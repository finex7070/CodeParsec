"""Unified and combined git diff text as a short summary.

First an overview per file, then the changes of source files with trimmed context. Lock files,
`.meta` files, Unity assets, Git LFS pointers, binary files and generated or minified files are
counted per group and not shown. "Generated" is decided by name and path only, never by line
length: prose and translation files have long lines too, and such a rule hid real changes in the
prototype.

What is left out is always named in the output: a group line, a note on a collapsed hunk, a marker
on a cut line, or the list of files that did not fit the budget.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from ...core import redaction

MAX_LINE = 400                  # longer diff lines are cut, with a note of how much is missing
DEFAULT_HINT = "codeparsec diff …"

SOURCE = "source"
# Groups that are counted but not shown: key, singular, plural.
GROUPS: list[tuple[str, str, str]] = [
    ("lock", "lock file", "lock files"),
    ("meta", ".meta file", ".meta files"),
    ("unity", "Unity asset", "Unity assets"),
    ("lfs", "LFS pointer", "LFS pointers"),
    ("binary", "binary file", "binary files"),
    ("generated", "generated/minified file", "generated/minified files"),
]
_GROUP_NAMES = {key: (one, many) for key, one, many in GROUPS}

_LOCK_NAMES = {"package-lock.json", "packages-lock.json", "npm-shrinkwrap.json", "composer.lock", "yarn.lock",
               "pnpm-lock.yaml", "cargo.lock", "poetry.lock", "uv.lock", "gemfile.lock", "pipfile.lock",
               "packages.lock.json", "bun.lockb", "bun.lock", "go.sum", "flake.lock", "pdm.lock", "mix.lock",
               "podfile.lock", "pubspec.lock"}
_UNITY_EXT = {".unity", ".prefab", ".asset", ".mat", ".anim", ".controller", ".overridecontroller", ".physicmaterial",
              ".physicsmaterial2d", ".playable", ".mask", ".flare", ".guiskin", ".fontsettings", ".lighting",
              ".rendertexture", ".mixer", ".shadervariants", ".spriteatlas", ".spriteatlasv2", ".terrainlayer",
              ".brush", ".preset", ".signal", ".scenetemplate", ".cubemap", ".giparams"}
_GENERATED_NAME = re.compile(
    r"(?i)(?:\.min\.(?:js|mjs|css)|\.g\.cs|\.g\.i\.cs|\.designer\.(?:cs|vb)|\.generated\.[^./]+|\.(?:js|mjs|css)\.map"
    r"|\.pb\.go|_pb2(?:_grpc)?\.pyi?)$")
_GENERATED_DIRS = {"dist", "build", "node_modules", "obj", "bin", "__pycache__", ".next", "bower_components"}
# In these files whitespace carries meaning, so a whitespace-only change is never collapsed.
_WS_SIGNIFICANT_EXT = {".py", ".pyi", ".pyx", ".yml", ".yaml", ".mk", ".haml", ".pug", ".jade", ".sass", ".styl",
                       ".coffee", ".nim", ".fs", ".fsx", ".hs", ".md", ".rst", ".slim", ".gd"}
_WS_SIGNIFICANT_NAMES = {"makefile", "gnumakefile"}

_LFS_VERSION = "version https://git-lfs.github.com/spec/v1"
_DIFF_LINE = re.compile(r"^diff --(git|cc|combined) (.*)$")
_HUNK_LINE = re.compile(r"^(@@+) ((?:-\d+(?:,\d+)? )+)\+(\d+)(?:,(\d+))? \1(.*)$")
_COMMIT_LINE = re.compile(r"^commit ([0-9a-f]{7,64})(?: \(.*\))?$")
_QUOTED_PAIR = re.compile(r'^("(?:[^"\\]|\\.)*"|\S+) ("(?:[^"\\]|\\.)*"|.+)$')
_WS = re.compile(r"\s+")
_ESCAPES = {"n": b"\n", "t": b"\t", "r": b"\r", "a": b"\a", "b": b"\b", "f": b"\f", "v": b"\v", '"': b'"', "\\": b"\\"}


# ---------------------------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------------------------

@dataclass
class Hunk:
    old_starts: list[int]           # one per parent; a combined diff has several
    old_counts: list[int]
    new_start: int
    new_count: int
    func: str                       # what git prints after the closing @@
    lines: list[str] = field(default_factory=list)      # body lines including their prefix columns


@dataclass
class FileDiff:
    old: str | None = None
    new: str | None = None
    status: str = "M"               # M modified, A new, D deleted, R renamed, C copied
    similarity: str | None = None
    old_mode: str | None = None
    new_mode: str | None = None
    binary: bool = False
    parents: int = 1                # number of prefix columns; more than one in a combined diff
    hunks: list[Hunk] = field(default_factory=list)
    added: int = 0
    removed: int = 0

    @property
    def path(self) -> str:
        return self.new or self.old or "?"

    @property
    def combined(self) -> bool:
        return self.parents > 1

    @property
    def category(self) -> str:
        return categorize(self)


@dataclass
class Section:
    """One diff: the whole text, or one commit of `git show` / `git log -p` output."""
    commit: str | None = None
    head: list[str] = field(default_factory=list)       # lines before the first file (commit header, message)
    files: list[FileDiff] = field(default_factory=list)
    raw_chars: int = 0


def _unquote(path: str) -> str:
    """Undo git's C-style quoting of unusual path names."""
    if len(path) < 2 or path[0] != '"' or path[-1] != '"':
        return path
    raw = path[1:-1]
    out = bytearray()
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt in "01234567":
                digits = re.match(r"[0-7]{1,3}", raw[i + 1:i + 4]).group(0)
                out.append(int(digits, 8) & 0xFF)
                i += 1 + len(digits)
                continue
            out += _ESCAPES.get(nxt, nxt.encode("utf-8"))
            i += 2
            continue
        out += ch.encode("utf-8")
        i += 1
    return out.decode("utf-8", "replace")


