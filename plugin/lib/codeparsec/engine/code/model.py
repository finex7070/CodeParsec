"""What every language collector produces."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_WS = re.compile(r"\s+")


@dataclass
class Entry:
    kind: str                     # namespace, class, struct, interface, enum, record, trait, method, function, ctor, property, field, event, const, ...
    names: list[str]              # qualified names; several for `int a, b;`
    sig: str                      # one-line signature without body
    start: int                    # first line (1-based)
    end: int                      # last line
    depth: int                    # nesting, for indentation
    start_byte: int               # including leading doc comments
    end_byte: int
    public: bool = True
    is_type: bool = False
    ptypes: list[str] | None = None        # parameter types, to tell overloads apart
    attrs: list[tuple[str, str]] = field(default_factory=list)   # (name, full text)

    @property
    def name(self) -> str:
        return self.names[0].rsplit(".", 1)[-1]


def squash(text: str) -> str:
    return _WS.sub(" ", text).strip()


def strip_ws(text: str) -> str:
    return _WS.sub("", text)


def text_of(data: bytes, start: int, end: int) -> str:
    return data[start:end].decode("utf-8", "replace")


def head(node, data: bytes, body_types: frozenset[str], skip_types: frozenset[str] = frozenset()) -> str:
    """Text of a declaration up to its body, on one line."""
    kids = [c for c in node.children if c.type not in skip_types]
    if not kids:
        return squash(text_of(data, node.start_byte, node.end_byte))
    body = next((c for c in kids if c.type in body_types), None)
    end = body.start_byte if body is not None else node.end_byte
    return squash(text_of(data, kids[0].start_byte, end)).rstrip(";:{").rstrip()
