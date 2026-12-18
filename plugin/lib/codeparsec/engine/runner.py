"""`codeparsec run -- <Befehl>`: runs a build or test command and returns only what matters.

The command runs on the client side, in the caller's shell environment. The daemon gets the captured
output and keeps errors, warnings and their surroundings, summary lines and the end; the rest goes
to the archive. The exit code is passed on unchanged.
"""
from __future__ import annotations

from pathlib import Path

from ..core.config import Config
from . import archive, diagnostics, grepping, metrics
from .compress import _IMPORTANT, _PASSED, _SUMMARY, _clean, _cap_lines, _fold_similar, nearest_frames

USAGE = """codeparsec run [--full] [--grep <text>] -- <command> [arguments]
    Runs a build or test command and shows only errors and warnings with context, summaries and
    the end. The exit code is passed on; the original goes to the archive.
    --full    show the whole output (control codes removed only)
    --grep    also show lines with this text (text or regular expression, case-insensitive)
    Example: codeparsec run -- dotnet build    codeparsec run -- npm test"""

CONTEXT = 2          # lines around each error or warning
TAIL = 12            # last lines are always shown: they hold the verdict of most tools
SHOW_ALL_BELOW = 40  # short outputs are shown as they are


def condense(text: str, exit_code: int, *, max_chars: int, max_line: int, grep: str | None = None) -> tuple[str, int]:
    """The shortened output and how many lines were left out."""
    cleaned, _ = _clean(text)
    lines = cleaned.rstrip("\n").split("\n") if cleaned.strip() else []
    lines, _ = _cap_lines(lines, max_line)
    lines, _ = diagnostics.group(lines)
    extra = grepping.matcher(grep) if grep else None
    if len(lines) <= SHOW_ALL_BELOW:
        return "\n".join(lines), 0
    keep: set[int] = set(range(max(0, len(lines) - TAIL), len(lines)))
    for i, line in enumerate(lines):
        if _SUMMARY.search(line) or (extra and extra(line)):
            keep.add(i)
        elif _IMPORTANT.search(line) and not _PASSED.search(line):
            keep.update(range(max(0, i - CONTEXT), min(len(lines), i + CONTEXT + 1)))
            keep.update(nearest_frames(lines, i, 0, len(lines)))      # where it happened
    out: list[str] = []
    prev = -1
    for i in sorted(keep):
        if i != prev + 1:
            out.append(f"  … lines {prev + 2}-{i} hidden")
        out.append(lines[i])
        prev = i
    out, _ = _fold_similar(out)
    shown = "\n".join(out)
    if len(shown) > max_chars:
        # Many errors: keep the first ones and the end, which together tell most of the story.
        head = shown[: int(max_chars * 0.6)].rsplit("\n", 1)[0]
        tail = "\n".join(lines[-TAIL:])
        shown = f"{head}\n  … more errors/warnings: codeparsec get <ID> --grep error\n{tail}"
    return shown, len(lines) - len(keep)


def command(cfg: Config, args: list[str]) -> tuple[int, str]:
    """Daemon side: `run --file <Pfad> --exit <Code> [--full] -- <Befehl>`."""
    try:
        path = Path(args[args.index("--file") + 1])
        exit_code = int(args[args.index("--exit") + 1])
    except (ValueError, IndexError):
        return 2, USAGE
    head_args = args[: args.index("--") if "--" in args else len(args)]
    full = "--full" in head_args
    grep = head_args[head_args.index("--grep") + 1] if "--grep" in head_args[:-1] else None
    shown_cmd = " ".join(args[args.index("--") + 1:]) if "--" in args else ""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return 1, f"CodeParsec: output not readable ({exc})."
    text = _decode(raw).replace("\r\n", "\n")
    head = f"[CodeParsec run: Exit {exit_code}"
    if full or len(text) < cfg.get("token_saving", "min_chars"):
        cleaned, _ = _clean(text)
        return exit_code, f"{cleaned.rstrip()}\n{head}]".lstrip("\n")
    shown, hidden = condense(text, exit_code, max_chars=cfg.get("token_saving", "max_chars"),
                             max_line=cfg.get("token_saving", "max_line"), grep=grep)
    ident = archive.store(text)
    shown = shown.replace("codeparsec get <ID>", f"codeparsec get {ident}")
    total = text.count("\n") + 1
    note = (f"{head}, {total} lines, {hidden} hidden; shown: errors/warnings with context, summaries, tail. "
            f"Original: codeparsec get {ident} (--grep <text> --context 3)]")
    metrics.record("run", cmd=shown_cmd.split(" ", 1)[0][:40], exit=exit_code, before=len(text), after=len(shown) + len(note))
    return exit_code, f"{shown}\n{note}"


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return raw.decode(locale.getpreferredencoding(False) or "latin-1", "replace")



def split_client_args(argv: list[str]) -> tuple[list[str], list[str]] | None:
    """Options before `--` and the command after it. Without `--` everything is the command."""
    if "--" in argv:
        i = argv.index("--")
        return argv[:i], argv[i + 1:]
    opts: list[str] = []
    i = 0
    while i < len(argv) and argv[i] in ("--full", "--grep"):
        take = 2 if argv[i] == "--grep" else 1
        opts.extend(argv[i:i + take])
        i += take
    return opts, argv[i:]
