"""CSV and TSV: columns, types, counts and a few rows instead of the rows. The file is read as a stream."""
from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterator, TextIO

from . import textio
from .model import DataError, View

SAMPLE_ROWS = 3                 # rows shown in the overview
FILTER_ROWS = 20                # rows shown with --where
DISTINCT_CAP = 10_000           # distinct values counted exactly per column
CELL_MAX = 60
DELIMITERS = [",", ";", "\t", "|"]
DELIMITER_NAMES = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
_OPERATOR = re.compile(r"^(.*?)(!=|<=|>=|=|~|<|>)(.*)$", re.S)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}.*)?$|\d{1,2}\.\d{1,2}\.\d{4}(?: \d{2}:\d{2}.*)?$")
_DECIMAL_COMMA = re.compile(r"[+-]?\d+,\d+$")
_BOOLS = {"true", "false", "ja", "nein", "yes", "no"}

FIELD_LIMIT = 64 * 1024 * 1024  # a single cell may be this long before the parser gives up
SNIFF_CHARS = 65536


def _number(text: str, comma: bool) -> float | int | None:
    """The cell as a number, or None. Words like `nan` and IDs with leading zeros are not numbers."""
    first = text[:1]
    if not (first.isdigit() or first in "+-."):
        return None
    if len(text) > 1 and first == "0" and text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    if comma and _DECIMAL_COMMA.match(text):
        return float(text.replace(",", "."))
    return None


class Column:
    __slots__ = ("name", "empty", "kinds", "distinct", "overflow", "low", "high", "text_low", "text_high")

    def __init__(self, name: str):
        self.name = name
        self.empty = 0
        self.kinds: dict[str, int] = {}
        self.distinct: set[str] = set()
        self.overflow = False
        self.low: float | int | None = None
        self.high: float | int | None = None
        self.text_low: str | None = None
        self.text_high: str | None = None

    def add(self, cell: str, comma: bool) -> None:
        text = cell.strip()
        if not text:
            self.empty += 1
            return
        if not self.overflow:
            self.distinct.add(text)
            if len(self.distinct) > DISTINCT_CAP:
                self.overflow = True
                self.distinct = set()
        number = _number(text, comma)
        if number is not None:
            kind = "int" if isinstance(number, int) else "float"
            if self.low is None or number < self.low:
                self.low = number
            if self.high is None or number > self.high:
                self.high = number
        else:
            if text.lower() in _BOOLS:
                kind = "bool"
            elif text[0].isdigit() and _DATE.match(text):
                kind = "date"
            else:
                kind = "str"
            if self.text_low is None or text < self.text_low:
                self.text_low = text
            if self.text_high is None or text > self.text_high:
                self.text_high = text
        self.kinds[kind] = self.kinds.get(kind, 0) + 1

    def kind(self) -> str:
        kinds = self.kinds
        if not kinds:
            return "empty"
        if len(kinds) == 1:
            return next(iter(kinds))
        if set(kinds) == {"int", "float"}:
            return "float"
        ranked = sorted(kinds.items(), key=lambda item: -item[1])
        return "mixed (" + ", ".join(f"{name} {count}" for name, count in ranked) + ")"

    def line(self) -> str:
        distinct = f"> {DISTINCT_CAP}" if self.overflow else str(len(self.distinct))
        parts = [f"empty {self.empty}", f"distinct {distinct}"]
        numeric = set(self.kinds) <= {"int", "float"}
        if self.kinds and numeric:
            parts.append(f"min {self.low}, max {self.high}")
        elif self.text_low is not None and set(self.kinds) != {"bool"}:
            note = " (text values only)" if self.low is not None else ""
            parts.append(f"from {_cell(self.text_low, 30)!r} to {_cell(self.text_high or '', 30)!r} alphabetically{note}")
        return f"  {self.name}: {self.kind()}; " + ", ".join(parts)


def _cell(text: str, limit: int = CELL_MAX) -> str:
    text = text.replace("\r", " ").replace("\n", "⏎")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def detect_delimiter(sample: str, prefer: str | None = None) -> str:
    """The candidate that splits the first lines into the same number (more than one) of cells most often."""
    lines = [line for line in sample.splitlines() if line.strip()][:30]
    if len(lines) > 1 and len(sample) >= SNIFF_CHARS:
        lines = lines[:-1]                      # the sample may end in the middle of a line
    best, best_score = prefer or ",", 0.0
    for delimiter in ([prefer] if prefer else []) + [d for d in DELIMITERS if d != prefer]:
        try:
            widths = [len(row) for row in csv.reader(lines, delimiter=delimiter)]
        except csv.Error:
            continue
        if not widths or widths[0] < 2:
            continue
        same = sum(1 for width in widths if width == widths[0]) / len(widths)
        score = same * 1000 + widths[0]
        if score > best_score:
            best, best_score = delimiter, score
    return best


def _looks_like_header(row: list[str], comma: bool) -> bool:
    cells = [cell.strip() for cell in row]
    return bool(cells) and all(cells) and len(set(cells)) == len(cells) and all(_number(cell, comma) is None for cell in cells)


