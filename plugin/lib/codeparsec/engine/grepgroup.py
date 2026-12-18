"""Search hits grouped by file: the path once as a heading instead of in front of every hit.

Takes `path:line:text` (and ripgrep's `path-line-text` for context lines). Nothing is dropped; only
the repeated paths go. Applied only when nearly every line has that shape and it saves enough.
"""
from __future__ import annotations

import re

# Drive letters (C:\...) belong to the path; the line number is the first `:<digits>[:-]` after it.
_HIT = re.compile(r"^(?P<path>(?:[A-Za-z]:[\\/])?[^:\n]+?)(?P<sep1>[:-])(?P<line>\d+)(?P<sep2>[:-])(?P<text>.*)$")
MIN_SHARE = 0.9        # share of lines that must look like hits
MIN_SAVING = 0.15      # grouping must save at least this share


def group(text: str) -> str | None:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    parsed = []
    hits = 0
    for line in lines:
        if line in ("--", ""):
            parsed.append(None)
            continue
        m = _HIT.match(line)
        if not m or m.group("sep1") != m.group("sep2"):
            parsed.append(line)                     # kept as it is
            continue
        parsed.append((m.group("path"), m.group("line"), m.group("sep2"), m.group("text")))
        hits += 1
    meaningful = sum(1 for p in parsed if p is not None)
    if not hits or hits < meaningful * MIN_SHARE:
        return None
    out: list[str] = []
    current = None
    for p in parsed:
        if p is None:
            if out and out[-1] != "  --":
                out.append("  --")
            continue
        if isinstance(p, str):
            out.append(p)
            current = None
            continue
        path, line_no, sep, body = p
        if path != current:
            out.append(path)
            current = path
        out.append(f"  {line_no}{':' if sep == ':' else '-'} {body}")
    grouped = "\n".join(out)
    if len(grouped) > len(text) * (1 - MIN_SAVING):
        return None
    return grouped
