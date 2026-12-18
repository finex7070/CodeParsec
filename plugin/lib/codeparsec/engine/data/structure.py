"""Generic views of parsed data (dicts, lists, scalars): structure, full subtree, path access and search."""
from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from typing import Any, Iterator

from .model import DataError

DEFAULT_DEPTH = 4
FOLD_MIN = 4                # lists of containers with at least this many entries are folded into a pattern
EXAMPLES = 2                # entries shown below a folded pattern
STR_MAX = 80                # longer strings are cut to length and start in the structure view
FULL_STR_MAX = 2000         # the same limit below --path
INLINE_MAX = 100            # small containers are written on one line up to this width
INLINE_ITEMS = 8            # and up to this many entries
FULL_INLINE_MAX = 160       # the same below --path, where nothing may be left out
FULL_INLINE_ITEMS = 60
SHAPE_KEYS = 12             # keys named in a pattern
SHAPE_DEPTH = 3
SHAPE_SAMPLE = 5000         # entries a pattern is derived from
MANY_KEYS = 60              # objects with more keys show only the first KEYS_SHOWN
KEYS_SHOWN = 40
MAP_FOLD_MIN = 8            # objects used as a map (same-shaped values) are folded from this many keys
PAD = "  "

WILDCARD = object()
_BASE64 = re.compile(r"[A-Za-z0-9+/_\-\s]+={0,2}\s*")
_HEX = re.compile(r"[0-9a-fA-F]+")
_PLAIN_KEY = re.compile(r"[^\s.\[\]\"']+")


# ---------------------------------------------------------------------------------------------- scalars

def type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (datetime.date, datetime.time)):
        return "date"
    if isinstance(value, (bytes, bytearray)):
        return "bytes"
    return type(value).__name__


def _long_kind(text: str) -> str:
    head = text[:400]
    if text.startswith("data:") and ";base64," in head:
        return "base64"
    if " " in head.strip():
        return "str"
    if _HEX.fullmatch(head):
        return "hex"
    if _BASE64.fullmatch(head):
        return "base64"
    return "str"


