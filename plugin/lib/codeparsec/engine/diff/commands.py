"""`codeparsec diff`: runs `git diff` or `git show` itself, or reads diff text from a file, and summarises it.

Only revisions, pathspecs and the options listed in USAGE are accepted. Git is called with an
argument list, never through a shell, and nothing that starts with `-` reaches it unless this
module put it there.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .. import metrics
from ...core import redaction
from . import reader

USAGE = """codeparsec diff [<rev> [<rev>]] [--staged] [options] [-- <path> ...]
    Like git diff, but summarised: without <rev> the working tree against the index, with --staged the index
    against HEAD (or <rev>), else <rev> against the working tree or <rev1> against <rev2> (also <rev1>..<rev2>).
codeparsec diff show [<commit> ...] [options] [-- <path> ...]
    Like git show: each commit under its own header with subject and counts. Without <commit>: HEAD.
codeparsec diff - <file> [options]
    Reads diff text from a file (a pipe arrives this way too: git diff | codeparsec diff -).

    First an overview per file with +/− lines, then the source changes. Counted only, not
    shown: lock files, .meta, Unity assets, LFS pointers, binaries, generated and minified files
    (recognized by name and path). Deleted files, pure renames and whitespace-only changes are
    one line each; lines over 400 chars are cut and marked.

  Options
    --stat               overview only
    --grep <text>        overview plus only the changed lines that match, with context and line number
                         (text or regex like a|b, case-insensitive; --context N for more context)
    --file <path>        the full diff of this file, also from the counted-only groups (repeatable)
    --all                also show the counted-only groups, cut like source
    --context <N>        context lines per change (default 1; with --file and no value as git delivers it)
    --budget <tokens>    for the whole call (default 3000). If it is not enough, whole files appear
                         while they fit; the rest is listed with the command to load it

Other git options are rejected. Paths go after --. Put several commits in one call."""

DEFAULT_BUDGET = 3000           # tokens for the whole call, estimated as characters / 4
MIN_TARGET_CHARS = 1200         # every commit gets at least this much
GIT_TIMEOUT = 60                # seconds per git call
MAX_INPUT_BYTES = 64 * 1024 * 1024
_MAX_ERROR_CHARS = 600

_VALUE_FLAGS = {"--file", "--context", "--budget", "--grep"}
_BOOL_FLAGS = {"--staged", "--cached", "--all", "--stat"}
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class Request:
    mode: str = "diff"                      # "diff", "show" or "file"
    revs: list[str] = field(default_factory=list)
    pathspecs: list[str] = field(default_factory=list)
    source: str | None = None               # path of the file with diff text, for mode "file"
    staged: bool = False
    show_all: bool = False
    stat: bool = False
    files: list[str] = field(default_factory=list)
    context: int | None = None              # None: not given
    budget: int = DEFAULT_BUDGET
    grep: str | None = None
    help: bool = False


def _number(flag: str, text: str, minimum: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise ValueError(f"{flag} needs a number.") from None
    if value < minimum:
        raise ValueError(f"{flag} needs a number of at least {minimum}.")
    return value


def _parse(args: list[str]) -> Request:
    """Sort the arguments. Raises ValueError with a message for anything not understood."""
    req = Request()
    positional: list[str] = []
    stdin = False
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            req.pathspecs = args[i:]
            break
        if arg == "-":
            stdin = True
            continue
        name, eq, inline = arg.partition("=")
        if name in _VALUE_FLAGS:
            if eq:
                value = inline
            elif i < len(args):
                value = args[i]
                i += 1
            else:
                raise ValueError(f"Missing value after {name}.")
            if name == "--file":
                if not value:
                    raise ValueError("--file needs a path.")
                req.files.append(value)
            elif name == "--context":
                req.context = _number(name, value, 0)
            elif name == "--grep":
                if not value:
                    raise ValueError("--grep needs a text.")
                req.grep = value
            else:
                req.budget = _number(name, value, 1)
        elif arg in _BOOL_FLAGS:
            if arg in ("--staged", "--cached"):
                req.staged = True
            elif arg == "--all":
                req.show_all = True
            else:
                req.stat = True
        elif arg in ("-h", "--help"):
            req.help = True
        elif arg.startswith("-"):
            raise ValueError(f"Unknown option {arg}. Allowed: --staged, --stat, --all, --file <path>, "
                             "--grep <text>, --context <N>, --budget <tokens>; other git options are not passed on. "
                             "Paths go after --.")
        else:
            positional.append(arg)

    for value in [*positional, *req.pathspecs]:
        if not value or _BAD_CHARS.search(value):
            raise ValueError("Empty values and control characters are not allowed in revisions and paths.")
    if stdin:
        req.mode = "file"
        if len(positional) != 1:
            raise ValueError("Exactly one file expected: codeparsec diff - <file>")
        if req.staged or req.pathspecs:
            raise ValueError("With - diff text is read; --staged and paths after -- do not apply there. "
                             "A single file is shown with --file <path>.")
        req.source = positional[0]
    elif positional[:1] == ["show"]:
        req.mode = "show"
        req.revs = positional[1:] or ["HEAD"]
        if req.staged:
            raise ValueError("--staged exists only for codeparsec diff, not for show.")
        for rev in req.revs:
            if ":" in rev and not rev.startswith(":/"):
                raise ValueError(f"{rev} names file content, not a commit. Read files directly; "
                                 "show takes only commits.")
    else:
        req.revs = positional
        if len(req.revs) > 2:
            raise ValueError("At most two revisions. Paths go after --; several commits: codeparsec diff show <commit> ...")
        if req.staged and len(req.revs) > 1:
            raise ValueError("--staged compares the index with at most one revision.")
    if req.stat and req.files:
        raise ValueError("--stat and --file exclude each other.")
    return req


def _git(argv: list[str], cwd: str) -> tuple[bool, str]:
    """Run git with an argument list. Returns (ok, stdout) or (False, error text)."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL,
                              env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return False, "git not found (not installed or not on PATH)."
    except subprocess.TimeoutExpired:
        return False, f"git did not answer within {GIT_TIMEOUT} seconds and was stopped. Narrow with -- <path>."
    except OSError as exc:
        return False, f"git could not be started: {exc.strerror or exc}"
    if done.returncode != 0:
        error = done.stderr.decode("utf-8", "replace").strip() or "(no error message)"
        if len(error) > _MAX_ERROR_CHARS:
            error = error[:_MAX_ERROR_CHARS] + " …"
        return False, f"git reports an error (code {done.returncode}):\n{error}"
    return True, done.stdout.decode("utf-8", "replace")


