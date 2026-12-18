"""Read guard: turns the first raw read of a large file away once per file type and session.

The model then learns that a cheaper reader exists for that file type. A repeated call passes, so
the full file is always available, for example before an edit. Partial reads are never turned away;
in the shell a range up to RANGE_LINES lines counts as partial.
"""
from __future__ import annotations

import os
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.config import Config
from . import metrics
from .code import outline
from .data import detect as data_detect
from .logs import detect as log_detect

BURST_SECONDS = 1.5     # raw reads of the same type sent in one step arrive within this window


@dataclass
class GuardState:
    """Per session. Lives in memory only; after a daemon restart the guard simply starts fresh."""
    turned_away_at: dict[str, float] = field(default_factory=dict)      # file type -> time of the last turn-away
    files: dict[str, set[str]] = field(default_factory=dict)            # file type -> files turned away in this period
    seen_hint: set[str] = field(default_factory=set)                    # file types whose hint the model has demonstrably read
    overwrites: set[str] = field(default_factory=set)                   # files whose full rewrite was turned away once


@dataclass
class Target:
    path: Path
    kind: str           # which reader applies: "code", "data" or "log"
    file_type: str      # what "once per file type" counts by: the extension, or "log" for all logs


def _classify(path: Path, cfg: Config) -> Target | None:
    suffix = path.suffix.lower()
    if cfg.enabled("code_outline") and outline.supported(path):
        return Target(path, "code", suffix)
    if cfg.enabled("data_reader") and data_detect.supported(path):
        return Target(path, "data", suffix or "daten")
    if cfg.enabled("log_reader") and not outline.supported(path) and log_detect.looks_like_log(path):
        return Target(path, "log", "log")
    return None


# Shell reads that show a whole file or a long stretch of one: `cat [-n] a b`, `type`, `Get-Content`,
# `head`/`tail` with many lines and `sed -n 'a,bp'` with a long range, also after `cd <dir> &&`.
# A segment with a pipe, a redirect or a substitution is left alone: a wrong turn-away there costs
# more than it saves. Short ranges are targeted reads and always pass.
RANGE_LINES = 150
_SHELL_UNSAFE = re.compile(r"[|<>`]|(?<!,)\$[\w{(]")    # pipes, redirects, substitutions, variables (not sed's `a,$p`)
_WHOLE = {"cat", "type", "get-content", "gc"}
_WHOLE_OPTIONS = {"-n", "-raw"}
_CD = {"cd", "set-location", "sl", "pushd"}
_SED_RANGE = re.compile(r"^(\d+)(?:,(\d+|\$))?p$")


_WORKS: dict[tuple[str, int, int], bool] = {}     # (path, size, mtime) -> the outline found something


def _reader_works(target: Target) -> bool:
    """Turn away only when the suggested command gives a result for this very file. For code that means a
    parse that finds at least one symbol; a file the outline cannot read passes."""
    if target.kind != "code":
        return True
    try:
        st = target.path.stat()
    except OSError:
        return False
    key = (os.path.normcase(str(target.path)), st.st_size, st.st_mtime_ns)
    if key not in _WORKS:
        try:
            _WORKS[key] = bool(outline.parse(target.path).entries)
        except Exception:
            _WORKS[key] = False
        if len(_WORKS) > 500:
            _WORKS.clear()
    return _WORKS[key]