def scalar(value: Any, limit: int = STR_MAX) -> str:
    """One value on one line. Long strings and embedded blocks become kind, length and start."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        if len(value) > limit:
            start = json.dumps(value[:40], ensure_ascii=False)[:-1]
            return f"{_long_kind(value)}({len(value)}) {start}…\""
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (bytes, bytearray)):
        return f"bytes({len(value)})"
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    return str(value)


def _is_container(value: Any) -> bool:
    return isinstance(value, (dict, list))


# ---------------------------------------------------------------------------------------------- patterns

def shape(value: Any, depth: int = SHAPE_DEPTH) -> str:
    """Type pattern of a value, e.g. `{id: int, tags: [str]}`."""
    return _merge([value], depth)


def _merge(values: list, depth: int) -> str:
    """Pattern that covers all the values: scalar types, then one merged object and one merged list pattern."""
    parts: list[str] = []
    dicts: list[dict] = []
    lists: list[list] = []
    for value in values:
        if isinstance(value, dict):
            dicts.append(value)
        elif isinstance(value, list):
            lists.append(value)
        else:
            name = type_name(value)
            if name not in parts:
                parts.append(name)
    if "null" in parts and len(parts) > 1:      # null last: `str|null`
        parts.remove("null")
        parts.append("null")
    if dicts:
        parts.insert(0, _dict_shape(dicts, depth))
    if lists:
        parts.insert(1 if dicts else 0, _list_shape(lists, depth))
    return "|".join(parts)


def _dict_shape(dicts: list[dict], depth: int) -> str:
    if depth <= 0:
        return "{…}"
    seen: dict[str, int] = {}
    for item in dicts:
        for key in item:
            seen[key] = seen.get(key, 0) + 1
    if not seen:
        return "{}"
    parts = []
    for key in list(seen)[:SHAPE_KEYS]:
        optional = "?" if seen[key] < len(dicts) else ""
        parts.append(f"{key}{optional}: {_merge([item[key] for item in dicts if key in item], depth - 1)}")
    if len(seen) > SHAPE_KEYS:
        parts.append(f"…+{len(seen) - SHAPE_KEYS}")
    return "{" + ", ".join(parts) + "}"


def _list_shape(lists: list[list], depth: int) -> str:
    items: list = []
    for one in lists:
        items.extend(one[:SHAPE_SAMPLE - len(items)])
        if len(items) >= SHAPE_SAMPLE:
            break
    if not items:
        return "[]"
    if depth <= 0:
        return "[…]"
    return "[" + _merge(items, depth - 1) + "]"


def _same_shaped(values: list) -> bool:
    """Whether objects share most of their keys, so that one pattern describes them honestly."""
    dicts = [value for value in values[:SHAPE_SAMPLE] if isinstance(value, dict)]
    if len(dicts) != min(len(values), SHAPE_SAMPLE):
        return all(isinstance(value, list) for value in values[:SHAPE_SAMPLE])
    union: set[str] = set()
    common: set[str] | None = None
    for item in dicts:
        keys = set(item)
        union |= keys
        common = keys if common is None else common & keys
    return bool(union) and len(common or ()) * 2 >= len(union)


def inline(value: Any, limit: int = INLINE_MAX, str_limit: int = STR_MAX, items: int = INLINE_ITEMS) -> str | None:
    """The value on one line, or None when it does not fit, has too many entries or nests too deep."""
    text = _inline(value, 2, limit, str_limit, items)
    return text if text is not None and len(text) <= limit else None


def _inline(value: Any, depth: int, limit: int, str_limit: int, items: int) -> str | None:
    if isinstance(value, dict):
        if not value:
            return "{}"
        if depth <= 0 or len(value) > items:
            return None
        parts = []
        size = 0
        for key, item in value.items():
            text = _inline(item, depth - 1, limit, str_limit, items)
            if text is None:
                return None
            parts.append(f"{key}: {text}")
            size += len(parts[-1]) + 2
            if size > limit:
                return None
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        if depth <= 0 or len(value) > items:
            return None
        parts = []
        size = 0
        for item in value:
            text = _inline(item, depth - 1, limit, str_limit, items)
            if text is None:
                return None
            parts.append(text)
            size += len(text) + 2
            if size > limit:
                return None
        return "[" + ", ".join(parts) + "]"
    return scalar(value, str_limit)


# ---------------------------------------------------------------------------------------------- structure view

@dataclass
class Rendered:
    lines: list[str]
    cut: bool = False           # deeper content was left out because of the depth limit


class _Structure:
    def __init__(self, depth: int, fold: bool):
        self.depth = depth
        self.fold = fold
        self.lines: list[str] = []
        self.cut = False

    def node(self, label: str, value: Any, indent: int, left: int) -> None:
        pad = PAD * indent
        if isinstance(value, dict):
            self._dict(label, value, pad, indent, left)
        elif isinstance(value, list):
            self._list(label, value, pad, indent, left)
        else:
            self.lines.append(f"{pad}{label}: {scalar(value)}")

    def _dict(self, label: str, value: dict, pad: str, indent: int, left: int) -> None:
        if not value:
            self.lines.append(f"{pad}{label}: {{}}")
            return
        short = inline(value)
        if short is not None:
            self.lines.append(f"{pad}{label}: {short}")
            return
        if left <= 0:
            keys = ", ".join(str(key) for key in list(value)[:6]) + (", …" if len(value) > 6 else "")
            self.lines.append(f"{pad}{label}: {{{_count(len(value), 'key', 'keys')}: {keys}}} ⤵")
            self.cut = True
            return
        items = list(value.items())
        if self.fold and len(items) >= MAP_FOLD_MIN and all(isinstance(v, dict) for _, v in items) \
                and _same_shaped([v for _, v in items]):
            self.lines.append(f"{pad}{label}: {{×{len(items)} keys}} each {_merge([v for _, v in items], SHAPE_DEPTH)}")
            for key, item in items[:EXAMPLES]:
                self.node(str(key), item, indent + 1, left - 1)
            rest = [str(key) for key, _ in items[EXAMPLES:]]
            self.lines.append(f"{pad}{PAD}… +{len(rest)} more: {', '.join(rest[:8])}{', …' if len(rest) > 8 else ''}")
            return
        self.lines.append(f"{pad}{label}:")
        self.children(value, indent + 1, left - 1)

    def children(self, value: dict, indent: int, left: int) -> None:
        items = list(value.items())
        shown = items if not self.fold or len(items) <= MANY_KEYS else items[:KEYS_SHOWN]
        for key, item in shown:
            self.node(str(key), item, indent, left)
        if len(shown) < len(items):
            rest = [str(key) for key, _ in items[len(shown):]]
            self.lines.append(f"{PAD * indent}… +{len(rest)} more keys: {', '.join(rest[:12])}{', …' if len(rest) > 12 else ''}")

    def _list(self, label: str, value: list, pad: str, indent: int, left: int) -> None:
        if not value:
            self.lines.append(f"{pad}{label}: []")
            return
        short = inline(value)
        if short is not None:
            self.lines.append(f"{pad}{label}: {short}")
            return
        count = len(value)
        if not any(_is_container(item) for item in value):
            examples = ", ".join(scalar(item, 30) for item in value[:3])
            self.lines.append(f"{pad}{label}: [×{count}] {_merge(value[:SHAPE_SAMPLE], 1)}, e.g. {examples}{', …' if count > 3 else ''}")
            return
        folded = self.fold and count >= FOLD_MIN
        if not folded and left > 0:
            self.lines.append(f"{pad}{label}: [×{count}]")
            for index, item in enumerate(value):
                self.node(f"[{index}]", item, indent + 1, left - 1)
            return
        note = "" if count <= SHAPE_SAMPLE else f" (pattern from the first {SHAPE_SAMPLE})"
        differ = "" if _same_shaped(value) else " (entries differ in shape)"
        self.lines.append(f"{pad}{label}: [×{count}] {_merge(value[:SHAPE_SAMPLE], SHAPE_DEPTH)}{note}{differ}")
        if left <= 0:
            self.cut = True
            return
        for index, item in enumerate(value[:EXAMPLES]):
            self.node(f"[{index}]", item, indent + 1, left - 1)
        if count > EXAMPLES:
            self.lines.append(f"{pad}{PAD}… +{count - EXAMPLES} more")


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def structure(value: Any, depth: int = DEFAULT_DEPTH, fold: bool = True) -> Rendered:
    """Keys, types, nesting, list sizes and a few examples instead of the content."""
    view = _Structure(depth, fold)
    if isinstance(value, dict) and value:
        view.children(value, 0, depth - 1)
    else:
        view.node("(root)", value, 0, depth)
    return Rendered(view.lines, view.cut)


def cut_note(depth: int) -> str:
    return f"⤵ = deeper content left out (depth {depth}). More: --depth <N> | --path <path>."


# ---------------------------------------------------------------------------------------------- full subtree

def full(value: Any, indent: int = 0, str_limit: int = FULL_STR_MAX) -> list[str]:
    """The whole subtree, nothing folded. Only very long strings are cut, unless the value itself is one."""
    if not _is_container(value):
        return [PAD * indent + (scalar(value, 10 ** 9) if indent == 0 else scalar(value, str_limit))]
    short = _full_inline(value, str_limit)
    if short is not None:
        return [PAD * indent + short]
    lines: list[str] = []
    _full(value, indent, str_limit, lines)
    return lines


def _full(value: Any, indent: int, str_limit: int, lines: list[str]) -> None:
    pad = PAD * indent
    if isinstance(value, dict):
        for key, item in value.items():
            short = _full_inline(item, str_limit)
            if short is None:
                lines.append(f"{pad}{key}:")
                _full(item, indent + 1, str_limit, lines)
            else:
                lines.append(f"{pad}{key}: {short}")
    else:
        for item in value:
            short = _full_inline(item, str_limit)
            if short is None:
                start = len(lines)
                _full(item, indent + 1, str_limit, lines)
                lines[start] = pad + "- " + lines[start][len(pad) + len(PAD):]
            else:
                lines.append(f"{pad}- {short}")


def _full_inline(value: Any, str_limit: int) -> str | None:
    """Scalars and small containers on one line, complete."""
    if not _is_container(value):
        return scalar(value, str_limit)
    return inline(value, FULL_INLINE_MAX, str_limit, FULL_INLINE_ITEMS)


# ---------------------------------------------------------------------------------------------- paths

_SEGMENT = re.compile(r"""\[(?:(-?\d+)|(\*)|"((?:[^"\\]|\\.)*)"|'([^']*)')\]|\.?([^.\[\]]+)|(\.)""")


