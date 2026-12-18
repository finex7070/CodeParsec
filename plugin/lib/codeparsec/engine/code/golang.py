"""Go collector: named types with their fields and interface methods, functions, methods, constants, package variables.

A method is declared outside its type, so it is listed at top level under the name `Type.Method`.
"""
from __future__ import annotations

from .model import Entry, squash, strip_ws, text_of

_BODY = frozenset({"block"})


def _doc_start(node, data: bytes) -> int:
    """First byte including the `//` comment lines directly above the declaration."""
    first = node.start_byte
    line = node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and prev.type == "comment" and prev.end_point[0] == line - 1:
        first, line = prev.start_byte, prev.start_point[0]
        prev = prev.prev_sibling
    return first


def _exported(name: str) -> bool:
    return name[:1].isupper()


def receiver_type(node, data: bytes) -> str:
    """Name of the type a method belongs to: `Service` for `(s *Service)` and `(s Service[T])`."""
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return ""
    stack = list(receiver.named_children)
    while stack:
        current = stack.pop(0)
        if current.type == "type_identifier":
            return text_of(data, current.start_byte, current.end_byte)
        if current.type == "parameter_declaration":
            t = current.child_by_field_name("type")
            stack = [t] if t is not None else []
        elif current.type in ("pointer_type", "parenthesized_type"):
            stack = list(current.named_children)
        elif current.type == "generic_type":
            t = current.child_by_field_name("type")
            stack = [t] if t is not None else []
    return ""


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        return None
    out = []
    for p in params.named_children:
        if p.type in ("parameter_declaration", "variadic_parameter_declaration"):
            t = p.child_by_field_name("type")
            text = strip_ws(text_of(data, t.start_byte, t.end_byte)) if t is not None else "?"
            if p.type == "variadic_parameter_declaration":
                text = "..." + text
            out.extend([text] * max(1, len(p.children_by_field_name("name"))))
    return out


def _head(node, data: bytes) -> str:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    return squash(text_of(data, node.start_byte, end))


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []

    def add(kind: str, name: str, sig: str, node, depth: int, *, outer=None, is_type: bool = False,
            ptypes: list[str] | None = None, public: bool | None = None) -> None:
        outer = outer or node
        entries.append(Entry(
            kind=kind, names=[name], sig=sig, start=node.start_point[0] + 1, end=node.end_point[0] + 1, depth=depth,
            start_byte=_doc_start(outer, data) if depth == 0 else node.start_byte, end_byte=node.end_byte,
            public=_exported(name.rsplit(".", 1)[-1]) if public is None else public, is_type=is_type, ptypes=ptypes))

    def type_spec(spec, decl, single: bool) -> None:
        name_node = spec.child_by_field_name("name")
        if name_node is None:
            return
        name = text_of(data, name_node.start_byte, name_node.end_byte)
        body = spec.child_by_field_name("type")
        params = spec.child_by_field_name("type_parameters")
        generic = squash(text_of(data, params.start_byte, params.end_byte)) if params is not None else ""
        outer = decl if single else spec
        if body is not None and body.type == "struct_type":
            add("struct", name, f"type {name}{generic} struct", spec, 0, outer=outer, is_type=True)
            for lst in body.named_children:
                if lst.type != "field_declaration_list":
                    continue
                for field in lst.named_children:
                    if field.type != "field_declaration":
                        continue
                    t = field.child_by_field_name("type")
                    type_text = squash(text_of(data, t.start_byte, t.end_byte)) if t is not None else ""
                    names = [text_of(data, n.start_byte, n.end_byte) for n in field.children_by_field_name("name")]
                    if not names:                       # embedded type: its name is the field's name
                        plain = type_text.lstrip("*").rsplit(".", 1)[-1].split("[", 1)[0]
                        add("field", f"{name}.{plain}", type_text, field, 1)
                    for n in names:
                        add("field", f"{name}.{n}", f"{n} {type_text}", field, 1)
        elif body is not None and body.type == "interface_type":
            add("interface", name, f"type {name}{generic} interface", spec, 0, outer=outer, is_type=True)
            for elem in body.named_children:
                if elem.type in ("method_elem", "method_spec"):
                    n = elem.child_by_field_name("name")
                    if n is not None:
                        method = text_of(data, n.start_byte, n.end_byte)
                        add("method", f"{name}.{method}", squash(text_of(data, elem.start_byte, elem.end_byte)), elem, 1,
                            ptypes=_param_types(elem, data), public=_exported(method))
        else:
            equals = " = " if spec.type == "type_alias" else " "
            shown = squash(text_of(data, body.start_byte, body.end_byte)) if body is not None else ""
            if len(shown) > 80:
                shown = shown[:77] + "…"
            add("type", name, f"type {name}{generic}{equals}{shown}", spec, 0, outer=outer, is_type=True)

    def value_spec(spec, decl, kind: str, single: bool) -> None:
        names = [text_of(data, n.start_byte, n.end_byte) for n in spec.children_by_field_name("name")]
        t = spec.child_by_field_name("type")
        type_text = " " + squash(text_of(data, t.start_byte, t.end_byte)) if t is not None else ""
        value = spec.child_by_field_name("value")
        shown = ""
        if kind == "const" and value is not None and len(names) == 1:
            text = squash(text_of(data, value.start_byte, value.end_byte))
            shown = f" = {text}" if len(text) <= 40 else ""
        for n in names:
            if n != "_":
                add(kind, n, f"{kind} {n}{type_text}{shown}", spec, 0, outer=decl if single else spec)

    def specs(decl, wanted: tuple[str, ...]) -> list:
        found = []
        for c in decl.named_children:
            if c.type in wanted:
                found.append(c)
            elif c.type.endswith("_spec_list"):         # var ( ... ) in newer grammars
                found.extend(x for x in c.named_children if x.type in wanted)
        return found

    for node in root.children:
        t = node.type
        if t == "function_declaration":
            n = node.child_by_field_name("name")
            if n is not None:
                add("function", text_of(data, n.start_byte, n.end_byte), _head(node, data), node, 0, ptypes=_param_types(node, data))
        elif t == "method_declaration":
            n = node.child_by_field_name("name")
            if n is not None:
                method = text_of(data, n.start_byte, n.end_byte)
                owner = receiver_type(node, data)
                add("method", f"{owner}.{method}" if owner else method, _head(node, data), node, 0,
                    ptypes=_param_types(node, data), public=_exported(method))
        elif t == "type_declaration":
            found = specs(node, ("type_spec", "type_alias"))
            for spec in found:
                type_spec(spec, node, len(found) == 1)
        elif t in ("const_declaration", "var_declaration"):
            kind = "const" if t == "const_declaration" else "var"
            found = specs(node, ("const_spec", "var_spec"))
            for spec in found:
                value_spec(spec, node, kind, len(found) == 1)
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""
