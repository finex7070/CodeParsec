"""Searching the index: which words of a text are worth searching, and the best chunk per session.

The raw FTS rank (BM25) only orders the chunks. Whether a hit is relevant is decided in `recall`
from the rarity of the words that the best chunk really contains.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import textclean
from .index import SessionIndex

MAX_DF_SHARE = 0.05         # a word in more than 5 % of all chunks says nothing about a topic
MAX_QUERY_TERMS = 12        # the rarest words of a prompt are searched, not all of them
ROW_LIMIT = 300             # chunks taken from the FTS ranking before grouping by session
MIN_TERM_CHARS = 3


@dataclass
class Terms:
    candidates: list[str]                       # distinct words of the text that are no stop words
    informative: list[str]                      # of those: known to the index and rare enough, rarest first

    @property
    def query(self) -> list[str]:
        return self.informative[:MAX_QUERY_TERMS]


@dataclass
class Hit:
    """The best matching chunk of one session."""
    session: str
    rowid: int
    entry: int
    role: str
    ts: float | None
    pos: int
    rank: float                                 # BM25 of the chunk; smaller is better
    chunks: int = 1                             # matching chunks of the session among the ranked rows
    matched: list[str] = field(default_factory=list)
    idf_sum: float = 0.0


def candidates(text: str) -> list[str]:
    """Distinct words worth looking up: no stop words, no short words, no short numbers."""
    found: dict[str, None] = {}
    for token in textclean.tokens(textclean.clean(text)):
        if len(token) < MIN_TERM_CHARS or token in textclean.STOP or (token.isdigit() and len(token) < 4):
            continue
        found.setdefault(token)
    return list(found)


def analyse(index: SessionIndex, text: str) -> Terms:
    words = candidates(text)
    ceiling = MAX_DF_SHARE * index.chunk_total()
    informative = [word for word in words if 0 < index.doc_freq(word) <= ceiling]
    informative.sort(key=index.doc_freq)
    return Terms(words, informative)


def idf(index: SessionIndex, term: str) -> float:
    """Rarity of a word, as BM25 weighs it: about 10 for a word in one of 20,000 chunks, 3 at the 5 % ceiling."""
    count = index.doc_freq(term)
    return math.log((index.chunk_total() - count + 0.5) / (count + 0.5) + 1.0)


def quoted(term: str, prefix: bool = False) -> str:
    return '"' + term.replace('"', "") + '"' + ("*" if prefix else "")


def any_of(terms: Sequence[str], prefix: bool = False) -> str:
    return " OR ".join(quoted(term, prefix) for term in terms)


def find(index: SessionIndex, match: str, *, exclude: Iterable[str] = (), only: Iterable[str] | None = None,
         since: float | None = None, until: float | None = None, limit_rows: int = ROW_LIMIT) -> list[Hit]:
    """The best chunk of every session that matches the FTS expression, best session first.

    `exclude` and `only` are session ids, `since` and `until` are times; all are applied before the row
    limit, so a long excluded session cannot push everything else out of the ranking.
    """
    sql = "SELECT rowid, rank FROM chunk WHERE chunk MATCH ?"
    args: list = [match]
    excluded = sorted(set(exclude))
    if excluded:
        sql += " AND rowid NOT IN (SELECT id FROM chunk_meta WHERE session IN (SELECT value FROM json_each(?)))"
        args.append(json.dumps(excluded))
    if only is not None or since is not None or until is not None:
        conditions = []
        if only is not None:
            conditions.append("session IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(sorted(set(only))))
        if since is not None:
            conditions.append("ts >= ?")
            args.append(since)
        if until is not None:
            conditions.append("ts < ?")
            args.append(until)
        # The unary plus keeps the full-text match in the lead. Without it SQLite walks the allowed rows and
        # asks the FTS table for each of them: a second instead of milliseconds on 20,000 chunks.
        sql += f" AND +rowid IN (SELECT id FROM chunk_meta WHERE {' AND '.join(conditions)})"
    sql += " ORDER BY rank LIMIT ?"
    args.append(limit_rows)
    ranked = index.query(sql, args)
    if not ranked:
        return []
    meta = {row[0]: row for row in index.query(
        "SELECT id, session, entry, role, ts, pos FROM chunk_meta WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps([rowid for rowid, _ in ranked]),))}
    best: dict[str, Hit] = {}
    for rowid, rank in ranked:
        row = meta.get(rowid)
        if row is None:
            continue                            # removed between the two reads
        hit = best.get(row[1])
        if hit is None:
            best[row[1]] = Hit(row[1], rowid, row[2], row[3], row[4], row[5], rank)
        else:
            hit.chunks += 1
    return list(best.values())


def weigh(index: SessionIndex, terms: Sequence[str], hits: Sequence[Hit]) -> None:
    """Fills in which of the terms each hit's chunk contains, and the sum of their rarity."""
    if not hits or not terms:
        return
    rowids = json.dumps([hit.rowid for hit in hits])
    by_row = {hit.rowid: hit for hit in hits}
    for hit in hits:
        hit.matched, hit.idf_sum = [], 0.0
    for term in terms:
        weight = idf(index, term)
        for (rowid,) in index.query(
                "SELECT rowid FROM chunk WHERE chunk MATCH ? AND rowid IN (SELECT value FROM json_each(?))",
                (quoted(term), rowids)):
            by_row[rowid].matched.append(term)
            by_row[rowid].idf_sum += weight
