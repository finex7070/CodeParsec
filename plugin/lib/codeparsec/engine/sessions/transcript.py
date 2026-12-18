"""Reads Claude Code transcript files: one JSON object per line, of which only `user` and `assistant` count.

Everything else (over 15 other line types, meta lines, subagent side chains, summaries after a
compaction) is skipped, and so is every line that cannot be parsed. The index and `sessions show` both
read through this module, so the entry numbers of the two agree.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from . import textclean

EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
TOOL_SUMMARY_CHARS = 120
# The input field that says best what a tool call did, in this order.
_SUMMARY_KEYS = ("command", "file_path", "notebook_path", "pattern", "query", "url", "description", "skill", "prompt")


@dataclass
class Line:
    role: str                                   # "user" or "assistant"
    ts: float | None = None                     # seconds since the epoch
    cwd: str | None = None
    branch: str | None = None
    text: str = ""                              # the prompt or the answer text; empty when the line has none
    tools: list[tuple[str, str]] = field(default_factory=list)      # tool calls: name, one-line summary
    edited: list[str] = field(default_factory=list)                 # names of the files written by edit tools


def timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def base_name(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _tool_summary(tool_input: Any) -> str:
    if not isinstance(tool_input, dict):
        return ""
    for key in _SUMMARY_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return textclean.cut(value, TOOL_SUMMARY_CHARS)
    for value in tool_input.values():
        if isinstance(value, str) and value.strip():
            return textclean.cut(value, TOOL_SUMMARY_CHARS)
    return ""


def _user_text(part: str) -> str:
    part = textclean.strip_tags(part).strip()
    return "" if textclean.is_wrapper(part) else part


def parse_line(raw: bytes) -> Line | None:
    """The line as a conversation line, or None when it is not one."""
    if b'"user"' not in raw and b'"assistant"' not in raw:
        return None                             # cheap test first: most bytes are other line types
    try:
        item = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(item, dict):
        return None
    role = item.get("type")
    if role not in ("user", "assistant"):
        return None
    if item.get("isMeta") or item.get("isSidechain") or item.get("isCompactSummary") or item.get("isVisibleInTranscriptOnly"):
        return None
    if item.get("promptSource") == "system" or item.get("isApiErrorMessage"):
        return None
    origin = item.get("origin")
    if role == "user" and isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        return None                             # task notices and messages from other agents
    cwd, branch = item.get("cwd"), item.get("gitBranch")
    line = Line(role, timestamp(item.get("timestamp")), cwd if isinstance(cwd, str) and cwd else None,
                branch if isinstance(branch, str) and branch else None)
    message = item.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif kind == "tool_use" and role == "assistant":
                name = block.get("name") if isinstance(block.get("name"), str) else "?"
                tool_input = block.get("input")
                line.tools.append((name, _tool_summary(tool_input)))
                if name in EDIT_TOOLS and isinstance(tool_input, dict):
                    path = tool_input.get("file_path") or tool_input.get("notebook_path")
                    if isinstance(path, str) and path.strip():
                        line.edited.append(base_name(path.strip()))
    if role == "user":
        parts = [_user_text(part) for part in parts]
    line.text = "\n\n".join(part.strip() for part in parts if part.strip())
    return line


def read_open(handle: BinaryIO, offset: int = 0) -> Iterator[tuple[int, int, Line | None]]:
    """Yields (start, end, line) for every complete line of an open transcript from byte `offset` on.

    A last line without a line end is a write in progress (the running session) and is left for the
    next read, unless it already is complete JSON.
    """
    handle.seek(offset)
    while True:
        start = handle.tell()
        raw = handle.readline()
        if not raw:
            return
        if not raw.endswith(b"\n"):
            try:
                json.loads(raw)
            except ValueError:
                return
        yield start, start + len(raw), parse_line(raw)


def read_lines(path: Path, offset: int = 0) -> Iterator[tuple[int, int, Line | None]]:
    """`read_open` for a path. Raises OSError when the file cannot be opened."""
    with path.open("rb") as handle:
        yield from read_open(handle, offset)


def line_at(path: Path, pos: int) -> Line | None:
    """The conversation line that starts at byte `pos`, or None when the file no longer has one there."""
    try:
        with path.open("rb") as handle:
            handle.seek(pos)
            return parse_line(handle.readline())
    except OSError:
        return None
