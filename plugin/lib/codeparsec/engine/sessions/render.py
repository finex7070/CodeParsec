"""Turns index rows and transcript lines into the texts the model reads: session cards and sections.

Sections are read from the transcript file at the byte position the index holds. Tool calls shrink to
one line, tool results are left out, and everything passes the secret redaction before it is cut.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Sequence

from ...core import redaction
from . import textclean, transcript
from .index import Card, SessionIndex, same_project, searchable

CONCERN_CHARS = 80          # the first prompt in hint lines and cards
TOOL_RUN_SHOWN = 3          # of a longer run of tool calls: the first two and the last
MIN_ENTRY_CHARS = 400

ROLE_NAMES = {"user": "User", "assistant": "Claude"}


def day(ts: float | None) -> str:
    return time.strftime("%d.%m.%Y", time.localtime(ts)) if ts is not None else "no date"


def moment(ts: float | None) -> str:
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts)) if ts is not None else "no time"


def number(value: int) -> str:
    return f"{value:,}"


def counted(value: int, one: str, many: str) -> str:
    return f"{number(value)} {one if value == 1 else many}"


def project_label(card: Card, project_roots: Sequence[str]) -> str:
    return "this project" if same_project(card.cwds, project_roots) else "other project"


def concern(card: Card, limit: int = CONCERN_CHARS) -> str:
    """The first prompt of the session, redacted and then cut."""
    return textclean.cut(redaction.redact(card.concern)[0], limit)


def time_range(card: Card) -> str:
    if card.first_ts is None or card.last_ts is None:
        return moment(card.first_ts or card.last_ts)
    if day(card.first_ts) == day(card.last_ts):
        return f"{moment(card.first_ts)} to {time.strftime('%H:%M', time.localtime(card.last_ts))}"
    return f"{moment(card.first_ts)} to {moment(card.last_ts)}"


def card_lines(index: SessionIndex, card: Card, project_roots: Sequence[str]) -> list[str]:
    """The session card: when, where, what it was about, which files were edited."""
    head = [index.short_id(card.id), time_range(card), project_label(card, project_roots)]
    if card.branch:
        head.append(f"Branch {card.branch}")
    head.append(f"{card.entries} entries" if card.entries != 1 else "1 entry")
    lines = [" · ".join(head), f"  Concern: {concern(card, 200) or '(no user prompt)'}"]
    if card.first_cwd:
        more = len(card.cwds) - 1
        lines.append(f"  Folder: {card.first_cwd}" + (f" (and {more} more)" if more > 0 else ""))
    if card.files:
        lines.append(f"  Edited: {', '.join(card.files)}")
    if card.parent:
        lines.append(f"  Copy (resumed or forked) of {index.short_id(card.parent)}")
    return lines


def shorten(text: str, limit: int, keep_end: bool = False) -> tuple[str, int]:
    """Cuts a text to `limit` characters and returns it with the number of characters left out.

    With `keep_end` the middle goes instead of the end: a closing answer names what is still open last.
    """
    if len(text) <= limit:
        return text, 0
    if keep_end:
        half = limit // 2
        return text[:half].rstrip() + "\n[…]\n" + text[-half:].lstrip(), len(text) - 2 * half
    return text[:limit].rstrip(), len(text) - limit


@dataclass
class Block:
    """One prompt or answer of a section, or a run of tool calls between two of them."""
    entry: int                  # 0 for a run of tool calls
    role: str
    ts: float | None
    text: str                   # redacted, not cut
    marked: bool = False

    def render(self, limit: int, keep_end: bool = False, note: bool = True) -> str:
        if not self.entry:
            return self.text
        body, left_out = shorten(self.text, limit, keep_end)
        if left_out and note:
            body += f"\n… [cut, {left_out} characters left out; in full with --from {self.entry} and a larger --budget]"
        elif left_out and not keep_end:
            body += " …"
        stamp = f", {moment(self.ts)}" if self.ts is not None else ""
        mark = "  ← hit" if self.marked else ""
        return f"[{self.entry}] {ROLE_NAMES.get(self.role, self.role)}{stamp}:{mark}\n{body}"


def _tool_block(calls: list[tuple[str, str]]) -> Block:
    lines = [f"[Tool {name}: {summary}]" if summary else f"[Tool {name}]" for name, summary in calls]
    if len(lines) > TOOL_RUN_SHOWN:
        lines = [*lines[:TOOL_RUN_SHOWN - 1], f"[… {len(lines) - TOOL_RUN_SHOWN} more tool calls]", lines[-1]]
    return Block(0, "tool", None, redaction.redact("\n".join(lines))[0])


def start_position(index: SessionIndex, card: Card, entry: int) -> tuple[int, int]:
    """Byte position to read from for the given entry, and the entry number of the first text there.

    Uses the position from the index when the file still has a matching line there, else the start of the file.
    """
    path = Path(card.file)
    for number_, pos, _, _ in index.entries(card.id):
        if number_ == entry:
            line = transcript.line_at(path, pos)
            if line is not None and line.text and searchable(line.text):
                return pos, entry
            break
    return 0, 1


def blocks(index: SessionIndex, card: Card, first_entry: int = 1, texts_only: bool = False,
           marked: int = 0) -> Iterator[Block]:
    """The session from the given entry on, in order. Raises OSError when the transcript cannot be read."""
    pos, entry = start_position(index, card, first_entry)
    entry -= 1
    calls: list[tuple[str, str]] = []
    for _, _, line in transcript.read_lines(Path(card.file), pos):
        if line is None:
            continue
        if line.text and searchable(line.text):
            entry += 1
            if entry >= first_entry:
                if calls and not texts_only:
                    yield _tool_block(calls)
                calls = []
                yield Block(entry, line.role, line.ts, redaction.redact(line.text)[0], entry == marked)
        if entry >= first_entry:
            calls.extend(line.tools)
    if calls and not texts_only:
        yield _tool_block(calls)


def entry_cap(limit_chars: int) -> int:
    return max(MIN_ENTRY_CHARS, limit_chars // 2)


@dataclass
class Section:
    texts: list[str]
    first: int = 0              # first and last entry shown
    last: int = 0
    resume: int | None = None   # entry to continue from when the budget did not hold everything


def forward(parts: Iterator[Block], limit_chars: int) -> Section:
    """The blocks in order, up to the budget."""
    section = Section([])
    used = 0
    cap = entry_cap(limit_chars)
    full = False
    for block in parts:
        text = block.render(cap)
        if full or (section.texts and used + len(text) > limit_chars):
            if block.entry:
                section.resume = block.entry
                break
            full = True                         # a run of tool calls at the cut: stop at the next entry
            continue
        section.texts.append(text)
        used += len(text) + 2
        if block.entry:
            section.first = section.first or block.entry
            section.last = block.entry
    return section


def backward(parts: list[Block], limit_chars: int) -> Section:
    """The last blocks that fit the budget, in order."""
    chosen: list[tuple[Block, str]] = []
    used = 0
    cap = entry_cap(limit_chars)
    for block in reversed(parts):
        text = block.render(cap)
        if chosen and used + len(text) > limit_chars:
            break
        chosen.append((block, text))
        used += len(text) + 2
    while chosen and not chosen[-1][0].entry:
        chosen.pop()                            # tool calls of an entry that is not shown
    chosen.reverse()
    numbers = [block.entry for block, _ in chosen if block.entry]
    return Section([text for _, text in chosen], numbers[0] if numbers else 0, numbers[-1] if numbers else 0)


def tail_start(index: SessionIndex, card: Card, limit_chars: int) -> int:
    """Entry from which the rest of the session roughly fills the budget (estimated from the indexed lengths)."""
    cap = entry_cap(limit_chars)
    used = 0
    start = 1
    for entry, _, chars, _ in reversed(index.entries(card.id)):
        start = entry
        used += min(chars, cap) + 40
        if used > limit_chars:
            break
    return start


def snippet(card: Card, pos: int, terms: Sequence[str], width: int = 160) -> str | None:
    """A redacted stretch of the entry at `pos` around the first of the terms; None when it cannot be read."""
    line = transcript.line_at(Path(card.file), pos)
    if line is None or not line.text:
        return None
    text = textclean.one_line(redaction.redact(line.text)[0])
    at = 0
    for match in textclean.WORD.finditer(text):
        word = textclean.fold(match.group())
        if any(word.startswith(term) for term in terms):
            at = match.start()
            break
    start = max(0, at - width // 3)
    if start:
        space = text.find(" ", start)
        start = space + 1 if 0 <= space < at else start
    piece = text[start:start + width]
    if start + width < len(text):
        piece = piece.rsplit(" ", 1)[0] if " " in piece[width // 2:] else piece
        piece += " …"
    return ("… " if start else "") + piece
