"""`codeparsec stats --discover`: where large tool results came from, and how much of it was shortened.

Reads Claude Code's local transcripts of the last days. Counts only: tool, command family, file type,
characters. Shows which kinds of calls bring the most text into the context without being shortened,
so it is clear where another rule would pay off. Nothing of the content is kept or shown.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import compress
from .savings import transcripts_root

LARGE = 2000                 # from this size on a result counts as large (the threshold of the shortening)
TOP = 15
_SHORTENED = "[CodeParsec"
_PREFIX = re.compile(r"^\s*(?:cd\s+(?:\"[^\"]+\"|'[^']+'|\S+)\s*(?:&&|;)\s*)+")
_ENV = re.compile(r"^(?:\w+=\S*\s+)+")
_TWO_WORDS = {"git", "dotnet", "npm", "pnpm", "yarn", "docker", "kubectl", "cargo", "go", "gh", "pip", "uv", "codeparsec",
              "unity", "adb", "az", "aws", "terraform", "make"}


@dataclass
class Row:
    calls: int = 0
    chars: int = 0
    shortened_calls: int = 0
    verbatim_calls: int = 0


def family(tool: str, tool_input: dict) -> str:
    if tool in ("Bash", "PowerShell"):
        command = _ENV.sub("", _PREFIX.sub("", str(tool_input.get("command") or "")))
        words = command.split()
        if not words:
            return tool
        first = Path(words[0].strip("\"'")).name.lower()
        if first in ("python", "python3", "py") and len(words) > 2 and words[1] == "-m":
            return f"{tool}: {first} -m {words[2]}"
        if first in _TWO_WORDS and len(words) > 1 and not words[1].startswith("-"):
            return f"{tool}: {first} {words[1]}"
        return f"{tool}: {first}"
    if tool == "Read":
        suffix = Path(str(tool_input.get("file_path") or "")).suffix.lower() or "(ohne Endung)"
        return f"Read {suffix}"
    return tool


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def scan(days: float, root: Path | None = None, budget_seconds: float = 45.0) -> tuple[dict[str, Row], int, int]:
    """Rows per family, the number of sessions read and of results counted."""
    root = root or transcripts_root()
    cutoff = time.time() - days * 86400
    rows: dict[str, Row] = {}
    sessions = results = 0
    started = time.monotonic()
    files = [p for p in root.glob("*/*.jsonl") if p.stat().st_mtime >= cutoff]
    for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
        if time.monotonic() - started > budget_seconds:
            break
        sessions += 1
        pending: dict[str, tuple[str, dict]] = {}
        try:
            fh = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"tool_use"' not in line and '"tool_result"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("isSidechain"):
                    continue
                content = (entry.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use":
                        pending[str(block.get("id"))] = (str(block.get("name") or ""), block.get("input") or {})
                    elif block.get("type") == "tool_result":
                        call = pending.pop(str(block.get("tool_use_id")), None)
                        if call is None:
                            continue
                        text = _text(block.get("content"))
                        results += 1
                        if len(text) < LARGE:
                            continue
                        tool, tool_input = call
                        row = rows.setdefault(family(tool, tool_input), Row())
                        row.calls += 1
                        row.chars += len(text)
                        if _SHORTENED in text[-600:] or text.startswith(_SHORTENED):
                            row.shortened_calls += 1
                        elif tool in ("Bash", "PowerShell") and compress._VERBATIM.search(str(tool_input.get("command") or "")):
                            row.verbatim_calls += 1
    return rows, sessions, results


def _num(value: float) -> str:
    return f"{value:,.0f}"


def report(days: float = 14.0) -> tuple[int, str]:
    rows, sessions, results = scan(days)
    if not rows:
        return 1, f"No large tool results in the transcripts of the last {days:g} days ({sessions} sessions)."
    total = sum(r.chars for r in rows.values())
    open_chars = {k: r.chars * (1 - r.shortened_calls / r.calls) for k, r in rows.items()}
    lines = [f"Large tool results (from {_num(LARGE)} chars) of the last {days:g} days: {sessions} sessions, "
             f"{_num(sum(r.calls for r in rows.values()))} of {_num(results)} results, {_num(total)} chars "
             f"(~{_num(total / 4)} tokens).",
             "Sorted by chars that reached the context unshortened. \"verbatim\": the command prints file or diff content "
             "and is deliberately not shortened.", "",
             f"{'Kind':<38} {'Calls':>7} {'Chars':>11} {'Share':>7} {'shortened':>9} {'verbatim':>9}"]
    for key in sorted(rows, key=lambda k: -open_chars[k])[:TOP]:
        r = rows[key]
        lines.append(f"{key[:38]:<38} {r.calls:>7} {_num(r.chars):>11} {r.chars / total:>6.0%} "
                     f"{r.shortened_calls / r.calls:>7.0%} {r.verbatim_calls / r.calls:>8.0%}")
    if len(rows) > TOP:
        rest = sorted(rows, key=lambda k: -open_chars[k])[TOP:]
        lines.append(f"… {len(rest)} more kinds with {_num(sum(rows[k].chars for k in rest))} chars together")
    return 0, "\n".join(lines)