def _git_argv(req: Request, rev: str | None) -> list[str]:
    # Fixed prefixes and no external helpers, whatever the user's git configuration says.
    # At least git's own three context lines are requested, so `--file` can show them.
    common = ["--no-color", "--no-ext-diff", "--find-renames", "--src-prefix=a/", "--dst-prefix=b/",
              f"--unified={max(3, req.context or 0)}"]
    argv = ["git", "--no-pager", "-c", "core.quotepath=off"]
    if req.mode == "show":
        argv += ["show", *common, "--format=medium", "--date=short", str(rev)]
    else:
        argv += ["diff", *common]
        if req.staged:
            argv.append("--cached")
        argv += req.revs
    return [*argv, "--", *req.pathspecs]


def _quote(arg: str) -> str:
    return f'"{arg}"' if re.search(r"[\s\"'&|<>;()$`^]", arg) or not arg else arg


def _hint(req: Request, rev: str | None) -> str:
    """The command to repeat for one target, for the hints on how to load more."""
    parts = ["codeparsec", "diff"]
    if req.mode == "file":
        parts += ["-", _quote(req.source or "")]
    elif req.mode == "show":
        parts += ["show", _quote(str(rev))]
    else:
        parts += [_quote(r) for r in req.revs]
        if req.staged:
            parts.append("--staged")
    return " ".join(parts)


def _label(req: Request) -> str:
    if req.mode == "file":
        return "diff from file"
    parts = ["git", "diff", *(["--staged"] if req.staged else []), *req.revs]
    if req.pathspecs:
        parts += ["--", *req.pathspecs]
    return " ".join(parts)


def _read_source(path: Path) -> str:
    with path.open("rb") as fh:
        data = fh.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"The file is larger than {MAX_INPUT_BYTES // (1024 * 1024)} MB.")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):          # PowerShell 5 redirects write UTF-16
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def _options(req: Request, max_chars: int, hint: str) -> reader.Options:
    context = req.context if req.files else (1 if req.context is None else req.context)
    return reader.Options(max_chars=max_chars, context=context, only_files=list(req.files), show_all=req.show_all,
                          stat_only=req.stat, hint=hint, label=_label(req), grep=req.grep)


def _path_hint(req: Request, cwd: str) -> str:
    """A revision that is a file on disk was most likely meant as a path."""
    paths = [r for r in req.revs if os.path.exists(os.path.join(cwd, r))]
    if not paths:
        return ""
    return f"\n{paths[0]} is a file or folder. Paths go after --: codeparsec diff -- {_quote(paths[0])}"


def run(args: list[str], cwd: str) -> tuple[int, str]:
    try:
        req = _parse(args)
    except ValueError as exc:
        return 2, str(exc)
    if req.help:
        return 0, USAGE
    budget_chars = req.budget * 4

    blocks: list[str] = []
    failed = 0
    reports: list[reader.Report] = []
    if req.mode == "file":
        targets: list[str | None] = [None]
        source = Path(req.source or "")
        if not source.is_absolute():
            source = Path(cwd) / source
        try:
            text = _read_source(source)
        except OSError as exc:
            return 1, f"Unreadable: {req.source}: {exc.strerror or exc}"
        except ValueError as exc:
            return 1, str(exc)
        report = reader.render(text, _options(req, budget_chars, _hint(req, None)))
        reports.append(report)
        blocks.append(report.text)
        failed = 0 if report.found else 1
    else:
        targets = list(req.revs) if req.mode == "show" else [None]
        per_target = max(MIN_TARGET_CHARS, budget_chars // len(targets))
        for rev in targets:
            ok, text = _git(_git_argv(req, rev), cwd)
            name = f"git show {rev}" if req.mode == "show" else _label(req)
            if not ok:
                blocks.append(redaction.redact(f"== {name}\n{text}{_path_hint(req, cwd)}")[0])
                failed += 1
                continue
            if not text.strip():
                blocks.append(f"== {name}\nNo changes.")
                continue
            report = reader.render(text, _options(req, per_target, _hint(req, rev)))
            reports.append(report)
            blocks.append(report.text)
            if not report.found:
                failed += 1
    out = "\n\n".join(blocks)
    metrics.record("diff", targets=len(targets), failed=failed, files=sum(r.files for r in reports),
                   shown=sum(r.shown for r in reports), hidden=sum(r.hidden for r in reports),
                   omitted=sum(r.omitted for r in reports), raw_chars=sum(r.raw_chars for r in reports), out_chars=len(out))
    return (1 if failed == len(targets) else 0), out
