"""The search index over the local transcripts: SQLite FTS5 in a file of its own, next to nothing that syncs.

What is in it: per session one card (id, file, working directories, time range, first prompt, edited
file names, branch) and per prompt or answer text the search terms with the byte position of the line
in its transcript. The FTS table is contentless: it can find a text but not return it, so the
conversations exist only in the transcript files. Tool calls, tool results, thinking and images are
not indexed at all.

Two connections: one writer, used by `update` under a lock, and one reader for all searches. With
WAL the reader is never blocked by the writer, and every transcript is written in a short
transaction of its own.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Sequence

from ...core import paths, redaction
from . import textclean, transcript

SCHEMA_VERSION = 1
CHUNK_CHARS = 4000          # longer texts are indexed as several chunks of the same line
MIN_TEXT_CHARS = 3          # shorter texts ("ok") are not worth an entry
CONCERN_CHARS = 300         # stored length of the first prompt
MAX_EDITED_FILES = 20
MAX_CWDS = 40
LEAD_PROMPTS = 3            # that many leading prompts identify a conversation, see `_link_families`
HEAD_BYTES = 512            # start of the file, hashed to notice a replaced file

_TOKENIZER = "unicode61 remove_diacritics 2 tokenchars '_'"
_TABLES = (
    "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID",
    """CREATE TABLE session(
        id TEXT PRIMARY KEY, file TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
        offset INTEGER NOT NULL,            -- bytes read so far: the end of the last complete line
        head TEXT NOT NULL,                 -- "<length>:<sha1>" of the first bytes
        first_cwd TEXT, cwds TEXT NOT NULL, first_ts REAL, last_ts REAL,
        concern TEXT NOT NULL,              -- first real user prompt: cleaned, redacted and cut
        files TEXT NOT NULL,                -- names of the files edited last, oldest first
        branch TEXT, entries INTEGER NOT NULL,
        parent TEXT                         -- for a forked or resumed copy: the oldest session of its family
    ) WITHOUT ROWID""",
    "CREATE INDEX session_parent ON session(parent)",
    "CREATE TABLE lead(hash TEXT NOT NULL, session TEXT NOT NULL, PRIMARY KEY(hash, session)) WITHOUT ROWID",
    "CREATE INDEX lead_session ON lead(session)",
    """CREATE TABLE chunk_meta(
        id INTEGER PRIMARY KEY, session TEXT NOT NULL,
        entry INTEGER NOT NULL,             -- number of the prompt or answer within its session, from 1
        part INTEGER NOT NULL, role TEXT NOT NULL, ts REAL,
        pos INTEGER NOT NULL,               -- byte position of the line in the transcript
        chars INTEGER NOT NULL)""",
    "CREATE INDEX chunk_meta_session ON chunk_meta(session, entry)",
)


def searchable(text: str) -> str:
    """The text of a prompt or an answer as it is indexed; empty when it is not worth an entry."""
    cleaned = textclean.clean(text).strip()
    return cleaned if len(cleaned) >= MIN_TEXT_CHARS else ""


def split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Cuts a long text into parts of at most `limit` characters, at a paragraph, line or word where possible."""
    parts: list[str] = []
    while len(text) > limit:
        cut_at = -1
        for separator in ("\n\n", "\n", " "):
            cut_at = text.rfind(separator, limit // 2, limit)
            if cut_at > 0:
                break
        if cut_at <= 0:
            cut_at = limit
        parts.append(text[:cut_at])
        text = text[cut_at:].lstrip()
    if text:
        parts.append(text)
    return parts


def normalize_path(path: str) -> str:
    """Comparable form of a directory: forward slashes, no trailing slash, lower case on Windows."""
    path = path.replace("\\", "/").rstrip("/")
    return path.lower() if os.name == "nt" else path


def same_project(cwds: Iterable[str], project_roots: Sequence[str]) -> bool:
    """True when one of the working directories lies at or below one of the project roots."""
    roots = [normalize_path(root) for root in project_roots if root]
    for cwd in cwds:
        folder = normalize_path(cwd)
        if any(folder == root or folder.startswith(root + "/") for root in roots):
            return True
    return False


@dataclass
class Card:
    """What the index knows about one session."""
    id: str
    file: str
    first_cwd: str | None = None
    cwds: list[str] = field(default_factory=list)
    first_ts: float | None = None
    last_ts: float | None = None
    concern: str = ""
    files: list[str] = field(default_factory=list)
    branch: str | None = None
    entries: int = 0
    parent: str | None = None


_CARD_COLUMNS = "id, file, first_cwd, cwds, first_ts, last_ts, concern, files, branch, entries, parent"
_KNOWN = "SELECT id, file, size, mtime_ns FROM session"


def _card(row: tuple) -> Card:
    return Card(row[0], row[1], row[2], json.loads(row[3]), row[4], row[5], row[6], json.loads(row[7]), row[8], row[9], row[10])


def _head(handle: BinaryIO, length: int) -> str:
    handle.seek(0)
    data = handle.read(length)
    return f"{len(data)}:{hashlib.sha1(data).hexdigest()}"


class SessionIndex:
    # False forces the fallback for SQLite before 3.43, which cannot delete from a contentless table.
    # The fallback keeps a copy of the indexed texts inside the index file.
    contentless = True

    def __init__(self, db_path: Path | None = None, transcripts_root: Path | None = None):
        self.db_path = Path(db_path) if db_path is not None else paths.cache_home() / "sessions" / "index.db"
        self.transcripts_root = (Path(transcripts_root) if transcripts_root is not None
                                 else Path.home() / ".claude" / "projects")
        self.checked: float | None = None           # time of the last `update` of this object
        self._write_lock = threading.Lock()
        self._read_lock = threading.RLock()
        self._closed = False
        self._seen_version = -1
        self._total: int | None = None
        self._doc_freq: dict[str, int] = {}
        self._project_cache: dict[tuple[str, ...], frozenset[str]] = {}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._writer = self._open_writer()
        self._reader = self._connect()
        self._reader.execute("PRAGMA query_only = 1")

    # ---- opening -------------------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None, check_same_thread=False)
        con.execute("PRAGMA busy_timeout = 10000")
        return con

    def _open_writer(self) -> sqlite3.Connection:
        """Opens the database. An index of another schema version or a damaged file is rebuilt."""
        con = None
        try:
            con = self._connect()
            version = con.execute("PRAGMA user_version").fetchone()[0]
            objects = con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
            usable = version == SCHEMA_VERSION or (version == 0 and objects == 0)
        except sqlite3.DatabaseError:
            usable = False
        if not usable:
            if con is not None:
                con.close()
            self._discard()
            con = self._connect()
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA journal_size_limit = 1048576")      # the WAL file shrinks again after a large build
        if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            self._create(con)
        return con

    def _discard(self) -> None:
        """Removes the index file. Nothing is lost: the index is rebuilt from the transcripts."""
        for suffix in ("-wal", "-shm", ""):
            try:
                Path(str(self.db_path) + suffix).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                if suffix:
                    continue
                self._empty_in_place()              # held open by another process (Windows)

    def _empty_in_place(self) -> None:
        con = self._connect()
        try:
            names = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
            for name in names:
                try:
                    con.execute(f'DROP TABLE IF EXISTS "{name}"')
                except sqlite3.DatabaseError:
                    pass                            # shadow table of a virtual table that is already gone
            con.execute("PRAGMA user_version = 0")
        finally:
            con.close()

    def _create(self, con: sqlite3.Connection) -> None:
        con.execute("BEGIN IMMEDIATE")
        try:
            for statement in _TABLES:
                con.execute(statement)
            mode = "stored"
            if self.contentless:
                try:
                    con.execute("CREATE VIRTUAL TABLE chunk USING fts5(text, content='', contentless_delete=1, "
                                f'tokenize="{_TOKENIZER}")')
                    mode = "contentless"
                except sqlite3.OperationalError:
                    pass
            if mode == "stored":
                con.execute(f'CREATE VIRTUAL TABLE chunk USING fts5(text, tokenize="{_TOKENIZER}")')
            con.execute("CREATE VIRTUAL TABLE chunk_v USING fts5vocab(chunk, row)")
            con.execute("INSERT INTO meta VALUES ('fts', ?)", (mode,))
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self._write_lock, self._read_lock:
            if self._closed:
                return
            self._closed = True
            self._reader.close()
            self._writer.close()

    # ---- reading -------------------------------------------------------------------------------

    def query(self, sql: str, args: Sequence[Any] = ()) -> list[tuple]:
        """Runs a read on the shared reader connection. Safe from any thread."""
        with self._read_lock:
            return self._reader.execute(sql, args).fetchall()

    def _fresh(self) -> None:
        """Drops the cached counts when any connection has changed the database."""
        version = self._reader.execute("PRAGMA data_version").fetchone()[0]
        if version != self._seen_version:
            self._seen_version = version
            self._total = None
            self._doc_freq = {}
            self._project_cache = {}

    def chunk_total(self) -> int:
        with self._read_lock:
            self._fresh()
            if self._total is None:
                self._total = self._reader.execute("SELECT count(*) FROM chunk_meta").fetchone()[0]
            return self._total

    def doc_freq(self, term: str) -> int:
        """Number of chunks that contain the term."""
        with self._read_lock:
            self._fresh()
            count = self._doc_freq.get(term)
            if count is None:
                row = self._reader.execute("SELECT doc FROM chunk_v WHERE term = ?", (term,)).fetchone()
                count = self._doc_freq[term] = row[0] if row else 0
            return count

    def card(self, session_id: str) -> Card | None:
        rows = self.query(f"SELECT {_CARD_COLUMNS} FROM session WHERE id = ?", (session_id,))
        return _card(rows[0]) if rows else None

    def cards(self, session_ids: Iterable[str]) -> dict[str, Card]:
        rows = self.query(f"SELECT {_CARD_COLUMNS} FROM session WHERE id IN (SELECT value FROM json_each(?))",
                          (json.dumps(list(session_ids)),))
        return {row[0]: _card(row) for row in rows}

    def resolve(self, prefix: str) -> list[str]:
        """All session ids that start with the prefix."""
        prefix = prefix.strip().lower()
        if not prefix:
            return []
        return [r[0] for r in self.query("SELECT id FROM session WHERE substr(lower(id), 1, ?) = ? ORDER BY id",
                                         (len(prefix), prefix))]

    def short_id(self, session_id: str, length: int = 8) -> str:
        """The first eight characters, or as many more as it takes to be unique."""
        while length < len(session_id) and len(self.resolve(session_id[:length])) > 1:
            length += 4
        return session_id[:length]

    def relatives(self, session_id: str) -> set[str]:
        """The session and every forked or resumed copy of the same conversation."""
        rows = self.query("SELECT parent FROM session WHERE id = ?", (session_id,))
        root = rows[0][0] if rows and rows[0][0] else session_id
        return {session_id, root, *(r[0] for r in self.query("SELECT id FROM session WHERE parent = ?", (root,)))}

    def project_sessions(self, project_roots: Sequence[str]) -> frozenset[str]:
        """Ids of the sessions that ran at or below one of the roots."""
        key = tuple(sorted(normalize_path(root) for root in project_roots if root))
        if not key:
            return frozenset()
        with self._read_lock:
            self._fresh()
            found = self._project_cache.get(key)
            if found is None:
                rows = self._reader.execute("SELECT id, cwds FROM session").fetchall()
                found = frozenset(sid for sid, cwds in rows if same_project(json.loads(cwds), key))
                self._project_cache[key] = found
            return found

    def recent(self, project_roots: Sequence[str], exclude: Iterable[str] = (), limit: int = 5) -> list[Card]:
        """The latest sessions of the project that have a user prompt, newest first."""
        wanted = self.project_sessions(project_roots) - set(exclude)
        if not wanted:
            return []
        rows = self.query(
            f"SELECT {_CARD_COLUMNS} FROM session WHERE concern != '' AND id IN (SELECT value FROM json_each(?)) "
            "ORDER BY coalesce(last_ts, 0) DESC, id LIMIT ?", (json.dumps(sorted(wanted)), limit))
        return [_card(row) for row in rows]

    def entries(self, session_id: str) -> list[tuple[int, int, int, str]]:
        """(entry, byte position, characters, role) of every indexed prompt and answer, in order."""
        return self.query("SELECT entry, min(pos), sum(chars), role FROM chunk_meta WHERE session = ? "
                          "GROUP BY entry ORDER BY entry", (session_id,))

    def stats(self) -> dict[str, Any]:
        sessions, with_text = self.query("SELECT count(*), coalesce(sum(entries > 0), 0) FROM session")[0]
        meta = dict(self.query("SELECT key, value FROM meta"))
        size = 0
        for suffix in ("", "-wal"):
            try:
                size += os.path.getsize(str(self.db_path) + suffix)
            except OSError:
                pass
        return {"sessions": sessions, "with_text": with_text, "chunks": self.chunk_total(), "bytes": size,
                "changed": float(meta["changed"]) if "changed" in meta else None, "checked": self.checked,
                "stores_text": meta.get("fts") != "contentless"}

    # ---- writing -------------------------------------------------------------------------------

    def _scan(self) -> tuple[dict[str, tuple[int, int]], set[str], bool]:
        """Transcripts on disk with size and change time, the folders that could not be listed, and
        whether the root itself could be. Subfolders of a project folder hold subagent files and are left out."""
        found: dict[str, tuple[int, int]] = {}
        unreadable: set[str] = set()
        try:
            folders = [entry.path for entry in os.scandir(self.transcripts_root) if entry.is_dir()]
        except FileNotFoundError:
            return found, unreadable, True
        except OSError:
            return found, unreadable, False
        for folder in folders:
            try:
                names = [entry.path for entry in os.scandir(folder) if entry.name.endswith(".jsonl") and entry.is_file()]
            except OSError:
                unreadable.add(folder)
                continue
            for name in names:
                try:
                    status = os.stat(name)          # not the directory entry: Windows updates that one late
                except OSError:
                    continue
                found[name] = (status.st_size, status.st_mtime_ns)
        return found, unreadable, True

    def _work(self, rows: Iterable[tuple]) -> tuple[list[str], list[str], int]:
        """Files to index (newest first), ids of sessions whose file is gone, and the unchanged count.

        `rows` is what the index holds: (id, file, size, mtime_ns) per session.
        """
        found, unreadable, root_listed = self._scan()
        known = {row[1]: (row[0], row[2], row[3]) for row in rows}
        gone = [sid for file, (sid, _, _) in known.items()
                if root_listed and file not in found and os.path.dirname(file) not in unreadable]
        newest: dict[str, str] = {}                 # one file per session id, should two folders hold the same name
        for file in found:
            stem = Path(file).stem
            if stem not in newest or found[file][1] > found[newest[stem]][1]:
                newest[stem] = file
        todo: list[tuple[int, str]] = []
        unchanged = 0
        for file in newest.values():
            if file in known and known[file][1:] == found[file]:
                unchanged += 1
            else:
                todo.append((found[file][1], file))
        todo.sort(reverse=True)
        return [file for _, file in todo], gone, unchanged

    def pending(self) -> int:
        """Number of transcripts that the next `update` would read."""
        if self._closed:
            return 0
        return len(self._work(self.query(_KNOWN))[0])       # on the reader: a running update is not waited for

    def update(self, budget_seconds: float | None = None) -> dict:
        """Brings the index up to date: reads new and changed transcripts, drops deleted ones.

        Grown files are read from where the last read ended. With a budget the newest files come
        first and the rest is reported as pending; at least one file is handled per call.
        """
        started = time.monotonic()
        counts = {"indexed": 0, "removed": 0, "skipped": 0, "pending": 0}
        with self._write_lock:
            if self._closed:
                return counts
            todo, gone, counts["skipped"] = self._work(self._writer.execute(_KNOWN).fetchall())
            for session_id in gone:
                self._transaction(lambda sid=session_id: self._delete(sid, with_card=True))
                counts["removed"] += 1
            for number, file in enumerate(todo):
                if budget_seconds is not None and number and time.monotonic() - started > budget_seconds:
                    counts["pending"] += len(todo) - number
                    break
                try:
                    self._index_file(Path(file))
                    counts["indexed"] += 1
                except OSError:
                    counts["pending"] += 1          # locked or just deleted: the next run tries again
            if counts["indexed"] or counts["removed"]:
                self._transaction(self._link_families)
                self._transaction(lambda: self._writer.execute(
                    "INSERT OR REPLACE INTO meta VALUES ('changed', ?)", (repr(time.time()),)))
            self.checked = time.time()
        return counts

    def _transaction(self, work: Callable[[], Any]) -> None:
        self._writer.execute("BEGIN IMMEDIATE")
        try:
            work()
            self._writer.execute("COMMIT")
        except BaseException:
            self._writer.execute("ROLLBACK")
            raise

    def _delete(self, session_id: str, with_card: bool) -> None:
        con = self._writer
        con.execute("DELETE FROM chunk WHERE rowid IN (SELECT id FROM chunk_meta WHERE session = ?)", (session_id,))
        con.execute("DELETE FROM chunk_meta WHERE session = ?", (session_id,))
        con.execute("DELETE FROM lead WHERE session = ?", (session_id,))
        if with_card:
            con.execute("DELETE FROM session WHERE id = ?", (session_id,))

    def _index_file(self, path: Path) -> None:
        """Reads one transcript, outside any transaction, and then writes its rows in a single short one."""
        con = self._writer
        session_id = path.stem
        chunks: list[tuple[int, int, str, float | None, int, str]] = []
        leads: list[str] = []
        with path.open("rb") as handle:
            status = os.fstat(handle.fileno())      # before reading: what is appended meanwhile shows as a change
            row = con.execute(f"SELECT {_CARD_COLUMNS}, size, offset, head FROM session WHERE id = ?", (session_id,)).fetchone()
            card, offset, lead_count, append = Card(session_id, str(path)), 0, 0, False
            if row is not None and row[1] == str(path) and status.st_size >= row[11]:
                if _head(handle, int(row[13].split(":", 1)[0])) == row[13]:
                    # The same file, grown: continue after the last complete line.
                    card, offset, append = _card(row), row[12], True
                    lead_count = con.execute("SELECT count(*) FROM lead WHERE session = ?", (session_id,)).fetchone()[0]
            if append and int(row[13].split(":", 1)[0]) >= HEAD_BYTES:
                head = row[13]
            else:
                head = _head(handle, HEAD_BYTES)
            for start, end, line in transcript.read_open(handle, offset):
                offset = end
                if line is None:
                    continue
                if line.ts is not None:
                    card.first_ts = line.ts if card.first_ts is None else card.first_ts
                    card.last_ts = line.ts
                if line.cwd and line.cwd not in card.cwds and len(card.cwds) < MAX_CWDS:
                    card.cwds.append(line.cwd)
                    card.first_cwd = card.first_cwd or line.cwd
                card.branch = line.branch or card.branch
                for name in line.edited:                # a file edited again moves to the end
                    if name in card.files:
                        card.files.remove(name)
                    card.files.append(name)
                text = searchable(line.text) if line.text else ""
                if not text:
                    continue
                card.entries += 1
                if line.role == "user" and lead_count + len(leads) < LEAD_PROMPTS and line.ts is not None:
                    leads.append(hashlib.sha1(f"{line.ts!r}\n{text}".encode("utf-8", "replace")).hexdigest())
                text = redaction.redact(text)[0]        # no secret becomes a search term or part of a card
                if line.role == "user" and not card.concern:
                    card.concern = textclean.one_line(text)[:CONCERN_CHARS]
                for part, piece in enumerate(split_chunks(text)):
                    chunks.append((card.entries, part, line.role, line.ts, start, piece))
        card.files = card.files[-MAX_EDITED_FILES:]

        def write() -> None:
            if not append:
                self._delete(session_id, with_card=False)
            first_id = con.execute("SELECT coalesce(max(id), 0) FROM chunk_meta").fetchone()[0] + 1
            con.executemany(
                "INSERT INTO chunk_meta(id, session, entry, part, role, ts, pos, chars) VALUES (?,?,?,?,?,?,?,?)",
                [(first_id + n, session_id, entry, part, role, ts, pos, len(piece))
                 for n, (entry, part, role, ts, pos, piece) in enumerate(chunks)])
            con.executemany("INSERT INTO chunk(rowid, text) VALUES (?, ?)",
                            [(first_id + n, chunk[5]) for n, chunk in enumerate(chunks)])
            con.executemany("INSERT OR IGNORE INTO lead VALUES (?, ?)", [(digest, session_id) for digest in leads])
            con.execute(
                "INSERT OR REPLACE INTO session(id, file, size, mtime_ns, offset, head, first_cwd, cwds, first_ts, last_ts, "
                "concern, files, branch, entries, parent) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (session_id, str(path), status.st_size, status.st_mtime_ns, offset, head, card.first_cwd,
                 json.dumps(card.cwds), card.first_ts, card.last_ts, card.concern, json.dumps(card.files), card.branch,
                 card.entries, card.parent if append else None))

        self._transaction(write)

    def _link_families(self) -> None:
        """Marks forked and resumed copies of a conversation.

        A copy starts with the lines of its origin, unchanged. Two sessions that share one of their
        first prompts, with the same text and the same timestamp, are therefore one family. Its oldest
        member (the one whose last line is the earliest) is the parent of the others and has none itself.
        """
        con = self._writer
        root: dict[str, str] = {}

        def find(sid: str) -> str:
            while root.setdefault(sid, sid) != sid:
                root[sid] = root[root[sid]]
                sid = root[sid]
            return sid

        members: dict[str, list[str]] = {}
        for digest, session_id in con.execute("SELECT hash, session FROM lead"):
            members.setdefault(digest, []).append(session_id)
        for group in members.values():
            for other in group[1:]:
                root[find(other)] = find(group[0])
        families: dict[str, list[str]] = {}
        for session_id in list(root):
            families.setdefault(find(session_id), []).append(session_id)
        ended = {r[0]: r[1] or 0.0 for r in con.execute("SELECT id, last_ts FROM session")}
        wanted: dict[str, str] = {}
        for family in families.values():
            if len(family) > 1:
                parent = min(family, key=lambda sid: (ended.get(sid, 0.0), sid))
                wanted.update({sid: parent for sid in family if sid != parent})
        current = {r[0]: r[1] for r in con.execute("SELECT id, parent FROM session WHERE parent IS NOT NULL")}
        for session_id in current.keys() - wanted.keys():
            con.execute("UPDATE session SET parent = NULL WHERE id = ?", (session_id,))
        for session_id, parent in wanted.items():
            if current.get(session_id) != parent:
                con.execute("UPDATE session SET parent = ? WHERE id = ?", (parent, session_id))