def _strip_side(path: str) -> str:
    return path[2:] if path[:2] in ("a/", "b/") else path


def _header_path(text: str) -> str | None:
    """Path of a `--- ` or `+++ ` line; None for /dev/null."""
    text = text.split("\t", 1)[0].rstrip()
    if text == "/dev/null":
        return None
    return _strip_side(_unquote(text))


def _names_from_git_line(rest: str) -> tuple[str | None, str | None]:
    """Both paths of a `diff --git a/x b/y` line. Ambiguous with spaces, so later header lines win."""
    if rest.startswith("a/"):
        half = (len(rest) - 1) // 2
        if len(rest) % 2 == 1 and rest[half] == " " and rest[half + 1:half + 3] == "b/" and rest[2:half] == rest[half + 3:]:
            return rest[2:half], rest[2:half]
        cut = rest.find(" b/")
        if cut > 0:
            return rest[2:cut], rest[cut + 3:]
    m = _QUOTED_PAIR.match(rest)
    if m:
        return _strip_side(_unquote(m.group(1))), _strip_side(_unquote(m.group(2)))
    return None, None


def _file_header(f: FileDiff, line: str) -> None:
    if line.startswith("new file mode "):
        f.status, f.new_mode = "A", line[14:].strip()
    elif line.startswith("deleted file mode "):
        f.status, f.old_mode = "D", line[18:].strip()
    elif line.startswith("old mode "):
        f.old_mode = line[9:].strip()
    elif line.startswith("new mode "):
        f.new_mode = line[9:].strip()
    elif line.startswith("rename from "):
        f.old, f.status = _unquote(line[12:]), "R"
    elif line.startswith("rename to "):
        f.new = _unquote(line[10:])
    elif line.startswith("copy from "):
        f.old, f.status = _unquote(line[10:]), "C"
    elif line.startswith("copy to "):
        f.new = _unquote(line[8:])
    elif line.startswith("similarity index "):
        f.similarity = line[17:].strip()
    elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
        f.binary = True
    elif line.startswith("--- "):
        path = _header_path(line[4:])
        if path is None:
            if f.status == "M":
                f.status = "A"
        elif f.status not in ("R", "C"):
            f.old = path
    elif line.startswith("+++ "):
        path = _header_path(line[4:])
        if path is None:
            if f.status == "M":
                f.status = "D"
        elif f.status not in ("R", "C"):
            f.new = path