class Condition:
    def __init__(self, text: str):
        match = _OPERATOR.match(text)
        if not match or not match.group(1).strip():
            raise ValueError(f"--where needs <column><operator><value> with =, !=, ~, <, >, <= or >=; got: {text!r}.")
        self.column = match.group(1).strip()
        self.op = match.group(2)
        self.value = match.group(3).strip()
        self.index = -1

    def test(self, cell: str, comma: bool) -> bool:
        cell = cell.strip()
        op = self.op
        if op == "~":
            return self.value.lower() in cell.lower()
        left, right = _number(cell, comma), _number(self.value, comma)
        numeric = left is not None and right is not None
        if op in ("=", "!="):
            same = left == right if numeric else cell.lower() == self.value.lower()
            return same if op == "=" else not same
        if not cell or (right is not None and left is None):
            return False                        # empty and non-numeric cells are neither smaller nor larger
        a, b = (left, right) if numeric else (cell, self.value)
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]      # type: ignore[operator]


def _pick(name: str, header: list[str]) -> int:
    lowered = [column.strip().lower() for column in header]
    if name.lower() in lowered:
        return lowered.index(name.lower())
    if name.isdigit() and 1 <= int(name) <= len(header):
        return int(name) - 1
    shown = ", ".join(header[:40]) + (", …" if len(header) > 40 else "")
    raise DataError(f"There is no column {name!r}. Available: {shown}")


class _Counter:
    """Counts the characters that pass through to the CSV parser."""

    def __init__(self, fh: TextIO):
        self.fh = fh
        self.chars = 0

    def __iter__(self) -> Iterator[str]:
        for line in self.fh:
            self.chars += len(line)
            yield line


def view(path: Path, tab: bool, where: list[Condition], columns: list[str] | None, rows: int | None,
         delimiter: str | None, header: bool) -> View:
    fh, encoding = textio.open_stream(path)
    with fh:
        sample = fh.read(SNIFF_CHARS)
        fh.seek(0)
        if delimiter is None:
            delimiter = detect_delimiter(sample, "\t" if tab else None)
        comma = delimiter != ","
        counter = _Counter(fh)
        csv.field_size_limit(FIELD_LIMIT)
        reader = csv.reader(counter, delimiter=delimiter)
        try:
            first = next(reader, None)
            while first is not None and not any(cell.strip() for cell in first):
                first = next(reader, None)      # blank lines before the table
            if first is None:
                raise DataError("The file is empty.")
            if first and first[0].startswith("\ufeff"):
                first[0] = first[0][1:]
            has_header = header and _looks_like_header(first, comma)
            names = [cell.strip() for cell in first] if has_header else [f"column{i + 1}" for i in range(len(first))]
            selected = [_pick(name, names) for name in columns] if columns else list(range(len(names)))
            for condition in where:
                condition.index = _pick(condition.column, names)
            stats = [Column(names[index]) for index in selected]
            width = len(names)
            limit = rows if rows is not None else (FILTER_ROWS if where else SAMPLE_ROWS)
            kept: list[tuple[int, list[str]]] = []
            total = matched = ragged = 0
            ragged_line = 0

            def take(row: list[str], line: int) -> None:
                nonlocal total, matched, ragged, ragged_line
                if not row:
                    return
                total += 1
                if len(row) != width:
                    ragged += 1
                    ragged_line = ragged_line or line
                    if len(row) < width:
                        row = row + [""] * (width - len(row))
                if any(not condition.test(row[condition.index], comma) for condition in where):
                    return
                matched += 1
                if len(kept) < limit:
                    kept.append((line, [row[index] for index in selected]))
                if not where:
                    for column, index in zip(stats, selected):
                        column.add(row[index], comma)

            if not has_header:
                take(first, reader.line_num)
            for row in reader:
                take(row, reader.line_num)
        except csv.Error as exc:
            raise DataError(f"CSV unreadable: {exc} (line {reader.line_num}).") from None

    name = "TSV" if delimiter == "\t" else "CSV"
    kind = (f"{name}, delimiter {DELIMITER_NAMES.get(delimiter, repr(delimiter))}, {encoding}, "
            f"{total} {'row' if total == 1 else 'rows'}, {width} {'column' if width == 1 else 'columns'}")
    lines: list[str] = []
    if not has_header:
        lines.append("No header row detected; the columns are named column1, column2, …" if header else "Read without header row (--no-header).")
    head = " | ".join(names[index] for index in selected)
    if where:
        lines.append(f"{matched} of {total} rows match {' and '.join(c.column + c.op + c.value for c in where)}.")
        if kept:
            lines.append(f"  line: {head}")
            lines += [f"  {line}: " + " | ".join(_cell(cell) for cell in cells) for line, cells in kept]
        if matched > len(kept):
            lines.append(f"  … +{matched - len(kept)} more hits; more with --rows <N>, fewer columns with --columns.")
    else:
        lines.append(f"Columns ({len(selected)}{f' of {width}' if len(selected) != width else ''}):")
        lines += [column.line() for column in stats]
        if kept:
            lines.append(f"First {len(kept)} rows (file line: {head}):" if len(kept) > 1 else f"First row (file line: {head}):")
            lines += [f"  {line}: " + " | ".join(_cell(cell) for cell in cells) for line, cells in kept]
    if ragged:
        lines.append(f"{ragged} {'row has' if ragged == 1 else 'rows have'} a different cell count than the header row "
                     f"(first at line {ragged_line}); missing cells count as empty.")
    return View(kind, lambda _depth: lines, counter.chars, "csv")


def conditions(texts: list[str]) -> list[Condition]:
    return [Condition(text) for text in texts]

