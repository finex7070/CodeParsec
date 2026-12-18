"""Memory entries as the commands see them: a cached view of the memory database, ids, anchors, staleness, writes.

View. Everything works on a snapshot of the Memory nodes of one project plus global memory
(tombstoned ones included, so that ids stay resolvable) with their anchors and links. Loading
2,000 entries costs tens of milliseconds, too much for every prompt, so the snapshot is kept
per store and project and reloaded when the store's logical clock has moved, and at the latest
after SNAPSHOT_MAX_SECONDS. Writes made through this module patch the snapshot in place.
Limits: a write by another thread between the start and the end of one of our writes is not
seen until the clock moves again; rows taken over from the server or an import with versions
below the local clock do not move it, and really removed rows (purge, project removal) do not
either. Whoever does that calls `invalidate(store)`; otherwise the view catches up after
SNAPSHOT_MAX_SECONDS.

Anchors. An anchor is an `anchored_at` edge from the Memory node to a `CodeFile` node (id from
`file_id(project, path)`, path relative to the project root, forward slashes). The node is
created with only `project_id` and `path` when it does not exist yet. The edge carries
`anchor_hash`: SHA-256 of the file's bytes at that moment with CRLF read as LF, so that a
checkout with other line endings is not a change. A symbol given
as `<file>::<Symbol>` is kept as a tag `anchor-symbol:<path>::<Symbol>` on the Memory node
(the edge has no column for it). Older databases may still hold anchors to `CodeSymbol` nodes;
they are read and shown like file anchors with their symbol name.

Staleness is computed when an entry is shown and never stored: the anchored file is missing or
its hash differs. It can only be checked for files of the session's own project. An entry
mirrored from an auto-memory file that was deleted carries the tag `auto-memory-deleted`
and counts as stale too.

An entry is "replaced" when a `replaces` edge points at it, even when the newer entry was
forgotten since: forgetting the newest version must not bring an old one back.

A new entry and its edges are written in separate transactions (the store offers no wider
one); a crash in between leaves an entry without its anchors.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ...core import project as core_project
from ...core.store import MemoryStore, file_id, new_memory_id
from . import text as tx
from .context import Context

LOCK = threading.RLock()            # one memory operation at a time
SNAPSHOT_MAX_SECONDS = 60.0         # a cached view is reloaded after this long even when the clock stands

MIN_ID_CHARS = 6                    # ids are shown with at least this many characters
MIN_PREFIX_CHARS = 4                # and accepted from this many on, when unique
SYMBOL_TAG = "anchor-symbol:"
AUTO_TAG = "auto-memory:"              # + topic name: the entry mirrors an auto-memory topic file
AUTO_FILE_TAG = "auto-memory-file:"    # + file stem, when it differs from the topic name
AUTO_DELETED_TAG = "auto-memory-deleted"
_AUTO_PREFIX = "auto-memory"
LINK_KINDS = ("replaces", "contradicts", "fixes", "justifies")


class MemoryProblem(Exception):
    """Something the caller did that cannot work; the message goes to the model."""


@dataclass(frozen=True)
class Anchor:
    table: str              # CodeFile or CodeSymbol
    node_id: str
    project_id: str         # project of the code node
    path: str
    symbol: str = ""
    anchor_hash: str = ""
    confidence: str = "EXTRACTED"

    @property
    def label(self) -> str:
        return f"{self.path}::{self.symbol}" if self.symbol else self.path


@dataclass
class Entry:
    node: dict[str, Any]
    anchors: list[Anchor] = field(default_factory=list)
    replaced_by: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)
    _terms: frozenset[str] | None = None
    _created: float | None = None
    _duplicate_key: str | None = None

    @property
    def duplicate_key(self) -> str:
        if self._duplicate_key is None:
            self._duplicate_key = tx.duplicate_key(self.text)
        return self._duplicate_key

    @property
    def id(self) -> str:
        return self.node["id"]

    @property
    def project_id(self) -> str:
        return self.node["project_id"]

    @property
    def is_global(self) -> bool:
        return not self.node["project_id"]

    @property
    def kind(self) -> str:
        return self.node["kind"]

    @property
    def text(self) -> str:
        return self.node["text"]

    @property
    def tags(self) -> list[str]:
        return self.node["tags"]

    @property
    def deleted(self) -> bool:
        return bool(self.node["deleted_at"])

    @property
    def live(self) -> bool:
        """Neither forgotten nor replaced: what search, digest and recall work on."""
        return not self.node["deleted_at"] and not self.replaced_by

    @property
    def created(self) -> float:
        if self._created is None:
            self._created = tx.parse_stamp(self.node["created_at"]) or 0.0
        return self._created

    @property
    def last_used(self) -> float | None:
        return tx.parse_stamp(self.node["last_used"]) if self.node["last_used"] else None

    @property
    def visible_tags(self) -> list[str]:
        return [t for t in self.tags if not t.startswith((SYMBOL_TAG, _AUTO_PREFIX))]

    @property
    def from_auto_memory(self) -> bool:
        return any(t.startswith(_AUTO_PREFIX) for t in self.tags)

    def symbols(self, path: str) -> list[str]:
        prefix = f"{SYMBOL_TAG}{path}::"
        return [t[len(prefix):] for t in self.tags if t.startswith(prefix)]

    def anchor_labels(self) -> list[str]:
        """`path` or `path::Symbol` per anchor, in a stable order."""
        out: list[str] = []
        for anchor in sorted(self.anchors, key=lambda a: a.label):
            names = [] if anchor.symbol else self.symbols(anchor.path)
            if names:
                out.extend(f"{anchor.path}::{name}" for name in names)
            else:
                out.append(anchor.label)
        return out

    def headline(self, limit: int = 0) -> str:
        return tx.one_line(self.node["title"] or self.text, limit)

    @property
    def terms(self) -> frozenset[str]:
        if self._terms is None:
            parts = [self.node["title"], self.text]
            for tag in self.tags:
                if tag.startswith(SYMBOL_TAG):
                    parts.append(tag.rpartition("::")[2])
                elif tag != AUTO_DELETED_TAG:
                    parts.append(tag.removeprefix(AUTO_FILE_TAG).removeprefix(AUTO_TAG))
            for anchor in self.anchors:
                parts.append(anchor.path.rsplit("/", 1)[-1])
                parts.append(anchor.symbol)
            self._terms = frozenset(tx.terms("\n".join(parts)))
        return self._terms


class Snapshot:
    def __init__(self, store: MemoryStore, project_id: str, previous: "Snapshot | None" = None):
        self.project_id = project_id
        self.scope = [project_id, ""] if project_id else [""]
        self.clock = store.clock
        self.loaded = time.monotonic()
        self.entries: dict[str, Entry] = {}
        self.links: list[tuple[str, str, str]] = []         # (kind, source id, target id), Memory to Memory
        for node in store.find_nodes("Memory", project_id=self.scope, include_deleted=True):
            self.entries[node["id"]] = Entry(node)
        edges = store.find_edges("anchored_at", project_id=self.scope)
        wanted: dict[str, set[str]] = {}
        for edge in edges:
            wanted.setdefault(edge["dst_table"], set()).add(edge["dst_id"])
        code: dict[tuple[str, str], dict] = {}
        for table, ids in wanted.items():
            for node in store.find_nodes(table, where=[("id", "in", sorted(ids))], include_deleted=True):
                code[(table, node["id"])] = node
        for edge in edges:
            entry = self.entries.get(edge["src_id"])
            target = code.get((edge["dst_table"], edge["dst_id"]))
            if entry is not None and target is not None:
                entry.anchors.append(Anchor(
                    edge["dst_table"], edge["dst_id"], target["project_id"], target["path"],
                    target.get("name", "") if edge["dst_table"] == "CodeSymbol" else "",
                    edge["anchor_hash"], edge["confidence"]))
        for kind in LINK_KINDS:
            for edge in store.find_edges(kind, project_id=self.scope):
                if edge["dst_table"] == "Memory" and edge["src_id"] in self.entries and edge["dst_id"] in self.entries:
                    self.add_link(kind, edge["src_id"], edge["dst_id"])
        # A global entry demoted into another project is replaced from outside this view.
        for edge in store.find_edges("replaces"):
            dst = self.entries.get(edge["dst_id"])
            if dst is not None and edge["src_id"] not in self.entries and edge["src_id"] not in dst.replaced_by:
                dst.replaced_by.append(edge["src_id"])
        if previous is not None:                              # tokenising is the expensive part of a reload
            for entry in self.entries.values():
                old = previous.entries.get(entry.id)
                if old is not None and old.node["version"] == entry.node["version"]:
                    entry._duplicate_key, entry._created = old._duplicate_key, old._created
                    if old.anchors == entry.anchors:
                        entry._terms = old._terms
        self.changed()

    def add_link(self, kind: str, src: str, dst: str) -> None:
        if (kind, src, dst) in self.links:
            return
        self.links.append((kind, src, dst))
        if kind == "replaces":
            self.entries[src].replaces.append(dst)
            self.entries[dst].replaced_by.append(src)

    def changed(self) -> None:
        self._df: dict[str, int] | None = None
        self._live: list[Entry] | None = None
        self._short: dict[str, str] | None = None
        self._dupes: dict[tuple[str, str], str] | None = None

    def added(self, entry: Entry) -> None:
        """Bring the derived tables up to date for one new live entry, instead of rebuilding them."""
        if self._live is not None:
            self._live.append(entry)
        if self._df is not None:
            for term in entry.terms:
                self._df[term] = self._df.get(term, 0) + 1
        if self._dupes is not None:
            self._dupes[(entry.project_id, entry.duplicate_key)] = entry.id
        if self._short is not None:
            head, need = entry.id[:MIN_ID_CHARS], MIN_ID_CHARS
            for other, short in self._short.items():
                if other.startswith(head):
                    shared = len(os.path.commonprefix([other, entry.id])) + 1
                    need = max(need, shared)
                    if shared > len(short):
                        self._short[other] = other[:shared]
            self._short[entry.id] = entry.id[:need]

    def live(self) -> list[Entry]:
        if self._live is None:
            self._live = [e for e in self.entries.values() if e.live]
        return self._live

    def document_frequency(self) -> tuple[dict[str, int], int]:
        """In how many live entries each term occurs, and the number of live entries."""
        if self._df is None:
            df: dict[str, int] = {}
            for entry in self.live():
                for term in entry.terms:
                    df[term] = df.get(term, 0) + 1
            self._df = df
        return self._df, len(self.live())

    def short_id(self, entry_id: str) -> str:
        """The shortest prefix (at least MIN_ID_CHARS) that names only this entry in the snapshot."""
        if self._short is None:
            ids = sorted(self.entries)
            short: dict[str, str] = {}
            for i, one in enumerate(ids):
                need = MIN_ID_CHARS
                for other in (ids[i - 1] if i else "", ids[i + 1] if i + 1 < len(ids) else ""):
                    need = max(need, len(os.path.commonprefix([one, other])) + 1)
                short[one] = one[:need]
            self._short = short
        return self._short.get(entry_id, entry_id[:MIN_ID_CHARS])

    def duplicate_of(self, project_id: str, text: str) -> str | None:
        """Id of a live entry in the same scope with the same normalised text."""
        if self._dupes is None:
            self._dupes = {(e.project_id, e.duplicate_key): e.id for e in self.live()}
        return self._dupes.get((project_id, tx.duplicate_key(text)))

    def resolve(self, given: str) -> Entry:
        """The entry an id or unique id prefix names. Raises MemoryProblem otherwise."""
        wanted = given.strip().lower()
        exact = self.entries.get(wanted)
        if exact is not None:
            return exact
        if len(wanted) < MIN_PREFIX_CHARS:
            raise MemoryProblem(f"{given}: too short, an ID needs at least {MIN_PREFIX_CHARS} characters.")
        found = [e for key, e in self.entries.items() if key.startswith(wanted)]
        if not found:
            raise MemoryProblem(f"{given}: no entry with this ID.")
        if len(found) > 1:
            names = ", ".join(sorted(self.short_id(e.id) for e in found)[:6])
            raise MemoryProblem(f"{given}: ambiguous, matches {len(found)} entries ({names}). Give more characters.")
        return found[0]


_SNAPSHOTS: "weakref.WeakKeyDictionary[MemoryStore, dict[str, Snapshot]]" = weakref.WeakKeyDictionary()


def snapshot(ctx: Context) -> Snapshot:
    """The current view for this context. Call with LOCK held."""
    per_store = _SNAPSHOTS.setdefault(ctx.store, {})
    snap = per_store.get(ctx.project_id)
    if (snap is None or snap.clock != ctx.store.clock
            or time.monotonic() - snap.loaded > SNAPSHOT_MAX_SECONDS):
        snap = per_store[ctx.project_id] = Snapshot(ctx.store, ctx.project_id, snap)
    return snap


def _written(ctx: Context, snap: Snapshot, content: bool = True) -> None:
    """Our own write is in the snapshot already; other views of this store reload by the clock.

    `content` is False when neither the set of live entries nor their words changed.
    """
    snap.clock = ctx.store.clock
    if content:
        snap.changed()


def invalidate(store: MemoryStore) -> None:
    """Drop every cached view of a store; for writers that do not move its clock (sync, import, purge)."""
    with LOCK:
        _SNAPSHOTS.pop(store, None)


def forget_snapshot(ctx: Context) -> None:
    """Drop the cached view, for example after a failed write."""
    _SNAPSHOTS.get(ctx.store, {}).pop(ctx.project_id, None)


# ---------------------------------------------------------------------------
# files, hashes, staleness
# ---------------------------------------------------------------------------

_HASHES: dict[str, tuple[int, int, str]] = {}       # path -> (mtime_ns, size, hash)


_RACY_NS = 2_000_000_000


def content_hash(path: Path) -> str | None:
    """SHA-256 of the file with CRLF read as LF; None when it cannot be read."""
    try:
        stat = path.stat()
        key = str(path)
        known = _HASHES.get(key)
        if known is not None and known[:2] == (stat.st_mtime_ns, stat.st_size):
            return known[2]
        digest = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        return None
    if time.time_ns() - stat.st_mtime_ns < _RACY_NS:
        # Written just now: a second write of the same size within the clock's resolution would look
        # unchanged. Such a file is hashed again next time instead of being remembered.
        _HASHES.pop(key, None)
        return digest
    if len(_HASHES) > 5000:
        _HASHES.clear()
    _HASHES[key] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def relative_path(ctx: Context, given: str) -> tuple[str, Path]:
    """A path as given by the caller as (path relative to the project root, absolute path).

    Relative paths are tried against the working directory first, then against the project root.
    """
    if not ctx.project_id or ctx.project_root is None:
        raise MemoryProblem("Anchors need a project; this session has none.")
    root = Path(os.path.realpath(ctx.project_root))
    raw = Path(given)
    candidates = [raw] if raw.is_absolute() else [Path(ctx.cwd) / raw, root / raw]
    chosen = next((c for c in candidates if c.exists()), candidates[0])
    full = Path(os.path.realpath(chosen))
    try:
        rel = full.relative_to(root)
    except ValueError:
        raise MemoryProblem(f"{given}: is not inside the project ({root}).") from None
    return rel.as_posix(), full


def file_anchor(ctx: Context, given: str, confidence: str = "EXTRACTED") -> Anchor:
    """An anchor for `<file>` or `<file>::<Symbol>` at the file's current content."""
    path_part, _, symbol = given.partition("::")
    rel, full = relative_path(ctx, path_part)
    if not full.is_file():
        raise MemoryProblem(f"{path_part}: no such file; an anchor needs an existing file.")
    digest = content_hash(full)
    if digest is None:
        raise MemoryProblem(f"{path_part}: not readable.")
    return Anchor("CodeFile", file_id(ctx.project_id, rel), ctx.project_id, rel, symbol.strip(), digest, confidence)


