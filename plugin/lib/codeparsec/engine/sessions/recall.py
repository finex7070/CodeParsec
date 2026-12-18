"""What the engine says about earlier sessions without being asked: the hint line per prompt, the context
for "continue where we left off", and the line for the start digest.

For an ordinary prompt only a hint line is given, never content: in the phase 0 measurement
(docs/phase0.md, section 13) 78 % of the hints above the threshold were relevant, but no rule
separated the hits well enough to inject content. The model loads a session itself when it needs it.
"""
from __future__ import annotations

import math
import re
import time
from typing import Sequence

from .. import metrics
from . import render, search
from .index import Card, SessionIndex, same_project

# The measured rule: S = sum of the rarity (IDF) of the distinct prompt words found in the best chunk
#                        + SAME_PROJECT_BONUS when the session ran in the same project
#                        - AGE_WEIGHT * log10(1 + age of the chunk in days)
MIN_INFORMATIVE_TERMS = 4   # shorter prompts are skipped; none of them had a relevant hit in the sample
SAME_PROJECT_BONUS = 6.0    # hits in the same project were relevant 48 % of the time, others 12 %
AGE_WEIGHT = 4.0            # a week costs 3.6 points, a month 6, half a year 9
HINT_THRESHOLD = 16.0       # a hint line is given from this score on
CANDIDATE_SESSIONS = 5      # sessions scored per prompt. The measurement scored only the best by BM25, so that
#                             one must pass the threshold; only then may a second session be named as well.

RESUME_ENTRY_SHARE = 0.45   # of the resume budget: the most one prompt or answer may take

_CONTINUE = re.compile(r"""(?ix)
      \b(?:letzte[nr]?|vorige[nr]?|vorherige[nr]?|gestrige[nr]?) \s+ (?:session|sitzung|chat|unterhaltung|gespr(?:ä|ae)ch)\b
    | \bwo \s+ (?:wir|ich) \s+ (?:\w+\s+){0,3}? (?:aufgeh(?:ö|oe)rt|stehen\s?geblieben|waren)\b
    | \bwo \s+ waren \s+ wir\b
    | \b(?:mach|mache|machen\s+wir|arbeite|arbeiten\s+wir) \s+ (?:bitte\s+)? (?:da|dort|daran) \s+ weiter\b
    | \b(?:da|dort|daran) \s+ weiter(?:machen|arbeiten)\b
    | \bweiter \s+ (?:wie|wo|von|ab) \s+ (?:gestern|vorhin|zuletzt|letzte[sm]?\s+mal|heute\s+(?:morgen|früh|frueh))\b
    | \b(?:continue|pick\s+up|resume|carry\s+on)\b .{0,40}? \bwhere \s+ (?:we|i) \s+ (?:left|stopped)\b
    | \bwhere \s+ (?:we|i) \s+ left \s+ off\b
    | \bwhere \s+ were \s+ we\b
    | \b(?:last|previous) \s+ (?:session|conversation|chat)\b
    | \bcontinue \s+ (?:from|with) \s+ (?:yesterday|last\s+time)\b
""")

# Words of the continue phrases themselves; they are no topic.
_INTENT_WORDS = frozenset("""
weiter weitermachen weiterarbeiten weitermachst aufgehort aufgehoert stehengeblieben geblieben stehen gestern vorhin zuletzt
letzte letzten letzter letztes vorige vorigen vorherige vorherigen gestrige gestrigen session sitzung chat unterhaltung gesprach
gespraech stand heute morgen fruh frueh arbeite arbeiten continue resume pick carry left off stopped last previous conversation
yesterday time where were
""".split())


def _record(action: str, hits: int, started: float, **fields: object) -> None:
    metrics.record("sessions", action=action, hits=hits, ms=round((time.perf_counter() - started) * 1000, 1), **fields)


def score(hit: search.Hit, in_project: bool, age_days: float) -> float:
    """S of the measured rule for the best chunk of a session."""
    return hit.idf_sum + (SAME_PROJECT_BONUS if in_project else 0.0) - AGE_WEIGHT * math.log10(1.0 + max(age_days, 0.0))


def hint_line(index: SessionIndex, card: Card, ts: float | None, in_project: bool) -> str:
    """One line, worded as a fact about the past and not as an instruction."""
    short = index.short_id(card.id)
    place = "this project" if in_project else "other project"
    topic = render.concern(card)
    about = f" on \"{topic}\"" if topic else ""
    return f"Earlier session {render.day(ts)} (ID {short}, {place}){about}. Optional: codeparsec sessions show {short}"


