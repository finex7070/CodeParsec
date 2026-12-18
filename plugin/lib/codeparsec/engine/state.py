"""What the daemon keeps in memory, and the little it persists about sessions."""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..core import config, paths, project
from ..core.store import MemoryStore, StoreError, ladybug_migration
from . import memory
from .delta import DeltaState
from .guard import GuardState
from .sessions.index import SessionIndex

_SESSION_MAX_AGE = 7 * 24 * 3600     # forget sessions that have been silent for a week
log = logging.getLogger("codeparsec.state")


def code_index_leftovers() -> list[Path]:
    """Folders the removed code index wrote: its per-project caches and the indexers it installed."""
    return [paths.cache_home() / "codegraph", paths.data_home() / "tools"]


def take_over_old_memory(store: MemoryStore) -> None:
    """One-time takeover from the former graph database; with it go the files of the removed code index."""
    if ladybug_migration.migrate(store) == "migrated":
        for folder in code_index_leftovers():
            shutil.rmtree(folder, ignore_errors=True)


@dataclass
class Session:
    id: str
    cwd: str
    registered: float
    last_seen: float
    resolution: project.Resolution | None = None     # not persisted, resolved again on demand
    guard: GuardState = field(default_factory=GuardState)
    delta: DeltaState = field(default_factory=DeltaState)
    shown_memory: set[str] = field(default_factory=set)        # memory entries already put into this context
    hinted_sessions: set[str] = field(default_factory=set)     # earlier sessions already pointed to
    reader_hints: set[str] = field(default_factory=set)        # pointers to the data and diff reader already given
    lost_bets: set[str] = field(default_factory=set)           # calls whose shortened output was fetched back in full
    run_hinted: bool = False                                   # the pointer to `codeparsec run` was given
    compact_note: int = 0                                      # context size to report with the next prompt (0 = nothing)
    context_hinted_at: int = 0                                 # context mark /compact was last suggested for (0 = not yet)
    edited: list[str] = field(default_factory=list)            # files the main context edited or wrote, newest last

    def note_edit(self, file_path: str, keep: int = 20) -> None:
        """For the compaction guidance: the most recent edits, each file once."""
        if not file_path:
            return
        if file_path in self.edited:
            self.edited.remove(file_path)
        self.edited.append(file_path)
        del self.edited[:-keep]


