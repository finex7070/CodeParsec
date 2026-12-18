"""Where Unity writes its logs on Windows, macOS and Linux."""
from __future__ import annotations

import os
import sys
from pathlib import Path

KINDS = ("editor", "editor-prev", "player")


class NotFound(LookupError):
    """No log at the usual place. The message names where was looked."""


def _places(kind: str, platform: str, env: dict, home: Path) -> tuple[Path, str]:
    """Base folder and glob below it."""
    name = {"editor": "Editor.log", "editor-prev": "Editor-prev.log"}.get(kind)
    if platform == "win32":
        if name:
            local = env.get("LOCALAPPDATA")
            return (Path(local) if local else home / "AppData" / "Local") / "Unity" / "Editor", name
        profile = env.get("USERPROFILE")
        return (Path(profile) if profile else home) / "AppData" / "LocalLow", "*/*/Player.log"
    if platform == "darwin":
        return (home / "Library" / "Logs" / "Unity", name) if name else (home / "Library" / "Logs", "*/*/Player.log")
    return (home / ".config" / "unity3d", name) if name else (home / ".config" / "unity3d", "*/*/Player.log")


def unity_log(kind: str, platform: str | None = None, env: dict | None = None, home: Path | None = None) -> Path:
    """The Editor log, the previous Editor log, or the newest Player log of any game."""
    base, pattern = _places(kind, platform or sys.platform, os.environ if env is None else env, home or Path.home())
    newest: Path | None = None
    newest_time = -1.0
    try:
        for path in base.glob(pattern):
            try:
                changed = path.stat().st_mtime
            except OSError:
                continue
            if path.is_file() and changed > newest_time:
                newest, newest_time = path, changed
    except OSError:
        pass
    if newest is None:
        raise NotFound(f"No Unity log found: {base / pattern} does not exist.")
    return newest