def prompt_hint(index: SessionIndex, prompt: str, *, project_roots: list[str], session_id: str,
                already: set[str], now: float | None = None, max_hits: int = 2) -> list[tuple[str, str]]:
    """Hint lines for earlier sessions that match the prompt: [(session id, line)], empty for most prompts.

    The running session, forked or resumed copies of it and the sessions in `already` (hinted
    earlier in this session) are never named.
    """
    started = time.perf_counter()
    text = prompt.strip()
    if not text or text.startswith("/"):
        _record("hint", 0, started, skipped=True)
        return []
    terms = search.analyse(index, text)
    if len(terms.informative) < MIN_INFORMATIVE_TERMS:
        _record("hint", 0, started, skipped=True)
        return []
    excluded = index.relatives(session_id) | set(already)
    hits = search.find(index, search.any_of(terms.query), exclude=excluded)[:CANDIDATE_SESSIONS]
    search.weigh(index, terms.query, hits)
    cards = index.cards(hit.session for hit in hits)
    moment = time.time() if now is None else now
    scored: list[tuple[float, search.Hit, Card, bool]] = []
    for place, hit in enumerate(hits):
        card = cards.get(hit.session)
        if card is None:
            continue
        in_project = same_project(card.cwds, project_roots)
        when = hit.ts if hit.ts is not None else card.last_ts
        age_days = (moment - when) / 86400 if when is not None else 0.0
        value = score(hit, in_project, age_days)
        if value >= HINT_THRESHOLD:
            scored.append((value, hit, card, in_project))
        elif place == 0:
            break                               # whether a prompt gets a hint at all is decided as it was measured
    scored.sort(key=lambda item: -item[0])
    result: list[tuple[str, str]] = []
    families: set[str] = set()
    for _, hit, card, in_project in scored:
        family = card.parent or card.id
        if family in families:
            continue                            # two copies of one conversation are one hit
        families.add(family)
        result.append((card.id, hint_line(index, card, hit.ts if hit.ts is not None else card.last_ts, in_project)))
        if len(result) >= max_hits:
            break
    _record("hint", len(result), started, skipped=False)
    return result


def continue_intent(prompt: str) -> bool:
    """True when the prompt asks to go on with earlier work ("mach da weiter", "letzte Session", …).

    A bare "weiter" or "mach weiter" is not enough: within a session it means the running task.
    """
    return bool(_CONTINUE.search(prompt))


def _pick(index: SessionIndex, prompt: str, project_roots: Sequence[str], session_id: str) -> tuple[Card | None, bool]:
    """The session to continue and whether a topic of the prompt chose it."""
    relatives = index.relatives(session_id)
    candidates = index.project_sessions(project_roots) - relatives
    if not candidates:
        return None, False
    topic = [term for term in search.analyse(index, prompt).informative if term not in _INTENT_WORDS][:search.MAX_QUERY_TERMS]
    if topic:
        hits = search.find(index, search.any_of(topic), only=candidates)[:CANDIDATE_SESSIONS]
        search.weigh(index, topic, hits)
        if hits:
            best = max(hits, key=lambda hit: (hit.idf_sum, -hit.rank))
            card = index.card(best.session)
            if card is not None:
                return card, True
    latest = index.recent(project_roots, exclude=relatives, limit=1)
    return (latest[0] if latest else None), False


def resume_context(index: SessionIndex, prompt: str, *, project_roots: list[str], session_id: str,
                   max_chars: int = 2400) -> str | None:
    """For the continue intent: the card of the session meant and the end of its conversation.

    A topic named in the prompt picks the best matching session of the same project, otherwise the
    most recent one counts. None when the project has no earlier session.
    """
    started = time.perf_counter()
    card, by_topic = _pick(index, prompt, project_roots, session_id)
    if card is None:
        _record("resume", 0, started)
        return None
    short = index.short_id(card.id)
    which = "topic match" if by_topic else "latest"
    head = [f"Earlier session of this project ({which}), local transcript:",
            *render.card_lines(index, card, project_roots)]
    foot = f"Full: codeparsec sessions show {short}"
    room = max(render.MIN_ENTRY_CHARS, max_chars - sum(len(line) + 1 for line in head) - len(foot) - 80)
    try:
        parts = list(render.blocks(index, card, render.tail_start(index, card, room), texts_only=True))
    except OSError:
        parts = []
    cap = max(200, int(room * RESUME_ENTRY_SHARE))
    chosen: list[str] = []
    used = 0
    first = 0
    for block in reversed(parts):
        text = block.render(cap, keep_end=True, note=False)
        if chosen and used + len(text) > room:
            break
        chosen.append(text)
        used += len(text) + 2
        first = block.entry
    lines = list(head)
    if chosen:
        lines += ["", f"Transcript end (from entry {first} of {card.entries}):", "\n\n".join(reversed(chosen))]
    else:
        lines += ["", "Transcript unreadable; card only."]
    lines += ["", foot]
    _record("resume", 1, started, by_topic=by_topic)
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[:max_chars - 1].rstrip() + "…"


def last_session_line(index: SessionIndex, *, project_roots: list[str], session_id: str) -> str | None:
    """One line for the start digest: when the last session of the project was, its concern, the files edited last."""
    latest = index.recent(project_roots, exclude=index.relatives(session_id), limit=1)
    if not latest:
        return None
    card = latest[0]
    line = f"Last session here: {render.moment(card.last_ts)} (ID {index.short_id(card.id)})"
    topic = render.concern(card)
    if topic:
        line += f", about \"{topic}\""
    if card.files:
        line += f", last edited: {', '.join(card.files[-3:])}"
    return line
