"""Tolerant parser for Unity's YAML (scenes, prefabs, assets).

Unity writes a restricted YAML that standard parsers reject (document tags like `!u!1 &123 stripped`,
repeated anchors) and that hand-merged files bend further. This parser knows only what Unity writes:
block mappings and sequences, flow mappings and sequences on one or several lines, quoted and plain
scalars. Lines it cannot place are skipped and counted, never fatal. All scalars stay text.
"""
from __future__ import annotations

import re
from typing import Any

from .model import DataError

_HEADER = re.compile(r"^--- !u!(\d+) &(-?\d+)( stripped)?[^\n]*\n", re.M)
_KEY_ITEM = re.compile(r"^[^\s{\[\'\"&*!|>#][^:]*:( |$)")
_DQ_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)")
_DQ_MAP = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " ", "_": " "}
_MAX_CONTINUATION = 200_000         # lines an unclosed quote or bracket may swallow


def is_unity_yaml(head: bytes) -> bool:
    """Judged by the first bytes. Hand-merged files may lack the %YAML lines and start with a document header."""
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    if head.startswith(b"--- !u!"):
        return True
    return head.startswith(b"%YAML") and b"!u!" in head[:200]      # callers pass at least the first 200 bytes


class Doc:
    """One YAML document: a GameObject, a component, a settings object."""
    __slots__ = ("class_id", "file_id", "stripped", "type", "data", "raw_len")

    def __init__(self, class_id: int, file_id: int, stripped: bool, type_: str, data: dict, raw_len: int):
        self.class_id, self.file_id, self.stripped = class_id, file_id, stripped
        self.type, self.data, self.raw_len = type_, data, raw_len


def _dq_unescape(match: re.Match[str]) -> str:
    escape = match.group(1)
    if escape[0] in "ux" and len(escape) > 1:
        try:
            return chr(int(escape[1:], 16))
        except ValueError:
            return escape
    return _DQ_MAP.get(escape, escape)


def _split_top(text: str) -> list[str]:
    """Split a flow body at its top-level commas."""
    out: list[str] = []
    depth, quote, start, i, n = 0, None, 0, 0, len(text)
    while i < n:
        char = text[i]
        if quote:
            if char == "\\" and quote == '"':
                i += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        elif char == "," and depth == 0:
            out.append(text[start:i])
            start = i + 1
        i += 1
    tail = text[start:]
    if tail.strip():
        out.append(tail)
    return out


def parse_scalar(value: str) -> Any:
    if not value:
        return ""
    first = value[0]
    if first == "{" and value[-1] == "}":
        inner = value[1:-1]
        out: dict[str, Any] = {}
        if not inner.strip():
            return out
        simple = "{" not in inner and "[" not in inner and '"' not in inner and "'" not in inner
        for part in (inner.split(",") if simple else _split_top(inner)):
            key, sep, item = part.partition(": ")
            if not sep:
                key = key.rstrip().rstrip(":")
            out[key.strip()] = item.strip() if simple else parse_scalar(item.strip())
        return out
    if first == "[" and value[-1] == "]":
        inner = value[1:-1]
        if not inner.strip():
            return []
        return [parse_scalar(part.strip()) for part in _split_top(inner)]
    if first == "'" and len(value) >= 2 and value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if first == '"' and len(value) >= 2 and value[-1] == '"':
        return _DQ_ESCAPE.sub(_dq_unescape, value[1:-1])
    return value


def _closed(value: str) -> bool:
    first = value[0]
    if first == "'":
        return len(value) >= 2 and value[1:].replace("''", "").endswith("'")
    if first == '"':
        if len(value) < 2 or value[-1] != '"':
            return False
        j, backslashes = len(value) - 2, 0
        while j >= 1 and value[j] == "\\":
            backslashes += 1
            j -= 1
        return backslashes % 2 == 0
    if first == "{":
        return value.count("{") <= value.count("}")
    if first == "[":
        return value.count("[") <= value.count("]")
    return True


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_item(content: str) -> bool:
    return content.startswith("- ") or content == "-"


