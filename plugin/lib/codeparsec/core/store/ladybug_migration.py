"""One-time takeover of the memory from the former Ladybug graph database.

Versions before the SQLite store kept memory in a Ladybug database at `graph_dir()/graph.lbug`.
On the first start with the SQLite store the daemon copies every Memory, Project, CodeFile and
CodeSymbol node and every memory edge over, tombstones and sync state included, plus the logical
clock and other meta keys. Code nodes that no memory edge points to are left behind: they belong
to the removed code index. After a successful copy a meta marker is set and the old folder is
renamed to `graph.migrated`; it is not deleted.

Ladybug is no longer a requirement, but the bootstrap never uninstalls, so existing environments
still have it. It is imported lazily here and nowhere else. When it cannot be imported the old
folder stays as it is, a warning is logged and the store starts empty; the next start tries again.

On Windows the Ladybug wheel does not bundle the OpenSSL libraries it links against, and Python
does not consult `PATH` for such dependencies; the folder that holds them is registered with
`os.add_dll_directory` before the import. Git for Windows ships them, so that is where we look.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from .. import paths
from . import schema
from .schema import StoreError
from .store import MemoryStore, _stamp, _utc_now

MARKER = "migrated_from_ladybug"            # meta key in the SQLite store, value: when
OLD_FILE_NAME = "graph.lbug"
RETIRED_SUFFIX = ".migrated"
OPENSSL_ENV = "CODEPARSEC_OPENSSL_DIR"
_OPENSSL_DLL = "libcrypto-3-x64.dll"
_GIT_SUBDIRS = (("ucrt64", "bin"), ("mingw64", "bin"), ("usr", "bin"))
_SKIPPED_META = ("schema_version", "clock", "code_index_removed")
_CODE_TABLES = ("CodeFile", "CodeSymbol")

log = logging.getLogger("codeparsec.store")
_dll_handles: list[Any] = []                # keeps the registered DLL directories alive


class LadybugUnavailable(Exception):
    """The Ladybug package cannot be imported on this machine."""


# ---------------------------------------------------------------------------
# loading Ladybug
# ---------------------------------------------------------------------------

def _git_roots() -> list[Path]:
    """Possible install folders of Git for Windows, best guess first, without duplicates."""
    roots: list[Path] = []
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows", 0, winreg.KEY_READ | view) as key:
                        value, _ = winreg.QueryValueEx(key, "InstallPath")
                except OSError:
                    continue
                if isinstance(value, str) and value.strip():
                    roots.append(Path(value.strip()))
    exe = shutil.which("git")
    if exe:
        try:
            roots += list(Path(exe).resolve().parents[1:4])
        except OSError:
            pass
    for var, tail in (("ProgramFiles", ("Git",)), ("ProgramW6432", ("Git",)), ("LOCALAPPDATA", ("Programs", "Git"))):
        base = os.environ.get(var)
        if base:
            roots.append(Path(base).joinpath(*tail))
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        key = os.path.normcase(str(root))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


def _openssl_dir() -> Path | None:
    override = os.environ.get(OPENSSL_ENV)
    if override:
        return Path(override)
    for root in _git_roots():
        for sub in _GIT_SUBDIRS:
            folder = root.joinpath(*sub)
            if (folder / _OPENSSL_DLL).is_file():
                return folder
    return None


def load_ladybug() -> Any:
    """Import Ladybug and return the module, or raise `LadybugUnavailable`."""
    if sys.platform == "win32":
        folder = _openssl_dir()
        if folder is not None and folder.is_dir():
            try:
                _dll_handles.append(os.add_dll_directory(str(folder)))
            except OSError:
                pass
    try:
        import ladybug
    except (ImportError, OSError) as error:
        raise LadybugUnavailable(f"Ladybug cannot be imported: {error}") from error
    return ladybug


# ---------------------------------------------------------------------------
# reading the old database
# ---------------------------------------------------------------------------

def _read(module: Any, old_file: Path) -> tuple[list[dict], dict[str, str]]:
    """Every row to take over, as store items, and the old meta keys."""
    db = module.Database(str(old_file), read_only=True)
    conn = module.Connection(db)

    def rows(query: str) -> list[list[Any]]:
        result = conn.execute(query)
        try:
            out = []
            while result.has_next():
                out.append(result.get_next())
            return out
        finally:
            close = getattr(result, "close", None)
            if close:
                close()

    try:
        tables = {row[1] for row in rows("CALL show_tables() RETURN *")}
        meta = {str(k): str(v) for k, v in rows("MATCH (m:Meta) RETURN m.`key`, m.`value`")} if "Meta" in tables else {}
        edges: list[dict] = []
        for kind in schema.EDGE_KINDS:
            if kind not in tables:
                continue
            for src_table, src_id, dst_table, dst_id, raw in rows(
                    f"MATCH (a)-[r:{kind}]->(b) RETURN label(a), a.`id`, label(b), b.`id`, r"):
                if (src_table, dst_table) not in schema.EDGE_PAIRS[kind]:
                    continue                    # for example an anchor to a code module, a table that is gone
                item = {c.name: raw.get(c.name) for c in schema.EDGE_COLUMNS[kind]}
                item.update(type="edge", kind=kind, src_table=src_table, src_id=src_id, dst_table=dst_table, dst_id=dst_id)
                edges.append(item)
        anchored = {(e["dst_table"], e["dst_id"]) for e in edges}
        nodes: list[dict] = []
        for table in schema.NODE_TABLES:
            if table not in tables:
                continue
            for (raw,) in rows(f"MATCH (n:{table}) RETURN n"):
                if table in _CODE_TABLES and (table, raw.get("id")) not in anchored:
                    continue
                item = {c.name: raw.get(c.name) for c in schema.NODE_COLUMNS[table]}
                item.update(type="node", table=table)
                nodes.append(item)
        return nodes + edges, meta
    finally:
        for handle in (conn, db):
            try:
                handle.close()
            except Exception:
                pass


def _retire(old_dir: Path) -> Path | None:
    """Rename the old folder out of the way. Returns the new name, or None when that failed."""
    target = old_dir.with_name(old_dir.name + RETIRED_SUFFIX)
    number = 2
    while target.exists():
        target = old_dir.with_name(f"{old_dir.name}{RETIRED_SUFFIX}-{number}")
        number += 1
    try:
        old_dir.rename(target)
    except OSError as error:
        log.warning("the former graph database folder %s could not be renamed: %s", old_dir, error)
        return None
    return target


def migrate(store: MemoryStore, old_dir: Path | None = None) -> str:
    """Take over the memory from the former Ladybug database once. Never raises.

    Returns "none" (no old database), "migrated", "renamed" (the copy was done before, only the
    folder was still in place), "unavailable" (Ladybug cannot be imported) or "failed".
    """
    old_dir = Path(old_dir) if old_dir is not None else paths.graph_dir()
    old_file = old_dir / OLD_FILE_NAME
    if store.read_only or not old_file.exists():
        return "none"
    try:
        if store.get_meta(MARKER):
            _retire(old_dir)
            return "renamed"
        module = load_ladybug()
    except LadybugUnavailable as error:
        log.warning("the former graph database %s was not taken over, memory starts empty: %s. "
                    "The folder stays in place; the next start tries again.", old_file, error)
        return "unavailable"
    except StoreError as error:
        log.warning("taking over the former graph database failed: %s", error)
        return "failed"
    try:
        items, meta = _read(module, old_file)
        with store.transaction():
            counts = store.import_items(items)
            clock = meta.get("clock", "")
            if clock.isdigit():
                store.advance_clock(int(clock))
            for key, value in meta.items():
                if key not in _SKIPPED_META:
                    store.set_meta(key, value)
            store.set_meta(MARKER, _stamp(_utc_now()))
    except Exception as error:      # a broken old database must not keep the daemon from starting
        log.warning("taking over the former graph database %s failed, it stays in place: %s", old_file, error)
        return "failed"
    _retire(old_dir)
    log.info("memory taken over from the former graph database: %s nodes, %s edges",
             counts["nodes"], counts["edges"])
    return "migrated"
