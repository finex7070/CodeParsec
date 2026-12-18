"""`codeparsec sessions`: search earlier sessions and show sections of them. Several targets in one call.

The commands read the index as it is; keeping it up to date (`SessionIndex.update`) is the job of
whoever owns the index, normally the daemon in the background. `status` says how far behind it is.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import metrics
from . import render, search, textclean
from .index import Card, SessionIndex

USAGE = """codeparsec sessions <command> ...
    Earlier sessions from Claude Code's local transcripts (~/.claude/projects). This machine only, and only
    as far back as Claude Code keeps transcripts. Output is redacted of secrets.

  search "<terms>" ["<terms>" ...] [--all-projects] [--limit N] [--since <date>]
        Hits per search: ID, date, project, concern and a snippet around the hit.
        Searches prompts and answer texts, not tool output; without --all-projects only this project;
        the running session does not count. All terms must be in the same section, otherwise hits
        with single terms follow. Word beginnings match from four characters on.
        --limit N          at most N sessions per search (default 5)
        --since <date>     only sections from 2026-12-01, 01.12.2026 or the last 7d (days)
  show <id> [<id> ...] [--around "<term>"] [--tail] [--from <n>] [--budget <tokens>]
        Section of a session: prompts and answers in order, tool calls as one line each,
        tool output left out. Without an option from the start.
        --around "<term>"      from just before the best hit of the term
        --tail                 the end of the session
        --from <n>             from entry n (given in the continuation line)
        --budget <tokens>      for the whole call (default 4000, tokens estimated as characters / 4)
  last [--limit N]             the latest sessions of this project as cards (default 5)
  status                       state of the search index
    An ID is any unique beginning of the session ID; eight characters are shown."""

DEFAULT_BUDGET = 4000           # tokens, estimated as characters / 4
MIN_TARGET_CHARS = 800
DEFAULT_LIMIT = 5
PREFIX_FROM_CHARS = 4           # search terms of this length also match as the beginning of a word
AROUND_LEAD = 1                 # entries shown before the hit of --around

_VALUE_FLAGS = {"search": {"--limit", "--since"}, "show": {"--around", "--from", "--budget"}, "last": {"--limit"}, "status": set()}
_BOOL_FLAGS = {"search": {"--all-projects"}, "show": {"--tail"}, "last": set(), "status": set()}


@dataclass
class Outcome:
    block: str
    hits: int = 0
    failed: bool = False


def _split(command: str, args: list[str]) -> tuple[list[str], dict[str, str]]:
    """Targets and flags of one sub-command."""
    targets: list[str] = []
    flags: dict[str, str] = {}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _VALUE_FLAGS[command]:
            if i + 1 >= len(args):
                raise ValueError(f"{arg} needs a value.")
            if arg in flags:
                raise ValueError(f"{arg} is given more than once.")
            flags[arg] = args[i + 1]
            i += 2
        elif arg in _BOOL_FLAGS[command]:
            flags[arg] = ""
            i += 1
        elif arg.startswith("--"):
            raise ValueError(f"Unknown option {arg} for \"sessions {command}\".\n\n{USAGE}")
        else:
            targets.append(arg)
            i += 1
    return targets, flags


def _number(flags: dict[str, str], name: str, default: int, minimum: int = 1) -> int:
    if name not in flags:
        return default
    try:
        value = int(flags[name])
    except ValueError:
        raise ValueError(f"{name} needs a number.")
    if value < minimum:
        raise ValueError(f"{name} needs a number from {minimum} on.")
    return value


def _since(value: str, now: float | None = None) -> float:
    """Start of the day given as 2026-12-01 or 01.12.2026, or the moment N days ago for `7d`."""
    value = value.strip()
    days = re.fullmatch(r"(\d+)\s*[dDtT]", value)
    if days:
        return (time.time() if now is None else now) - int(days.group(1)) * 86400
    for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, pattern).timestamp()
        except ValueError:
            continue
    raise ValueError(f"--since does not understand \"{value}\". Possible: 2026-12-01, 01.12.2026 or 7d for the last seven days.")


def _quote(value: str) -> str:
    return value if re.fullmatch(r"[\w.,:/\\@%+=~-]+", value) else '"' + value.replace('"', '\\"') + '"'


def _megabytes(size: int) -> str:
    return f"{size / 1e6:.1f} MB"


def query_terms(text: str) -> list[str]:
    """The words of a search as the index compares them; stop words only when there is nothing else."""
    words = list(dict.fromkeys(token for token in textclean.tokens(text) if len(token) >= 2))
    informative = [word for word in words if word not in textclean.STOP]
    return informative or words


def _expression(terms: list[str], every: bool) -> str:
    parts = [search.quoted(term, prefix=len(term) >= PREFIX_FROM_CHARS) for term in terms]
    return (" AND " if every else " OR ").join(parts)


# ---- search ------------------------------------------------------------------------------------

def _search_one(index: SessionIndex, text: str, *, project_roots: list[str], exclude: set[str], all_projects: bool,
                limit: int, since: float | None) -> Outcome:
    terms = query_terms(text)
    if not terms:
        return Outcome(f"== Search \"{text}\"\nNo searchable terms (words of letters or digits, at least two characters).",
                       failed=True)
    scoped = bool(project_roots) and not all_projects
    only = index.project_sessions(project_roots) if scoped else None
    hits = search.find(index, _expression(terms, every=True), exclude=exclude, only=only, since=since)
    loose = False
    if not hits and len(terms) > 1:
        hits = search.find(index, _expression(terms, every=False), exclude=exclude, only=only, since=since)
        loose = bool(hits)
    scope = "in this project" if scoped else "in all projects"
    lines: list[str] = []
    if not project_roots and not all_projects:
        lines.append("No project is known for this folder; searched all projects.")
    if not hits:
        lines.insert(0, f"== Search \"{text}\": no hits {scope}")
        if scoped:
            elsewhere = len(search.find(index, _expression(terms, every=False), exclude=exclude, since=since))
            if elsewhere:
                lines.append(f"In other projects: {render.counted(elsewhere, 'session', 'sessions')} with single terms "
                             "(show with --all-projects).")
        return Outcome("\n".join(lines))
    shown = hits[:limit]
    cards = index.cards(hit.session for hit in shown)
    more = f", {len(shown)} shown" if len(hits) > len(shown) else ""
    lines.insert(0, f"== Search \"{text}\": {render.counted(len(hits), 'session', 'sessions')} {scope}{more}")
    if loose:
        lines.append("No section holds all terms; hits with single terms:")
    for hit in shown:
        card = cards.get(hit.session)
        if card is None:
            continue
        topic = render.concern(card)
        lines.append(f"{index.short_id(card.id)}  {render.day(hit.ts if hit.ts is not None else card.last_ts)}  "
                     f"{render.project_label(card, project_roots)}  " + (f"\"{topic}\"" if topic else "(no user prompt)"))
        piece = render.snippet(card, hit.pos, terms)
        role = render.ROLE_NAMES.get(hit.role, hit.role)
        lines.append(f"    [{hit.entry}] {role}: {piece}" if piece else f"    [{hit.entry}] {role}: (transcript no longer readable)")
    lines.append(f"Load a section: codeparsec sessions show <id> --around {_quote(text)}")
    return Outcome("\n".join(lines), hits=len(shown))


def _search(index: SessionIndex, args: list[str], project_roots: list[str], session_id: str) -> tuple[int, str, int]:
    queries, flags = _split("search", args)
    if not queries:
        raise ValueError("What should be searched? Example: codeparsec sessions search \"addressables build\"")
    limit = _number(flags, "--limit", DEFAULT_LIMIT)
    since = _since(flags["--since"]) if "--since" in flags else None
    exclude = index.relatives(session_id) if session_id else set()
    outcomes = [_search_one(index, text, project_roots=project_roots, exclude=exclude,
                            all_projects="--all-projects" in flags, limit=limit, since=since) for text in queries]
    failed = sum(1 for outcome in outcomes if outcome.failed)
    return (1 if failed == len(outcomes) else 0), "\n\n".join(o.block for o in outcomes), sum(o.hits for o in outcomes)


# ---- show --------------------------------------------------------------------------------------

def _resolve(index: SessionIndex, name: str) -> tuple[Card | None, str]:
    """The session a (possibly shortened) id names, or the reason why there is none."""
    if not re.fullmatch(r"[0-9A-Za-z_-]+", name):
        return None, f"== {name}\n\"{name}\" is not a session ID."
    found = index.resolve(name)
    if not found:
        return None, f"== {name}\nNo session ID starts with \"{name}\". IDs: codeparsec sessions last | search."
    if len(found) > 1:
        some = ", ".join(sid[:max(12, len(name) + 4)] for sid in found[:5]) + (" …" if len(found) > 5 else "")
        return None, f"== {name}\n\"{name}\" is ambiguous: {len(found)} sessions start like this ({some}). Give more characters."
    card = index.card(found[0])
    return (card, "") if card is not None else (None, f"== {name}\nThe session just disappeared from the index.")


def _show_one(index: SessionIndex, name: str, flags: dict[str, str], limit_chars: int, project_roots: list[str]) -> Outcome:
    card, problem = _resolve(index, name)
    if card is None:
        return Outcome(problem, failed=True)
    short = index.short_id(card.id)
    lines = ["== " + line if n == 0 else line for n, line in enumerate(render.card_lines(index, card, project_roots))]
    if not Path(card.file).is_file():
        lines.append("The transcript of this session no longer exists; only this card is left.")
        return Outcome("\n".join(lines), failed=True)
    if not card.entries:
        lines.append("This session holds no conversation text (only tool calls or bookkeeping lines).")
        return Outcome("\n".join(lines))
    first, marked = _number(flags, "--from", 1), 0
    if "--around" in flags:
        terms = query_terms(flags["--around"])
        hits = search.find(index, _expression(terms, every=True), only=[card.id]) if terms else []
        if not hits and len(terms) > 1:
            hits = search.find(index, _expression(terms, every=False), only=[card.id])
        if not hits:
            lines.append(f"\"{flags['--around']}\" does not occur in the prompts and answers of this session. "
                         f"Without --around the command shows the start, with --tail the end.")
            return Outcome("\n".join(lines), failed=True)
        marked = hits[0].entry
        first = max(1, marked - AROUND_LEAD)
    if first > card.entries:
        lines.append(f"The session has only {card.entries} entries; --from {first} is past the end.")
        return Outcome("\n".join(lines), failed=True)
    try:
        if "--tail" in flags:
            start = render.tail_start(index, card, limit_chars)
            section = render.backward(list(render.blocks(index, card, start)), limit_chars)
        else:
            section = render.forward(render.blocks(index, card, first, marked=marked), limit_chars)
    except OSError as exc:
        lines.append(f"The transcript is not readable: {exc.strerror or exc}")
        return Outcome("\n".join(lines), failed=True)
    if not section.texts:
        lines.append("The transcript has no conversation text at this point any more (the file changed since indexing).")
        return Outcome("\n".join(lines), failed=True)
    total = max(card.entries, section.last)
    lines += ["", f"Entries {section.first} to {section.last} of {total}:", "\n\n".join(section.texts)]
    if section.resume is not None:
        lines += ["", f"… cut. Continue with: codeparsec sessions show {short} --from {section.resume}"]
    elif section.first > 1 and "--tail" in flags:
        lines += ["", f"{section.first - 1} earlier entries: codeparsec sessions show {short} --from 1"]
    return Outcome("\n".join(lines), hits=section.last - section.first + 1)


def _show(index: SessionIndex, args: list[str], project_roots: list[str]) -> tuple[int, str, int]:
    names, flags = _split("show", args)
    if not names:
        raise ValueError("Which session? Example: codeparsec sessions show 3f2a9c1b --tail")
    if "--tail" in flags and ("--from" in flags or "--around" in flags):
        raise ValueError("--tail cannot be combined with --from or --around.")
    if "--from" in flags and "--around" in flags:
        raise ValueError("--from and --around cannot be combined.")
    _number(flags, "--from", 1)
    limit_chars = max(MIN_TARGET_CHARS, _number(flags, "--budget", DEFAULT_BUDGET) * 4 // len(names))
    outcomes = [_show_one(index, name, flags, limit_chars, project_roots) for name in names]
    failed = sum(1 for outcome in outcomes if outcome.failed)
    return (1 if failed == len(outcomes) else 0), "\n\n".join(o.block for o in outcomes), sum(o.hits for o in outcomes)


# ---- last, status ------------------------------------------------------------------------------

def _last(index: SessionIndex, args: list[str], project_roots: list[str], session_id: str) -> tuple[int, str, int]:
    extra, flags = _split("last", args)
    if extra:
        raise ValueError(f"\"sessions last\" takes no names, only --limit N (got: {extra[0]}).")
    limit = _number(flags, "--limit", DEFAULT_LIMIT)
    if not project_roots:
        return 0, "No project for this folder. " \
                  "All projects: codeparsec sessions search \"<terms>\" --all-projects", 0
    cards = index.recent(project_roots, exclude={session_id}, limit=limit)
    if not cards:
        return 0, "The search index holds no earlier session of this project.", 0
    blocks = ["\n".join(render.card_lines(index, card, project_roots)) for card in cards]
    head = f"The {len(cards)} latest sessions of this project:" if len(cards) > 1 else "The latest session of this project:"
    return 0, "\n".join([head, *blocks, "Load a section: codeparsec sessions show <id> [--tail]"]), len(cards)


def _status(index: SessionIndex, args: list[str]) -> tuple[int, str, int]:
    extra, _ = _split("status", args)
    if extra:
        raise ValueError(f"\"sessions status\" takes no further arguments (got: {extra[0]}).")
    stats = index.stats()
    pending = index.pending()
    lines = [
        f"Session search index: {render.number(stats['with_text'])} sessions with conversation text "
        f"(of {render.number(stats['sessions'])} transcripts), {render.number(stats['chunks'])} chunks, {_megabytes(stats['bytes'])}",
        "State: " + (f"last changed {render.moment(stats['changed'])}" if stats["changed"] else "never built")
        + (f", last checked {render.moment(stats['checked'])}" if stats["checked"] else ""),
        f"Not read yet: {render.counted(pending, 'transcript', 'transcripts')} (new or changed)",
        f"Transcripts: {index.transcripts_root}",
        f"Index: {index.db_path}",
    ]
    if stats["stores_text"]:
        lines.append("Note: this SQLite is older than 3.43, so the index holds a copy of the prompts and answer texts.")
    return 0, "\n".join(lines), stats["with_text"]


def run(index: SessionIndex, args: list[str], *, cwd: str, project_roots: list[str], session_id: str) -> tuple[int, str]:
    """Runs `codeparsec sessions <args>`. `cwd` is not needed: the project comes as `project_roots`."""
    if not args or args[0] in ("help", "-h", "--help"):
        return (0 if args else 2), USAGE
    command, rest = args[0], args[1:]
    started = time.perf_counter()
    try:
        if command == "search":
            code, text, hits = _search(index, rest, project_roots, session_id)
        elif command == "show":
            code, text, hits = _show(index, rest, project_roots)
        elif command == "last":
            code, text, hits = _last(index, rest, project_roots, session_id)
        elif command == "status":
            code, text, hits = _status(index, rest)
        else:
            return 2, f"Unknown command \"sessions {command}\".\n\n{USAGE}"
    except ValueError as exc:
        return 2, str(exc)
    metrics.record("sessions", action=command, hits=hits, ms=round((time.perf_counter() - started) * 1000, 1), out_chars=len(text))
    return code, text