def stale_reasons(ctx: Context, entry: Entry) -> list[str]:
    """Why an entry may be outdated; empty when nothing speaks for it (or nothing can be checked)."""
    reasons: list[str] = []
    if AUTO_DELETED_TAG in entry.tags:
        reasons.append("auto-memory file deleted")
    if ctx.project_root is None or not ctx.project_id:
        return reasons
    for anchor in sorted(entry.anchors, key=lambda a: a.label):
        if anchor.project_id != ctx.project_id or not anchor.anchor_hash:
            continue
        current = content_hash(Path(ctx.project_root) / anchor.path)
        if current is None:
            reasons.append(f"{anchor.path} missing")
        elif current != anchor.anchor_hash:
            reasons.append(f"{anchor.path} changed")
    return list(dict.fromkeys(reasons))


def head_commit(ctx: Context) -> str:
    """HEAD of the project's repository, or "" without git. Starts git only when there is a `.git` above."""
    root = ctx.project_root
    if root is None or not ctx.project_id:
        return ""
    root = Path(root)
    if not any((folder / ".git").exists() for folder in (root, *root.parents)):
        return ""
    return core_project._git(root, "rev-parse", "HEAD") or ""


# ---------------------------------------------------------------------------
# writes
# ---------------------------------------------------------------------------

