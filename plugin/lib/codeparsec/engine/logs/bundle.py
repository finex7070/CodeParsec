"""Bundling of repeated entries and the order markers.

The bundler sees every entry once and keeps only what the output needs: one bundle per distinct
entry (its display lines, counts and line numbers) and a sequence of items in file order: first
occurrences, marker groups for repeats, and gaps. Memory grows with the number of distinct entries,
not with the size of the file; `MAX_BUNDLES` and `MAX_LOW_BUNDLES` cap even that.
"""
from __future__ import annotations

import re

from ...core import redaction
from .entries import Entry
from .formats import UNKNOWN

FOLD_MIN_RUN = 8                # a section is folded when it would take at least this many lines of output
FOLD_KEEP_COUNT = 10            # a one-line bundle seen this often stays visible instead of being folded
MAX_BUNDLES = 200_000           # distinct entries kept; beyond that new ones are only counted
MAX_LOW_BUNDLES = 50_000        # the same for entries below warning, so that errors are never crowded out
MAX_LINE_CHARS = 400            # longer lines are cut in the output
MAX_MESSAGE_LINES = 20          # message lines of one entry shown before its stack trace
KEY_MESSAGE_LINES = 6           # message lines compared
KEY_FRAMES = 3                  # stack frames compared
MASK_CACHE = 20_000

LETTER = {"fatal": "F", "error": "E", "warning": "W", "info": "I", "debug": "D", UNKNOWN: "U"}
LOW = frozenset(("debug", "info", UNKNOWN))

