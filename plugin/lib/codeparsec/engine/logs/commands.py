"""`codeparsec logs`: reads log files as entries, bundles repeats and filters. Several targets in one call.

Files are read as a stream. Per file only the bundles (one per distinct entry) and the order
markers are kept, so the count of a bundle can stand at its first occurrence.
"""
from __future__ import annotations

import glob
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, TextIO

from .. import metrics
from ...core import redaction
from . import detect, entries, formats, locations, render, timeparse
from .bundle import Bundler, Gap
from .formats import LEVELS, RANK, UNKNOWN, Format

USAGE = """codeparsec logs <file> [<file> ...] [--unity editor|editor-prev|player] [options]
    Reads logs as entries (message with stack trace), bundles repeats and filters.
    [E1] is the first occurrence of a bundle with its total, ↻ E1 ×412 stands for later repeats.
    Letters: F fatal, E error, W warning, I info, D debug, U level unknown (never guessed).

  Selection
    --level <level>      this level and above: debug < info < warning < error < fatal; entries without level drop out
    --only <level>       exactly this level, also "unknown"
    --match <text>       only entries containing the text (case-insensitive; repeated = any of them)
    --exclude <text>     drop entries containing the text         --regex   texts are regexes
    --context <N>        N entries before and after each hit
    --since / --until <time>   HH:MM[:SS], 2024-05-01 or 2024-05-01T10:00 (only formats with timestamps)
    --head <N> / --tail <N>    the first / last N matching entries
    --tag <tag>          only this tag (logcat, logger name)
  Bundling
    --exact              bundle only literally equal entries (default: numbers, IDs, GUIDs, IPs, times,
                         durations, sizes and absolute paths are ignored)
    --mask-paths         also ignore relative paths and quoted names
    --no-fold            do not fold long runs of single lines without level
    --max-frames <N>     stack trace lines at the first occurrence (default 12, 0 = all)
  Output
    --overview           only the 30 most frequent bundles, without order
    --budget <tokens>    for the whole call (default 6000)      --from-entry <N>   continue from entry N
    --format <name>      set the format instead of detecting it: unity, php, apache-access, apache-error,
                         nginx-access, nginx-error, logcat, python, jsonl, generic

Line numbers are those of the file, so the raw spot can be read directly.
Custom formats: TOML files in ~/.codeparsec/logformats/ or <project>/.codeparsec/logformats/ with
name, detect (patterns for detection), start (patterns with the groups time, level, tag, message),
continuation ("until-start", "indent", "blocks", "none") and the table [levels] (text = level).
Put several files in one call."""

DEFAULT_BUDGET = 6000           # tokens for the whole call, estimated as characters / 4
MIN_TARGET_CHARS = 1200         # every target gets at least this much
UNKNOWN_NOTE_SHARE = 0.2        # a level filter mentions entries without level above this share

_VALUE_FLAGS = {"--format", "--unity", "--level", "--only", "--match", "--exclude", "--context", "--since", "--until",
                "--head", "--tail", "--tag", "--budget", "--from-entry", "--max-frames"}
_BOOL_FLAGS = {"--exact", "--mask-paths", "--regex", "--no-fold", "--overview"}
_REPEATABLE = {"--match", "--exclude", "--unity"}
_NOT_CARRIED = {"--from-entry", "--unity"}      # not repeated in the continuation hint
_LEVEL_WORDS = {**{name: name for name in LEVELS}, "warn": "warning", "err": "error",
                UNKNOWN: UNKNOWN, "unbekannt": UNKNOWN}

Matcher = Callable[[str], bool]


@dataclass
class Options:
    format: str | None = None
    level: int | None = None                    # minimum rank
    only: str | None = None
    match: list[Matcher] = field(default_factory=list)
    exclude: list[Matcher] = field(default_factory=list)
    context: int = 0
    since: timeparse.Moment | None = None
    until: timeparse.Moment | None = None
    head: int = 0
    tail: int = 0
    tag: str | None = None
    from_entry: int = 1
    max_frames: int = 12
    exact: bool = False
    mask_paths: bool = False
    fold: bool = True
    overview: bool = False

    @property
    def folds(self) -> bool:
        """Folding hides lines without level; not when a filter asks for exactly those."""
        asks = (self.match or self.only or self.tag or self.head or self.tail or self.context
                or (self.level is not None and self.level <= RANK["info"]))
        return self.fold and not asks