def _symbol_tags(anchors: Iterable[Anchor]) -> list[str]:
    return [f"{SYMBOL_TAG}{a.path}::{a.symbol}" for a in anchors if a.symbol and a.table == "CodeFile"]


def create(ctx: Context, snap: Snapshot, *, project_id: str, kind: str, text: str, title: str = "",
           tags: Iterable[str] = (), anchors: Iterable[Anchor] = (), commit: str = "", author: str | None = None,
           origin_session: str | None = None, origin_project: str | None = None,
           replaces: Iterable[str] = ()) -> Entry:
    """Write a new entry with its anchors and `replaces` edges and add it to the snapshot."""
    anchors = list(dict.fromkeys(anchors))
    store = ctx.store
    all_tags = list(dict.fromkeys([*tags, *_symbol_tags(anchors)]))
    try:
        node = store.upsert_node("Memory", new_memory_id(), {
            "project_id": project_id, "kind": kind, "title": title, "text": text, "tags": all_tags,
            "author": ctx.author if author is None else author,
            "origin_session": ctx.session_id if origin_session is None else origin_session,
            "origin_project": ctx.project_id if origin_project is None else origin_project,
            "valid_from_commit": commit, "visibility": "private", "confidence": "EXTRACTED",
        })
        entry = Entry(node)
        ref = ("Memory", node["id"])
        edges = []
        seen: set[tuple[str, str]] = set()
        for anchor in anchors:
            if (anchor.table, anchor.node_id) in seen:          # two symbols of one file: one edge
                continue
            seen.add((anchor.table, anchor.node_id))
            if anchor.table == "CodeFile" and store.get_node("CodeFile", anchor.node_id, include_deleted=True) is None:
                store.upsert_node("CodeFile", anchor.node_id, {"project_id": anchor.project_id, "path": anchor.path})
            edges.append((ref, (anchor.table, anchor.node_id),
                          {"anchor_hash": anchor.anchor_hash, "confidence": anchor.confidence}))
            entry.anchors.append(Anchor(anchor.table, anchor.node_id, anchor.project_id, anchor.path,
                                        anchor.symbol if anchor.table == "CodeSymbol" else "",
                                        anchor.anchor_hash, anchor.confidence))
        if edges:
            store.upsert_edges("anchored_at", edges)
        snap.entries[entry.id] = entry
        old_ids = list(dict.fromkeys(replaces))
        if old_ids:
            store.upsert_edges("replaces", [(ref, ("Memory", old)) for old in old_ids])
            for old in old_ids:
                snap.add_link("replaces", entry.id, old)
    except BaseException:
        forget_snapshot(ctx)
        raise
    if old_ids:
        _written(ctx, snap)
    else:
        snap.added(entry)
        _written(ctx, snap, content=False)
    return entry


