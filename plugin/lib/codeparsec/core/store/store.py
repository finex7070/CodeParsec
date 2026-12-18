"""The memory store: a narrow interface over the local memory database (SQLite).

Callers name tables, edge kinds and columns from the fixed schema and pass values; the store
builds the queries. Names are checked against the schema before they reach a query and values
always travel as parameters, so nothing a caller passes is ever executed as query text.

Layout. Two tables hold every row: `node` (key: table name and id) and `edge` (key: kind and
both ends). The columns that queries filter on (`project_id`, the sync state, the tombstone) are
real columns; all other schema columns live in the JSON column `props`. A third table, `meta`,
keeps the schema version, the logical clock and markers. The layout is relational on purpose,
so that a server database can use the same shape.

Rows are plain dicts ("items") that go unchanged into the export and to the sync client:

    node: {"type": "node", "table": "Memory", "id": ..., <all columns>}
    edge: {"type": "edge", "kind": "anchored_at", "src_table": ..., "src_id": ...,
           "dst_table": ..., "dst_id": ..., "id": ..., <all columns>}

A node is addressed as `(table, id)`; an item works too. Between two nodes there is at most one
edge of a kind. One connection guarded by a lock serves all threads. The daemon is the writer;
the database runs in WAL mode, so other processes can read meanwhile. Every write transaction
reads the clock inside SQLite's write lock, so versions stay unique even with a second writer.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import paths
from . import schema
from .schema import Column, StoreError

EXPORT_FORMAT = "codeparsec-memory"
_LEGACY_EXPORT_FORMATS = ("codeparsec-graph",)      # written by versions before the SQLite store
EXPORT_FORMAT_VERSION = 1
BUSY_TIMEOUT_MS = 5000
_CHUNK = 500                # values per IN list, well below SQLite's parameter limit
_IMPORT_BATCH = 5000
_RESERVED_META = ("schema_version", "clock")
_OPERATORS = {"=": "=", "!=": "<>", "<": "<", "<=": "<=", ">": ">", ">=": ">=",
              "in": None, "starts_with": None, "contains": None, "has": None}

# Schema columns that are real database columns; every other column lives in `props`.
_REAL = ("id", "project_id", "version", "unsent", "server_pos", "deleted_at")
_NODE_SELECT = "n.table_name, n.id, n.project_id, n.version, n.unsent, n.server_pos, n.deleted_at, n.props"
_EDGE_SELECT = ("e.kind, e.src_table, e.src_id, e.dst_table, e.dst_id, "
                "e.id, e.project_id, e.version, e.unsent, e.server_pos, e.deleted_at, e.props")
_VISIBILITY = next(c for c in schema.COMMON if c.name == "visibility")

_DDL = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    """CREATE TABLE IF NOT EXISTS node (
        table_name TEXT NOT NULL, id TEXT NOT NULL, project_id TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 0, unsent INTEGER NOT NULL DEFAULT 0,
        server_pos INTEGER NOT NULL DEFAULT 0, deleted_at TEXT NOT NULL DEFAULT '',
        props TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (table_name, id)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS node_project ON node (table_name, project_id)",
    """CREATE TABLE IF NOT EXISTS edge (
        kind TEXT NOT NULL, src_table TEXT NOT NULL, src_id TEXT NOT NULL,
        dst_table TEXT NOT NULL, dst_id TEXT NOT NULL, id TEXT NOT NULL,
        project_id TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 0,
        unsent INTEGER NOT NULL DEFAULT 0, server_pos INTEGER NOT NULL DEFAULT 0,
        deleted_at TEXT NOT NULL DEFAULT '', props TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (kind, src_table, src_id, dst_table, dst_id)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS edge_src ON edge (src_table, src_id)",
    "CREATE INDEX IF NOT EXISTS edge_dst ON edge (dst_table, dst_id)",
    "CREATE INDEX IF NOT EXISTS edge_project ON edge (project_id)",
)

NodeRef = tuple[str, str]
Item = dict[str, Any]


def default_db_path() -> Path:
    return paths.memory_db()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    """UTC, fixed width, so that strings sort like the moments they name."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ref(node: Any) -> NodeRef:
    if isinstance(node, Mapping):
        node = (node.get("table"), node.get("id"))
    if (not isinstance(node, (tuple, list)) or len(node) != 2
            or not isinstance(node[1], str) or not node[1]):
        raise StoreError(f"A node is given as (table, id), not as {node!r}.")
    schema.node_columns(node[0])
    return node[0], node[1]


def _chunks(rows: list, size: int = _CHUNK) -> Iterator[list]:
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def _marks(count: int) -> str:
    return ", ".join("?" * count)


def _limit(limit: int | None) -> str:
    if limit is None:
        return ""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise StoreError(f"limit must be a non-negative integer, not {limit!r}.")
    return f" LIMIT {limit}"


def _default(column: Column) -> Any:
    return list(column.default) if column.type == schema.STRINGS else column.default


def _literal(column: Column) -> str:
    """The column's default as SQL text. Defaults come from the schema, never from a caller."""
    default = column.default
    if column.type == schema.STRING:
        return "'" + str(default).replace("'", "''") + "'"
    if column.type == schema.BOOL:
        return "1" if default else "0"
    if column.type == schema.INT:
        return str(int(default))
    return "'[]'"


def _expr(column: Column, alias: str) -> str:
    """SQL expression for a schema column. Column names come from the schema only."""
    if column.name in _REAL:
        return f"{alias}.{column.name}"
    return f"coalesce(json_extract({alias}.props, '$.{column.name}'), {_literal(column)})"


def _decode(columns: tuple[Column, ...], real: Mapping[str, Any], props: str) -> Item:
    """Schema columns only, in schema order; a column no one ever wrote gets its default."""
    raw = json.loads(props) if props else {}
    raw.update(real)
    out: Item = {}
    for column in columns:
        value = raw.get(column.name)
        if value is None:
            value = column.default
        if column.type == schema.BOOL:
            value = bool(value)
        elif column.type == schema.STRINGS:
            value = list(value)
        out[column.name] = value
    return out


def _node_item(row: Sequence[Any]) -> Item:
    table = row[0]
    real = dict(zip(_REAL, row[1:7]))
    return {"type": "node", "table": table, **_decode(schema.NODE_COLUMNS[table], real, row[7])}


def _edge_item(row: Sequence[Any]) -> Item:
    kind, src_table, src_id, dst_table, dst_id = row[:5]
    real = dict(zip(_REAL, row[5:11]))
    return {"type": "edge", "kind": kind, "src_table": src_table, "src_id": src_id,
            "dst_table": dst_table, "dst_id": dst_id, **_decode(schema.EDGE_COLUMNS[kind], real, row[11])}


def _encode(columns: tuple[Column, ...], row: Mapping[str, Any]) -> tuple[Any, ...]:
    """The real columns in `_REAL` order, then `props` as JSON."""
    props = {c.name: row[c.name] for c in columns if c.name not in _REAL}
    return (row["id"], row["project_id"], int(row["version"]), 1 if row["unsent"] else 0, int(row["server_pos"]),
            row["deleted_at"], json.dumps(props, ensure_ascii=False, separators=(",", ":")))


def _caller_props(columns: tuple[Column, ...], props: Mapping[str, Any] | None, where: str) -> dict[str, Any]:
    by_name = {c.name: c for c in columns}
    out: dict[str, Any] = {}
    for name, value in (props or {}).items():
        column = by_name.get(name)
        if column is None:
            raise StoreError(f"{where} has no column {name!r}.")
        if column.managed:
            raise StoreError(f"{where}.{name} is managed by the database and cannot be set.")
        out[name] = schema.coerce(column, value, where)
    return out


def _conditions(columns: tuple[Column, ...], alias: str, project_id: Any, where: Any,
                include_deleted: bool, label: str, params: dict[str, Any]) -> list[str]:
    """WHERE parts for a row filter; values go into `params`. Only schema names reach the query text."""
    by_name = {c.name: c for c in columns}
    triples: list[tuple[str, str, Any]] = []
    if project_id is not None:
        if isinstance(project_id, str):
            triples.append(("project_id", "=", project_id))
        else:
            triples.append(("project_id", "in", list(project_id)))
    if isinstance(where, Mapping):
        for name, value in where.items():
            if isinstance(value, tuple) and len(value) == 2 and value[0] in _OPERATORS:
                triples.append((name, value[0], value[1]))
            else:
                triples.append((name, "=", value))
    elif where is not None:
        for entry in where:
            if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                raise StoreError(f"A condition has the form (column, operator, value), not {entry!r}.")
            triples.append((entry[0], entry[1], entry[2]))

    def param(value: Any) -> str:
        key = f"w{len(params)}"
        params[key] = value
        return f":{key}"

    parts: list[str] = []
    for name, op, value in triples:
        column = by_name.get(name) if isinstance(name, str) else None
        if column is None:
            raise StoreError(f"{label} has no column {name!r}.")
        if op not in _OPERATORS:
            raise StoreError(f"Unknown operator {op!r}. Known: {', '.join(_OPERATORS)}.")
        expr = _expr(column, alias)
        if op == "has":
            if column.type != schema.STRINGS or not isinstance(value, str):
                raise StoreError(f"{label}.{name}: 'has' checks whether a list column contains a text.")
            parts.append(f"EXISTS (SELECT 1 FROM json_each({alias}.props, '$.{name}') WHERE value = {param(value)})")
        elif column.type == schema.STRINGS:
            raise StoreError(f"{label}.{name}: a list column is only checked with 'has'.")
        elif op == "in":
            if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
                raise StoreError(f"{label}.{name}: operator 'in' needs a list.")
            values = [schema.coerce(Column(name, column.type), v, label) for v in value]
            parts.append(f"{expr} IN ({', '.join(param(v) for v in values)})" if values else "0")
        elif op in ("starts_with", "contains"):
            if column.type != schema.STRING or not isinstance(value, str):
                raise StoreError(f"{label}.{name}: '{op}' only applies to text columns and text values.")
            parts.append(f"instr({expr}, {param(value)}) {'= 1' if op == 'starts_with' else '> 0'}")
        else:
            value = schema.coerce(Column(name, column.type), value, label)
            parts.append(f"{expr} {_OPERATORS[op]} {param(value)}")
    if not include_deleted:
        parts.append(f"{alias}.deleted_at = ''")
    return parts


def _and(parts: list[str]) -> str:
    return "".join(f" AND ({p})" for p in parts)


# ---------------------------------------------------------------------------
# migrations
# ---------------------------------------------------------------------------

# Target schema version -> step that brings a database from the version before to it. Version 1
# is the first schema and needs no step. A column added to the schema needs no step either: it
# lives in `props`, and rows written before it read as the column's default.
MIGRATIONS: dict[int, Callable[["MemoryStore"], None]] = {}


class MemoryStore:
    """An open memory database. Use as a context manager or call `close()`."""

    def __init__(self, path: str | os.PathLike[str] | None = None, *, read_only: bool = False,
                 now: Callable[[], datetime] | None = None):
        """Open the database, creating it and its schema when needed.

        `read_only` opens an existing database without the right to write. `now` replaces the
        wall clock in tests.
        """
        self.path = Path(path) if path is not None else default_db_path()
        self.read_only = read_only
        self._now = now or _utc_now
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._clock = 0
        self._conn: sqlite3.Connection | None = None
        if read_only and not self.path.exists():
            raise StoreError(f"The memory database {self.path} does not exist yet; it cannot be created read-only.")
        if not read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if read_only:
                target, uri = self.path.resolve().as_uri() + "?mode=ro", True
            else:
                target, uri = str(self.path), False
            self._conn = sqlite3.connect(target, uri=uri, timeout=BUSY_TIMEOUT_MS / 1000,
                                         isolation_level=None, check_same_thread=False)
            self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            if not read_only:
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error as error:
            self.close()
            raise StoreError(f"The memory database {self.path} cannot be opened: {error}.") from error
        try:
            self.ensure_schema()
            self._clock = int(self._get_meta("clock") or 0)
        except BaseException:
            self.close()
            raise

    # -- life cycle ---------------------------------------------------------

    def close(self) -> None:
        """Close the connection. Safe to call more than once."""
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def closed(self) -> bool:
        return self._conn is None

    @property
    def clock(self) -> int:
        """Logical clock of this database: the highest `version` it has handed out or seen."""
        with self._lock:
            if self._conn is not None and not self._tx_depth:
                stored = self._get_meta("clock")        # another process may have written meanwhile
                if stored:
                    self._clock = max(self._clock, int(stored))
            return self._clock

    # -- low level ----------------------------------------------------------

    def _cursor(self, query: str, params: Mapping[str, Any] | Sequence[Any], many: bool = False) -> sqlite3.Cursor:
        with self._lock:
            if self._conn is None:
                raise StoreError("The memory database is closed.")
            try:
                return self._conn.executemany(query, params) if many else self._conn.execute(query, params)
            except sqlite3.Error as error:
                raise StoreError(f"Memory database error: {error}") from error

    def _run(self, query: str, params: Mapping[str, Any] | Sequence[Any] = ()) -> list[tuple]:
        with self._lock:
            return self._cursor(query, params).fetchall()

    def _count(self, query: str, params: Mapping[str, Any] | Sequence[Any] = ()) -> int:
        """Run a changing statement and return the number of rows it changed."""
        with self._lock:
            return self._cursor(query, params).rowcount

    def _many(self, query: str, rows: list[Sequence[Any]]) -> None:
        if rows:
            self._cursor(query, rows, many=True)

    @contextmanager
    def _write(self) -> Iterator[None]:
        """BEGIN IMMEDIATE ... COMMIT, without the clock."""
        with self._lock:
            if self.read_only:
                raise StoreError("The memory database is open read-only.")
            self._run("BEGIN IMMEDIATE")
            try:
                yield
                self._run("COMMIT")
            except BaseException:
                try:
                    self._run("ROLLBACK")
                except StoreError:
                    pass
                raise

    @contextmanager
    def _tx(self) -> Iterator[None]:
        """One write transaction; nested use joins the outer one. The clock is saved with the data."""
        with self._lock:
            if self.read_only:
                raise StoreError("The memory database is open read-only.")
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            with self._write():
                self._tx_depth = 1
                self._clock = max(self._clock, int(self._get_meta("clock") or 0))
                clock_before = self._clock
                try:
                    yield
                    if self._clock != clock_before:
                        self._set_meta("clock", str(self._clock))
                except BaseException:
                    self._clock = clock_before
                    raise
                finally:
                    self._tx_depth = 0

    def _tick(self) -> int:
        self._clock += 1
        return self._clock

    def _get_meta(self, key: str) -> str | None:
        rows = self._run("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0][0] if rows else None

    def _set_meta(self, key: str, value: str) -> None:
        self._run("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                  (key, value))

    def get_meta(self, key: str) -> str | None:
        """A stored marker or setting, or None."""
        return self._get_meta(key)

    def set_meta(self, key: str, value: str) -> None:
        """Store a marker or setting. The schema version and the clock are kept by the store itself."""
        if not isinstance(key, str) or not key or key in _RESERVED_META:
            raise StoreError(f"The meta key {key!r} cannot be set.")
        if not isinstance(value, str):
            raise StoreError("A meta value is text.")
        with self._tx():
            self._set_meta(key, value)

    def advance_clock(self, value: int) -> int:
        """Move the logical clock forward to at least `value`, for example after taking over rows
        of another database whose clock was ahead of its rows. Returns the clock."""
        if not isinstance(value, int) or isinstance(value, bool):
            raise StoreError("The clock is an integer.")
        with self._tx():
            self._clock = max(self._clock, value)
        return self._clock

    # -- schema -------------------------------------------------------------

    def schema_version(self) -> int:
        return int(self._get_meta("schema_version") or 0)

    def ensure_schema(self) -> int:
        """Create missing tables and migrate an older database forward. Idempotent.

        A database written by a newer plugin is refused rather than guessed at. In read-only
        mode nothing is changed; an outdated database is refused then.
        """
        with self._lock:
            tables = {row[0] for row in self._run("SELECT name FROM sqlite_master WHERE type = 'table'")}
            fresh = "meta" not in tables
            stored = None if fresh else self._get_meta("schema_version")
            version = schema.SCHEMA_VERSION if stored is None else int(stored)
            if version > schema.SCHEMA_VERSION:
                raise StoreError(
                    f"The memory database {self.path} has schema version {version}; this plugin only knows "
                    f"{schema.SCHEMA_VERSION}. Fix: update the plugin."
                )
            if self.read_only:
                if fresh or stored is None or version < schema.SCHEMA_VERSION:
                    raise StoreError(
                        f"The memory database {self.path} does not have the current schema yet. "
                        "Fix: open it once for writing (the daemon does this on start)."
                    )
                return version
            with self._write():
                for statement in _DDL:
                    self._run(statement)
                for target in range(version + 1, schema.SCHEMA_VERSION + 1):
                    step = MIGRATIONS.get(target)
                    if step is not None:
                        step(self)
                    self._set_meta("schema_version", str(target))
                if stored is None:
                    self._set_meta("schema_version", str(schema.SCHEMA_VERSION))
                if self._get_meta("clock") is None:
                    self._set_meta("clock", "0")
            return schema.SCHEMA_VERSION

    # -- reading ------------------------------------------------------------

    def _fetch_nodes(self, table: str, ids: Sequence[str]) -> dict[str, Item]:
        out: dict[str, Item] = {}
        for chunk in _chunks(list(ids)):
            query = f"SELECT {_NODE_SELECT} FROM node n WHERE n.table_name = ? AND n.id IN ({_marks(len(chunk))})"
            for row in self._run(query, (table, *chunk)):
                out[row[1]] = _node_item(row)
        return out

    def _fetch_edges(self, kind: str, src_table: str, dst_table: str,
                     pairs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], Item]:
        out: dict[tuple[str, str], Item] = {}
        for chunk in _chunks(list(pairs)):
            values = ", ".join("(?, ?)" for _ in chunk)
            query = (f"SELECT {_EDGE_SELECT} FROM edge e WHERE e.kind = ? AND e.src_table = ? AND e.dst_table = ? "
                     f"AND (e.src_id, e.dst_id) IN (VALUES {values})")
            for row in self._run(query, (kind, src_table, dst_table, *(v for pair in chunk for v in pair))):
                out[(row[2], row[4])] = _edge_item(row)
        return out

    def get_node(self, table: str, node_id: str, *, include_deleted: bool = False) -> Item | None:
        """One node by id, or None. A tombstoned node counts as missing unless asked for."""
        schema.node_columns(table)
        item = self._fetch_nodes(table, [node_id]).get(node_id)
        if item is not None and item["deleted_at"] and not include_deleted:
            return None
        return item

    def get_edge(self, kind: str, src: Any, dst: Any, *, include_deleted: bool = False) -> Item | None:
        src, dst = _ref(src), _ref(dst)
        schema.check_pair(kind, src[0], dst[0])
        item = self._fetch_edges(kind, src[0], dst[0], [(src[1], dst[1])]).get((src[1], dst[1]))
        if item is not None and item["deleted_at"] and not include_deleted:
            return None
        return item

    def find_nodes(self, table: str, *, project_id: str | Iterable[str] | None = None, where: Any = None,
                   include_deleted: bool = False, order_by: str | None = None, descending: bool = False,
                   limit: int | None = None) -> list[Item]:
        """Nodes of one table that match all conditions.

        `project_id`: one id, several ids (for example the project and "" for global memory),
        or None for every project. `where`: `{column: value}` for equality, `{column: (op, value)}`
        or a list of `(column, op, value)`; operators are =, !=, <, <=, >, >=, in, starts_with,
        contains and has (a list column contains a text).
        """
        columns = schema.node_columns(table)
        params: dict[str, Any] = {"table": table}
        parts = _conditions(columns, "n", project_id, where, include_deleted, table, params)
        order = ""
        if order_by is not None:
            column = next((c for c in columns if c.name == order_by), None)
            if column is None:
                raise StoreError(f"{table} has no column {order_by!r}.")
            order = f" ORDER BY {_expr(column, 'n')}{' DESC' if descending else ''}"
        query = f"SELECT {_NODE_SELECT} FROM node n WHERE n.table_name = :table{_and(parts)}{order}{_limit(limit)}"
        return [_node_item(row) for row in self._run(query, params)]

    def find_edges(self, kind: str, *, src: Any = None, dst: Any = None, project_id: str | Iterable[str] | None = None,
                   where: Any = None, include_deleted: bool = False, limit: int | None = None) -> list[Item]:
        """Edges of one kind, optionally from one node and/or to one node."""
        columns = schema.edge_columns(kind)
        params: dict[str, Any] = {"kind": kind}
        parts = _conditions(columns, "e", project_id, where, include_deleted, kind, params)
        if src is not None:
            params["src_table"], params["src_id"] = _ref(src)
            parts += ["e.src_table = :src_table", "e.src_id = :src_id"]
        if dst is not None:
            params["dst_table"], params["dst_id"] = _ref(dst)
            parts += ["e.dst_table = :dst_table", "e.dst_id = :dst_id"]
        query = f"SELECT {_EDGE_SELECT} FROM edge e WHERE e.kind = :kind{_and(parts)}{_limit(limit)}"
        return [_edge_item(row) for row in self._run(query, params)]

    def node_ids(self, table: str, project_id: str, *, include_deleted: bool = False) -> list[str]:
        """Ids of all nodes of one table in one project, without loading the rows."""
        schema.node_columns(table)
        alive = "" if include_deleted else " AND deleted_at = ''"
        rows = self._run(f"SELECT id FROM node WHERE table_name = ? AND project_id = ?{alive}", (table, project_id))
        return sorted(r[0] for r in rows)

    def transaction(self):
        """Group several writes into one transaction: `with store.transaction(): ...`. Nested use joins the outer one."""
        return self._tx()

    # -- writing ------------------------------------------------------------

    def _write_nodes(self, table: str, rows: list[dict]) -> None:
        columns = schema.NODE_COLUMNS[table]
        self._many("INSERT OR REPLACE INTO node (table_name, id, project_id, version, unsent, server_pos, deleted_at, props) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(table, *_encode(columns, row)) for row in rows])

    def _write_edges(self, kind: str, src_table: str, dst_table: str, rows: list[dict]) -> None:
        """Rows carry the columns plus `src_id` and `dst_id`."""
        columns = schema.EDGE_COLUMNS[kind]
        self._many("INSERT OR REPLACE INTO edge (kind, src_table, src_id, dst_table, dst_id, "
                   "id, project_id, version, unsent, server_pos, deleted_at, props) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [(kind, src_table, row["src_id"], dst_table, row["dst_id"], *_encode(columns, row)) for row in rows])

    def _endpoints(self, refs: Iterable[NodeRef]) -> dict[NodeRef, str]:
        """Existing nodes among `refs` (tombstoned ones included) with their project id."""
        by_table: dict[str, set[str]] = {}
        for table, node_id in refs:
            by_table.setdefault(table, set()).add(node_id)
        out: dict[NodeRef, str] = {}
        for table, ids in by_table.items():
            for chunk in _chunks(sorted(ids)):
                query = f"SELECT id, project_id FROM node WHERE table_name = ? AND id IN ({_marks(len(chunk))})"
                for node_id, project_id in self._run(query, (table, *chunk)):
                    out[(table, node_id)] = project_id or ""
        return out

    def _upsert_nodes(self, table: str, rows: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Item], int]:
        columns = schema.node_columns(table)
        wanted: dict[str, dict[str, Any]] = {}
        for row in rows:
            row = dict(row)
            node_id = row.pop("id", None)
            if not isinstance(node_id, str) or not node_id:
                raise StoreError(f"{table}: every row needs an id as non-empty text.")
            wanted.setdefault(node_id, {}).update(_caller_props(columns, row, table))
        final: dict[str, Item] = {}
        with self._tx():
            existing = self._fetch_nodes(table, list(wanted)) if wanted else {}
            now = _stamp(self._now())
            written: list[dict] = []
            for node_id, props in wanted.items():
                old = existing.get(node_id)
                if old is None:
                    row = {c.name: _default(c) for c in columns}
                    row.update(props, id=node_id, created_at=now, updated_at=now, version=self._tick(), unsent=True)
                elif not old["deleted_at"] and all(old[k] == v for k, v in props.items()):
                    final[node_id] = old
                    continue
                else:
                    row = {c.name: old[c.name] for c in columns}
                    row.update(props, updated_at=now, version=self._tick(), unsent=True, deleted_at="")
                written.append(row)
                final[node_id] = {"type": "node", "table": table, **row}
            self._write_nodes(table, written)
        return final, len(written)

    def upsert_node(self, table: str, node_id: str, props: Mapping[str, Any] | None = None) -> Item:
        """Create or change one node and return it as stored.

        Columns that are not named keep their value (their default on creation). A write bumps
        `version` from the logical clock and sets `unsent` and `updated_at`; when nothing would
        change, nothing is written and the version stays. Writing to a tombstoned node revives it.
        """
        final, _ = self._upsert_nodes(table, [{**(props or {}), "id": node_id}])
        return final[node_id]

    def upsert_nodes(self, table: str, rows: Iterable[Mapping[str, Any]]) -> int:
        """Batch form of `upsert_node`: dicts with "id" and columns, one transaction.

        Returns the number of rows written (unchanged ones are skipped). The same id twice in
        one batch is one write; later columns win.
        """
        return self._upsert_nodes(table, rows)[1]

    def _upsert_edges(self, kind: str, edges: Iterable[Sequence[Any]]) -> tuple[dict[tuple[NodeRef, NodeRef], Item], int]:
        columns = schema.edge_columns(kind)
        wanted: dict[tuple[NodeRef, NodeRef], dict[str, Any]] = {}
        for edge in edges:
            if not isinstance(edge, (tuple, list)) or len(edge) not in (2, 3):
                raise StoreError(f"An edge is given as (source, target[, columns]), not as {edge!r}.")
            src, dst = _ref(edge[0]), _ref(edge[1])
            schema.check_pair(kind, src[0], dst[0])
            props = _caller_props(columns, edge[2] if len(edge) == 3 else None, kind)
            wanted.setdefault((src, dst), {}).update(props)
        final: dict[tuple[NodeRef, NodeRef], Item] = {}
        written = 0
        with self._tx():
            known = self._endpoints(ref for key in wanted for ref in key) if wanted else {}
            for key in wanted:
                for ref in key:
                    if ref not in known:
                        raise StoreError(f"Edge '{kind}': node {ref[0]} {ref[1]!r} does not exist.")
            groups: dict[tuple[str, str], list[tuple[NodeRef, NodeRef]]] = {}
            for src, dst in wanted:
                groups.setdefault((src[0], dst[0]), []).append((src, dst))
            now = _stamp(self._now())
            for (src_table, dst_table), keys in groups.items():
                existing = self._fetch_edges(kind, src_table, dst_table, [(s[1], d[1]) for s, d in keys])
                rows: list[dict] = []
                for src, dst in keys:
                    props = wanted[(src, dst)]
                    old = existing.get((src[1], dst[1]))
                    if old is None:
                        row = {c.name: _default(c) for c in columns}
                        row.update(project_id=known[src])       # an edge belongs to its source's project
                        row.update(props, id=schema.edge_id(kind, src, dst), created_at=now, updated_at=now,
                                   version=self._tick(), unsent=True)
                    elif not old["deleted_at"] and all(old[k] == v for k, v in props.items()):
                        final[(src, dst)] = old
                        continue
                    else:
                        row = {c.name: old[c.name] for c in columns}
                        row.update(props, updated_at=now, version=self._tick(), unsent=True, deleted_at="")
                    rows.append({**row, "src_id": src[1], "dst_id": dst[1]})
                    final[(src, dst)] = {"type": "edge", "kind": kind, "src_table": src[0], "src_id": src[1],
                                         "dst_table": dst[0], "dst_id": dst[1], **row}
                self._write_edges(kind, src_table, dst_table, rows)
                written += len(rows)
        return final, written

    def upsert_edge(self, kind: str, src: Any, dst: Any, props: Mapping[str, Any] | None = None) -> Item:
        """Create or change the edge of `kind` from `src` to `dst` and return it as stored.

        Both nodes must exist and the pair of tables must be one the kind allows. Without a
        `project_id` a new edge takes the project of its source node. Versioning as in `upsert_node`.
        """
        src, dst = _ref(src), _ref(dst)
        final, _ = self._upsert_edges(kind, [(src, dst, props)])
        return final[(src, dst)]

    def upsert_edges(self, kind: str, edges: Iterable[Sequence[Any]]) -> int:
        """Batch form of `upsert_edge`: `(src, dst)` or `(src, dst, props)` tuples, one transaction.

        Returns the number of edges written.
        """
        return self._upsert_edges(kind, edges)[1]

    # -- tombstones and removal ---------------------------------------------

    def mark_deleted(self, table: str, node_id: str) -> bool:
        """Tombstone a node. Returns False when it does not exist or already is tombstoned.

        Its edges stay as they are; a purge removes them together with the node.
        """
        schema.node_columns(table)
        with self._tx():
            old = self._fetch_nodes(table, [node_id]).get(node_id)
            if old is None or old["deleted_at"]:
                return False
            now = _stamp(self._now())
            row = {k: v for k, v in old.items() if k not in ("type", "table")}
            row.update(deleted_at=now, updated_at=now, version=self._tick(), unsent=True)
            self._write_nodes(table, [row])
            return True

    def mark_edge_deleted(self, kind: str, src: Any, dst: Any) -> bool:
        """Tombstone an edge. Returns False when it does not exist or already is tombstoned."""
        src, dst = _ref(src), _ref(dst)
        schema.check_pair(kind, src[0], dst[0])
        with self._tx():
            old = self._fetch_edges(kind, src[0], dst[0], [(src[1], dst[1])]).get((src[1], dst[1]))
            if old is None or old["deleted_at"]:
                return False
            now = _stamp(self._now())
            row = {c.name: old[c.name] for c in schema.EDGE_COLUMNS[kind]}
            row.update(deleted_at=now, updated_at=now, version=self._tick(), unsent=True, src_id=src[1], dst_id=dst[1])
            self._write_edges(kind, src[0], dst[0], [row])
            return True

    def _detach(self, node_condition: str, params: Mapping[str, Any]) -> None:
        """Remove every edge that starts or ends at a node matching the condition."""
        nodes = f"SELECT table_name, id FROM node WHERE {node_condition}"
        self._count(f"DELETE FROM edge WHERE (src_table, src_id) IN ({nodes}) OR (dst_table, dst_id) IN ({nodes})", params)

    def purge_deleted(self, older_than_days: float = 90) -> int:
        """Really remove rows tombstoned more than `older_than_days` ago. Returns how many.

        A tombstone the server knows the row of but has not confirmed yet (`unsent` with a
        `server_pos`) is kept, otherwise the deletion would never reach the team. Edges of a
        removed node go with it (and are not counted).
        """
        params = {"cutoff": _stamp(self._now() - timedelta(days=older_than_days))}
        due = "deleted_at <> '' AND deleted_at < :cutoff AND NOT (unsent AND server_pos > 0)"
        with self._tx():
            removed = self._count(f"DELETE FROM edge WHERE {due}", params)
            self._detach(due, params)
            removed += self._count(f"DELETE FROM node WHERE {due}", params)
        return removed

    def delete_project(self, project_id: str) -> dict[str, int]:
        """Really remove every node and edge of one project, and its Project node.

        Other projects and global memory stay; edges from there to removed nodes go with the
        nodes. Returns the number of removed nodes and of removed edges that carried the project id.
        """
        if not isinstance(project_id, str) or not project_id:
            raise StoreError("delete_project needs a project id; global memory cannot be deleted this way.")
        params = {"p": project_id}
        nodes = "project_id = :p OR (table_name = 'Project' AND id = :p)"
        with self._tx():
            edges = self._run("SELECT count(*) FROM edge WHERE project_id = :p", params)[0][0]
            self._detach(nodes, params)
            removed = self._count(f"DELETE FROM node WHERE {nodes}", params)
            self._count("DELETE FROM edge WHERE project_id = :p", params)
        return {"nodes": removed, "edges": edges}

    # -- sync support -------------------------------------------------------

    def unsent(self, limit: int | None = None, *, visibility: str | None = None) -> list[Item]:
        """Rows changed locally and not confirmed by the server, oldest change first.

        Tombstoned rows are included: a deletion has to travel too. Nodes come before edges of
        the same version. `visibility` narrows to "team" or "private" rows.
        """
        if visibility is not None and visibility not in schema.VISIBILITY:
            raise StoreError(f"visibility: {visibility!r} is not allowed. Allowed: {', '.join(schema.VISIBILITY)}.")
        tail = _limit(limit)

        def query(select: str, table: str, alias: str) -> str:
            narrow = f" AND {_expr(_VISIBILITY, alias)} = :v" if visibility is not None else ""
            return f"SELECT {select} FROM {table} {alias} WHERE {alias}.unsent{narrow} ORDER BY {alias}.version{tail}"

        params = {"v": visibility}
        with self._lock:
            items = [_node_item(row) for row in self._run(query(_NODE_SELECT, "node", "n"), params)]
            items += [_edge_item(row) for row in self._run(query(_EDGE_SELECT, "edge", "e"), params)]
        items.sort(key=lambda item: (item["version"], item["type"] != "node"))
        return items if limit is None else items[:limit]

    def mark_sent(self, items: Sequence[Mapping[str, Any]], server_positions: Sequence[int]) -> int:
        """Record that the server accepted `items` (as returned by `unsent`) at the given positions.

        Stores `server_pos` and clears `unsent`, the latter only when the row still has the
        version that was sent; a row changed since stays unsent. Returns how many were cleared.
        """
        if len(items) != len(server_positions):
            raise StoreError("mark_sent needs exactly one server position per entry.")
        nodes: dict[str, dict[str, tuple[int, int]]] = {}
        edges: dict[tuple[str, str, str], dict[tuple[str, str], tuple[int, int]]] = {}
        for item, position in zip(items, server_positions):
            if not isinstance(position, int) or isinstance(position, bool) or position < 0:
                raise StoreError(f"A server position is a non-negative integer, not {position!r}.")
            sent = (int(item["version"]), position)
            if item.get("type") == "edge":
                src, dst = _ref((item["src_table"], item["src_id"])), _ref((item["dst_table"], item["dst_id"]))
                schema.check_pair(item["kind"], src[0], dst[0])
                edges.setdefault((item["kind"], src[0], dst[0]), {})[(src[1], dst[1])] = sent
            else:
                table, node_id = _ref(item)
                nodes.setdefault(table, {})[node_id] = sent
        cleared = 0
        with self._tx():
            for table, sent_nodes in nodes.items():
                rows = []
                for node_id, old in self._fetch_nodes(table, list(sent_nodes)).items():
                    version, position = sent_nodes[node_id]
                    done = old["unsent"] and old["version"] == version
                    cleared += done
                    rows.append((position, int(old["unsent"] and not done), table, node_id))
                self._many("UPDATE node SET server_pos = ?, unsent = ? WHERE table_name = ? AND id = ?", rows)
            for (kind, src_table, dst_table), sent_edges in edges.items():
                rows = []
                for (s, d), old in self._fetch_edges(kind, src_table, dst_table, list(sent_edges)).items():
                    version, position = sent_edges[(s, d)]
                    done = old["unsent"] and old["version"] == version
                    cleared += done
                    rows.append((position, int(old["unsent"] and not done), kind, src_table, s, dst_table, d))
                self._many("UPDATE edge SET server_pos = ?, unsent = ? WHERE kind = ? AND src_table = ? AND src_id = ? "
                           "AND dst_table = ? AND dst_id = ?", rows)
        return cleared

    def _apply(self, items: Iterable[Mapping[str, Any]], *, from_server: bool) -> list[str]:
        """Take rows over as they are, per row: the higher version wins, on a tie the incoming row.

        Returns one status per item: "applied", "stale" (the local row is newer) or "dangling"
        (an edge whose end is not in this database).
        """
        items = list(items)
        status = ["stale"] * len(items)
        nodes: dict[str, dict[str, tuple[int, dict]]] = {}
        edges: dict[tuple[str, str, str], dict[tuple[str, str], tuple[int, dict]]] = {}
        highest = 0
        for index, item in enumerate(items):
            if not isinstance(item, Mapping) or item.get("type") not in ("node", "edge"):
                raise StoreError(f"Not a memory store entry: {str(item)[:80]!r}.")
            is_edge = item["type"] == "edge"
            if is_edge:
                kind = item.get("kind")
                columns = schema.edge_columns(kind)
                src, dst = _ref((item.get("src_table"), item.get("src_id"))), _ref((item.get("dst_table"), item.get("dst_id")))
                schema.check_pair(kind, src[0], dst[0])
                label = kind
            else:
                label, row_id = _ref(item)
                columns = schema.node_columns(label)
            row = {c.name: schema.coerce(c, item.get(c.name), label) for c in columns}
            if from_server:
                row["unsent"] = False
            highest = max(highest, row["version"])
            if is_edge:
                row["id"] = row["id"] or schema.edge_id(kind, src, dst)
                bucket, key = edges.setdefault((kind, src[0], dst[0]), {}), (src[1], dst[1])
                row.update(src_id=src[1], dst_id=dst[1])
            else:
                row["id"] = row_id
                bucket, key = nodes.setdefault(label, {}), row_id
            previous = bucket.get(key)
            if previous is None or row["version"] >= previous[1]["version"]:
                bucket[key] = (index, row)      # the same row twice in one batch: the newer one counts
        with self._tx():
            for table, incoming in nodes.items():
                existing = self._fetch_nodes(table, list(incoming))
                rows = []
                for node_id, (index, row) in incoming.items():
                    old = existing.get(node_id)
                    if old is not None and old["version"] > row["version"]:
                        continue
                    rows.append(row)
                    status[index] = "applied"
                self._write_nodes(table, rows)
            wanted_ends = [(t, i) for (kind, st, dt), incoming in edges.items()
                           for (s, d) in incoming for t, i in ((st, s), (dt, d))]
            known = self._endpoints(wanted_ends) if wanted_ends else {}
            for (kind, src_table, dst_table), incoming in edges.items():
                existing = self._fetch_edges(kind, src_table, dst_table, list(incoming))
                rows = []
                for (s, d), (index, row) in incoming.items():
                    if (src_table, s) not in known or (dst_table, d) not in known:
                        status[index] = "dangling"
                        continue
                    old = existing.get((s, d))
                    if old is not None and old["version"] > row["version"]:
                        continue
                    rows.append(row)
                    status[index] = "applied"
                self._write_edges(kind, src_table, dst_table, rows)
            self._clock = max(self._clock, highest)
        return status

    def apply_remote(self, item: Mapping[str, Any]) -> str:
        """Apply one row that came from the server.

        Conflicts are resolved per row: the higher `version` wins, with equal versions the
        remote row. An applied row is stored exactly as the server sent it (tombstone and
        `server_pos` included) and is not marked unsent. The local clock advances to at least
        the remote version either way. Returns "applied", "stale" (local row is newer and stays)
        or "dangling" (an edge whose end does not exist here).
        """
        return self._apply([item], from_server=True)[0]

    def apply_remote_many(self, items: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        """`apply_remote` for a batch in one transaction, nodes before edges. Returns counts per status."""
        counts = {"applied": 0, "stale": 0, "dangling": 0}
        for status in self._apply(items, from_server=True):
            counts[status] += 1
        return counts

    def import_items(self, items: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        """Take over rows as they are (version, `unsent`, `server_pos`, tombstone) in one transaction.

        Where a row exists already the higher version wins, on a tie the incoming one; the clock
        advances to the highest version. Nodes are written before edges. Returns counts: nodes
        and edges applied, "stale" and "dangling".
        """
        items = list(items)
        counts = {"nodes": 0, "edges": 0, "stale": 0, "dangling": 0}
        for item, status in zip(items, self._apply(items, from_server=False)):
            counts[("edges" if item["type"] == "edge" else "nodes") if status == "applied" else status] += 1
        return counts

    def max_server_pos(self) -> int:
        """Highest server position stored on any row; the pull asks for everything after it."""
        highest = 0
        for table in ("node", "edge"):
            rows = self._run(f"SELECT max(server_pos) FROM {table}")
            if rows and rows[0][0] is not None:
                highest = max(highest, rows[0][0])
        return highest

    # -- export, import, statistics -----------------------------------------

    def _export_items(self, project_id: str | None) -> Iterator[Item]:
        for table in schema.NODE_TABLES:
            params: dict[str, Any] = {"t": table}
            condition = ""
            if project_id is not None:
                params["p"] = project_id
                condition = " AND (n.project_id = :p" + (" OR n.id = :p)" if table == "Project" else ")")
            query = f"SELECT {_NODE_SELECT} FROM node n WHERE n.table_name = :t{condition} ORDER BY n.id"
            for row in self._run(query, params):
                yield _node_item(row)
        for kind in schema.EDGE_KINDS:
            params = {"k": kind}
            joins = condition = ""
            if project_id is not None:
                params["p"] = project_id
                joins = (" JOIN node a ON a.table_name = e.src_table AND a.id = e.src_id"
                         " JOIN node b ON b.table_name = e.dst_table AND b.id = e.dst_id")
                condition = " AND (e.project_id = :p OR a.project_id = :p OR b.project_id = :p)"
            query = f"SELECT {_EDGE_SELECT} FROM edge e{joins} WHERE e.kind = :k{condition} ORDER BY e.id"
            for row in self._run(query, params):
                yield _edge_item(row)

    def export(self, path: str | os.PathLike[str], project_id: str | None = None) -> dict[str, int]:
        """Write the store as JSON lines: a header, then one object per node and per edge.

        Every field is written, tombstones and sync state included, so that an import restores
        the same state. `project_id` limits the export to one project ("" for global memory):
        its nodes, its Project node and every edge that belongs to it or touches one of its nodes.
        Returns the number of nodes and edges written.
        """
        target = Path(path)
        counts = {"nodes": 0, "edges": 0}
        header = {"type": "header", "format": EXPORT_FORMAT, "format_version": EXPORT_FORMAT_VERSION,
                  "schema_version": schema.SCHEMA_VERSION, "exported_at": _stamp(self._now()), "project_id": project_id}
        temporary = target.with_name(target.name + ".tmp")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._lock, temporary.open("w", encoding="utf-8", newline="\n") as out:
                out.write(json.dumps(header, ensure_ascii=False) + "\n")
                for item in self._export_items(project_id):
                    out.write(json.dumps(item, ensure_ascii=False) + "\n")
                    counts["nodes" if item["type"] == "node" else "edges"] += 1
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return counts

    def import_(self, path: str | os.PathLike[str]) -> dict[str, int]:
        """Read an export into this database, empty or not.

        Rows are taken over as in `import_items`. Nodes are read before edges, in batches with
        one transaction each, so an import that fails midway leaves the earlier batches in place.
        Returns counts: nodes and edges applied, "stale" (local row newer) and "dangling" (edges
        whose end is missing, as happens with a one-project export).
        """
        source = Path(path)
        counts = {"nodes": 0, "edges": 0, "stale": 0, "dangling": 0}
        if self.read_only:
            raise StoreError("The memory database is open read-only.")
        known_formats = (EXPORT_FORMAT, *_LEGACY_EXPORT_FORMATS)

        def batches(wanted_type: str) -> Iterator[list[Item]]:
            batch: list[Item] = []
            with source.open("r", encoding="utf-8") as lines:
                for number, line in enumerate(lines, 1):
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError as error:
                        raise StoreError(f"{source}, line {number}: invalid JSON ({error.msg}).") from error
                    kind = item.get("type") if isinstance(item, dict) else None
                    if kind == "header":
                        if item.get("format") not in known_formats or item.get("format_version", 0) > EXPORT_FORMAT_VERSION:
                            raise StoreError(f"{source} is not a memory export this plugin can read.")
                    elif kind not in ("node", "edge"):
                        raise StoreError(f"{source}, line {number}: not a memory store entry.")
                    elif kind == wanted_type:
                        batch.append(item)
                        if len(batch) >= _IMPORT_BATCH:
                            yield batch
                            batch = []
            if batch:
                yield batch

        for wanted_type in ("node", "edge"):
            for batch in batches(wanted_type):
                for key, value in self.import_items(batch).items():
                    counts[key] += value
        return counts

    def stats(self) -> dict[str, Any]:
        """Row counts per table and project: alive, tombstoned ("deleted") and unsent.

        `{"nodes": {table: {project_id: {"alive": n, "deleted": n, "unsent": n}}}, "edges": {kind: ...},
        "clock": n, "schema_version": n}`; projects without rows are left out of the inner dicts.
        """
        out: dict[str, Any] = {"nodes": {t: {} for t in schema.NODE_TABLES}, "edges": {k: {} for k in schema.EDGE_KINDS}}
        with self._lock:
            for section, table, name in (("nodes", "node", "table_name"), ("edges", "edge", "kind")):
                query = f"SELECT {name}, project_id, deleted_at <> '', unsent <> 0, count(*) FROM {table} GROUP BY 1, 2, 3, 4"
                for label, project_id, deleted, unsent, count in self._run(query):
                    if label not in out[section]:
                        continue
                    entry = out[section][label].setdefault(project_id or "", {"alive": 0, "deleted": 0, "unsent": 0})
                    entry["deleted" if deleted else "alive"] += count
                    if unsent:
                        entry["unsent"] += count
            out["clock"] = self.clock
            out["schema_version"] = self.schema_version()
        return out


def open_store(path: str | os.PathLike[str] | None = None, *, read_only: bool = False) -> MemoryStore:
    """Open the memory database, by default the one in the data home."""
    return MemoryStore(path, read_only=read_only)
