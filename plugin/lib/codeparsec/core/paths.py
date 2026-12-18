"""Where CodeParsec keeps its files.

Everything lives in the data home, which survives a plugin uninstall: durable data (memory
database, project registry, settings, secret) at its top, recoverable data (archive, session
index, savings cache) in `cache/`. One place no matter who started the daemon: a hook (with
`CLAUDE_PLUGIN_DATA` set) and a shell (without) see the same files.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

DEFAULT_PORT = 47821


def data_home() -> Path:
    """Durable data directory. `CODEPARSEC_HOME` overrides the default `~/.codeparsec`."""
    override = os.environ.get("CODEPARSEC_HOME")
    return Path(override) if override else Path.home() / ".codeparsec"


def cache_home() -> Path:
    """Recoverable data: archive, session index, savings cache."""
    return data_home() / "cache"


def former_cache_homes() -> list[Path]:
    """Plugin data folders earlier versions used for recoverable data when a hook started the daemon."""
    found = {Path(os.environ["CLAUDE_PLUGIN_DATA"])} if os.environ.get("CLAUDE_PLUGIN_DATA") else set()
    if not os.environ.get("CODEPARSEC_HOME"):         # a separate home (tests) leaves the real folders alone
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        found.update((config / "plugins" / "data").glob("codeparsec-*"))
    return sorted(p for p in found if p.is_dir() and p != cache_home())


def renamed(old: Path, new: Path) -> Path:
    """`new`, after moving a file or folder still at its former name `old` there."""
    if not new.exists() and old.exists():
        try:
            old.rename(new)
        except OSError:
            pass
    return new


def _fold(src: Path, dst: Path) -> None:
    """Move the files of `src` into `dst` (an existing name in `dst` wins), then drop `src`."""
    if not src.is_dir():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if not (dst / item.name).exists():
            try:
                shutil.move(str(item), str(dst / item.name))
            except OSError:
                pass
    shutil.rmtree(src, ignore_errors=True)


def merge_former_caches() -> int:
    """Move archived outputs from former cache folders and names into `cache/archive`, then delete
    the former folders. Session index and savings cache are rebuilt from the transcripts, so they
    are dropped. Claude Code recreates its plugin data folder empty; an empty one is left alone.
    Returns the number of non-empty folders merged."""
    archive = cache_home() / "archive"
    _fold(cache_home() / "archiv", archive)
    merged = 0
    for old in former_cache_homes():
        if not any(old.iterdir()):
            continue
        for name in ("archive", "archiv"):
            _fold(old / name, archive)
        shutil.rmtree(old, ignore_errors=True)
        old.mkdir(exist_ok=True)                        # Claude Code expects its folder to exist
        merged += 1
    return merged


def port() -> int:
    """Fixed localhost port of the daemon. `CODEPARSEC_PORT` exists for tests only."""
    return int(os.environ.get("CODEPARSEC_PORT", DEFAULT_PORT))


def secret_file() -> Path:
    return data_home() / "secret"


def registry_file() -> Path:
    return renamed(data_home() / "projekte.toml", data_home() / "projects.toml")


def config_file() -> Path:
    return data_home() / "config.toml"


def daemon_log() -> Path:
    return data_home() / "daemon.log"


def daemon_pid_file() -> Path:
    return data_home() / "daemon.pid"


def venv_dir() -> Path:
    return data_home() / "venv"


def memory_db() -> Path:
    """The memory database (SQLite): memory entries, projects and the files they are anchored at."""
    return data_home() / "memory.sqlite3"


def graph_dir() -> Path:
    """Folder of the former Ladybug graph database; read once by the migration to the memory database."""
    return data_home() / "graph"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path
