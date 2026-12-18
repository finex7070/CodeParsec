"""Entries instead of lines: splits a stream of numbered lines into log entries.

Everything here is a generator; at any time only the entry being built is in memory. What decides
where an entry begins comes from the format definition (`formats.py`); this module only implements
the four continuation rules, the JSON reader and the recognition of stack-trace lines.

Heuristic parts, stated plainly:
- "blocks" (Unity): a log without any line prefix. An entry is a message, optional stack frames and
  a closing blank line or trailer. Whether an unindented line is a stack frame is decided by its
  shape (`Type.Method (args)`), and a short block of lines directly above a stack trace is taken as
  one multi-line message. Both can be wrong.
- Lines before the first recognised start line ("orphans") are entries of their own; only indented
  lines and stack frames are attached to them. The same holds after a start line without a
  timestamp: without one there is no telling whether an unindented line still belongs to it.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Iterator

from .formats import UNKNOWN, Format

MAX_ENTRY_LINES = 400           # lines kept per entry; more are counted but not stored
MULTILINE_MESSAGE_MAX = 3       # "blocks": lines directly above a stack trace that count as its message
LEVEL_RULE_FRAMES = 12          # stack lines a level rule looks at

Numbered = Iterable[tuple[int, str]]

_FRAME = re.compile(r"""
      \s+at\s+\S                                    # C#, Java, JavaScript
    | \s*\#\d+\s                                    # PHP, native
    | \s+File\s".*",\sline\s\d+                     # Python
    | \s*Caused\sby:
    | \s*Suppressed:
    | \s*\.\.\.\s\d+\s(?:more|common\sframes)
    | \s*---\sEnd\sof\s
    | 0x[0-9a-fA-F]{8,}\s\(                         # Unity native frame
    | \s*PHP\s+\d+\.\s                              # xdebug
    | (?:PHP\s)?Stack\strace:\s*$
    | Traceback\s\(most\srecent\scall\slast\):
    | \s+thrown\sin\s
""", re.X)
_TRACEBACK = re.compile(r"\s*Traceback \(most recent call last\):")
# A logcat line that continues a Java stack trace (the message part after the line prefix).
_MERGED = re.compile(r"\s*(?:at\s+\S+\(|Caused by:|Suppressed:|\.\.\. \d+ more)")

# Unindented managed frames as Unity prints them: `Game.Player:Update () (at Assets/Player.cs:12)`.
_GENERIC_ARGS = re.compile(r"<[^<>()]*>")
_FRAME_HEAD = re.compile(r"[A-Za-z_][\w`+/$|\[\]]*(?:[.:][\w`+/$|\[\].:]*)+")
_FRAME_TAIL = re.compile(r">:\d+$")


def is_frame(line: str) -> bool:
    """Strict: lines that are stack-trace lines in any of the supported languages."""
    return _FRAME.match(line) is not None


def is_frame_loose(line: str) -> bool:
    """Also accepts unindented `Type.Method (args)` lines. Only used for logs without a line prefix."""
    if _FRAME.match(line):
        return True
    if line[:1] in " \t":
        return False
    paren = line.find("(")
    if paren <= 0:
        return False
    stripped = line.rstrip()
    if not (stripped.endswith(")") or " [0x" in stripped or _FRAME_TAIL.search(stripped)):
        return False
    head = line[:paren].rstrip()
    if " " in head:
        previous = None
        while previous != head:
            previous, head = head, _GENERIC_ARGS.sub("", head)
        if " " in head:
            return False
    else:
        head = head.replace("<", "").replace(">", "")
    return _FRAME_HEAD.fullmatch(head) is not None


class Entry:
    """One log entry. `lines` are the raw lines for display, contiguous from `start` (blank lines
    inside are kept so that line numbers can be computed)."""

    __slots__ = ("index", "start", "end", "lines", "stack_at", "blanks", "matched", "time", "level_raw",
                 "tag", "status", "message", "level", "wait", "traceback", "closed")

    def __init__(self, no: int, raw: str):
        self.index = 0
        self.start = self.end = no
        self.lines = [raw]
        self.stack_at: int | None = None     # index of the first stack line
        self.blanks = 0                      # blank lines seen that belong inside only if more follows
        self.matched = False                 # began with a start pattern of the format
        self.time: str | None = None
        self.level_raw: str | None = None
        self.tag: str | None = None
        self.status: str | None = None
        self.message: str | None = None
        self.level = UNKNOWN
        self.wait = False
        self.traceback = False               # Python traceback: the newest call and the error come last
        self.closed = False

    @property
    def has_stack(self) -> bool:
        return self.stack_at is not None

    @property
    def n_msg(self) -> int:
        return len(self.lines) if self.stack_at is None else self.stack_at

    def add(self, no: int, raw: str, frame: bool = False) -> None:
        room = MAX_ENTRY_LINES - len(self.lines)
        if self.blanks:
            self.lines.extend([""] * min(self.blanks, max(room, 0)))
            room -= self.blanks
            self.blanks = 0
        if frame and self.stack_at is None:
            self.stack_at = len(self.lines)
            self.traceback = _TRACEBACK.match(raw) is not None
        if room > 0:
            self.lines.append(raw)
        self.end = no

    def absorb(self, other: "Entry") -> None:
        """Append an entry that follows directly."""
        if self.stack_at is None and other.stack_at is not None:
            self.stack_at = len(self.lines) + other.stack_at
        self.lines.extend(other.lines[:max(0, MAX_ENTRY_LINES - len(self.lines))])
        self.end = other.end

    def text(self) -> str:
        return "\n".join(self.lines)


def _fields(entry: Entry, groups: dict | None, pre: dict | None) -> None:
    for source in (pre, groups):
        if not source:
            continue
        entry.time = source.get("time") or entry.time
        entry.level_raw = source.get("level") or entry.level_raw
        entry.tag = source.get("tag") or entry.tag
        entry.status = source.get("status") or entry.status
        if source.get("message") is not None:
            entry.message = source["message"]


def _unwrap(fmt: Format, raw: str) -> tuple[str, dict | None]:
    if fmt.prefix is not None:
        hit = fmt.prefix.match(raw)
        if hit:
            return raw[hit.end():], hit.groupdict()
    return raw, None


def _match_start(fmt: Format, line: str) -> re.Match[str] | None:
    for pattern in fmt.start:
        hit = pattern.match(line)
        if hit:
            return hit
    return None


def _orphan(no: int, raw: str, line: str, pre: dict | None) -> Entry:
    entry = Entry(no, raw)
    _fields(entry, None, pre)
    if _TRACEBACK.match(line):
        entry.stack_at, entry.traceback = 1, True
    return entry


def _split_start(lines: Numbered, fmt: Format) -> Iterator[Entry]:
    """Rules "until-start", "indent" and "none"."""
    rule = fmt.continuation
    cur: Entry | None = None
    for no, raw in lines:
        line, pre = _unwrap(fmt, raw)
        if not line or line.isspace():
            if cur is not None:
                if rule == "until-start" and cur.matched and cur.time is not None:
                    cur.blanks += 1
                else:
                    yield cur
                    cur = None
            continue
        forced = cur is not None and any(p.search(line) for p in fmt.cont)
        hit = None if forced else _match_start(fmt, line)
        if hit is not None:
            groups = hit.groupdict()
            if (fmt.merge_frames and cur is not None and cur.matched and groups.get("tag") == cur.tag
                    and groups.get("level") == cur.level_raw and _MERGED.match(groups.get("message") or "")):
                cur.add(no, "\t" + groups["message"].strip(), frame=True)
                continue
            if cur is not None:
                yield cur
            cur = Entry(no, raw)
            cur.matched = True
            _fields(cur, groups, pre)
        elif cur is None:
            cur = _orphan(no, raw, line, pre)
        elif forced:
            cur.add(no, raw, frame=True)
        elif rule == "none":
            yield cur
            cur = _orphan(no, raw, line, pre)
        elif rule == "until-start" and cur.matched and cur.time is not None:
            cur.add(no, raw, frame=cur.stack_at is None and is_frame(line))
        elif not cur.closed and (line[0] in " \t" or is_frame(line)):
            cur.add(no, raw, frame=is_frame(line))
        elif not cur.closed and cur.traceback:
            cur.add(no, raw)                # the closing "ValueError: ..." line of a Python traceback
            cur.closed = True
        else:
            yield cur
            cur = _orphan(no, raw, line, pre)
    if cur is not None:
        yield cur


def _split_blocks(lines: Numbered, fmt: Format) -> Iterator[Entry]:
    """Rule "blocks": message line(s), stack frames, then a blank line or the trailer."""
    trailer = fmt.trailer
    cur: Entry | None = None
    for no, raw in lines:
        line, pre = _unwrap(fmt, raw)
        if not line or line.isspace():
            if cur is not None:
                cur.wait = True             # a trailer may still follow after the blank line
                cur.blanks += 1
            continue
        if cur is not None and trailer is not None and trailer.match(line):
            cur.add(no, raw)
            yield cur
            cur = None
            continue
        if cur is not None and cur.wait:
            yield cur
            cur = None
        if cur is not None:
            if is_frame_loose(line):
                cur.add(no, raw, frame=True)
                continue
            if not cur.has_stack and line[0] in " \t":
                cur.add(no, raw)            # indented continuation of the message
                continue
            yield cur
        cur = Entry(no, raw)                # the first line is always the message, whatever it looks like
        hit = _match_start(fmt, line)
        _fields(cur, hit.groupdict() if hit else None, pre)
        cur.matched = hit is not None
    if cur is not None:
        yield cur


def _merge_multiline(entries: Iterator[Entry]) -> Iterator[Entry]:
    """A block of up to `MULTILINE_MESSAGE_MAX` one-line entries that starts after a gap and is
    directly followed by an entry with a stack trace is one multi-line message, for example
    "ArgumentNullException: ..." / "Parameter name: x" / frames."""
    held: list[Entry] = []
    prev_end = -1
    for entry in entries:
        adjacent = bool(held) and entry.start == held[-1].end + 1
        if held and adjacent and entry.has_stack:
            first = held[0]
            for other in held[1:] + [entry]:
                first.absorb(other)
            held = []
            prev_end = first.end
            yield first
            continue
        if held and not (adjacent and len(held) < MULTILINE_MESSAGE_MAX and not entry.has_stack):
            yield from held
            prev_end = held[-1].end
            held = []
        if entry.has_stack or len(entry.lines) > 1:
            prev_end = entry.end
            yield entry
        elif held or entry.start > prev_end + 1:
            held.append(entry)
        else:
            prev_end = entry.end
            yield entry
    yield from held


def _pick(obj: dict, keys: tuple[str, ...]):
    """Value and top-level key of the first key that is present. "a.b" looks one level down."""
    for key in keys:
        if key in obj:
            return obj[key], key
        outer, _, inner = key.partition(".")
        if inner and isinstance(obj.get(outer), dict) and inner in obj[outer]:
            return obj[outer][inner], None
    return None, None


def _split_json(lines: Numbered, fmt: Format) -> Iterator[Entry]:
    """One JSON object per line. Lines that are not an object are entries without fields."""
    keys = fmt.json_keys
    for no, raw in lines:
        line, pre = _unwrap(fmt, raw)
        text = line.strip()
        if not text:
            continue
        entry = Entry(no, raw)
        _fields(entry, None, pre)
        obj = None
        if text[0] == "{":
            try:
                obj = json.loads(text)
            except ValueError:
                obj = None
        if isinstance(obj, dict):
            entry.matched = True
            used = set()
            values = {}
            for fld in ("time", "level", "tag", "message", "stack"):
                values[fld], key = _pick(obj, keys[fld])
                used.add(key)
            if values["time"] is not None:
                entry.time = str(values["time"])
            if isinstance(values["level"], str):
                entry.level_raw = values["level"]
            if isinstance(values["tag"], str):
                entry.tag = values["tag"]
            if values["message"] is not None:
                entry.message = str(values["message"])
                rest = {k: v for k, v in obj.items() if k not in used}
                shown = [str(values[f]) for f in ("time", "level", "tag") if values[f] is not None]
                shown.append(entry.message)
                if rest:
                    shown.append(json.dumps(rest, ensure_ascii=False, separators=(",", ":")))
                entry.lines[0] = " ".join(shown)
            stack = values["stack"]
            if isinstance(stack, list):
                stack = "\n".join(str(part) for part in stack)
            if isinstance(stack, str) and stack.strip() and values["message"] is not None:
                stack_lines = stack.splitlines()[:MAX_ENTRY_LINES - 1]
                entry.stack_at = 1
                entry.traceback = _TRACEBACK.match(stack_lines[0]) is not None
                entry.lines.extend(stack_lines)
        yield entry


def level_of(fmt: Format, entry: Entry) -> str:
    """The level the format gives evidence for, otherwise `unknown`."""
    if entry.level_raw:
        level = fmt.level_for(entry.level_raw)
        if level:
            return level
    for rule in fmt.level_rules:
        if rule.needs_stack and not entry.has_stack:
            continue
        if rule.where == "stack":
            at = entry.n_msg
            hit = any(rule.pattern.search(line) for line in entry.lines[at:at + LEVEL_RULE_FRAMES])
        elif rule.where == "text":
            hit = any(rule.pattern.search(line) for line in entry.lines)
        elif rule.where == "message":
            hit = rule.pattern.search(entry.lines[0] if entry.message is None else entry.message) is not None
        else:
            value = entry.status if rule.where == "status" else entry.tag
            hit = value is not None and rule.pattern.search(value) is not None
        if hit:
            return rule.level
    return UNKNOWN


def read(lines: Numbered, fmt: Format) -> Iterator[Entry]:
    """Entries of the stream, numbered from 1, with their level."""
    if fmt.kind == "json":
        source = _split_json(lines, fmt)
    elif fmt.continuation == "blocks":
        source = _merge_multiline(_split_blocks(lines, fmt))
    else:
        source = _split_start(lines, fmt)
    for index, entry in enumerate(source, 1):
        entry.index = index
        entry.level = level_of(fmt, entry)
        yield entry
