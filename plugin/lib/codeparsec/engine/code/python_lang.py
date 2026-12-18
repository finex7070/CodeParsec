"""Python collector: classes, functions and methods. Bodies of functions are not descended into."""
from __future__ import annotations

from .model import Entry, head, squash, strip_ws, text_of

_BODY = frozenset({"block"})


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        return None
    out = []
    for p in params.children:
        if p.type in ("identifier", "typed_parameter", "default_parameter", "typed_default_parameter",
                      "list_splat_pattern", "dictionary_splat_pattern"):
            name = text_of(data, p.start_byte, p.end_byte).split(":")[0].split("=")[0]
            out.append(strip_ws(name))
    return out


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []

    def add(node, outer, depth: int, scope: list[str]) -> Entry | None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return None
        name = text_of(data, name_node.start_byte, name_node.end_byte)
        is_class = node.type == "class_definition"
        decorators = [squash(text_of(data, d.start_byte, d.end_byte)) for d in outer.children if d.type == "decorator"] if outer is not node else []
        sig = " ".join(decorators + [head(node, data, _BODY)])
        entry = Entry(
            kind="class" if is_class else ("method" if scope else "function"),
            names=[".".join(scope + [name])], sig=sig,
            start=outer.start_point[0] + 1, end=node.end_point[0] + 1, depth=depth,
            start_byte=outer.start_byte, end_byte=node.end_byte,
            public=not name.startswith("_") or (name.startswith("__") and name.endswith("__")),
            is_type=is_class, ptypes=None if is_class else _param_types(node, data),
        )
        entries.append(entry)
        return entry

    def walk(node, depth: int, scope: list[str]) -> None:
        for c in node.children:
            outer = c
            if c.type == "decorated_definition":
                c = c.child_by_field_name("definition") or c
            if c.type == "class_definition":
                e = add(c, outer, depth, scope)
                body = c.child_by_field_name("body")
                if e is not None and body is not None:
                    walk(body, depth + 1, scope + [e.name])
            elif c.type == "function_definition":
                add(c, outer, depth, scope)

    walk(root, 0, [])
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""
