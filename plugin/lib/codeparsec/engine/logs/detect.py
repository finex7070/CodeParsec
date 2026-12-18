"""Opening log files as text and recognising their format from the first lines."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TextIO

from . import formats
from .entries import _pick, is_frame
from .formats import Format

SAMPLE_LINES = 200              # non-blank lines looked at for detection
SAMPLE_LINE_CHARS = 4096
GUARD_LINES = 60                # lines `looks_like_log` reads
GUARD_MIN_LINES = 5
GUARD_SHARE = 0.6

_LOG_NAME = re.compile(r"\.log(?:$|[.\-_])|logcat", re.I)
# Source code, configuration, documents and data: never a log, whatever the content looks like.
_NOT_LOG = frozenset("""
    .cs .py .php .js .jsx .ts .tsx .java .kt .c .cc .cpp .h .hpp .go .rs .rb .swift .m .lua .sh .ps1 .bat .cmd
    .json .yaml .yml .toml .xml .html .htm .css .scss .md .rst .ini .cfg .conf .csv .tsv .sql .svg .lock
    .unity .prefab .asset .meta .mat .shader .hlsl .cginc .uss .uxml .asmdef .csproj .sln .slnx .props .targets
""".split())

_builtin: list[Format] | None = None


class NotText(OSError):
    """The file is binary."""


def open_text(path: Path) -> TextIO:
    """Open for streaming. UTF-8 (with or without BOM) or UTF-16 with BOM; undecodable bytes are replaced."""
    with open(path, "rb") as fh:
        head = fh.read(4096)
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encoding = "utf-16"
    elif b"\x00" in head:
        raise NotText("binary file, not text")
    else:
        encoding = "utf-8-sig"
    return open(path, "r", encoding=encoding, errors="replace")


def sample(path: Path, count: int = SAMPLE_LINES) -> list[str]:
    """The first non-blank lines, each cut to a sane length."""
    lines: list[str] = []
    with open_text(path) as fh:
        for _ in range(count * 4):
            line = fh.readline(SAMPLE_LINE_CHARS)
            if not line:
                break
            if line.strip():
                lines.append(line.rstrip("\r\n"))
                if len(lines) >= count:
                    break
    return lines


def _candidates(lines: list[str]) -> list[str]:
    """Lines that could begin an entry: not indented and not a stack frame."""
    return [line for line in lines if line[0] not in " \t" and not is_frame(line)]


def _json_share(fmt: Format, lines: list[str]) -> float:
    hits = 0
    for line in lines:
        text = line.strip()
        if not (text.startswith("{") and text.endswith("}")):
            continue
        try:
            obj = json.loads(text)
        except ValueError:
            continue
        if not isinstance(obj, dict) or _pick(obj, fmt.json_keys["message"])[0] is None:
            continue
        if _pick(obj, fmt.json_keys["level"])[0] is not None or _pick(obj, fmt.json_keys["time"])[0] is not None:
            hits += 1
    return hits / len(lines) if lines else 0.0


def _share(fmt: Format, lines: list[str], candidates: list[str]) -> float:
    if fmt.kind == "json":
        return _json_share(fmt, lines)
    if fmt.prefix is not None:
        lines = [fmt.prefix.sub("", line, count=1) for line in lines]
        candidates = _candidates([line for line in lines if line.strip()])
    if any(pattern.search(line) for pattern in fmt.detect_any for line in lines):
        return 1.0
    if not fmt.detect or not candidates:
        return 0.0
    return sum(1 for line in candidates if any(p.search(line) for p in fmt.detect)) / len(candidates)


def detect_format(lines: list[str], path: str, known: list[Format]) -> Format:
    """The format whose detection patterns fit the sample best; `generic` when none does. Formats
    earlier in `known` win ties, a matching file name wins over that."""
    candidates = _candidates(lines)
    best: Format | None = None
    best_score = 0.0
    for fmt in known:
        share = _share(fmt, lines, candidates)
        if share < fmt.detect_share:
            continue
        score = share + (0.01 if fmt.name_matches(path) else 0.0)
        if score > best_score:
            best, best_score = fmt, score
    if best is not None:
        return best
    return next(fmt for fmt in known if fmt.name == formats.GENERIC)


def looks_like_log(path) -> bool:
    """Cheap check for the read guard: the name and the first lines. Uses the built-in formats only."""
    global _builtin
    path = Path(path)
    if path.suffix.lower() in _NOT_LOG:
        return False
    try:
        lines = sample(path, GUARD_LINES)
    except OSError:
        return False
    if not lines:
        return False
    if _LOG_NAME.search(path.name):
        return True
    if _builtin is None:
        _builtin = formats.builtin()
    fmt = detect_format(lines, str(path), _builtin)
    if fmt.name != formats.GENERIC:
        return True
    candidates = _candidates(lines)
    if len(candidates) < GUARD_MIN_LINES:
        return False
    hits = sum(1 for line in candidates if any(p.match(line) for p in fmt.start))
    return hits / len(candidates) >= GUARD_SHARE
