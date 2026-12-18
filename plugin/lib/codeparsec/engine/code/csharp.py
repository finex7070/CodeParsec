"""C# collector."""
from __future__ import annotations

from .model import Entry, head, squash, strip_ws, text_of

TYPE_DECLS = {
    "class_declaration": "class",
    "struct_declaration": "struct",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "record_struct_declaration": "record",
}
NS_DECLS = {"namespace_declaration", "file_scoped_namespace_declaration"}
MEMBER_DECLS = {
    "method_declaration": "method",
    "constructor_declaration": "ctor",
    "destructor_declaration": "dtor",
    "property_declaration": "property",
    "indexer_declaration": "indexer",
    "field_declaration": "field",
    "event_field_declaration": "event",
    "event_declaration": "event",
    "delegate_declaration": "delegate",
    "operator_declaration": "operator",
    "conversion_operator_declaration": "operator",
}
BODY_TYPES = frozenset({"block", "arrow_expression_clause", "accessor_list", "declaration_list", "enum_member_declaration_list"})
_SKIP = frozenset({"attribute_list"})
# Attributes worth keeping in an outline of Unity code; everything else is dropped.
KEPT_ATTRS = {"SerializeField", "Networked", "Rpc", "Header"}
_FULL_ATTRS = {"Rpc", "Header"}


def _signature(node, data: bytes, kind: str) -> str:
    kids = [c for c in node.children if c.type not in _SKIP]
    if not kids:
        return squash(text_of(data, node.start_byte, node.end_byte))
    start = kids[0].start_byte
    if kind in ("field", "event") and node.type != "event_declaration":
        decl = next((c for c in kids if c.type == "variable_declaration"), None)
        if decl is not None:
            prefix = squash(text_of(data, start, decl.start_byte))
            is_const = " const " in f" {prefix} "
            type_node = decl.child_by_field_name("type")
            names = []
            for d in decl.children:
                if d.type == "variable_declarator":
                    t = squash(text_of(data, d.start_byte, d.end_byte))
                    if "=" in t:
                        name, value = t.split("=", 1)
                        t = t if (is_const and len(value) <= 40) else name.strip()   # keep short constants
                    names.append(t)
            type_text = squash(text_of(data, type_node.start_byte, type_node.end_byte)) if type_node else ""
            return squash(f"{prefix} {type_text} {', '.join(names)}")
    sig = head(node, data, BODY_TYPES, _SKIP)
    body = next((c for c in kids if c.type in BODY_TYPES), None)
    if kind in ("property", "indexer", "event") and body is not None:
        if body.type == "accessor_list":
            accessors = []
            for a in body.children:
                if a.type == "accessor_declaration":
                    a_body = next((c for c in a.children if c.type in ("block", "arrow_expression_clause")), None)
                    a_end = a_body.start_byte if a_body is not None else a.end_byte
                    a_kids = [c for c in a.children if c.type != "attribute_list"]
                    accessors.append(squash(text_of(data, a_kids[0].start_byte, a_end)).rstrip(";").strip())
            sig += " { " + "; ".join(accessors) + "; }"
        else:
            sig += " { get; }"
    if kind == "enum" and body is not None:
        members = []
        for m in body.children:
            if m.type == "enum_member_declaration":
                m_kids = [c for c in m.children if c.type != "attribute_list"]
                members.append(squash(text_of(data, m_kids[0].start_byte, m.end_byte)))
        sig += " { " + ", ".join(members) + " }"
    return sig


def _names(node, data: bytes, kind: str) -> list[str]:
    n = node.child_by_field_name("name")
    if n is not None:
        return [text_of(data, n.start_byte, n.end_byte)]
    if kind in ("field", "event"):
        out = []
        for decl in node.children:
            if decl.type == "variable_declaration":
                for d in decl.children:
                    if d.type == "variable_declarator":
                        dn = d.child_by_field_name("name") or d.children[0]
                        out.append(text_of(data, dn.start_byte, dn.end_byte))
        return out or ["?"]
    return [{"indexer": "this", "operator": "operator", "dtor": "~"}.get(kind, "?")]


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        return None
    out = []
    for p in params.children:
        if p.type == "parameter":
            t = p.child_by_field_name("type")
            out.append(strip_ws(text_of(data, t.start_byte, t.end_byte)) if t else "?")
    return out


def _doc_start(node, data: bytes) -> int:
    """First byte including the `///` comment lines directly above the declaration."""
    first = node.start_byte
    prev = node.prev_sibling
    while prev is not None and prev.type == "comment" and text_of(data, prev.start_byte, prev.end_byte).startswith("///"):
        first = prev.start_byte
        prev = prev.prev_sibling
    return first


def _attrs(node, data: bytes) -> list[tuple[str, str]]:
    out = []
    for lst in node.children:
        if lst.type == "attribute_list":
            for a in lst.children:
                if a.type == "attribute":
                    n = a.child_by_field_name("name")
                    out.append((text_of(data, n.start_byte, n.end_byte) if n else "?", squash(text_of(data, a.start_byte, a.end_byte))))
    return out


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
            public="public" in words or (in_interface and not words & {"private", "protected", "internal"}),
            is_type=kind in TYPE_DECLS.values() or kind == "namespace",
            ptypes=_param_types(node, data), attrs=_attrs(node, data),
        )
        entries.append(entry)
        return entry

    def walk(node, depth: int, scope: list[str], in_interface: bool) -> None:
        for c in node.children:
            t = c.type
            if t in NS_DECLS:
                add(c, "namespace", depth, scope, False)
                # Members of a file-scoped namespace are siblings or children depending on the grammar version.
                walk(c, depth if t == "file_scoped_namespace_declaration" else depth + 1, scope, False)
            elif t in TYPE_DECLS:
                e = add(c, TYPE_DECLS[t], depth, scope, in_interface)
                if t != "enum_declaration":
                    walk(c, depth + 1, scope + [e.name], t == "interface_declaration")
            elif t in MEMBER_DECLS:
                add(c, MEMBER_DECLS[t], depth, scope, in_interface)
            elif t == "declaration_list" or t.startswith("preproc_") or t == "ERROR":
                walk(c, depth, scope, in_interface)

    walk(root, 0, [], False)
    return entries


def attr_prefix(entry: Entry) -> str:
    keep = [full if name in _FULL_ATTRS else name for name, full in entry.attrs if name in KEPT_ATTRS]
    return "[" + ", ".join(keep) + "] " if keep else ""