def parse_path(text: str) -> list:
    """`a.b[3].c`, `a["key.with.dots"]`, `list[*].name` -> segments (str, int or WILDCARD)."""
    text = text.strip()
    segments: list = []
    if text in ("", ".", "$"):
        return segments
    pos = 0
    while pos < len(text):
        match = _SEGMENT.match(text, pos)
        if not match or match.end() == pos or match.group(6):
            raise DataError(f"Path unreadable from position {pos + 1}: {text!r}. Form: a.b[3].c, a[\"x.y\"], list[*].name")
        index, star, double, single, plain = match.group(1, 2, 3, 4, 5)
        if index is not None:
            segments.append(int(index))
        elif star:
            segments.append(WILDCARD)
        elif double is not None:
            segments.append(re.sub(r"\\(.)", r"\1", double))
        elif single is not None:
            segments.append(single)
        else:
            segments.append(plain.strip())
        pos = match.end()
    return segments


def join_path(base: str, segment: Any) -> str:
    if isinstance(segment, int):
        return f"{base}[{segment}]"
    key = str(segment)
    if not _PLAIN_KEY.fullmatch(key):
        return f"{base}[{json.dumps(key, ensure_ascii=False)}]"
    return f"{base}.{key}" if base else key


def resolve(value: Any, segments: list) -> list[tuple[str, Any]]:
    """All values a path reaches, each with its concrete path. Raises DataError naming what exists instead."""
    found = [("", value)]
    for segment in segments:
        nxt: list[tuple[str, Any]] = []
        problem = ""
        for base, current in found:
            try:
                nxt.extend(_step(base, current, segment))
            except DataError as exc:
                problem = problem or str(exc)
        if not nxt:
            raise DataError(problem or "The path leads nowhere.")
        found = nxt
    return found


