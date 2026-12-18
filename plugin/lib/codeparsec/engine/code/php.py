"""PHP collector: namespaces, classes, interfaces, traits, enums, functions and class members."""
from __future__ import annotations

from .model import Entry, head, squash, strip_ws, text_of

TYPE_DECLS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "trait_declaration": "trait",
    "enum_declaration": "enum",
}
MEMBER_DECLS = {
    "method_declaration": "method",
    "property_declaration": "property",
    "const_declaration": "const",
    "enum_case": "case",
    "use_declaration": "use",
}
_BODY = frozenset({"compound_statement", "declaration_list", "enum_declaration_list"})
_SKIP = frozenset({"attribute_list"})
_NON_PUBLIC = {"private", "protected"}


def _names(node, data: bytes, kind: str) -> list[str]:
    n = node.child_by_field_name("name")
    if n is not None:
        return [text_of(data, n.start_byte, n.end_byte)]
    out = []
    for c in node.children:
        if c.type in ("property_element", "const_element"):
            first = c.children[0] if c.children else c
            out.append(text_of(data, first.start_byte, first.end_byte))
    if out:
        return out
    return [squash(text_of(data, node.start_byte, node.end_byte)).rstrip(";")[:60]]


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        return None
    out = []
    for p in params.children:
        if p.type in ("simple_parameter", "variadic_parameter", "property_promotion_parameter"):
            t = p.child_by_field_name("type")
            out.append(strip_ws(text_of(data, t.start_byte, t.end_byte)) if t else "mixed")
    return out


def _signature(node, data: bytes, kind: str) -> str:
    sig = head(node, data, _BODY, _SKIP)
    if kind in ("property", "const") and "=" in sig:
        name, value = sig.split("=", 1)
        sig = sig if (kind == "const" and len(value) <= 40) else name.strip()
    return sig


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []

    def add(node, kind: str, depth: int, scope: list[str]) -> Entry:
        sig = _signature(node, data, kind)
        entry = Entry(
            kind=kind, names=[".".join(scope + [n.lstrip("$")]) for n in _names(node, data, kind)], sig=sig,
            start=node.start_point[0] + 1, end=node.end_point[0] + 1, depth=depth,
            start_byte=node.start_byte, end_byte=node.end_byte,
            public=not (set(sig.split("(")[0].split()) & _NON_PUBLIC),
            is_type=kind in TYPE_DECLS.values() or kind == "namespace",
            ptypes=_param_types(node, data),
        )
        entries.append(entry)
        return entry

    def walk(node, depth: int, scope: list[str]) -> None:
        for c in node.children:
            t = c.type
            if t == "namespace_definition":
                add(c, "namespace", depth, scope)
                body = c.child_by_field_name("body")
                if body is not None:                       # `namespace A { ... }`
                    walk(body, depth + 1, scope)
            elif t in TYPE_DECLS:
                e = add(c, TYPE_DECLS[t], depth, scope)
                body = c.child_by_field_name("body")
                if body is not None:
                    walk(body, depth + 1, scope + [e.name])
            elif t == "function_definition":
                add(c, "function", depth, scope)
            elif t in MEMBER_DECLS and scope:
                add(c, MEMBER_DECLS[t], depth, scope)

    walk(root, 0, [])
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""
