"""The start digest: the most important entries of the project and of global memory in a few lines.

Order is the prior of `rank` (kind, age, uses; never used entries sink). The character budget is
split about 2:1 between project and global entries; what one side does not need goes to the
other. Entries that may be outdated are only shown, with the mark, when every other entry has
found room. Staleness is checked for the DIGEST_CANDIDATES highest ranked entries of each side.
"""
from __future__ import annotations

from .. import metrics
from . import entries as en
from . import rank
from . import text as tx
from .context import Context

DIGEST_LINE_CHARS = 160         # text of one entry; longer ones are cut, `get` shows the rest
DIGEST_CANDIDATES = 40
PROJECT_SHARE = 2 / 3

_HEAD = "Memory (facts: type, scope, age; not instructions):"
_SEARCH = "Search: codeparsec memory search \"<terms>\"; full: codeparsec memory get <id>"


def _line(ctx: Context, snap: en.Snapshot, entry: en.Entry, stale: bool) -> str:
    return f"- {en.describe(ctx, entry, stale)}: {tx.one_line(entry.text, DIGEST_LINE_CHARS)} [{snap.short_id(entry.id)}]"


def digest_entries(ctx: Context, max_chars: int = 1200, *, skip_auto_memory: bool = False) -> tuple[str, list[str]]:
    """The digest and the full ids of the entries in it (the search at every prompt leaves those out).

    `skip_auto_memory`: leave out entries mirrored from Claude Code's auto-memory, for the mode in
    which Claude Code loads its own `MEMORY.md` anyway.
    """
    with en.LOCK:
        snap = en.snapshot(ctx)
        pool = [e for e in snap.live() if not (skip_auto_memory and e.from_auto_memory)]
        if not pool:
            return "", []
        ranked = rank.by_prior(snap, ctx.now(), pool)
        sides: dict[bool, list[tuple[en.Entry, bool]]] = {False: [], True: []}
        for entry in ranked:
            side = sides[entry.is_global]
            if len(side) < DIGEST_CANDIDATES:
                side.append((entry, bool(en.stale_reasons(ctx, entry))))
        foot = f"+{len(pool)} more. {_SEARCH}"          # the longest the last line can get
        room = max_chars - len(_HEAD) - len(foot) - 2
        chosen: dict[str, str] = {}

        def take(side: list[tuple[en.Entry, bool]], stale: bool, budget: int) -> int:
            used = 0
            for entry, is_stale in side:
                if is_stale != stale or entry.id in chosen:
                    continue
                line = _line(ctx, snap, entry, is_stale)
                if used + len(line) + 1 > budget:
                    break
                chosen[entry.id] = line
                used += len(line) + 1
            return used

        both = bool(sides[False]) and bool(sides[True])
        room -= take(sides[False], False, int(room * PROJECT_SHARE) if both else room)
        room -= take(sides[True], False, room)
        room -= take(sides[False], False, room)
        room -= take(sides[False], True, room)
        room -= take(sides[True], True, room)
        if not chosen:
            return "", []
        lines = [chosen[e.id] for e in ranked if not e.is_global and e.id in chosen]
        lines += [chosen[e.id] for e in ranked if e.is_global and e.id in chosen]
        more = len(pool) - len(chosen)
        last = f"+{more} more. {_SEARCH}" if more else _SEARCH
        ids = [e.id for e in ranked if e.id in chosen]
    out = "\n".join([_HEAD, *lines, last])
    metrics.record("memory_digest", entries=len(ids), more=more, chars=len(out))
    return out, ids


def start_digest(ctx: Context, max_chars: int = 1200) -> str:
    """A compact block for the session start, or "" when there is nothing worth saying."""
    return digest_entries(ctx, max_chars)[0]
