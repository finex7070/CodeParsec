"""Java collector: types, methods, constructors, fields and enum constants. Bodies are not descended into,
except for the members of types declared inside them (anonymous and local classes are left out)."""
from __future__ import annotations

from .model import Entry, squash, strip_ws, text_of

TYPE_DECLS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "interface",
}
MEMBER_DECLS = {
    "method_declaration": "method",
    "constructor_declaration": "ctor",
    "compact_constructor_declaration": "ctor",
    "field_declaration": "field",
    "constant_declaration": "const",                       # a field of an interface
    "annotation_type_element_declaration": "method",
    "enum_constant": "enum_member",
}
BODY_TYPES = frozenset({"block", "constructor_body", "class_body", "interface_body", "enum_body", "annotation_type_body",
                        "record_body"})
_BODIES = frozenset({"class_body", "interface_body", "enum_body", "annotation_type_body", "enum_body_declarations"})
_SKIP = frozenset({"line_comment", "block_comment"})
# Annotations worth a place in the outline; everything else is dropped.
KEPT_ATTRS = {"Override", "Deprecated", "Test", "Inject", "Autowired", "Transactional"}


def _modifiers(node):
    return next((c for c in node.children if c.type == "modifiers"), None)


def _annotations(node, data: bytes) -> list[tuple[str, str]]:
    mods = _modifiers(node)
    out = []
    for a in mods.children if mods is not None else ():
        if a.type in ("annotation", "marker_annotation"):
            n = a.child_by_field_name("name")
            out.append((text_of(data, n.start_byte, n.end_byte) if n else "?", squash(text_of(data, a.start_byte, a.end_byte))))
    return out


def _without_annotations(node, data: bytes, end: int) -> str:
    """Text of a declaration from its first token to `end`, on one line, with annotations cut out."""
    mods = _modifiers(node)
    parts = []
    at = node.start_byte
    for a in mods.children if mods is not None else ():
        if a.type in ("annotation", "marker_annotation"):
            parts.append(text_of(data, at, a.start_byte))
            at = a.end_byte
    parts.append(text_of(data, at, end))
    return squash(" ".join(parts)).rstrip(";{").rstrip()


def _signature(node, data: bytes, kind: str) -> str:
    if kind == "enum_member":
        name = node.child_by_field_name("name")
        args = node.child_by_field_name("arguments")
        return squash(text_of(data, name.start_byte, (args or name).end_byte)) if name is not None else "?"
    if kind in ("field", "const"):
        text = _without_annotations(node, data, node.end_byte)
        if "=" in text:                                   # keep short constants, drop long initialisers
            left, value = text.split("=", 1)
            constant = " final " in f" {left} " or kind == "const"
            text = text if constant and len(value) <= 40 and "\n" not in value else left.strip()
        return text.rstrip(";").strip()
    body = next((c for c in node.children if c.type in BODY_TYPES), None)
    return _without_annotations(node, data, body.start_byte if body is not None else node.end_byte)


def _names(node, data: bytes, kind: str) -> list[str]:
    n = node.child_by_field_name("name")
    if n is not None:
        return [text_of(data, n.start_byte, n.end_byte)]
    if kind in ("field", "const"):
        out = []
        for d in node.children:
            if d.type == "variable_declarator":
                dn = d.child_by_field_name("name") or d.children[0]
                out.append(text_of(data, dn.start_byte, dn.end_byte))
        return out or ["?"]
    return ["?"]


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        return [] if node.type == "annotation_type_element_declaration" else None
    out = []
    for p in params.children:
        if p.type == "formal_parameter":
            t = p.child_by_field_name("type")
            text = strip_ws(text_of(data, t.start_byte, t.end_byte)) if t else "?"
            dims = p.child_by_field_name("dimensions")
            out.append(text + (strip_ws(text_of(data, dims.start_byte, dims.end_byte)) if dims is not None else ""))
        elif p.type == "spread_parameter":
            t = next((c for c in p.named_children if c.type not in ("modifiers", "variable_declarator")), None)
            out.append((strip_ws(text_of(data, t.start_byte, t.end_byte)) if t else "?") + "...")
        elif p.type == "receiver_parameter":
            continue
    return out


def _doc_start(node, data: bytes) -> int:
    """First byte including the Javadoc comment directly above the declaration."""
    prev = node.prev_sibling
    if prev is not None and prev.type == "block_comment" and text_of(data, prev.start_byte, prev.start_byte + 3) == "/**":
        return prev.start_byte
    return node.start_byte


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []

    def add(node, kind: str, depth: int, scope: list[str], in_interface: bool) -> Entry:
        names = _names(node, data, kind)
        sig = _signature(node, data, kind)
        words = set(sig.split("(")[0].split())
        entry = Entry(
            kind=kind, names=[".".join(scope + [n]) for n in names], sig=sig,
            start=node.start_point[0] + 1, end=node.end_point[0] + 1, depth=depth,
            start_byte=_doc_start(node, data), end_byte=node.end_byte,
            public="public" in words or kind == "enum_member" or (in_interface and not words & {"private", "protected"}),
            is_type=kind in TYPE_DECLS.values() and node.type in TYPE_DECLS,
            ptypes=_param_types(node, data) if kind in ("method", "ctor") else None, attrs=_annotations(node, data),
        )
        entries.append(entry)
        return entry

    def walk(node, depth: int, scope: list[str], in_interface: bool) -> None:
        for c in node.children:
            t = c.type
            if t in TYPE_DECLS:
                e = add(c, TYPE_DECLS[t], depth, scope, in_interface)
                if t == "record_declaration":             # the components are the record's fields
                    params = c.child_by_field_name("parameters")
                    for p in params.children if params is not None else ():
                        if p.type == "formal_parameter" and p.child_by_field_name("name") is not None:
                            n = p.child_by_field_name("name")
                            entries.append(Entry(
                                kind="field", names=[".".join(scope + [e.name, text_of(data, n.start_byte, n.end_byte)])],
                                sig=squash(text_of(data, p.start_byte, p.end_byte)), start=p.start_point[0] + 1,
                                end=p.end_point[0] + 1, depth=depth + 1, start_byte=p.start_byte, end_byte=p.end_byte))
                walk(c, depth + 1, scope + [e.name], t in ("interface_declaration", "annotation_type_declaration"))
            elif t in MEMBER_DECLS:
                add(c, MEMBER_DECLS[t], depth, scope, in_interface)
            elif t in _BODIES or t == "ERROR":
                walk(c, depth, scope, in_interface)

    walk(root, 0, [], False)
    return entries


def attr_prefix(entry: Entry) -> str:
    keep = [name for name, _ in entry.attrs if name in KEPT_ATTRS]
    return "".join(f"@{name} " for name in keep)


