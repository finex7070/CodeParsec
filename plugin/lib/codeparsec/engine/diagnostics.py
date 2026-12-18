"""Compiler, linter and build messages grouped by code: one line per kind instead of hundreds.

Recognised are the usual shapes:
  src/A.cs(12,5): warning CS0618: 'X' is obsolete [proj.csproj]      MSBuild, Unity, tsc
  src/a.c:12:5: warning: unused variable 'x' [-Wunused-variable]      gcc, clang, go vet
  src/a.py:12:5: E501 line too long (120 > 100)                       ruff, flake8, eslint (unix)
Messages of the same severity and code are one group, also when they are spread over the output.
Exact repeats (MSBuild prints every warning twice) count once. Groups with at least MIN_GROUP
messages become a summary with the first few places; smaller groups stay as they are.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MIN_GROUP = 3        # from this many messages of one kind on, they are summarised
SHOW_PLACES = 3      # places named in a summary
SHOW_ERRORS = 5      # errors matter more: this many stay in full

_MSBUILD = re.compile(r"^\s*(?P<file>[^\s(][^(]*?)\((?P<line>\d+)(?:,\d+)*\)\s*:\s*(?P<sev>error|warning|info)\s+(?P<code>[A-Za-z]+\d+)\s*:\s*(?P<msg>.*?)\s*(?:\[[^\]]+\])?\s*$", re.I)
_GCC = re.compile(r"^\s*(?P<file>[^\s:][^:]*?|[A-Za-z]:[^:]+?):(?P<line>\d+)(?::\d+)?:\s*(?P<sev>error|warning|note|fatal error)\s*:\s*(?P<msg>.*?)(?:\s*\[(?P<code>-W[\w-]+|[\w-]+)\])?\s*$", re.I)
_LINT = re.compile(r"^\s*(?P<file>[^\s:][^:]*?|[A-Za-z]:[^:]+?):(?P<line>\d+):\d+:\s*(?P<code>[A-Z]{1,4}\d{2,5})\s+(?P<msg>.*?)\s*$")


@dataclass
class _Group:
    sev: str
    code: str
    first_msg: str
    places: list[str] = field(default_factory=list)
    files: set[str] = field(default_factory=set)
    first_index: int = 0


def parse(line: str) -> tuple[str, str, str, str, str] | None:
    """(severity, code, file, line, message) or None."""
    for rx in (_MSBUILD, _GCC, _LINT):
        m = rx.match(line)
        if m:
            d = m.groupdict()
            sev = (d.get("sev") or ("error" if (d.get("code") or "").startswith(("E", "F")) else "warning")).lower()
            code = d.get("code") or ""
            msg = d.get("msg") or ""
            if not code:
                # gcc without a flag: the message itself, with names and numbers taken out, is the kind
                code = re.sub(r"'[^']*'|\"[^\"]*\"|\d+", "…", msg)[:60]
            return sev, code, d["file"].strip(), d["line"], msg
    return None


def group(lines: list[str]) -> tuple[list[str], int]:
    """Lines with large groups summarised, and how many lines that took out."""
    groups: dict[tuple[str, str], _Group] = {}
    member: dict[int, tuple[str, str]] = {}
    seen: set[str] = set()
    duplicates: set[int] = set()
    for i, line in enumerate(lines):
        parsed = parse(line)
        if not parsed:
            continue
        key_line = line.strip()
        if key_line in seen:
            duplicates.add(i)
            continue
        seen.add(key_line)
        sev, code, file, line_no, msg = parsed
        key = (sev, code)
        g = groups.get(key)
        if g is None:
            g = groups[key] = _Group(sev, code, msg, first_index=i)
        g.places.append(f"{file}:{line_no}")
        g.files.add(file)
        member[i] = key
    big = {k for k, g in groups.items() if len(g.places) >= MIN_GROUP}
    if not big and len(duplicates) < MIN_GROUP:
        return lines, 0
    out: list[str] = []
    shown_errors: dict[tuple[str, str], int] = {}
    removed = 0
    for i, line in enumerate(lines):
        if i in duplicates:
            removed += 1
            continue
        key = member.get(i)
        if key not in big:
            out.append(line)
            continue
        g = groups[key]
        if g.sev in ("error", "fatal error"):
            count = shown_errors.get(key, 0)
            if count < SHOW_ERRORS:
                shown_errors[key] = count + 1
                out.append(line)
                if count + 1 == SHOW_ERRORS and len(g.places) > SHOW_ERRORS:
                    out.append(f"  … {len(g.places) - SHOW_ERRORS} more {g.sev} {g.code} "
                               f"in {len(g.files)} files")
                continue
            removed += 1
            continue
        if i != g.first_index:
            removed += 1
            continue
        places = ", ".join(g.places[:SHOW_PLACES]) + (", …" if len(g.places) > SHOW_PLACES else "")
        out.append(f"{g.sev} {g.code} ×{len(g.places)} in {len(g.files)} "
                   f"{'file' if len(g.files) == 1 else 'files'}: {g.first_msg[:200]}  ({places})")
    return out, removed
