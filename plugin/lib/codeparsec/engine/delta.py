"""Delta reads: a repeated full read of a file returns only what changed since the last read.

This is the riskiest saving of the plugin, because the model edits wrongly when it lacks the old
content. The module therefore ships switched off and decides for the full file whenever it is not
sure that the earlier content is still in front of the model:

- Only reads that deliver the whole file take part. A read of a part of a file does nothing at
  all here: it gets no replacement, is not stored, and neither refreshes nor removes what is
  stored for the file, because a part says nothing about the rest.
- A read that names `offset` or `limit` and still delivers the whole file is the way to force a
  full read: it is never replaced, and its content becomes the new base.
- The first read, a read of a small file, a read after `forget`, and a read more than
  `max_age_seconds` after the model last received the whole file all return the full file.
- After `max_deltas_in_row` diffs in a row the next changed read returns the full file, so the
  model never has to put together a long chain of diffs.
- A diff is only used when it is clearly smaller than the file (below 40 %).

Limits the caller has to respect:

- One `DeltaState` stands for one context window. A subagent has its own context and has not seen
  what the main conversation read; it needs its own state, or none.
- `forget` must be called whenever the context was compacted or cleared.
- The state is not told what the model edits. `note_write` only records that the model wrote a
  file itself, so the next diff can say that its own changes are part of it; the stored content
  stays, because the model still has it in its context together with its own edit.

Everything comes from the tool response; the file system is not touched.
"""
from __future__ import annotations

import copy
import difflib
import ntpath
import os
import posixpath
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

MAX_SHARE = 0.4                 # a diff has to be smaller than this share of the file
CONTEXT_LINES = 3
_MAX_DIFF_LINES = 20000         # larger files are not compared: difflib gets slow
FORCE_HINT = "Whole file: Read again with offset: 1."   # a Read, so Edit still accepts the file


@dataclass
class _Seen:
    content: str                # what the model knows: the last content delivered in full or as a diff
    full_at: float              # when the model last received the whole file
    read_at: float              # when the file was last read in full (replaced or not)
    deltas: int = 0             # diffs returned since the model last received the whole file
    written: bool = False       # the model wrote the file itself since the last read


@dataclass
class DeltaState:
    """What one context window has read in full. Per session (and per agent), in memory only."""
    max_files: int = 40                     # at most this many files are remembered ...
    max_total_chars: int = 4_000_000        # ... with at most this many characters together
    max_deltas_in_row: int = 2              # after this many diffs in a row the full file is returned
    files: "OrderedDict[str, _Seen]" = field(default_factory=OrderedDict)       # least recently read first
    total_chars: int = 0
    lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)


def _key(path: str, windows: bool | None = None) -> str:
    """Normalised path for comparing. On Windows without regard to case and to the kind of slash."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return ntpath.normcase(ntpath.normpath(path))
    return posixpath.normpath(path)


def forget(state: DeltaState) -> None:
    """Drop everything. To be called when the session's context was compacted or cleared."""
    with state.lock:
        state.files.clear()
        state.total_chars = 0


def note_write(state: DeltaState, file_path: str) -> None:
    """The model edited or wrote this file itself. The next diff of the file mentions it."""
    if not isinstance(file_path, str) or not file_path:
        return
    with state.lock:
        seen = state.files.get(_key(file_path))
        if seen is not None:
            seen.written = True


def _drop(state: DeltaState, key: str) -> None:
    old = state.files.pop(key, None)
    if old is not None:
        state.total_chars -= len(old.content)


def _store(state: DeltaState, key: str, seen: _Seen) -> None:
    """Remember a file as most recently read and drop the least recently read ones beyond the bounds."""
    _drop(state, key)
    if len(seen.content) > state.max_total_chars or state.max_files < 1:
        return                              # too large to remember: every read of it stays a full read
    state.files[key] = seen
    state.total_chars += len(seen.content)
    while len(state.files) > state.max_files or state.total_chars > state.max_total_chars:
        _, dropped = state.files.popitem(last=False)
        state.total_chars -= len(dropped.content)


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    return f"{hours} h ago"


def _line_count(text: str) -> int:
    return text.count("\n") + 1


