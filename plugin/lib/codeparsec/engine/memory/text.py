"""Words, labels and small text helpers shared by the memory modules.

Normalisation for matching: lower-case (casefold), umlauts written out (ä → ae), identifiers such
as `PlayerController` or `snake_case` split into their parts with the whole kept, German and
English stop words dropped, and a crude suffix stripper (one of -en -er -es -e -n -s from words of
five or more letters) so that "Zeilenenden" and "Zeilenende" meet. It is not a real stemmer:
irregular forms and compounds do not meet.
"""
from __future__ import annotations

import calendar
import re
import time

# Schema kind -> label, and the words `--type` accepts (German and English).
KIND_LABEL = {"decision": "decision", "convention": "convention", "bugfix": "bugfix", "insight": "insight",
              "open": "open", "concept": "concept"}
KIND_WORDS = {
    "entscheidung": "decision", "decision": "decision",
    "konvention": "convention", "convention": "convention", "regel": "convention", "rule": "convention",
    "bug": "bugfix", "bugfix": "bugfix", "fix": "bugfix", "fehler": "bugfix",
    "erkenntnis": "insight", "insight": "insight",
    "offen": "open", "open": "open", "todo": "open",
    "konzept": "concept", "concept": "concept",
}
TYPE_CHOICES = "decision|convention|bugfix|insight|open|concept"

STALE_MARK = "possibly stale"

_STOP = frozenset("""
aber alle allem allen aller alles als also am an ander andere anderen auch auf aus bei beim bin bis bist bitte da
dabei dafuer damit dann das dass dazu dein deine dem den denn der des dessen dich die dies diese diesem diesen dieser
dieses dir doch dort du durch eben ein eine einem einen einer eines einfach er es etwa etwas euch fuer ganz gar geht
gegen gerade gibt habe haben hat hatte hier hin ich ihm ihn ihr ihre im immer in ins ist ja jede jedem jeden jeder
jedes jetzt kann kannst kein keine keinem keinen keiner koennen koennte machen macht mach mal man mehr mein meine mich
mir mit muss muessen nach nicht nichts noch nochmal nun nur ob oder ohne schon sehr sein seine sich sie sind so soll
sollen sollte sondern ueber um und uns unser unter viel vom von vor wann war waere warum was weil welche welcher
welches wenn wer werden wie wieder will wir wird wo wohl wollen wuerde zu zum zur zwar zwischen gerne bzw
a about after again all also am an and any are as at be because been before being but by can cannot could did do does
doing done down each for from get got had has have having he her here him his how i if in into is it its just let me
more most my no nor not now of off on once one only or other our out over please same she should so some such than
that the their them then there these they this those through to too under until up us very was we were what when
where which while who why will with would you your yours
""".split())

_RAW_WORD = re.compile(r"\w+")
_PART = re.compile(r"[A-ZÄÖÜ]+(?![a-zäöüß])|[A-ZÄÖÜ]?[a-zäöüß]+|\d+|[^\W\d_]+")
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_SUFFIXES = ("en", "er", "es", "e", "n", "s")


def fold(word: str) -> str:
    return word.casefold().translate(_UMLAUTS)


def _stem(word: str) -> str:
    if len(word) >= 5 and word.isalpha():
        for suffix in _SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                return word[:-len(suffix)]
    return word


def _keep(word: str) -> bool:
    if len(word) < 2 or word in _STOP:
        return False
    return not (word.isdigit() and len(word) < 3)


_WORDS: dict[str, tuple[str, tuple[str, ...]] | None] = {}      # raw word -> group; words repeat a lot
_MAX_WORDS = 50000


def _group(raw: str) -> tuple[str, tuple[str, ...]] | None:
    raw = raw.strip("_")
    pieces = [fold(p) for chunk in raw.split("_") for p in _PART.findall(chunk)]
    if len(pieces) <= 1:
        word = fold(raw)
        return (_stem(word), ()) if _keep(word) else None
    whole = fold(raw)
    parts = tuple(dict.fromkeys(_stem(p) for p in pieces if _keep(p) and len(p) >= 3))
    return (whole, parts) if parts or _keep(whole) else None


def groups(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """The informative words of a text in order, each as (whole, parts). Parts are empty for plain words."""
    out: list[tuple[str, tuple[str, ...]]] = []
    for raw in _RAW_WORD.findall(text):
        try:
            group = _WORDS[raw]
        except KeyError:
            if len(_WORDS) >= _MAX_WORDS:
                _WORDS.clear()
            group = _WORDS[raw] = _group(raw)
        if group is not None:
            out.append(group)
    return out


def terms(text: str) -> set[str]:
    """Every term a text can be found by: wholes and parts."""
    found: set[str] = set()
    for whole, parts in groups(text):
        found.add(whole)
        found.update(parts)
    return found


def query_groups(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Distinct informative words of a query."""
    seen: dict[str, tuple[str, ...]] = {}
    for whole, parts in groups(text):
        seen.setdefault(whole, parts)
    return list(seen.items())


_NOT_WORD = re.compile(r"[\W_]+")


def duplicate_key(text: str) -> str:
    """Two texts with the same key count as the same entry: case, punctuation and spacing do not matter."""
    return _NOT_WORD.sub(" ", text.casefold()).strip()


def one_line(text: str, limit: int = 0) -> str:
    line = " ".join(text.split())
    if limit and len(line) > limit:
        line = line[:max(1, limit - 1)].rstrip() + "…"
    return line


def age(seconds: float) -> str:
    days = int(max(0.0, seconds) // 86400)
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


def stamp(moment: float) -> str:
    """UTC in the store's format, so that strings sort like the moments they name."""
    whole = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(moment))
    return f"{whole}.{int((moment % 1) * 1_000_000):06d}Z"


def parse_stamp(value: str) -> float | None:
    """Seconds since the epoch for a stamp in the store's format (`2026-01-31T12:00:00.000000Z`), else None."""
    try:
        whole = calendar.timegm((int(value[0:4]), int(value[5:7]), int(value[8:10]),
                                 int(value[11:13]), int(value[14:16]), int(value[17:19])))
        digits = value[20:].rstrip("Z")
        return whole + (int(digits) / 10 ** len(digits) if digits.isdigit() else 0.0)
    except (ValueError, OverflowError, IndexError):
        return None
