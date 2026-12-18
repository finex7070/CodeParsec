"""The fixed schema of the memory store and the ids of its rows.

One database holds the global memory and the memory of every project. A row is a node of one
table (`Memory`, `Project`, ...) or an edge of one kind between two nodes. The kind of a row
follows from its table, the project from the column `project_id` (empty for global memory).
The schema does not grow with the number of projects.

`CodeFile` and `CodeSymbol` are the targets of memory anchors. New anchors point to files only;
anchors to symbols come from an older version and are still read and shown.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1

CONFIDENCE = ("EXTRACTED", "INFERRED", "AMBIGUOUS")
VISIBILITY = ("private", "team")
MEMORY_KINDS = ("decision", "convention", "bugfix", "insight", "open", "concept")

STRING, INT, BOOL, STRINGS = "text", "integer", "boolean", "text list"


class StoreError(Exception):
    """A store operation was refused: unknown table or column, invalid value, wrong mode."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    default: Any = ""
    managed: bool = False      # set by the store only, never by the caller of upsert
    choices: tuple[str, ...] = ()


# Fields on every node and every edge (plan 3.3 and 5).
COMMON: tuple[Column, ...] = (
    Column("project_id", STRING),                       # empty: global memory
    Column("confidence", STRING, "EXTRACTED", choices=CONFIDENCE),
    Column("author", STRING),
    Column("created_at", STRING, managed=True),         # UTC, ISO 8601
    Column("updated_at", STRING, managed=True),
    Column("origin_session", STRING),
    Column("origin_project", STRING),
    Column("visibility", STRING, "private", choices=VISIBILITY),
    Column("valid_from_commit", STRING),                # empty without git
    Column("version", INT, 0, managed=True),            # logical clock of the last change
    Column("unsent", BOOL, False, managed=True),        # changed locally, not confirmed by the server
    Column("server_pos", INT, 0, managed=True),         # running number from the server, 0: never synced
    Column("deleted_at", STRING, managed=True),         # tombstone; empty while alive
)

NODE_CONTENT: dict[str, tuple[Column, ...]] = {
    "Project": (Column("name", STRING),),
    "Memory": (
        Column("kind", STRING, "insight", choices=MEMORY_KINDS),
        Column("title", STRING), Column("text", STRING), Column("tags", STRINGS, ()),
        Column("uses", INT, 0), Column("last_used", STRING),
    ),
    "CodeFile": (
        Column("path", STRING), Column("language", STRING), Column("content_hash", STRING),
        Column("commit", STRING), Column("uncommitted", BOOL, False),
    ),
    "CodeSymbol": (
        Column("path", STRING), Column("name", STRING), Column("qualified_name", STRING), Column("kind", STRING),
        Column("start_line", INT, 0), Column("end_line", INT, 0), Column("signature", STRING),
        Column("commit", STRING), Column("uncommitted", BOOL, False),
    ),
}

_CODE_TARGETS = ("CodeFile", "CodeSymbol")

# Edge kind -> (FROM table, TO table) pairs.
EDGE_PAIRS: dict[str, tuple[tuple[str, str], ...]] = {
    "touches": tuple(("Memory", t) for t in _CODE_TARGETS),                           # loose reference
    "justifies": (("Memory", "Memory"), *(("Memory", t) for t in _CODE_TARGETS)),
    "replaces": (("Memory", "Memory"),),                                              # new -> old
    "contradicts": (("Memory", "Memory"),),
    "fixes": (("Memory", "Memory"), *(("Memory", t) for t in _CODE_TARGETS)),
    "anchored_at": tuple(("Memory", t) for t in _CODE_TARGETS),
    "depends_on": (("Project", "Project"),),                                          # project depends on project
}

EDGE_CONTENT: dict[str, tuple[Column, ...]] = {
    # Content hash of the anchor when the entry was written; a different hash later marks the
    # entry as possibly outdated (plan 3.3).
    "anchored_at": (Column("anchor_hash", STRING),),
}

NODE_TABLES: tuple[str, ...] = tuple(NODE_CONTENT)
EDGE_KINDS: tuple[str, ...] = tuple(EDGE_PAIRS)

_ID = Column("id", STRING, managed=True)
NODE_COLUMNS: dict[str, tuple[Column, ...]] = {t: (_ID, *COMMON, *cols) for t, cols in NODE_CONTENT.items()}
EDGE_COLUMNS: dict[str, tuple[Column, ...]] = {k: (_ID, *COMMON, *EDGE_CONTENT.get(k, ())) for k in EDGE_KINDS}


def node_columns(table: str) -> tuple[Column, ...]:
    columns = NODE_COLUMNS.get(table) if isinstance(table, str) else None
    if columns is None:
        raise StoreError(f"Unknown node table: {table!r}. Known: {', '.join(NODE_TABLES)}.")
    return columns


def edge_columns(kind: str) -> tuple[Column, ...]:
    columns = EDGE_COLUMNS.get(kind) if isinstance(kind, str) else None
    if columns is None:
        raise StoreError(f"Unknown edge kind: {kind!r}. Known: {', '.join(EDGE_KINDS)}.")
    return columns


def check_pair(kind: str, src_table: str, dst_table: str) -> None:
    edge_columns(kind)
    if (src_table, dst_table) not in EDGE_PAIRS[kind]:
        allowed = ", ".join(f"{a} → {b}" for a, b in EDGE_PAIRS[kind])
        raise StoreError(f"There is no edge '{kind}' from {src_table} to {dst_table}. Allowed: {allowed}.")


def coerce(column: Column, value: Any, where: str) -> Any:
    """Bring a value into the column's type or refuse it. `None` becomes the default."""
    if value is None:
        value = column.default
    if column.type == STRING:
        ok = isinstance(value, str)
    elif column.type == INT:
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif column.type == BOOL:
        ok = isinstance(value, bool)
    else:
        ok = isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value)
        value = list(value) if ok else value
    if not ok:
        raise StoreError(f"{where}.{column.name}: a value of type {type(value).__name__} does not fit {column.type}.")
    if column.choices and value not in column.choices:
        raise StoreError(f"{where}.{column.name}: {value!r} is not allowed. Allowed: {', '.join(column.choices)}.")
    return value


# ---------------------------------------------------------------------------
# ids
# ---------------------------------------------------------------------------

def _path_part(path: str) -> str:
    """Forward slashes, no leading `./`; `%` and `#` escaped so the separator stays unambiguous."""
    path = str(path).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.replace("%", "%25").replace("#", "%23")


def file_id(project_id: str, path: str) -> str:
    return f"file:{project_id}:{_path_part(path)}"


def symbol_id(project_id: str, path: str, qualified_name: str) -> str:
    """Id of a code symbol from project, path and qualified symbol name (plan 3.3)."""
    return f"sym:{project_id}:{_path_part(path)}#{qualified_name}"


def new_memory_id() -> str:
    """Random and unique."""
    return uuid.uuid4().hex


def edge_id(kind: str, src: tuple[str, str], dst: tuple[str, str]) -> str:
    """Deterministic: there is at most one edge of a kind between two nodes, on every machine."""
    raw = "\x1f".join((kind, src[0], src[1], dst[0], dst[1]))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
