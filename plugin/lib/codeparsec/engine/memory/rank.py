"""One scoring function for `search`, the start digest and the search at every prompt. No model, no index.

    score(entry, query) = relevance + file bonus + prior

relevance   Sum over the distinct informative words of the query that occur in the entry (title,
            text, tags, anchor file names and symbols) of their rarity. rarity(t) = idf(t) / idf of
            a term that occurs in one entry, with idf(t) = ln(1 + (N - df + 0.5) / (df + 0.5)) over
            the N live entries of the project and global memory. So rarity is 1 for a term only
            one entry has and falls towards 0 for a term every entry has; relevance counts
            "rare-term equivalents" and hardly depends on how many entries there are. N is taken
            as at least IDF_MIN_ENTRIES: a handful of entries says little about what is rare, and
            without the floor two entries on one topic would halve each other's weight. An
            identifier of the query that is not in the entry as a whole counts through its parts,
            each at PART_WEIGHT, at most 1 in total.
file bonus  FILE_BONUS when an anchor of the entry is one of the files being worked on.
prior       KIND_WEIGHT[kind]
            + PROJECT_BONUS for an entry of the project (not global)
            + RECENCY_BONUS * 0.5 ** (age / RECENCY_HALF_LIFE_DAYS)
            + USE_BONUS * min(1, log2(1 + uses) / log2(1 + USE_SATURATION)) * 0.5 ** (days since last use / USE_HALF_LIFE_DAYS)
            - UNUSED_PENALTY * (1 - 0.5 ** (age / UNUSED_HALF_LIFE_DAYS)) for an entry never read with `get`

Without a query (digest, `list`) the order is the prior alone. `search` keeps every entry with
relevance above 0. The search at every prompt (`recall.prompt_hits`) is stricter, see there.

Limits. With few entries rarity cannot be estimated: every shared word counts as fairly rare. The
constants are set by judgement and by the crafted cases in the tests, not measured on real use;
that is still open (see the checklist in the plan). There is no phrase or word-order matching and only a crude suffix
stripper (see `text`).
"""
from __future__ import annotations

import math

from .entries import Entry, Snapshot

IDF_MIN_ENTRIES = 50
PART_WEIGHT = 0.5
FILE_BONUS = 1.0
PROJECT_BONUS = 0.5
RECENCY_BONUS = 0.3
RECENCY_HALF_LIFE_DAYS = 30.0
USE_BONUS = 0.3
USE_SATURATION = 15                 # uses from which the use bonus is full
USE_HALF_LIFE_DAYS = 90.0
UNUSED_PENALTY = 0.3
UNUSED_HALF_LIFE_DAYS = 60.0
KIND_WEIGHT = {"convention": 0.2, "decision": 0.2, "open": 0.15, "bugfix": 0.1, "insight": 0.1, "concept": 0.0}

_DAY = 86400.0
Groups = list[tuple[str, tuple[str, ...]]]


def idf(df: int, n: int) -> float:
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def _norm_path(path: str) -> str:
    return path.replace("\\", "/").casefold().strip("/")


class Scorer:
    """Scores the live entries of one snapshot at one moment."""

    def __init__(self, snap: Snapshot, now: float, recent_files: list[str] | None = None):
        self.df, live = snap.document_frequency()
        self.n = max(live, IDF_MIN_ENTRIES)
        self.now = now
        self._unit = idf(1, self.n)
        self._rarity: dict[str, float] = {}
        self._recent = [_norm_path(p) for p in (recent_files or []) if p]

    def rarity(self, term: str) -> float:
        value = self._rarity.get(term)
        if value is None:
            df = self.df.get(term, 0)
            value = self._rarity[term] = idf(df, self.n) / self._unit if df else 0.0
        return value

    def relevance(self, groups: Groups, entry: Entry) -> tuple[float, int]:
        """Rare-term equivalents the entry shares with the query, and how many query words matched."""
        terms = entry.terms
        total, matched = 0.0, 0
        for whole, parts in groups:
            if whole in terms:
                total += self.rarity(whole)
                matched += 1
            elif parts:
                share = sum(PART_WEIGHT * self.rarity(p) for p in parts if p in terms)
                if share:
                    total += min(1.0, share)
                    matched += 1
        return total, matched

    def file_bonus(self, entry: Entry) -> float:
        if not self._recent or not entry.anchors:
            return 0.0
        for anchor in entry.anchors:
            path = _norm_path(anchor.path)
            if any(recent == path or recent.endswith("/" + path) for recent in self._recent):
                return FILE_BONUS
        return 0.0

    def prior(self, entry: Entry) -> float:
        age = max(0.0, self.now - entry.created) / _DAY
        value = KIND_WEIGHT.get(entry.kind, 0.0) + RECENCY_BONUS * 0.5 ** (age / RECENCY_HALF_LIFE_DAYS)
        if not entry.is_global:
            value += PROJECT_BONUS
        uses = entry.node["uses"]
        if uses > 0:
            last = entry.last_used
            idle = max(0.0, self.now - (last if last is not None else entry.created)) / _DAY
            strength = min(1.0, math.log2(1 + uses) / math.log2(1 + USE_SATURATION))
            value += USE_BONUS * strength * 0.5 ** (idle / USE_HALF_LIFE_DAYS)
        else:
            value -= UNUSED_PENALTY * (1.0 - 0.5 ** (age / UNUSED_HALF_LIFE_DAYS))
        return value

    def score(self, groups: Groups, entry: Entry) -> tuple[float, float, int]:
        """(score, relevance including the file bonus, matched query words)."""
        relevance, matched = self.relevance(groups, entry)
        relevance += self.file_bonus(entry)
        return relevance + self.prior(entry), relevance, matched


def by_prior(snap: Snapshot, now: float, entries: list[Entry] | None = None) -> list[Entry]:
    """Entries in the order of the digest and of `list`: highest prior first, newer first on a tie."""
    scorer = Scorer(snap, now)
    pool = snap.live() if entries is None else entries
    return sorted(pool, key=lambda e: (-scorer.prior(e), -e.created, e.id))


def search(snap: Snapshot, now: float, groups: Groups, entries: list[Entry] | None = None,
           recent_files: list[str] | None = None) -> list[tuple[Entry, float, float, int]]:
    """Entries that share a word with the query as (entry, score, relevance, matched), best first."""
    if not groups:
        return []
    scorer = Scorer(snap, now, recent_files)
    hits = []
    for entry in (snap.live() if entries is None else entries):
        relevance, matched = scorer.relevance(groups, entry)
        if matched:
            relevance += scorer.file_bonus(entry)
            hits.append((entry, relevance + scorer.prior(entry), relevance, matched))
    hits.sort(key=lambda hit: (-hit[1], -hit[0].created, hit[0].id))
    return hits
