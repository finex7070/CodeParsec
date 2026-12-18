"""What a memory call knows about its caller."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ...core.store import MemoryStore


@dataclass
class Context:
    store: MemoryStore           # open memory store (the daemon is the writer)
    project_id: str              # "" when the session has no project
    project_name: str
    project_root: Path | None
    cwd: str
    session_id: str              # "" when called outside a session
    author: str                  # e.g. the OS user name
    now: Callable[[], float] = time.time