# What changes from one occurrence to the next. One alternation, so a line is scanned once; the
# order decides which mask wins at a position.
_MASKS = [
    ("GUID", r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    ("ZEIT", r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b"),
    ("PFAD", r"(?:\b[A-Za-z]:[\\/]|(?<![\w.<])/(?:Users|home|var|tmp|etc|usr|opt|srv|mnt|private|Applications|data"
             r"|storage|sdcard|proc|sys|dev)/)[^\s\"'<>|*?,;)]*"),
    ("HEX", r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{12,}\b"),
    ("IP", r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"),
    ("DAUER", r"(?<![\w.])-?\d+(?:[.,]\d+)?\s?(?:ms|us|µs|ns|s|sec|secs|seconds?|min|minutes?|h)\b"),
    ("GROESSE", r"(?<![\w.])-?\d+(?:[.,]\d+)?\s?(?:bytes?|[kKmMgGtT]i?[bB]|B)\b"),
    ("N", r"(?<![A-Za-z_])-?\d+(?:\.\d+)?(?:e[+-]?\d+)?"),
]
# `--mask-paths`: relative paths and quoted names as well. Deliberately generous.
_PATH_MASKS = [
    ("NAME", r"'[^'\n]{1,200}'|\"[^\"\n]{1,200}\""),
    ("RELPFAD", r"(?<![\w<])[\w.@+-]+(?:[\\/][\w.@+ -]+)+"),
]
_PLUMBING = re.compile(
    r"^\s*(?:at )?UnityEngine\.(?:Debug|StackTraceUtility|DebugLogHandler|Logger)\b"
    r"|^\s*Traceback \(|^(?:\[[^\]]+\] )?(?:PHP )?Stack trace:")
_CAUSE = re.compile(r"\s*Caused by:")


def _compile(parts: list[tuple[str, str]]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in parts))


class Keys:
    """Turns an entry into the text that decides which bundle it belongs to."""

    def __init__(self, exact: bool = False, mask_paths: bool = False):
        self.exact = exact
        self._pattern = _compile(_MASKS[:3] + _PATH_MASKS + _MASKS[3:] if mask_paths else _MASKS)
        self._cache: dict[str, str] = {}

    @staticmethod
    def _placeholder(hit: re.Match[str]) -> str:
        return "<" + hit.lastgroup + ">"

    def mask(self, text: str) -> str:
        masked = self._cache.get(text)
        if masked is None:
            if len(self._cache) >= MASK_CACHE:
                self._cache.clear()
            masked = self._cache[text] = self._pattern.sub(self._placeholder, text)
        return masked

    def of(self, entry: Entry) -> str:
        head = entry.lines[0] if entry.message is None else entry.message
        if self.exact:
            return "\n".join([head, *entry.lines[1:]])
        n_msg = entry.n_msg
        parts = [self.mask(head)]
        if len(entry.lines) > 1:
            parts.extend(self.mask(line) for line in entry.lines[1:min(n_msg, KEY_MESSAGE_LINES)])
            if entry.stack_at is not None:
                stack = [line for line in entry.lines[n_msg:] if line.strip() and not _PLUMBING.search(line)]
                top = stack[-KEY_FRAMES:] if entry.traceback else stack[:KEY_FRAMES]
                parts.append("@" + "|".join(self.mask(line.strip()) for line in top))
        if entry.tag:
            parts.append("#" + entry.tag)
        if entry.status:
            parts.append("=" + entry.status)
        return "\n".join(parts)


class Bundle:
    __slots__ = ("id", "level", "count", "index", "start", "end", "last_line", "last_time",
                 "shown", "frame", "head", "varied", "single")

    def __init__(self, ident: str, entry: Entry, shown: list[str], frame: str | None):
        self.id = ident
        self.level = entry.level
        self.count = 1
        self.index = entry.index
        self.start, self.end = entry.start, entry.end       # lines of the first occurrence
        self.last_line = entry.start
        self.last_time = entry.time
        self.shown = shown                                  # redacted and cut display lines
        self.frame = frame                                  # first meaningful stack frame, for the overview
        self.head = entry.lines[0] if entry.message is None else entry.message
        self.varied = False                                 # occurrences differ in the masked parts
        self.single = entry.end == entry.start and len(shown) == 1


class First:
    """First occurrence of a bundle."""
    __slots__ = ("bundle", "index")

    def __init__(self, bundle: Bundle):
        self.bundle = bundle
        self.index = bundle.index


class Repeat:
    """Repeats of known bundles that follow each other directly."""
    __slots__ = ("counts", "first_line", "last_line", "index", "time")

    def __init__(self, entry: Entry):
        self.counts: dict[str, int] = {}
        self.first_line = entry.start
        self.last_line = entry.end
        self.index = entry.index
        self.time = entry.time


class Gap:
    """Entries that are counted but not shown: "fold" (a folded section) or "skip" (over the cap)."""
    __slots__ = ("kind", "count", "first_line", "last_line", "index", "sample", "unknown_only")

    def __init__(self, kind: str, count: int, first_line: int, last_line: int, index: int,
                 sample: str = "", unknown_only: bool = True):
        self.kind = kind
        self.count = count
        self.first_line = first_line
        self.last_line = last_line
        self.index = index
        self.sample = sample
        self.unknown_only = unknown_only


def cut(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    return f"{line[:MAX_LINE_CHARS]}… (+{len(line) - MAX_LINE_CHARS} chars)"


def _range(first: int, last: int) -> str:
    return f"line {first}" if first >= last else f"lines {first}–{last}"


class Bundler:
    def __init__(self, exact: bool = False, mask_paths: bool = False, max_frames: int = 12):
        self.keys = Keys(exact, mask_paths)
        self.max_frames = max_frames
        self.bundles: dict[tuple[str, str], Bundle] = {}
        self.sequence: list[First | Repeat | Gap] = []
        self.entries = 0                    # entries that reached the bundler
        self._counters: dict[str, int] = {}
        self._low = 0

    def add(self, entry: Entry) -> None:
        self.entries += 1
        key = (entry.level, self.keys.of(entry))
        bundle = self.bundles.get(key)
        last = self.sequence[-1] if self.sequence else None
        if bundle is None:
            low = entry.level in LOW
            if len(self.bundles) >= MAX_BUNDLES or (low and self._low >= MAX_LOW_BUNDLES):
                if isinstance(last, Gap) and last.kind == "skip":
                    last.count += 1
                    last.last_line = entry.end
                else:
                    self.sequence.append(Gap("skip", 1, entry.start, entry.end, entry.index))
                return
            self._low += low
            number = self._counters[entry.level] = self._counters.get(entry.level, 0) + 1
            bundle = self.bundles[key] = Bundle(f"{LETTER[entry.level]}{number}", entry, *self._display(entry))
            self.sequence.append(First(bundle))
            return
        bundle.count += 1
        bundle.last_line = entry.start
        if entry.time is not None:
            bundle.last_time = entry.time
        if not bundle.varied and (entry.lines[0] if entry.message is None else entry.message) != bundle.head:
            bundle.varied = True
        if not isinstance(last, Repeat):
            last = Repeat(entry)
            self.sequence.append(last)
        last.counts[bundle.id] = last.counts.get(bundle.id, 0) + 1
        last.last_line = entry.end
        last.time = entry.time or last.time

    def _display(self, entry: Entry) -> tuple[list[str], str | None]:
        """What the first occurrence shows: the message, at most `max_frames` stack lines, and where
        the rest is. Redacted before anything is cut, so a cut can never expose half a secret."""
        n_msg = entry.n_msg
        total = max(len(entry.lines), entry.end - entry.start + 1)
        message, stack = entry.lines[:n_msg], entry.lines[n_msg:]
        shown: list[tuple[str, bool]] = [(line, False) for line in message[:MAX_MESSAGE_LINES]]   # (text, is a note)
        if len(message) > MAX_MESSAGE_LINES:
            hidden = (total if not stack else n_msg) - MAX_MESSAGE_LINES
            last = entry.end if not stack else min(entry.start + n_msg - 1, entry.end)
            shown.append((f"… +{hidden} lines ({_range(min(entry.start + MAX_MESSAGE_LINES, last), last)})", True))
        frame = None
        if stack:
            frame = next((line.strip() for line in stack if line.strip() and not _PLUMBING.search(line)), None)
            limit = self.max_frames or len(stack)
            rest = stack[limit:]
            kept = [line for line in rest if _CAUSE.match(line)][:3]
            if entry.traceback and rest and rest[-1].strip() and rest[-1] not in kept:
                kept.append(rest[-1])                           # the error line of a Python traceback
            hidden = total - n_msg - min(limit, len(stack)) - len(kept)
            shown.extend((line, False) for line in stack[:limit])
            if hidden > 0:
                first_hidden = min(entry.start + n_msg + limit, entry.end)
                shown.append((f"… +{hidden} lines of stack trace ({_range(first_hidden, entry.end)})", True))
            shown.extend((line, False) for line in kept)
        text = "\n".join(line for line, note in shown if note or line.strip())
        lines = [cut(line) for line in redaction.redact(text)[0].split("\n")]
        if frame is not None:
            frame = redaction.redact(frame)[0][:140]
        return lines, frame