def set_fields(ctx: Context, snap: Snapshot, entry: Entry, **props: Any) -> None:
    entry.node = ctx.store.upsert_node("Memory", entry.id, props)
    entry._terms = entry._duplicate_key = None
    _written(ctx, snap)


def count_use(ctx: Context, snap: Snapshot, entry: Entry) -> None:
    """Reading an entry in full counts as a use; the ranking prefers used entries."""
    entry.node = ctx.store.upsert_node("Memory", entry.id, {"uses": entry.node["uses"] + 1,
                                                           "last_used": tx.stamp(ctx.now())})
    _written(ctx, snap, content=False)


def forget(ctx: Context, snap: Snapshot, entry: Entry) -> bool:
    done = ctx.store.mark_deleted("Memory", entry.id)
    fresh = ctx.store.get_node("Memory", entry.id, include_deleted=True)
    if fresh is not None:
        entry.node = fresh
    _written(ctx, snap)
    return done


def link(ctx: Context, snap: Snapshot, kind: str, src: Entry, dst: Entry) -> None:
    ctx.store.upsert_edge(kind, ("Memory", src.id), ("Memory", dst.id))
    snap.add_link(kind, src.id, dst.id)
    _written(ctx, snap)


def scope_label(entry: Entry) -> str:
    return "global" if entry.is_global else "project"


def describe(ctx: Context, entry: Entry, stale: bool | None = None) -> str:
    """`convention, project, 3 days ago[, possibly stale]`: kind and provenance of an entry."""
    if stale is None:
        stale = bool(stale_reasons(ctx, entry))
    parts = [tx.KIND_LABEL.get(entry.kind, entry.kind), scope_label(entry), tx.age(ctx.now() - entry.created)]
    if stale:
        parts.append(tx.STALE_MARK)
    return ", ".join(parts)