@dataclass
class Target:
    label: str                                  # as the user wrote it, for headers and hints
    path: Path | None
    error: str | None = None


@dataclass
class Outcome:
    block: str
    raw_chars: int = 0
    entries: int = 0
    bundles: int = 0
    failed: bool = False


def _split(args: list[str]) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Targets, flags with their values, and the filter flags to repeat in a continuation hint."""
    targets: list[str] = []
    flags: dict[str, list[str]] = {}
    carried: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _VALUE_FLAGS:
            if i + 1 >= len(args):
                raise ValueError(f"Missing value after {arg}.")
            if arg in flags and arg not in _REPEATABLE:
                raise ValueError(f"{arg} given more than once.")
            flags.setdefault(arg, []).append(args[i + 1])
            if arg not in _NOT_CARRIED:
                carried += [arg, _quote(args[i + 1])]
            i += 2
        elif arg in _BOOL_FLAGS:
            flags[arg] = []
            carried.append(arg)
            i += 1
        elif arg.startswith("--"):
            raise ValueError(f"Unknown option {arg}.\n\n{USAGE}")
        else:
            targets.append(arg)
            i += 1
    return targets, flags, carried


def _quote(value: str) -> str:
    return value if re.fullmatch(r"[\w.,:/\\@%+=~-]+", value) else '"' + value.replace('"', '\\"') + '"'


def _number(flags: dict, name: str, default: int, minimum: int) -> int:
    if name not in flags:
        return default
    try:
        value = int(flags[name][0])
    except ValueError:
        raise ValueError(f"{name} needs a number.")
    if value < minimum:
        raise ValueError(f"{name} needs a number of at least {minimum}.")
    return value


def _level_word(flags: dict, name: str, allow_unknown: bool) -> str | None:
    if name not in flags:
        return None
    level = _LEVEL_WORDS.get(flags[name][0].lower())
    if level is None or (level == UNKNOWN and not allow_unknown):
        extra = ", unknown" if allow_unknown else " (entries without level: --only unknown)"
        raise ValueError(f"{name} needs a level: {', '.join(LEVELS)}{extra}.")
    return level


def _matchers(flags: dict, name: str, regex: bool) -> list[Matcher]:
    out: list[Matcher] = []
    for text in flags.get(name, []):
        if regex:
            try:
                out.append(re.compile(text, re.I).search)       # type: ignore[arg-type]
            except re.error as exc:
                raise ValueError(f"{name}: invalid regex ({exc}).")
        else:
            needle = text.lower()
            out.append(lambda haystack, needle=needle: needle in haystack.lower())
    return out


def _moment(flags: dict, name: str, upper: bool) -> timeparse.Moment | None:
    if name not in flags:
        return None
    moment = timeparse.parse_bound(flags[name][0], upper)
    if moment is None:
        raise ValueError(f"{name} needs a time: HH:MM[:SS], 2024-05-01 or 2024-05-01T10:00[:SS].")
    return moment


def _options(flags: dict[str, list[str]]) -> Options:
    level = _level_word(flags, "--level", allow_unknown=False)
    regex = "--regex" in flags
    return Options(
        format=flags["--format"][0] if "--format" in flags else None,
        level=RANK[level] if level else None,
        only=_level_word(flags, "--only", allow_unknown=True),
        match=_matchers(flags, "--match", regex), exclude=_matchers(flags, "--exclude", regex),
        context=_number(flags, "--context", 0, 0),
        since=_moment(flags, "--since", upper=False), until=_moment(flags, "--until", upper=True),
        head=_number(flags, "--head", 0, 1), tail=_number(flags, "--tail", 0, 1),
        tag=flags["--tag"][0].lower() if "--tag" in flags else None,
        from_entry=_number(flags, "--from-entry", 1, 1), max_frames=_number(flags, "--max-frames", 12, 0),
        exact="--exact" in flags, mask_paths="--mask-paths" in flags,
        fold="--no-fold" not in flags, overview="--overview" in flags)


def _targets(names: list[str], unity: list[str], cwd: str) -> list[Target]:
    out: list[Target] = []
    for name in names:
        path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
        if glob.has_magic(name) and not path.exists():      # the Windows shell does not expand patterns itself
            hits = sorted(p for p in glob.glob(str(path)) if Path(p).is_file())
            for hit in hits:
                relative = Path(hit).is_relative_to(cwd) and not Path(name).is_absolute()
                out.append(Target(Path(hit).relative_to(cwd).as_posix() if relative else hit, Path(hit)))
            if not hits:
                out.append(Target(name, None, "No file matches this pattern."))
            continue
        out.append(Target(name, path))
    for kind in unity:
        if kind not in locations.KINDS:
            raise ValueError(f"--unity needs one of: {', '.join(locations.KINDS)}.")
        try:
            out.append(Target(f"--unity {kind}", locations.unity_log(kind)))
        except locations.NotFound as exc:
            out.append(Target(f"--unity {kind}", None, str(exc)))
    return out


class _Tally:
    """Lines and characters read so far."""
    __slots__ = ("lines", "chars")

    def __init__(self) -> None:
        self.lines = 0
        self.chars = 0


def _numbered(fh: TextIO, tally: _Tally) -> Iterator[tuple[int, str]]:
    for line in fh:
        tally.lines += 1
        tally.chars += len(line)
        yield tally.lines, line.rstrip("\r\n")


class _Filter:
    """Decides entry by entry what reaches the bundler."""

    def __init__(self, opts: Options):
        self.opts = opts
        self.timed = opts.since is not None or opts.until is not None
        self.moment: timeparse.Moment | None = None     # time of the last entry that had one
        self.searches = bool(opts.match or opts.exclude)

    def passes(self, entry: entries.Entry) -> bool:
        opts = self.opts
        if self.timed:
            if entry.time is not None:
                self.moment = timeparse.parse(entry.time) or self.moment
            if self.moment is None:
                return False                # entries inherit the time of the one before; none yet
            if opts.since is not None and timeparse.compare(self.moment, opts.since) < 0:
                return False
            if opts.until is not None and timeparse.compare(self.moment, opts.until) > 0:
                return False
        if opts.level is not None and (entry.level == UNKNOWN or RANK[entry.level] < opts.level):
            return False
        if opts.only is not None and entry.level != opts.only:
            return False
        if opts.tag is not None and (entry.tag or "").lower() != opts.tag:
            return False
        if self.searches:
            text = entry.text()
            if opts.match and not any(matcher(text) for matcher in opts.match):
                return False
            if any(matcher(text) for matcher in opts.exclude):
                return False
        return True


def _read(path: Path, fmt: Format, opts: Options) -> tuple[Bundler, _Tally, dict[str, int], int]:
    """Stream the file through splitter, filter and bundler. Returns the bundler, what was read,
    the levels of all entries of the file and how many entries carried a timestamp."""
    bundler = Bundler(opts.exact, opts.mask_paths, opts.max_frames)
    tally = _Tally()
    levels: dict[str, int] = {}
    timed = 0
    flt = _Filter(opts)
    before: deque[entries.Entry] = deque(maxlen=opts.context or None)
    last: deque[entries.Entry] | None = deque(maxlen=opts.tail) if opts.tail else None
    after = 0
    taken = 0

    def take(entry: entries.Entry) -> None:
        nonlocal taken
        if opts.head and taken >= opts.head:
            return
        taken += 1
        if last is not None:
            last.append(entry)
        else:
            bundler.add(entry)

    with detect.open_text(path) as fh:
        for entry in entries.read(_numbered(fh, tally), fmt):
            levels[entry.level] = levels.get(entry.level, 0) + 1
            if entry.time is not None:
                timed += 1
            if entry.index < opts.from_entry:
                continue
            if flt.passes(entry):
                while before:
                    take(before.popleft())
                take(entry)
                after = opts.context
            elif after > 0:
                take(entry)
                after -= 1
            elif opts.context:
                before.append(entry)
    for entry in last or ():
        bundler.add(entry)
    return bundler, tally, levels, timed


def _process(target: Target, known: list[Format], opts: Options, limit: int, carried: list[str]) -> Outcome:
    label = target.label
    if target.path is None:
        return Outcome(f"== {label}\n{target.error}", failed=True)
    path = target.path
    try:
        if path.is_dir():
            return Outcome(f"== {label}\nThis is a folder. Give log files one by one or as a pattern, e.g. {label}/*.log", failed=True)
        if opts.format is not None:
            fmt = next(f for f in known if f.name == opts.format)
        else:
            fmt = detect.detect_format(detect.sample(path), str(path), known)
        bundler, tally, levels, timed = _read(path, fmt, opts)
    except OSError as exc:
        return Outcome(f"== {label}\nUnreadable: {exc.strerror or exc}", failed=True)

    total = sum(levels.values())
    lines = [f"== {label} ({tally.lines} lines, {tally.chars} chars, format {fmt.name})"]
    if (opts.since is not None or opts.until is not None) and not timed:
        lines.append("This log has no recognizable timestamps; --since and --until find nothing here.")
    folded_lines = folded_sections = 0
    if not bundler.bundles and not bundler.sequence:
        lines.append("(no matching entries)")
    elif opts.overview:
        lines += render.overview(bundler, limit)
    else:
        items, hidden = render.fold(bundler) if opts.folds else (bundler.sequence, set())
        for item in items:
            if isinstance(item, Gap) and item.kind == "fold":
                folded_lines += item.count
                folded_sections += 1
        body, resume = render.sequence(items, limit, hidden)
        lines += body
        if resume is not None:
            again = label if label.startswith("--unity ") else _quote(label)
            lines.append(f"… cut. Continue: codeparsec logs {' '.join([again, *carried])} --from-entry {resume}"
                         "  (or narrow with --level, --match, --overview)")
        lines.append(render.sum_line(bundler))
    if total:
        lines.append(f"File: {render.counted(total, 'entry', 'entries')}; {render.level_counts(levels)}")
    if folded_sections:
        lines.append(f"Folded: {folded_lines} lines in {render.counted(folded_sections, 'section', 'sections')}; show with --no-fold or --match <text>.")
    unknown = levels.get(UNKNOWN, 0)
    by_level = opts.level is not None or (opts.only is not None and opts.only != UNKNOWN)
    if by_level and total and unknown > UNKNOWN_NOTE_SHARE * total:
        lines.append(f"Note: {unknown} of {total} entries have no recognizable level and are missing here. "
                     "Get them: --match <text> | --only unknown | no level filter.")
    block = redaction.redact("\n".join(lines))[0]
    return Outcome(block, tally.chars, total, len(bundler.bundles))


def run(args: list[str], cwd: str) -> tuple[int, str]:
    try:
        names, flags, carried = _split(args)
        opts = _options(flags)
        targets = _targets(names, flags.get("--unity", []), cwd)
        if not targets:
            return 2, USAGE
        known, warnings = formats.load(formats.user_dirs(cwd))
        if opts.format is not None and all(f.name != opts.format for f in known):
            raise ValueError(f"Unknown format {opts.format}. Known: {', '.join(f.name for f in known)}.")
        budget_chars = _number(flags, "--budget", DEFAULT_BUDGET, 1) * 4
    except ValueError as exc:
        return 2, str(exc)
    per_target = max(MIN_TARGET_CHARS, budget_chars // len(targets))
    outcomes = [_process(target, known, opts, per_target, carried) for target in targets]
    failed = sum(1 for outcome in outcomes if outcome.failed)
    text = "\n\n".join([*warnings, *(outcome.block for outcome in outcomes)])
    metrics.record("logs", files=len(targets), failed=failed, raw_chars=sum(o.raw_chars for o in outcomes),
                   out_chars=len(text), entries=sum(o.entries for o in outcomes), bundles=sum(o.bundles for o in outcomes))
    return (1 if failed == len(targets) else 0), text