def parse(text: str) -> list[Section]:
    """Split diff text into sections (one per commit, or one for a plain diff) with their files.

    Hunk bodies are read by the line counts of their `@@` header, so content that looks like a
    header (a removed line `-- x` shows as `--- x`) is never mistaken for one.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    sections = [Section()]
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    left: list[int] = []                    # lines still expected: one counter per parent, then the new side
    if lines and lines[-1] == "":
        lines.pop()                         # the text ends with a line end
    n = len(lines)
    for i, line in enumerate(lines):
        sec = sections[-1]
        if hunk is not None and cur is not None and any(v > 0 for v in left):
            width = cur.parents
            if line.startswith("\\"):
                hunk.lines.append(line)
                sec.raw_chars += len(line) + 1
                continue
            size = len(line) + 1
            if line == "":
                line = " " * width          # an empty context line whose trailing blank was stripped
            prefix = line[:width]
            if len(prefix) == width and not prefix.strip(" +-"):
                hunk.lines.append(line)
                sec.raw_chars += size
                minus = "-" in prefix
                for k in range(width):
                    if prefix[k] == "-" or (not minus and prefix[k] == " "):
                        left[k] -= 1
                if minus:
                    cur.removed += 1
                else:
                    left[width] -= 1
                    if "+" in prefix:
                        cur.added += 1
                continue
            hunk = None                     # not a hunk line: the hunk is shorter than announced
        m = _COMMIT_LINE.match(line)
        if m:
            if sec.files or sec.commit is not None:
                sec = Section()
                sections.append(sec)
            sec.commit = m.group(1)
            sec.raw_chars += len(line) + 1
            cur = hunk = None
            continue
        sec.raw_chars += len(line) + 1
        if line.startswith("\\") and hunk is not None:
            hunk.lines.append(line)
            continue
        m = _DIFF_LINE.match(line)
        if m:
            cur = FileDiff()
            if m.group(1) == "git":
                cur.old, cur.new = _names_from_git_line(m.group(2))
            else:
                cur.new = _unquote(m.group(2))
                cur.parents = 2
            sec.files.append(cur)
            hunk = None
            continue
        if cur is not None:
            m = _HUNK_LINE.match(line)
            if m and len(m.group(2).split()) == len(m.group(1)) - 1:
                olds = [r[1:].split(",") for r in m.group(2).split()]
                hunk = Hunk([int(r[0]) for r in olds], [int(r[1]) if len(r) > 1 else 1 for r in olds],
                            int(m.group(3)), int(m.group(4)) if m.group(4) is not None else 1, m.group(5))
                cur.parents = len(olds)
                cur.hunks.append(hunk)
                left = [*hunk.old_counts, hunk.new_count]
                continue
            if not cur.hunks:
                _file_header(cur, line)
                continue
        if line.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ ") and (cur is None or cur.hunks):
            cur = FileDiff()                # plain unified diff without a `diff --git` line
            _file_header(cur, line)
            sec.files.append(cur)
            hunk = None
            continue
        if cur is None:
            sec.head.append(line)
        # Anything else after the hunks of a file (blank lines, a patch signature) carries no change.
    return sections


def looks_like_diff(text: str) -> bool:
    """Cheap check for unified or combined git diff text. Looks only at the first 400 lines."""
    if not isinstance(text, str) or len(text) < 20:
        return False
    lines = [l.rstrip("\r") for l in text[:200_000].split("\n", 400)[:400]]
    for i, line in enumerate(lines):
        if line[:1] not in ("d", "-"):
            continue
        m = _DIFF_LINE.match(line)
        if m:
            # `diff --git` needs two paths; a file header or a hunk has to follow close by.
            if m.group(1) == "git" and " " not in m.group(2).strip():
                continue
            follow = lines[i + 1:i + 8]
            if any(re.match(r"(?:index |@@|--- |new file mode|deleted file mode|old mode|similarity index|Binary files|rename from)", l)
                   for l in follow):
                return True
            continue
        if line.startswith("--- ") and i + 2 < len(lines) and lines[i + 1].startswith("+++ ") \
                and _HUNK_LINE.match(lines[i + 2]):
            return True
    return False


# ---------------------------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------------------------

def _is_lfs_pointer(f: FileDiff) -> bool:
    """True when the old or the new side of the file is a Git LFS pointer (decided by content)."""
    if not f.hunks:
        return False
    width = f.parents
    if f.combined:
        body = [l[width:] for h in f.hunks for l in h.lines if not l.startswith("\\")]
        return len(body) <= 12 and _LFS_VERSION in body and any(l.startswith("oid sha256:") for l in body)
    for side in "-+":
        body = [l[1:] for h in f.hunks for l in h.lines if l[:1] == " " or l[:1] == side]
        if body and len(body) <= 6 and body[0] == _LFS_VERSION and any(l.startswith("oid sha256:") for l in body):
            return True
    return False


def categorize(f: FileDiff) -> str:
    """Group of a file: "source" or one of the keys in GROUPS. Name and path decide, plus LFS content."""
    if f.binary:
        return "binary"
    if _is_lfs_pointer(f):
        return "lfs"
    path = f.path.lower()
    base = os.path.basename(path)
    ext = os.path.splitext(base)[1]
    if ext == ".meta":
        return "meta"
    if base in _LOCK_NAMES or ext == ".lock":
        return "lock"
    if ext in _UNITY_EXT:
        return "unity"
    if _GENERATED_NAME.search(base) or any(part in _GENERATED_DIRS for part in path.split("/")[:-1]):
        return "generated"
    return SOURCE


def _ws_significant(path: str) -> bool:
    base = os.path.basename(path).lower()
    return base in _WS_SIGNIFICANT_NAMES or os.path.splitext(base)[1] in _WS_SIGNIFICANT_EXT


# ---------------------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------------------

@dataclass
class Options:
    max_chars: int
    context: int | None = 1                 # None: context as it is in the diff text
    only_files: list[str] = field(default_factory=list)
    show_all: bool = False
    stat_only: bool = False
    hint: str = DEFAULT_HINT                # the command that produced this diff, for the reload hints
    label: str = "Diff"
    grep: str | None = None              # only changed lines that match, with context


@dataclass
class Report:
    text: str
    files: int = 0                          # files in the diff
    shown: int = 0                          # files whose changes are in the text
    hidden: int = 0                         # files of the groups that are only counted
    omitted: int = 0                        # files that did not fit the budget
    raw_chars: int = 0
    found: bool = True                      # False: no diff in the text, or none of the wanted files


@dataclass
class _Segment:
    """A run of changed lines of one hunk with its context."""
    header: str
    body: list[str]
    added: int
    removed: int
    ws_only: bool


def _num(value: int) -> str:
    return f"{value:,}"


def counts(added: int, removed: int) -> str:
    return " ".join(x for x in (f"+{added}" if added else "", f"−{removed}" if removed else "") if x) or "±0"


def _cut(line: str) -> str:
    if len(line) <= MAX_LINE:
        return line
    return f"{line[:MAX_LINE]} … [+{len(line) - MAX_LINE} chars]"


def _is_ws_only(body: list[str]) -> bool:
    removed = [l[1:] for l in body if l.startswith("-")]
    added = [l[1:] for l in body if l.startswith("+")]
    return bool(removed) and bool(added) and _WS.sub("", "".join(removed)) == _WS.sub("", "".join(added))


def _segments(f: FileDiff, hunk: Hunk, context: int | None) -> list[_Segment]:
    """Split a hunk into runs of changes with at most `context` lines around each, with new `@@` headers."""
    width = f.parents
    lines = hunk.lines
    n = len(lines)
    changed = [not l.startswith("\\") and bool(l[:width].strip()) for l in lines]
    if context is None:
        keep = [True] * n
    else:
        keep = list(changed)
        if context > 0:
            for i, flag in enumerate(changed):
                if flag:
                    for j in range(max(0, i - context), min(n, i + context + 1)):
                        keep[j] = True
        for i in range(1, n):
            if lines[i].startswith("\\"):   # "\ No newline at end of file" belongs to the line above
                keep[i] = keep[i - 1]
    marks = "@" * (width + 1)
    # Line numbers of the next line on each side. With a count of zero git names the line before.
    pos = [s + (1 if c == 0 else 0) for s, c in zip(hunk.old_starts, hunk.old_counts)]
    pos.append(hunk.new_start + (1 if hunk.new_count == 0 else 0))
    out: list[_Segment] = []
    i = 0
    while i < n:
        start = list(pos)
        seen = [0] * (width + 1)
        added = removed = 0
        j = i
        while j < n and keep[j] == keep[i]:
            line = lines[j]
            if not line.startswith("\\"):
                prefix = line[:width]
                minus = "-" in prefix
                for k in range(width):
                    if prefix[k] == "-" or (not minus and prefix[k] == " "):
                        seen[k] += 1
                if minus:
                    removed += 1
                else:
                    seen[width] += 1
                    if "+" in prefix:
                        added += 1
            j += 1
        for k in range(width + 1):
            pos[k] += seen[k]
        if keep[i]:
            ranges = [f"{s if c else s - 1},{c}" for s, c in zip(start, seen)]
            header = f"{marks} {' '.join('-' + r for r in ranges[:-1])} +{ranges[-1]} {marks}{hunk.func if not out else ''}"
            body = lines[i:j]
            out.append(_Segment(header, body, added, removed, width == 1 and _is_ws_only(body)))
        i = j
    return out


def _blocks(f: FileDiff, context: int | None, collapse_ws: bool) -> tuple[list[list[str]], bool]:
    """The changes of one file as blocks of lines (one per run of changes) that are never split
    silently, and whether every block is a collapsed whitespace-only change."""
    blocks: list[list[str]] = []
    all_ws = bool(f.hunks)
    marks = "@" * (f.parents + 1)
    for hunk in f.hunks:
        for seg in _segments(f, hunk, context):
            if collapse_ws and seg.ws_only:
                ranges = seg.header.split(f" {marks}", 1)[0]
                blocks.append([f"{ranges} {marks} whitespace-only change ({counts(seg.added, seg.removed)}), not shown"])
            else:
                all_ws = False
                blocks.append([_cut(seg.header), *(_cut(l) for l in seg.body)])
    return blocks, all_ws


def _display_name(f: FileDiff) -> str:
    if f.status in ("R", "C") and f.old and f.new and f.old != f.new:
        return f"{f.old} → {f.new}"
    return f.path


def _status_notes(f: FileDiff) -> list[str]:
    notes: list[str] = []
    if f.status == "A":
        notes.append("new")
    elif f.status == "D":
        notes.append("deleted")
    elif f.status in ("R", "C"):
        word = "renamed" if f.status == "R" else "copied"
        if f.similarity and f.similarity != "100%":
            word += f", {f.similarity} similar"
        notes.append(word)
    if f.old_mode and f.new_mode and f.old_mode != f.new_mode:
        notes.append(f"mode {f.old_mode} → {f.new_mode}")
    if f.binary:
        notes.append("binary")
    if f.combined:
        notes.append("merge, combined diff")
    return notes


def _overview_line(f: FileDiff, extra: list[str], tag: str = "") -> str:
    parts = [_display_name(f)]
    if f.added or f.removed:
        parts.append(counts(f.added, f.removed))
    notes = _status_notes(f) + extra
    if tag:
        parts.append(f"[{tag}]")
    if notes:
        parts.append(f"({', '.join(notes)})")
    return "  " + "  ".join(parts)


def _commit_header(sec: Section) -> list[str]:
    """Header lines of a commit: hash, subject, author, date. The rest of the message is counted."""
    author = date = merge = ""
    message: list[str] = []
    for line in sec.head:
        if line.startswith("Author:"):
            author = re.sub(r"\s*<[^>]*>", "", line[7:]).strip()
        elif line.startswith("Date:"):
            date = line[5:].strip()
        elif line.startswith("Merge:"):
            merge = line[6:].strip()
        elif line.startswith("    ") and line.strip():
            message.append(line.strip())
    subject = message[0] if message else "(no message)"
    who = ", ".join(x for x in (author, date) if x)
    head = f"== Commit {(sec.commit or '')[:12]}: {_cut(subject)}"
    if who:
        head += f" ({who})"
    if len(message) > 1:
        head += f" [message: +{len(message) - 1} lines]"
    out = [head]
    if merge:
        out.append(f"Merge of {merge}: the combined diff shows only files that differ from all parents.")
    return out


def _find(files: list[FileDiff], want: str) -> tuple[list[FileDiff], list[str]]:
    """Files matching a wanted path, and similar names when nothing matches."""
    want = want.replace("\\", "/")
    while want.startswith("./"):
        want = want[2:]
    low = want.lower()
    for test in (lambda p: p == want, lambda p: p.lower() == low, lambda p: p.lower().endswith("/" + low)):
        hits = [f for f in files if any(test(p) for p in (f.new, f.old) if p)]
        if hits:
            return hits, []
    base = os.path.basename(low)
    near = [f.path for f in files if base and base in f.path.lower()]
    return [], near[:5]


def _fit(blocks: list[list[str]], limit: int) -> tuple[list[str], str | None]:
    """Whole blocks while they fit. Only the first block is cut inside, when it alone is too large."""
    out: list[str] = []
    used = 0
    total = sum(len(l) + 1 for b in blocks for l in b)
    need = f"in full with --budget {((total + 800) // 4 + 99) // 100 * 100}"
    for index, block in enumerate(blocks):
        size = sum(len(l) + 1 for l in block)
        if used + size <= limit:
            out.extend(block)
            used += size
            continue
        if index == 0:
            taken = 0
            for line in block:
                if used + len(line) + 1 > limit and taken:
                    break
                out.append(line)
                used += len(line) + 1
                taken += 1
            rest = len(blocks) - 1
            more = f"; {rest} more change blocks missing" if rest else ""
            return out, (f"… Budget reached: this change block is cut after {taken} of {len(block)} lines"
                         f"{more} ({need})")
        return out, f"… Budget reached: change blocks {index + 1}–{len(blocks)} of {len(blocks)} missing ({need})"
    return out, None


def _render_files(sec: Section, opts: Options, budget: int, head: list[str]) -> tuple[list[str], int, bool]:
    """`--file`: the full diff of the wanted files, whatever their group."""
    out = list(head)
    shown = 0
    found = False
    share = max(800, (budget - sum(len(l) + 1 for l in head)) // max(1, len(opts.only_files)))
    for want in opts.only_files:
        hits, near = _find(sec.files, want)
        if not hits:
            line = f"== {want}\nNot in this diff."
            if near:
                line += " Similar: " + ", ".join(near)
            out.append(line)
            continue
        found = True
        for f in hits:
            tag = "" if f.category == SOURCE else _GROUP_NAMES[f.category][0]
            out.append("== " + _overview_line(f, [], tag).strip())
            blocks, _ = _blocks(f, opts.context, collapse_ws=False)
            if not blocks:
                out.append("(binary file, no text diff)" if f.binary else "(no content change)")
                continue
            lines, note = _fit(blocks, max(400, share // len(hits)))
            out.extend(lines)
            if note:
                out.append(note)
            shown += 1
    return out, shown, found


def _render_section(sec: Section, opts: Options, budget: int) -> Report:
    files = sec.files
    added = sum(f.added for f in files)
    removed = sum(f.removed for f in files)
    head = _commit_header(sec) if sec.commit else []
    title = f"{len(files)} {'file' if len(files) == 1 else 'files'}, {counts(added, removed)} (raw {_num(sec.raw_chars)} chars)"
    if sec.commit:
        head.append(title)
    else:
        extra = [l for l in sec.head if l.strip()]
        head.append(f"== {opts.label}: {title}")
        head.extend(_cut(l) for l in extra[:10])
        if len(extra) > 10:
            head.append(f"… {len(extra) - 10} more lines before the diff")
    report = Report("", files=len(files), raw_chars=sec.raw_chars)
    if not files:
        head.append("(no file changes)")
        report.text = "\n".join(head)
        return report
    if opts.only_files:
        lines, report.shown, report.found = _render_files(sec, opts, budget, head)
        report.text = "\n".join(lines)
        return report

    # Overview: one line per listed file, one line per group that is only counted.
    listed: list[tuple[FileDiff, str]] = []
    bodies: list[tuple[FileDiff, list[str]]] = []
    groups: dict[str, list[FileDiff]] = {}
    for f in files:
        category = f.category
        if category != SOURCE and not opts.show_all:
            groups.setdefault(category, []).append(f)
            continue
        tag = "" if category == SOURCE else _GROUP_NAMES[category][0]
        blocks, all_ws = _blocks(f, opts.context, collapse_ws=not _ws_significant(f.path))
        extra: list[str] = []
        if f.status == "D":
            extra.append("content not shown")
        elif f.binary:
            pass
        elif not blocks:
            if f.status in ("R", "C"):
                extra.append("content unchanged")
            elif f.status == "A":
                extra.append("empty")
            elif not (f.old_mode and f.new_mode):
                extra.append("no content change")
        elif all_ws:
            extra.append("whitespace-only change, not shown")
        else:
            name = f"{f.path} (was {f.old})" if f.status in ("R", "C") and f.old != f.new else f.path
            bodies.append((f, [f"== {name}  {counts(f.added, f.removed)}", *(l for b in blocks for l in b)]))
        listed.append((f, _overview_line(f, extra, tag)))
    report.hidden = sum(len(v) for v in groups.values())

    out = list(head)
    file_limit = budget if opts.stat_only else max(600, budget // 2)
    if listed:
        out.append(f"{'Files' if opts.show_all else 'Source'} ({len(listed)}):")
        used = 0
        for index, (f, line) in enumerate(listed):
            if used + len(line) + 1 > file_limit and index:
                rest = [g for g, _ in listed[index:]]
                out.append(f"  … {len(rest)} more files, {counts(sum(g.added for g in rest), sum(g.removed for g in rest))} "
                           "(budget; all with --stat and a larger --budget, or narrow with -- <path>)")
                break
            out.append(line)
            used += len(line) + 1
    if groups:
        out.append("Counted only (single with --file <path>, all with --all):")
        for key, one, many in GROUPS:
            members = groups.get(key)
            if not members:
                continue
            names = ", ".join(_display_name(f) for f in members[:3])
            if len(members) > 3:
                names += f", … +{len(members) - 3}"
            out.append(_cut(f"  {len(members)} {one if len(members) == 1 else many}, "
                            f"{counts(sum(f.added for f in members), sum(f.removed for f in members))}, not shown: {names}"))
    if opts.stat_only:
        report.text = "\n".join(out)
        return report
    if opts.grep:
        from .. import grepping
        match = grepping.matcher(opts.grep)
        context = 1 if opts.context is None else opts.context
        remaining = budget - sum(len(l) + 1 for l in out) - 200
        searched = [f for f in files if (f.category == SOURCE or opts.show_all) and not f.binary]
        total_hits = 0
        cut: list[str] = []
        for f in searched:
            found, hits = grep_file(f, match, context)
            if not hits:
                continue
            total_hits += hits
            block = ["", f"== {f.path}  {counts(f.added, f.removed)}, {hits} matching lines", *found]
            size = sum(len(l) + 1 for l in block)
            if size > remaining:
                cut.append(f.path)
                continue
            out.extend(block)
            remaining -= size
            report.shown += 1
        if not total_hits:
            out.append("")
            out.append(f"No changed line matches \"{opts.grep}\" ({len(searched)} files searched"
                       f"{'' if opts.show_all else ', source only; all with --all'}).")
        if cut:
            out.append("")
            out.append(f"Hits not shown, budget too small: {', '.join(cut[:10])}. "
                       f"Load: {opts.hint} --file <path> --grep <text>, or a larger --budget")
        report.text = "\n".join(out)
        return report

    # Changes: complete files as long as they fit; the rest is named with the way to get it.
    remaining = budget - sum(len(l) + 1 for l in out) - 300
    omitted: list[tuple[FileDiff, int]] = []
    # Tests say less about a change than the code they test: they get the budget last.
    bodies.sort(key=lambda item: bool(_TEST_PATH.search(item[0].path)))
    for f, lines in bodies:
        size = sum(len(l) + 1 for l in lines) + 1
        if size <= remaining:
            out.append("")
            out.extend(lines)
            remaining -= size
            report.shown += 1
        else:
            omitted.append((f, size))
    if omitted:
        # Telling lines of the files that did not fit: often enough to answer without loading them.
        keys_budget = max(0, remaining)
        key_block: list[str] = []
        for f, size in omitted:
            found, total_keys = key_lines(f)
            if not found:
                continue
            more = f", {total_keys - len(found)} more" if total_keys > len(found) else ""
            block = [f"== {f.path}  {counts(f.added, f.removed)}, ~{_num(size // 4 + 1)} tokens, key lines only{more}:", *found]
            cost = sum(len(l) + 1 for l in block)
            if cost > keys_budget:
                break
            key_block.extend(block)
            keys_budget -= cost
        if key_block:
            out.append("")
            out.extend(key_block)
        names = ", ".join(f"{f.path} (~{_num(size // 4 + 1)} tokens)" for f, size in omitted[:10])
        if len(omitted) > 10:
            names += f" and {len(omitted) - 10} more"
        total = sum(len(l) + 1 for l in out) + sum(size for _, size in omitted) + 800
        out.append("")
        out.append(f"Not shown, budget too small ({len(omitted)} of {len(bodies)} changed files): {names}")
        out.append(f"Load: {opts.hint} --file <path> [--file <path> ...], targeted with --grep <text>, "
                   f"or everything with --budget {(total // 4 + 99) // 100 * 100}")
        report.omitted = len(omitted)
    report.text = "\n".join(out)
    return report


# Added lines that say what a change is about: definitions, constants and command-line options.
_KEY_LINE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|func|interface|enum|struct|trait|impl|namespace|type|record)\s+\w"
    r"|^\s*(?:public|private|protected|internal)\s+[\w<>\[\],\s]*\w+\s*\("
    r"|^\s*(?:const\s+|static\s+|final\s+)*[A-Z][A-Z0-9_]{2,}\s*(?::[^=]+)?="
    r"|[\"'`]--[a-z][\w-]+")
KEY_LINES_PER_FILE = 8
_TEST_PATH = re.compile(r"(?:^|/)(?:[Tt]ests?|[Ss]pecs?|__tests__)/|(?:^|/)test_[^/]*$|[._-](?:test|spec)s?\.\w+$|[a-z0-9]Tests?\.\w+$")


def key_lines(f: FileDiff, limit: int = KEY_LINES_PER_FILE) -> tuple[list[str], int]:
    """Up to `limit` telling added lines with their new line numbers, and how many there were in all."""
    found: list[str] = []
    total = 0
    width = max(1, f.parents)
    for hunk in f.hunks:
        line_no = hunk.new_start
        for raw in hunk.lines:
            prefix, body = raw[:width], raw[width:]
            if "-" in prefix:
                continue
            if "+" in prefix and _KEY_LINE.search(body):
                total += 1
                if len(found) < limit:
                    found.append(_cut(f"  {line_no}: {body.strip()}")[:200])
            line_no += 1
    return found, total


def grep_file(f: FileDiff, match, context: int) -> tuple[list[str], int]:
    """Changed lines that match, with `context` neighbours from the same hunk. `+12:` new line 12, `-30:` old line 30."""
    width = max(1, f.parents)
    out: list[str] = []
    hits = 0
    for hunk in f.hunks:
        rows: list[tuple[str, str]] = []
        changed: list[bool] = []
        new_no, old_no = hunk.new_start, (hunk.old_starts[0] if hunk.old_starts else 0)
        for raw in hunk.lines:
            prefix, body = raw[:width], raw[width:]
            if "-" in prefix:
                rows.append((f"-{old_no}", body)); old_no += 1; changed.append(True)
            elif "+" in prefix:
                rows.append((f"+{new_no}", body)); new_no += 1; changed.append(True)
            else:
                rows.append((f" {new_no}", body)); new_no += 1; old_no += 1; changed.append(False)
        hit_idx = [i for i, (_, body) in enumerate(rows) if changed[i] and match(body)]
        hits += len(hit_idx)
        keep: list[int] = []
        for i in hit_idx:
            for j in range(max(0, i - context), min(len(rows), i + context + 1)):
                if not keep or j > keep[-1]:
                    keep.append(j)
        prev = None
        for j in keep:
            if out and (prev is None or j != prev + 1):
                out.append("--")
            out.append(_cut(f"{rows[j][0]}: {rows[j][1]}"))
            prev = j
    return out, hits


def render(diff_text: str, opts: Options) -> Report:
    """Summary of diff text with the numbers for the metrics. The text is redacted."""
    sections = [s for s in parse(diff_text) if s.files or s.commit is not None]
    if not sections:
        return Report("No diff found (expected output of git diff or git show).",
                      raw_chars=len(diff_text), found=False)
    budget = max(1200, opts.max_chars // len(sections))
    reports = [_render_section(sec, opts, budget) for sec in sections]
    total = Report(redaction.redact("\n\n".join(r.text for r in reports))[0], raw_chars=len(diff_text))
    for r in reports:
        total.files += r.files
        total.shown += r.shown
        total.hidden += r.hidden
        total.omitted += r.omitted
    if opts.only_files:
        total.found = any(r.found and r.files for r in reports)
    return total


def summarize(diff_text: str, *, max_chars: int, context: int = 1, only_file: str | None = None) -> str:
    """Overview per file and the changes of source files, within about `max_chars` characters.

    `context` is the number of unchanged lines kept around each change. With `only_file` the
    complete diff of that one file is returned, whatever its group, with the context lines as they
    are in the text and without collapsing anything; `context` is not applied then.
    """
    if only_file is not None:
        return render(diff_text, Options(max_chars=max_chars, context=None, only_files=[only_file])).text
    return render(diff_text, Options(max_chars=max_chars, context=max(0, context))).text