def diff_text(old: str, new: str, ago: str, written: bool) -> str | None:
    """Header line and unified diff from old to new, or None when the diff is not clearly smaller.

    The hunk headers are those of a unified diff: the numbers behind `+` are line numbers of the
    new content. Every line that differs is part of the output; nothing is cut or shortened.
    """
    limit = MAX_SHARE * len(new)
    if abs(len(new) - len(old)) >= limit:
        return None                         # that much was added or removed, the diff cannot be small
    old_lines, new_lines = old.split("\n"), new.split("\n")
    if len(old_lines) > _MAX_DIFF_LINES or len(new_lines) > _MAX_DIFF_LINES:
        return None
    body: list[str] = []
    size = added = removed = hunks = 0
    for line in difflib.unified_diff(old_lines, new_lines, n=CONTEXT_LINES, lineterm=""):
        if not hunks and (line.startswith("--- ") or line.startswith("+++ ")):
            continue                        # the two file name lines before the first hunk
        if line.startswith("@@"):
            hunks += 1
        elif line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
        body.append(line)
        size += len(line) + 1
        if size >= limit:
            return None
    if not body:
        return None
    places = "1 hunk" if hunks == 1 else f"{hunks} hunks"
    own = ", incl. your edits" if written else ""
    header = (f"[CodeParsec: diff since read {ago}, {places}, +{added} -{removed}{own}. Rest unchanged. "
              f"@@ + lines = current file ({len(new_lines)} lines). {FORCE_HINT}]")
    text = header + "\n" + "\n".join(body)
    return text if len(text) < limit else None


def _unchanged_text(seen: _Seen, ago: str) -> str:
    where = "" if not seen.deltas else " Earlier diffs apply."
    return f"[CodeParsec: unchanged since read {ago}.{where} {FORCE_HINT}]"


def _replace(response: dict, text: str) -> dict:
    """The response in its own shape with another content. `totalLines` stays the size of the file."""
    updated = copy.deepcopy(response)
    updated["file"]["content"] = text
    updated["file"]["numLines"] = _line_count(text)
    return updated


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def process(state: DeltaState, tool_input: dict, response: dict, *, now: float | None = None,
            min_chars: int = 4000, max_age_seconds: float = 1800.0) -> dict | None:
    """Replacement for the response of a successful `Read` in the response's own shape, or None
    to leave it as it is. To be called for every successful `Read` of the context the state stands for."""
    if not isinstance(response, dict) or response.get("type") != "text":
        return None                         # images, PDFs, notebooks
    file = response.get("file")
    if not isinstance(file, dict):
        return None
    if not isinstance(tool_input, dict):
        tool_input = {}
    content = file.get("content")
    path = file.get("filePath") or tool_input.get("file_path")
    start, lines, total = file.get("startLine"), file.get("numLines"), file.get("totalLines")
    if not isinstance(content, str) or not isinstance(path, str) or not path:
        return None
    if not (_is_count(start) and _is_count(lines) and _is_count(total)):
        return None
    if start != 1 or lines != total:
        return None                         # a part of the file: nothing to learn, nothing to change
    forced = tool_input.get("offset") is not None or tool_input.get("limit") is not None
    if now is None:
        now = time.time()
    key = _key(path)
    with state.lock:
        seen = state.files.get(key)
        fresh = _Seen(content, now, now)
        if seen is None or forced or len(content) < min_chars:
            _store(state, key, fresh)
            return None
        if not 0 <= now - seen.full_at <= max_age_seconds:
            _store(state, key, fresh)       # the old content may have left the context
            return None
        ago = _ago(now - seen.read_at)
        if content == seen.content:
            if seen.written:                # written by the model and still the same: not understood, so in full
                _store(state, key, fresh)
                return None
            seen.read_at = now
            state.files.move_to_end(key)
            return _replace(response, _unchanged_text(seen, ago))
        if seen.deltas >= state.max_deltas_in_row:
            _store(state, key, fresh)
            return None
        text = diff_text(seen.content, content, ago, seen.written)
        if text is None:
            _store(state, key, fresh)
            return None
        _store(state, key, _Seen(content, seen.full_at, now, seen.deltas + 1))
        if key not in state.files:
            return None                     # could not be remembered, so the next diff would have no base
        return _replace(response, text)