def _to_path(raw: str, cwd: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        # Git Bash paths such as /c/Users/... are absolute for the shell but not for Windows.
        m = re.match(r"^/([a-zA-Z])/(.*)$", raw)
        path = Path(f"{m.group(1)}:/{m.group(2)}") if (m and os.name == "nt") else Path(cwd) / path
    return path


def _lines_option(args: list[str]) -> tuple[int | None, list[str]]:
    """`head`/`tail` options: the line count and the remaining arguments; None for anything unknown."""
    count, rest, i = 10, [], 0
    while i < len(args):
        arg = args[i]
        if arg == "-n" and i + 1 < len(args) and args[i + 1].lstrip("+").isdigit():
            count, i = int(args[i + 1].lstrip("+")), i + 2
            continue
        m = re.fullmatch(r"-(?:n)?(\d+)|--lines=(\d+)", arg)
        if m:
            count = int(m.group(1) or m.group(2))
        elif arg.startswith("-"):
            return None, []
        else:
            rest.append(arg)
        i += 1
    return count, rest


def _sed_span(script: str) -> int:
    """Lines a `sed -n` script prints; a script that is not just ranges counts as 0."""
    total = 0
    for part in filter(None, script.split(";")):
        m = _SED_RANGE.match(part.strip())
        if not m:
            return 0
        start, end = int(m.group(1)), m.group(2)
        total += 10**9 if end == "$" else (int(end) - start + 1 if end else 1)
    return total


def _segments(command: str) -> list[str]:
    """Split at `&&`, `||`, `;` and line breaks outside quotes."""
    out, current, quote, i = [], [], "", 0
    while i < len(command):
        ch = command[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in ";\n" or command[i:i + 2] in ("&&", "||"):
            out.append("".join(current).strip())
            current = []
            i += 1 if ch in ";\n" else 2
            continue
        current.append(ch)
        i += 1
    out.append("".join(current).strip())
    return out


def _segment_reads(words: list[str]) -> list[str]:
    """The files one simple command reads in full or in a long stretch."""
    name, args = words[0].lower(), words[1:]
    if name in _WHOLE:
        if any(a.startswith("-") and a.lower() not in _WHOLE_OPTIONS for a in args):
            return []
        return [a for a in args if not a.startswith("-")]
    if name in ("head", "tail"):
        count, files = _lines_option(args)
        return files if count is not None and count > RANGE_LINES else []
    if name == "sed" and len(args) >= 3 and args[0] == "-n" and not any(a.startswith("-") for a in args[2:]):
        return args[2:] if _sed_span(args[1]) > RANGE_LINES else []
    return []


def raw_read_paths(tool: str, tool_input: dict[str, Any], cwd: str) -> list[Path]:
    """The files a tool call would read in full (or in a long stretch, for shell commands)."""
    if tool == "Read":
        if tool_input.get("offset") or tool_input.get("limit") or tool_input.get("pages"):
            return []
        raw = str(tool_input.get("file_path") or "")
        return [_to_path(raw, cwd)] if raw else []
    if tool not in ("Bash", "PowerShell"):
        return []
    out: list[Path] = []
    base = cwd
    for segment in _segments(str(tool_input.get("command") or "")):
        if not segment or _SHELL_UNSAFE.search(segment):
            continue
        try:
            # PowerShell keeps backslashes in paths; POSIX splitting would eat them.
            words = [w.strip("\"'") for w in shlex.split(segment, posix=(tool == "Bash"))]
        except ValueError:
            continue
        words = [w for w in words if w]
        if not words:
            continue
        if words[0].lower() in _CD:
            if len(words) == 2:
                base = str(_to_path(words[1], base))
            continue
        out.extend(_to_path(raw, base) for raw in _segment_reads(words))
    return out


def _reason(target: Target, size: int, tool: str) -> str:
    """Short and in English: models skim long hook messages and repeat the call. The ready command comes
    on its own line, so it can be run as it is."""
    quoted = f'"{target.path}"'
    again = "Re-Read" if tool == "Read" else "Use Read"
    if target.kind == "data":
        ready, then = f"codeparsec data {quoted}", "then --path <path> | --find <text>."
    elif target.kind == "log":
        ready, then = f"codeparsec logs {quoted}", "Filters: --level warning, --match <text>."
    else:
        part = "Heading" if target.path.suffix.lower() in (".md", ".markdown", ".mdx") else "Symbol"
        ready, then = f"codeparsec code outline {quoted}", f"then codeparsec code read {quoted[:-1]}::<{part}>\"."
    ran = "" if tool == "Read" else ", command not run"
    return (f"CodeParsec: large file ({size:,} chars){ran}. Use:\n  {ready}\n"
            f"{then} {again} only to edit.")


def check(state: GuardState, cfg: Config, tool: str, tool_input: dict[str, Any], cwd: str,
          now: float | None = None) -> str | None:
    """Reason for turning the call away, or None to let it pass."""
    if not cfg.enabled("read_guard"):
        return None
    now = time.time() if now is None else now
    for path in raw_read_paths(tool, tool_input, cwd):
        reason = _check_one(state, cfg, tool, path, now)
        if reason:
            return reason
    return None


def _check_one(state: GuardState, cfg: Config, tool: str, path: Path, now: float) -> str | None:
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size < cfg.get("read_guard", "min_chars"):
        return None
    target = _classify(path, cfg)          # after the size check: recognising a log reads its first lines
    if target is None:
        return None
    if not _reader_works(target):
        metrics.record("guard_no_reader", file_type=target.file_type, size=size, tool=tool)
        return None

    key = os.path.normcase(str(path))
    last = state.turned_away_at.get(target.file_type)
    rearm = cfg.get("read_guard", "rearm_hours") * 3600
    if last is not None and now - last >= rearm:
        last = None                                             # the hint has likely left the context
        state.files.pop(target.file_type, None)
        state.seen_hint.discard(target.file_type)

    seen = state.files.setdefault(target.file_type, set())
    if last is None:
        turn_away = True
    else:
        # Same step as the first turn-away: the model has not seen the hint yet. A file that was
        # already turned away is a deliberate repeat and passes.
        turn_away = (now - last) < BURST_SECONDS and key not in seen and target.file_type not in state.seen_hint

    if not turn_away:
        if key in seen:
            # A deliberate repeat proves the model has read the hint; from here on nothing of this
            # type is "the same step" any more.
            state.seen_hint.add(target.file_type)
            metrics.record("guard_repeat", file_type=target.file_type, size=size, tool=tool)
        else:
            metrics.record("guard_pass", file_type=target.file_type, size=size, tool=tool)
        return None
    if last is None:
        state.turned_away_at[target.file_type] = now
    seen.add(key)
    metrics.record("guard_turn_away", file_type=target.file_type, size=size, tool=tool)
    return _reason(target, size, tool)


def check_overwrite(state: GuardState, cfg: Config, tool_input: dict[str, Any], cwd: str) -> str | None:
    """Reason for turning a Write over an existing large file away, once per file and session. The full text
    costs output tokens and stays in the context for the rest of the session; Edit sends only the changes."""
    if not cfg.enabled("read_guard") or not cfg.get("read_guard", "overwrite"):
        return None
    raw = str(tool_input.get("file_path") or "")
    if not raw:
        return None
    path = Path(raw) if Path(raw).is_absolute() else Path(cwd) / raw
    try:
        size = path.stat().st_size
    except OSError:
        return None                                             # a new file: nothing to edit
    if size < cfg.get("read_guard", "min_chars"):
        return None
    key = os.path.normcase(str(path))
    if key in state.overwrites:
        metrics.record("overwrite_repeat", size=size)
        return None
    state.overwrites.add(key)
    metrics.record("overwrite_turned_away", size=size)
    return (f"CodeParsec: {path.name} exists ({size:,} chars). Use Edit. "
            f"Re-Write only if most of the file changes.")

