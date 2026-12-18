"""Markdown: sections by heading. Pure Python, no grammar needed.

A section runs from its heading to the next heading of the same or a higher level, so reading a section
includes its subsections. Headings inside fenced code blocks do not count.
"""
from __future__ import annotations

import re

from .model import Entry

_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _headings(data: bytes) -> list[tuple[int, str, int, int]]:
    """(level, title, line, byte offset of the line) for every heading outside code fences."""
    found: list[tuple[int, str, int, int]] = []
    fence: str | None = None
    offset = 0
    prev: tuple[str, int, int] | None = None          # previous non-empty line: text, line, offset
    for number, raw in enumerate(data.split(b"\n"), 1):
        line = raw.decode("utf-8", "replace").rstrip("\r")
        start, offset = offset, offset + len(raw) + 1
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)[0]
            if fence is None:
                fence = mark
            elif fence == mark:
                fence = None
            prev = None
            continue
        if fence is not None:
            continue
        m = _ATX.match(line)
        if m and m.group(2):
            found.append((len(m.group(1)), m.group(2).strip(), number, start))
            prev = None
            continue
        m = _SETEXT.match(line)
        if m and prev is not None and not prev[0].lstrip().startswith(("-", "*", ">", "|")):
            found.append((1 if m.group(1)[0] == "=" else 2, prev[0].strip(), prev[1], prev[2]))
            prev = None
            continue
        prev = (line, number, start) if line.strip() else None
    return found


def collect_text(data: bytes) -> list[Entry]:
    heads = _headings(data)
    total_lines = data.count(b"\n") + 1
    entries: list[Entry] = []
    path: list[str] = []
    for i, (level, title, line, start) in enumerate(heads):
        end_byte, end_line = len(data), total_lines
        for later in heads[i + 1:]:
            if later[0] <= level:
                end_byte, end_line = later[3], later[2] - 1
                break
        body = data[start:end_byte].rstrip()                   # drop trailing blank lines of the section
        end_byte, end_line = start + len(body), line + body.count(b"\n")
        del path[level - 1:]
        path.extend([""] * (level - 1 - len(path)))
        path.append(title)
        qualified = "/".join(p for p in path if p)
        entries.append(Entry(kind="section", names=[qualified, title], sig=f"{'#' * level} {title}",
                             start=line, end=max(line, end_line), depth=min(level, len(path)) - 1,
                             start_byte=start, end_byte=end_byte, is_type=True))
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""


def find(entries: list[Entry], symbol: str) -> list[Entry]:
    """`Heading`, `Parent/Heading`, `Heading:LINE` or a unique part of a heading; case is ignored."""
    line = None
    m = re.match(r"^(.*?):(\d+)$", symbol)
    if m:
        symbol, line = m.group(1), int(m.group(2))
    want = symbol.strip().lstrip("#").strip().lower()
    pool = [e for e in entries if line is None or e.start <= line <= e.end]
    if line is not None and not want:
        return [min(pool, key=lambda e: e.end - e.start)] if pool else []
    exact = [e for e in pool if want in (e.names[1].lower(), e.names[0].lower())
             or e.names[0].lower().endswith("/" + want)]
    if exact:
        return [min(exact, key=lambda e: e.end - e.start)] if line is not None else exact
    return [e for e in pool if want in e.names[1].lower()]