class Engine:
    """Single owner of all engine state. Every access goes through `lock`."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.started = time.time()
        self.last_request = time.monotonic()
        self.ready = False
        self.secret = ""
        self.registry = project.Registry()
        self.sessions: dict[str, Session] = {}
        self._sessions_file = paths.data_home() / "sessions.json"
        self._config_cache: dict[str, tuple[float, config.Config]] = {}
        self._resolution_cache: dict[str, tuple[float, project.Resolution]] = {}
        self._store: MemoryStore | None = None
        self._sessions_index: SessionIndex | None = None
        self.store_error = ""
        self.ui = None                                              # the local web interface, created on first use
        self._roots_file = paths.data_home() / "project_roots.json"
        self._roots: dict[str, list[str]] = self._load_roots()
        self.archived: dict[str, tuple[str, str]] = {}          # archive id -> (session id, call signature)
        self._load_sessions()

    # -- sessions ---------------------------------------------------------

    def _load_sessions(self) -> None:
        """Registrations survive a daemon restart, so hooks of running sessions keep being accepted."""
        try:
            raw = json.loads(self._sessions_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now = time.time()
        for item in raw if isinstance(raw, list) else []:
            try:
                if now - float(item["last_seen"]) < _SESSION_MAX_AGE:
                    self.sessions[item["id"]] = Session(item["id"], item["cwd"], float(item["registered"]), float(item["last_seen"]))
            except (KeyError, TypeError, ValueError):
                continue

    def _save_sessions(self) -> None:
        data = [{"id": s.id, "cwd": s.cwd, "registered": s.registered, "last_seen": s.last_seen} for s in self.sessions.values()]
        tmp = self._sessions_file.with_name(self._sessions_file.name + ".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self._sessions_file)
        except OSError:
            pass

    def register(self, session_id: str, cwd: str) -> Session:
        with self.lock:
            now = time.time()
            session = self.sessions.get(session_id)
            if session is None:
                session = Session(session_id, cwd, now, now)
                self.sessions[session_id] = session
            session.cwd = cwd
            session.last_seen = now
            session.resolution = project.resolve(cwd, self.registry)
            self._save_sessions()
            self.note_project(session.resolution)
            return session

    def known(self, session_id: str | None) -> Session | None:
        with self.lock:
            session = self.sessions.get(session_id or "")
            if session:
                session.last_seen = time.time()
            return session

    def remember_archived(self, ident: str, session_id: str, signature: str) -> None:
        with self.lock:
            self.archived[ident] = (session_id, signature)
            while len(self.archived) > 2000:
                self.archived.pop(next(iter(self.archived)))

    def archived_for(self, session_id: str, limit: int) -> list[str]:
        """Archive ids of this session's shortened outputs, newest first."""
        with self.lock:
            own = [ident for ident, (sid, _) in self.archived.items() if sid == session_id]
        return own[::-1][:limit]

    def lost_bet(self, ident: str) -> bool:
        """The model fetched this original back in full: do not shorten the same call again in that session."""
        with self.lock:
            entry = self.archived.get(ident)
            session = self.sessions.get(entry[0]) if entry else None
            if session is None:
                return False
            session.lost_bets.add(entry[1])
            return True

    def forget(self, session_id: str) -> None:
        with self.lock:
            if self.sessions.pop(session_id, None):
                self._save_sessions()

    def resolution_for(self, cwd: str | Path) -> project.Resolution:
        """Project of a folder. Resolving starts git, so the answer is reused for a few seconds."""
        key = os.path.normcase(str(cwd))
        with self.lock:
            cached = self._resolution_cache.get(key)
            now = time.monotonic()
            if cached is None or now - cached[0] > 10.0:
                cached = (now, project.resolve(cwd, self.registry))
                self._resolution_cache[key] = cached
                self._note_root(cached[1])
            return cached[1]

    # -- folders of a project (for the web interface) ------------------------

    def _load_roots(self) -> dict[str, list[str]]:
        try:
            raw = json.loads(self._roots_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(k): [str(p) for p in v] for k, v in raw.items() if isinstance(v, list)} if isinstance(raw, dict) else {}

    def _note_root(self, res: project.Resolution) -> None:
        """Remember where a project lives, so the web interface can reach its files and settings without a session."""
        if res.kind != "project" or res.project is None or res.root is None:
            return
        root = str(res.root)
        known = self._roots.setdefault(res.project.id, [])
        if root in known:
            return
        known.append(root)
        try:
            paths.ensure_dir(self._roots_file.parent)
            self._roots_file.write_text(json.dumps(self._roots, indent=1), encoding="utf-8")
        except OSError:
            pass

    def ui_auth(self):
        """Keys and sessions of the local web interface, kept in memory only."""
        with self.lock:
            if self.ui is None:
                from .web.auth import UiAuth
                self.ui = UiAuth()
            return self.ui

    def roots_of(self, project_id: str) -> list[str]:
        """Folders of a project that still exist, most recently learned last."""
        with self.lock:
            return [r for r in self._roots.get(project_id, []) if Path(r).is_dir()]

    def forget_roots(self, project_id: str, root: str | None = None) -> None:
        with self.lock:
            if root is None:
                self._roots.pop(project_id, None)
            elif root in self._roots.get(project_id, []):
                self._roots[project_id].remove(root)
            try:
                self._roots_file.write_text(json.dumps(self._roots, indent=1), encoding="utf-8")
            except OSError:
                pass

    def refresh_resolutions(self) -> None:
        """After an assignment changed, running sessions must see it."""
        with self.lock:
            self._resolution_cache.clear()
            self._config_cache.clear()
            for session in self.sessions.values():
                session.resolution = project.resolve(session.cwd, self.registry)

    # -- memory database ----------------------------------------------------

    def store(self) -> MemoryStore | None:
        """The memory database, opened on first use. None when it cannot be opened; `store_error`
        then says why. Everything outside memory keeps working without it."""
        with self.lock:
            if self._store is None and not self.store_error:
                try:
                    self._store = MemoryStore()
                except (StoreError, OSError) as exc:
                    self.store_error = f"The memory database could not be opened: {exc}"
                else:
                    take_over_old_memory(self._store)
            return self._store

    def close_store(self) -> None:
        with self.lock:
            if self._store is not None:
                self._store.close()
                self._store = None

    def note_project(self, res: project.Resolution) -> None:
        """Every project has a Project node in the memory database. Writing it again changes nothing."""
        if res.kind != "project" or res.project is None:
            return
        store = self.store()
        if store is None:
            return
        try:
            store.upsert_node("Project", res.project.id, {"name": res.project.name})
        except StoreError:
            pass

    # -- memory and earlier sessions ---------------------------------------

    def memory_context(self, cwd: str | Path, session_id: str = "") -> memory.Context | None:
        """Everything the memory module needs for one call, or None when the memory database is unavailable."""
        store = self.store()
        if store is None:
            return None
        res = self.resolution_for(cwd)
        in_project = res.kind == "project" and res.project is not None
        try:
            author = os.getlogin()
        except OSError:
            author = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        return memory.Context(
            store=store, project_id=res.project.id if in_project else "", project_name=res.project.name if in_project else "",
            project_root=res.root if in_project else None, cwd=str(cwd), session_id=session_id, author=author)

    def project_roots(self, cwd: str | Path) -> list[str]:
        res = self.resolution_for(cwd)
        return [str(res.root)] if res.kind == "project" and res.root is not None else []

    def sessions_index(self) -> SessionIndex:
        """Search index over Claude Code's local transcripts, opened on first use."""
        with self.lock:
            if self._sessions_index is None:
                root = os.environ.get("CODEPARSEC_TRANSCRIPTS")           # tests point this at synthetic transcripts
                self._sessions_index = SessionIndex(transcripts_root=Path(root) if root else None)
            return self._sessions_index

    def close_sessions_index(self) -> None:
        with self.lock:
            if self._sessions_index is not None:
                self._sessions_index.close()
                self._sessions_index = None

    def session_for_cwd(self, cwd: str | Path) -> Session | None:
        """The command line does not know its session id; the most recently active session in the folder is it."""
        key = os.path.normcase(os.path.abspath(str(cwd)))
        with self.lock:
            matching = [s for s in self.sessions.values() if os.path.normcase(os.path.abspath(s.cwd)) == key]
            return max(matching, key=lambda s: s.last_seen) if matching else None

    # -- settings ---------------------------------------------------------

    def config_for(self, cwd: str | Path | None) -> config.Config:
        root = None
        if cwd is not None:
            res = self.resolution_for(cwd)
            root = res.root if res.kind == "project" else None
        return config.load(root)

    def config_for_session(self, session: Session) -> config.Config:
        """Settings for a hook call. Hooks run on every tool call, so nothing here may start a process:
        the project comes from the registration and the files are re-read at most every few seconds."""
        with self.lock:
            if session.resolution is None:
                session.resolution = project.resolve(session.cwd, self.registry)
            res = session.resolution
            root = res.root if res.kind == "project" else None
            key = str(root)
            cached = self._config_cache.get(key)
            now = time.monotonic()
            if cached is None or now - cached[0] > 5.0:
                cached = (now, config.load(root))
                self._config_cache[key] = cached
            return cached[1]
