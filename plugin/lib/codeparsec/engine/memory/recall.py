"""Memory at every prompt: the few entries that clearly belong to what the user just wrote.

Scoring is `rank` (see there). An entry is injected only when
  - the prompt has at least PROMPT_MIN_TERMS informative words and is not a slash command,
  - at least PROMPT_MIN_MATCHES of them occur in the entry, and
  - relevance plus file bonus reaches PROMPT_THRESHOLD rare-term equivalents: three words that
    hardly any other entry has, or two of them plus an anchor at a file being worked on.
Most prompts get nothing. The threshold is a first setting, not measured on real prompts; tuning it
on a populated memory is still open. Very long prompts (pasted logs) share words with an entry by chance
more easily; only the first PROMPT_SCAN_CHARS characters are looked at.

Every line states a fact with its provenance ("Memory (convention, project, 3 days ago): …"),
never an instruction. Short entries come verbatim, longer ones as their title or first words
with the command that shows the rest.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .. import metrics
from . import entries as en
from . import rank
from . import text as tx
from .context import Context

PROMPT_MIN_TERMS = 4            # informative words a prompt needs to be searched at all
PROMPT_MIN_MATCHES = 2          # of them must occur in the entry
PROMPT_THRESHOLD = 2.5          # rare-term equivalents (relevance + file bonus) an entry needs
PROMPT_SCAN_CHARS = 4000
VERBATIM_MAX_CHARS = 200        # longer entries are injected as one line with their id
POINTER_HEADLINE_CHARS = 100


@dataclass
class Hit:
    id: str
    line: str
    score: float


def verbatim_line(ctx: Context, entry: en.Entry) -> str:
    return f"Memory ({en.describe(ctx, entry)}): {tx.one_line(entry.text)}"


def pointer_line(ctx: Context, snap: en.Snapshot, entry: en.Entry) -> str:
    return (f"Memory ({en.describe(ctx, entry)}): {entry.headline(POINTER_HEADLINE_CHARS)} "
            f"(codeparsec memory get {snap.short_id(entry.id)})")


def prompt_hits(ctx: Context, prompt: str, exclude_ids: set[str], *, max_entries: int = 3, max_chars: int = 500,
                recent_files: list[str] | None = None) -> list[Hit]:
    """Entries worth injecting for this prompt, best first; usually none.

    `exclude_ids`: full ids already injected in this session or shown in the start digest.
    `max_chars` bounds the lines together.
    """
    text = prompt.strip()[:PROMPT_SCAN_CHARS]
    if not text or text.startswith("/"):
        return []
    groups = tx.query_groups(text)
    if len(groups) < PROMPT_MIN_TERMS:
        return []
    out: list[Hit] = []
    with en.LOCK:
        snap = en.snapshot(ctx)
        used = 0
        for entry, score, relevance, matched in rank.search(snap, ctx.now(), groups, None, recent_files):
            if len(out) >= max_entries:
                break
            if entry.id in exclude_ids or matched < PROMPT_MIN_MATCHES or relevance < PROMPT_THRESHOLD:
                continue
            line = verbatim_line(ctx, entry)
            if len(tx.one_line(entry.text)) > VERBATIM_MAX_CHARS or used + len(line) > max_chars:
                line = pointer_line(ctx, snap, entry)
            if used + len(line) > max_chars:
                continue
            out.append(Hit(entry.id, line, score))
            used += len(line) + 1
    if out:
        metrics.record("memory_recall", hits=len(out), chars=sum(len(h.line) for h in out))
    return out


# Casual wording that asks to keep something for later. The explicit "merke dir" is left to the skill.
_EXPLICIT = re.compile(r"\b(?:merk(?:e|t|en)?\s+(?:dir|euch|es\s+dir)|remember\s+(?:this|that)|memorize)\b", re.I)
_CASUAL = re.compile(r"""(?ix)
    \b(?:
        ab\s+(?:jetzt|sofort|heute|nun) | von\s+(?:nun|jetzt)\s+an
      | in\s+zukunft | (?:zu)?k(?:ü|ue)nftig
      | vergiss\s+(?:bitte\s+)?(?:das\s+|es\s+)?(?:nicht|nie) | nicht\s+vergessen
      | denk(?:e)?\s+(?:bitte\s+)?(?:immer\s+)?(?:daran|dran)
      | from\s+now\s+on | going\s+forward | in\s+(?:the\s+)?future | from\s+here\s+on
      | (?:don'?t|do\s+not|never)\s+forget | keep\s+in\s+mind
      | grunds(?:ä|ae)tzlich\s+(?:immer|nie)
    )\b""")
# "always …" / "immer …" only as the start of a statement: "warum ist das immer so?" asks, it does not tell.
_RULE_START = re.compile(r"(?i)(?:^|[.!:;]\s+)(?:(?:bitte|please)\s+)?(?:immer|niemals|nie|always|never)\b")


def wants_to_remember(prompt: str) -> bool:
    """True for casual wording such as "ab jetzt immer …", "in Zukunft", "künftig", "vergiss nicht",
    "from now on", "always …". False for the explicit "merke dir" (the skill handles it) and for questions.
    """
    text = prompt.strip()
    if not text or text.startswith("/") or _EXPLICIT.search(text):
        return False
    if _CASUAL.search(text):
        return True
    return bool(_RULE_START.search(text)) and not text.endswith("?")