class _Parser:
    """Parses the body of one document. `skipped` counts the lines that fit nowhere."""

    def __init__(self, lines: list[str]):
        self.lines = lines
        self.n = len(lines)
        self.i = 0
        self.skipped = 0

    def parse(self) -> dict:
        out: dict = {}
        while self.i < self.n:
            line = self.lines[self.i]
            if not line.strip():
                self.i += 1
                continue
            before = self.i
            node = self.block(_indent(line))
            if isinstance(node, dict):
                out.update(node)
            if self.i == before:                # no progress: skip the line, stay tolerant
                self.i += 1
                self.skipped += 1
        return out

    def block(self, indent: int) -> Any:
        return self.seq(indent) if _is_item(self.lines[self.i][indent:]) else self.map(indent)

    def map(self, indent: int) -> dict:
        out: dict = {}
        lines, n = self.lines, self.n
        while self.i < n:
            line = lines[self.i]
            content = line.lstrip(" ")
            if not content:
                self.i += 1
                continue
            at = len(line) - len(content)
            if at < indent:
                break
            if at > indent:                     # stray deeper line
                self.i += 1
                self.skipped += 1
                continue
            if content[0] == "-" and (content == "-" or content[1] == " "):
                break
            cut = content.find(": ")
            if cut >= 0:
                key, value = content[:cut], content[cut + 2:].strip()
            else:
                stripped = content.rstrip()
                if not stripped.endswith(":"):
                    self.i += 1
                    self.skipped += 1
                    continue
                key, value = stripped[:-1], ""
            self.i += 1
            out[key] = self.value(value, indent)
        return out

    def value(self, value: str, indent: int) -> Any:
        if value:
            return self.scalar(value, indent)
        lines, n = self.lines, self.n
        j = self.i
        while j < n and not lines[j].strip():
            j += 1
        if j < n:
            line = lines[j]
            content = line.lstrip(" ")
            at = len(line) - len(content)
            if at > indent:
                self.i = j
                return self.block(at)
            if at == indent and _is_item(content):      # Unity writes sequences at the indent of their key
                self.i = j
                return self.seq(indent)
        return ""

    def scalar(self, value: str, indent: int) -> Any:
        """`value` is the text on the key's line; continuation lines are consumed."""
        lines, n = self.lines, self.n
        first = value[0]
        if first in "\"'{[":
            if not _closed(value):
                parts = [value]
                guard = 0
                while self.i < n and guard < _MAX_CONTINUATION:
                    nxt = lines[self.i].strip()
                    self.i += 1
                    guard += 1
                    if not nxt:
                        parts.append("\n")
                    else:
                        escaped_break = first == '"' and parts[-1].endswith("\\")
                        if escaped_break:
                            parts[-1] = parts[-1][:-1]
                        elif parts[-1] != "\n":
                            parts.append(" ")
                        parts.append(nxt)
                    if _closed("".join(parts)) if nxt else False:
                        break
                value = "".join(parts)
            return parse_scalar(value)
        # plain scalar: continuation lines are indented deeper than the key
        if self.i < n:
            line = lines[self.i]
            deeper = line.startswith(" " * (indent + 1)) and line.strip()
            if deeper or (not line.strip() and self._blank_then_deeper(indent)):
                parts = [value]
                while self.i < n:
                    line = lines[self.i]
                    stripped = line.strip()
                    if not stripped:
                        if self._blank_then_deeper(indent):
                            parts.append("\n")
                            self.i += 1
                            continue
                        break
                    if _indent(line) <= indent:
                        break
                    parts.append(stripped)
                    self.i += 1
                return " ".join(parts)
        return value

    def _blank_then_deeper(self, indent: int) -> bool:
        lines, n = self.lines, self.n
        j = self.i
        while j < n and not lines[j].strip():
            j += 1
        return j < n and j != self.i and _indent(lines[j]) > indent

    def seq(self, indent: int) -> list:
        out: list = []
        lines, n = self.lines, self.n
        while self.i < n:
            line = lines[self.i]
            content = line.lstrip(" ")
            if not content:
                self.i += 1
                continue
            at = len(line) - len(content)
            if at != indent or not _is_item(content):
                if at > indent:
                    self.i += 1
                    self.skipped += 1
                    continue
                break
            rest = content[2:].strip() if len(content) > 1 else ""
            if rest == "":
                self.i += 1
                out.append(self.value("", indent))
            elif rest[0] == "-" and (rest == "-" or rest[1:2] == " "):
                lines[self.i] = " " * (indent + 2) + rest       # nested sequence: re-read the rest as its first item
                out.append(self.seq(indent + 2))
            elif _KEY_ITEM.match(rest):
                lines[self.i] = " " * (indent + 2) + rest       # mapping item: re-read the rest as its first key
                out.append(self.map(indent + 2))
            else:
                self.i += 1
                out.append(self.scalar(rest, indent))
        return out


def parse_documents(text: str) -> tuple[list[Doc], int]:
    """All documents of a Unity YAML text and the number of lines the parser could not place."""
    if not text.lstrip("\ufeff").startswith(("%YAML", "--- !u!")):
        raise DataError("Not Unity YAML (the %YAML header line is missing).")
    headers = list(_HEADER.finditer(text))
    docs: list[Doc] = []
    skipped = 0
    for k, match in enumerate(headers):
        end = headers[k + 1].start() if k + 1 < len(headers) else len(text)
        lines = text[match.end():end].split("\n")
        if lines and lines[0].endswith("\r"):
            lines = [line.rstrip("\r") for line in lines]
        parser = _Parser(lines)
        root = parser.parse()
        skipped += parser.skipped
        type_name, data = "?", {}
        if root:
            type_name = next(iter(root))
            data = root[type_name] if isinstance(root[type_name], dict) else {}
        docs.append(Doc(int(match.group(1)), int(match.group(2)), bool(match.group(3)), type_name, data, end - match.start()))
    return docs, skipped
