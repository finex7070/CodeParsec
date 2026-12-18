"""Archive of original tool outputs that were shortened.

Every shortened output carries an id; `codeparsec get <id>` brings the original back. Originals are
redacted before they are written and deleted after a few days.
"""
from __future__ import annotations

import os
import re
import secrets
import time
from pathlib import Path

from ..core import paths, redaction
from . import grepping

_ID = re.compile(r"^[0-9a-f]{8}$")


def _dir() -> Path:
    return paths.ensure_dir(paths.renamed(paths.cache_home() / "archiv", paths.cache_home() / "archive"))


def store(text: str) -> str:
    """Redact and save. Returns the id."""
    redacted, _ = redaction.redact(text)
    while True:
        ident = secrets.token_hex(4)
        path = _dir() / f"{ident}.txt"
        if not path.exists():
            break
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)      # readable by the current user only
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(redacted)
    return ident


def load(ident: str) -> str | None:
    if not _ID.match(ident):
        return None
    try:
        with (_dir() / f"{ident}.txt").open(encoding="utf-8", newline="") as fh:     # exactly as stored
            return fh.read()
    except OSError:
        return None


def prune(max_age_days: float) -> int:
    """Delete originals older than the given age. Returns how many were removed."""
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    for path in _dir().glob("*.txt"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


USAGE = """codeparsec get <ID> [<ID> ...] [--lines <A>-<B>] [--grep <Text>] [--context <N>] [--budget <Tokens>]
codeparsec get --grep <Text> [--context <N>]
    Original of a shortened tool output. Without options: the start, up to the budget.
    --lines   only these lines
    --grep    matching lines only, with line numbers; case-insensitive, text or regular expression (a|b)
    --context N lines before and after (with --grep)
    Without an id, --grep searches the originals of the last 24 hours."""

DEFAULT_BUDGET = 6000
RECENT_SECONDS = 24 * 3600
RECENT_MAX = 40


_matcher = grepping.matcher
_grep_lines = grepping.lines


def _recent_ids() -> list[str]:
    cutoff = time.time() - RECENT_SECONDS
    found = []
    for path in _dir().glob("*.txt"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff and _ID.match(path.stem):
            found.append((mtime, path.stem))
    found.sort(reverse=True)
    return [ident for _, ident in found[:RECENT_MAX]]


def parse(args: list[str]) -> dict | None:
    opts = {"ids": [], "lines": None, "grep": None, "context": 0, "budget": DEFAULT_BUDGET}
    i = 0
    try:
        while i < len(args):
            a = args[i]
            if a in ("--lines", "--grep", "--budget", "--context", "-C"):
                value = args[i + 1]
                if a == "--lines":
                    m = re.match(r"^(\d+)-(\d+)$", value)
                    if not m:
                        return None
                    opts["lines"] = (int(m.group(1)), int(m.group(2)))
                elif a == "--grep":
                    opts["grep"] = value
                elif a == "--budget":
                    opts["budget"] = max(1, int(value))
                else:
                    opts["context"] = max(0, min(20, int(value)))
                i += 2
            else:
                opts["ids"].append(a)
                i += 1
    except (IndexError, ValueError):
        return None
    return opts


def is_full_fetch(args: list[str]) -> list[str]:
    """Ids fetched without a filter: the model wanted the whole original back."""
    opts = parse(args)
    if not opts or opts["lines"] or opts["grep"]:
        return []
    return [i for i in opts["ids"] if _ID.match(i)]


def command(args: list[str]) -> tuple[int, str]:
    opts = parse(args)
    if opts is None:
        if "--lines" in args:
            return 2, "--lines needs a range like 120-180."
        return 2, USAGE
    ids, lines_opt, grep, budget = opts["ids"], opts["lines"], opts["grep"], opts["budget"]
    searching_all = not ids and grep
    if searching_all:
        ids = _recent_ids()
        if not ids:
            return 1, "No originals from the last 24 hours."
    if not ids:
        return 2, USAGE
    match = _matcher(grep) if grep else None
    per_id = max(800, budget * 4 // len(ids))
    blocks: list[str] = []
    failed = 0
    for ident in ids:
        text = load(ident)
        if text is None:
            blocks.append(f"== {ident}\nNo original with this id (expired or never stored).")
            failed += 1
            continue
        all_lines = text.split("\n")
        if lines_opt:
            a, b = lines_opt
            chosen = [(n, all_lines[n - 1]) for n in range(max(1, a), min(len(all_lines), b) + 1)]
        elif match:
            chosen = _grep_lines(all_lines, match, opts["context"])
            if searching_all and not chosen:
                continue
        else:
            chosen = list(enumerate(all_lines, 1))
        numbered = bool(lines_opt or grep)
        out: list[str] = []
        used = 0
        cut_at = None
        for item in chosen:
            if item is None:
                out.append("--")
                continue
            n, line = item
            rendered = f"{n}: {line}" if numbered else line
            if used + len(rendered) + 1 > per_id and out:
                cut_at = n
                break
            out.append(rendered)
            used += len(rendered) + 1
        block = f"== {ident} ({len(all_lines)} lines, {len(text)} chars)\n" + ("\n".join(out) if out else "(no matching lines)")
        if cut_at is not None:
            block += f"\n… cut at line {cut_at}. Continue: codeparsec get {ident} --lines {cut_at}-{min(len(all_lines), cut_at + 200)}"
        blocks.append(block)
    if searching_all:
        if not blocks:
            return 1, f"No match in {len(ids)} originals of the last 24 hours."
        return 0, "\n\n".join(blocks)
    return (1 if failed == len(ids) else 0), "\n\n".join(blocks)