def _step(base: str, current: Any, segment: Any) -> list[tuple[str, Any]]:
    where = base or "the root"
    if segment is WILDCARD:
        if isinstance(current, list):
            return [(join_path(base, index), item) for index, item in enumerate(current)]
        if isinstance(current, dict):
            return [(join_path(base, key), item) for key, item in current.items()]
        raise DataError(f"[*] does not fit: {where} holds a single value ({type_name(current)}).")
    if isinstance(segment, int):
        if isinstance(current, list):
            if -len(current) <= segment < len(current):
                index = segment % len(current)
                return [(join_path(base, index), current[index])]
            raise DataError(f"No index {segment} under {where} (list with {_count(len(current), 'entry', 'entries')}).")
        if segment in (0, -1):                  # a single XML element is not a list; [0] still means it
            return [(base, current)]
        raise DataError(f"{where} holds no list but {_what(current)}.")
    if isinstance(current, dict):
        if segment in current:
            return [(join_path(base, segment), current[segment])]
        lowered = [key for key in current if str(key).lower() == segment.lower()]
        if len(lowered) == 1:
            return [(join_path(base, lowered[0]), current[lowered[0]])]
        keys = ", ".join(str(key) for key in list(current)[:30]) + (", …" if len(current) > 30 else "")
        raise DataError(f"No key {segment!r} under {where}. Available: {keys}")
    if isinstance(current, list):               # a key applied to a list reaches into every entry that has it
        out: list[tuple[str, Any]] = []
        for index, item in enumerate(current):
            if isinstance(item, dict) and segment in item:
                out.append((join_path(join_path(base, index), segment), item[segment]))
        if out:
            return out
        raise DataError(f"{where} holds a list with {_count(len(current), 'entry', 'entries')}; "
                        f"no entry has the key {segment!r}. Single entries: {base}[0]")
    raise DataError(f"{where} holds {_what(current)}, there is nothing below it.")


def _what(value: Any) -> str:
    if isinstance(value, dict):
        return f"an object with {_count(len(value), 'key', 'keys')}"
    if isinstance(value, list):
        return f"a list with {_count(len(value), 'entry', 'entries')}"
    return f"a single value ({type_name(value)})"


# ---------------------------------------------------------------------------------------------- search

def _walk(value: Any) -> Iterator[tuple[str, str | None, Any]]:
    """(path, key or None, value) for every node below the root, without recursion."""
    stack: list[tuple[str, str | None, Any]] = [("", None, value)]
    while stack:
        path, key, current = stack.pop()
        if path:
            yield path, key, current
        if isinstance(current, dict):
            for child_key in reversed(list(current)):
                stack.append((join_path(path, str(child_key)), str(child_key), current[child_key]))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                stack.append((join_path(path, index), None, current[index]))


def find(value: Any, needle: str, keys: bool = True, values: bool = True) -> tuple[int, list[str]]:
    """Paths whose key or value contains the text (case-insensitive). Many hits at the same place in
    same-shaped entries are folded: the first three in full, the rest as a count."""
    low = needle.lower()
    groups: dict[str, list] = {}         # general path -> [count, first hits]
    total = 0
    for path, key, current in _walk(value):
        hit = keys and key is not None and low in key.lower()
        if not hit and values and not _is_container(current):
            text = current if isinstance(current, str) else scalar(current)
            hit = low in text.lower()
        if not hit:
            continue
        total += 1
        group = groups.setdefault(re.sub(r"\[\d+\]", "[*]", path), [0, []])
        group[0] += 1
        if group[0] <= 3:
            group[1].append(f"{path} = {scalar(current, 160)}" if not _is_container(current) else f"{path}: {shape(current, 2)}")
    lines: list[str] = []
    for general, (count, hits) in groups.items():
        lines.extend(hits)
        if count > 3:
            lines.append(f"{PAD}… +{count - 3} more hits under {general}")
    return total, lines
