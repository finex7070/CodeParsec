"""The one `--grep` every command shares: text or regular expression, case ignored, with context lines."""
from __future__ import annotations

import re
from typing import Callable

Matcher = Callable[[str], bool]


def matcher(pattern: str) -> Matcher:
    """A regular expression when it is one (`a|b`), otherwise plain text; case is ignored either way."""
    try:
        rx = re.compile(pattern, re.I)
        return lambda line: rx.search(line) is not None
    except re.error:
        low = pattern.lower()
        return lambda line: low in line.lower()


def lines(all_lines: list[str], match: Matcher, context: int = 0, first: int = 1) -> list[tuple[int, str] | None]:
    """Matching lines with their neighbours as (line number, text); None marks a gap between groups.

    `first` is the line number of `all_lines[0]`, for excerpts of a larger file.
    """
    hits = [i for i, line in enumerate(all_lines) if match(line)]
    keep: list[int] = []
    for i in hits:
        for j in range(max(0, i - context), min(len(all_lines), i + context + 1)):
            if not keep or j > keep[-1]:
                keep.append(j)
    out: list[tuple[int, str] | None] = []
    prev = None
    for j in keep:
        if prev is not None and j != prev + 1:
            out.append(None)
        out.append((j + first, all_lines[j]))
        prev = j
    return out


def render(chosen: list[tuple[int, str] | None], max_chars: int) -> tuple[str, int | None]:
    """Numbered lines up to the budget, and the line number where it was cut (None when complete)."""
    out: list[str] = []
    used = 0
    for item in chosen:
        if item is None:
            out.append("--")
            continue
        n, text = item
        row = f"{n}: {text}"
        if used + len(row) + 1 > max_chars and out:
            return "\n".join(out), n
        out.append(row)
        used += len(row) + 1
    return "\n".join(out), None
