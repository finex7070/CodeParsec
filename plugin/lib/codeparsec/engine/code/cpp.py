"""C and C++ collector: namespaces, types, functions and methods (declared or defined), fields, aliases, macros.

Names carry their namespaces and outer types joined with dots: `geo.Box.area`, also for a method
defined outside its class (`double geo::Box::area() { ... }`). A declaration without a body carries
the attribute `decl`; the namespace of an entry stands in the attribute `ns`. Neither is printed.
"""
from __future__ import annotations

from .model import Entry, squash, strip_ws, text_of

TYPE_SPECS = {"class_specifier": "class", "struct_specifier": "struct", "union_specifier": "union", "enum_specifier": "enum"}
_BODIES = frozenset({"compound_statement", "field_declaration_list", "enumerator_list", "declaration_list",
                     "field_initializer_list", "try_statement", "default_method_clause", "delete_method_clause",
                     "pure_virtual_clause"})
_THROUGH = frozenset({"declaration_list", "linkage_specification", "ERROR", "export_declaration"})
_WRAPPERS = frozenset({"pointer_declarator", "reference_declarator", "parenthesized_declarator", "array_declarator",
                       "attributed_declarator", "init_declarator", "abstract_pointer_declarator",
                       "abstract_reference_declarator", "abstract_parenthesized_declarator"})
_MAX_SIG = 240


def _t(data: bytes, node) -> str:
    return text_of(data, node.start_byte, node.end_byte)


def _name_parts(data: bytes, node) -> list[str]:
    """`geo::Box<int>::area` -> [geo, Box, area]; template arguments are dropped."""
    t = node.type
    if t == "qualified_identifier":
        scope = node.child_by_field_name("scope")
        name = node.child_by_field_name("name")
        return (_name_parts(data, scope) if scope is not None else []) + (_name_parts(data, name) if name is not None else [])
    if t in ("template_type", "template_function", "template_method"):
        inner = node.child_by_field_name("name")
        return _name_parts(data, inner) if inner is not None else []
    if t == "destructor_name":
        return ["~" + "".join(_t(data, c) for c in node.named_children)]
    if t in ("operator_name", "operator_cast"):
        return [strip_ws(_t(data, node).split("(")[0])]
    if t in ("dependent_name", "nested_namespace_specifier"):
        out: list[str] = []
        for c in node.named_children:
            out += _name_parts(data, c)
        return out
    return [_t(data, node)]


def function_declarator(node):
    """The function declarator inside a declarator, or None. `int (*cb)(int)` is a variable, not a function."""
    while node is not None:
        t = node.type
        if t == "function_declarator":
            inner = node.child_by_field_name("declarator")
            while inner is not None and inner.type in ("parenthesized_declarator", "attributed_declarator"):
                kids = [c for c in inner.named_children]
                if len(kids) == 1 and kids[0].type in ("pointer_declarator", "reference_declarator"):
                    return None                                  # pointer to function
                inner = kids[0] if kids else None
            return node
        if t in _WRAPPERS:
            nxt = node.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in node.named_children if c.type in _WRAPPERS or c.type == "function_declarator"), None)
            node = nxt
        else:
            return None
    return None


def declared_name(node):
    """The node that names what a (non-function) declarator declares, or None."""
    while node is not None:
        t = node.type
        if t in ("identifier", "field_identifier", "type_identifier", "qualified_identifier", "operator_name",
                 "destructor_name", "template_function", "operator_cast"):
            return node
        if t == "function_declarator" or t in _WRAPPERS:
            nxt = node.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in node.named_children
                            if c.type in _WRAPPERS or c.type in ("identifier", "field_identifier", "type_identifier",
                                                                 "function_declarator")), None)
            node = nxt
        else:
            return None
    return None


def param_types(data: bytes, fn) -> list[str]:
    params = fn.child_by_field_name("parameters")
    out: list[str] = []
    if params is None:
        return out
    for p in params.named_children:
        if p.type == "variadic_parameter_declaration" or _t(data, p) == "...":
            out.append("...")
            continue
        if p.type not in ("parameter_declaration", "optional_parameter_declaration"):
            continue
        kind = p.child_by_field_name("type")
        text = _t(data, kind) if kind is not None else "?"
        decl = p.child_by_field_name("declarator")
        marks = "".join(ch for ch in _t(data, decl) if ch in "*&") if decl is not None else ""
        if decl is not None and "[" in _t(data, decl):
            marks += "[]"
        out.append(strip_ws(text.replace("struct ", "").replace("class ", "").replace("enum ", "")) + marks)
    return [] if out == ["void"] else out


def _doc_start(node, data: bytes) -> int:
    """First byte including the comment lines directly above the declaration."""
    first, line = node.start_byte, node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and prev.type == "comment" and prev.end_point[0] >= line - 1:
        first, line = prev.start_byte, prev.start_point[0]
        prev = prev.prev_sibling
    return first


def _head(data: bytes, outer, inner) -> str:
    """Text from the start of `outer` up to the body of `inner`, on one line."""
    body = next((c for c in inner.children if c.type in _BODIES), None)
    end = body.start_byte if body is not None else outer.end_byte
    sig = squash(text_of(data, outer.start_byte, end)).rstrip(";{:= ").rstrip()
    return sig if len(sig) <= _MAX_SIG else sig[:_MAX_SIG - 1] + "…"


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []

    def add(outer, kind: str, names: list[str], sig: str, depth: int, ns: list[str], *, public: bool = True,
            ptypes: list[str] | None = None, decl: bool = False, node=None) -> Entry:
        node = node or outer
        attrs = [("ns", ".".join(ns))] + ([("decl", "")] if decl else [])
        end_byte = node.end_byte
        while end_byte > node.start_byte and data[end_byte - 1:end_byte] in (b"\n", b"\r"):
            end_byte -= 1                    # a preprocessor line ends behind its line break
        end = node.start_point[0] + 1 + data.count(b"\n", node.start_byte, end_byte)
        entry = Entry(kind=kind, names=names, sig=sig, start=outer.start_point[0] + 1, end=end,
                      depth=depth, start_byte=_doc_start(outer, data), end_byte=end_byte, public=public,
                      is_type=kind in ("class", "struct", "union", "enum", "namespace"), ptypes=ptypes, attrs=attrs)
        entries.append(entry)
        return entry

    def type_spec(spec, outer, depth: int, scope: list[str], ns: list[str], public: bool) -> str | None:
        """A class, struct, union or enum with a body (or a named forward declaration is skipped). Returns its name."""
        body = spec.child_by_field_name("body")
        name = spec.child_by_field_name("name")
        if body is None:
            return None
        parts = _name_parts(data, name) if name is not None else []
        label = parts[-1] if parts else ""
        kind = TYPE_SPECS[spec.type]
        if not label:
            # An anonymous struct or union inside a type: its members belong to the outer one.
            if kind != "enum" and scope:
                walk(body, depth, scope, ns, True, kind != "class")
            return None
        sig = _head(data, outer, spec)
        if kind == "enum":
            members = [_t(data, m.child_by_field_name("name")) for m in body.named_children
                       if m.type == "enumerator" and m.child_by_field_name("name") is not None]
            shown = ", ".join(members)
            sig += " { " + (shown if len(shown) <= 160 else shown[:159] + "…") + " }"
        add(outer, kind, [".".join(scope + parts)], sig, depth, ns, public=public, node=spec if outer is spec else outer)
        if kind != "enum":
            walk(body, depth + 1, scope + parts, ns, True, kind != "class")
        return label

    def function(node, outer, fn, depth: int, scope: list[str], ns: list[str], in_type: bool, public: bool, defined: bool) -> None:
        name = fn.child_by_field_name("declarator")
        parts = _name_parts(data, name) if name is not None else []
        if not parts or not parts[-1]:
            return
        last = parts[-1]
        owner = parts[-2] if len(parts) > 1 else (scope[-1] if in_type and scope else "")
        if last.startswith("~"):
            kind = "dtor"
        elif last.startswith("operator"):
            kind = "operator"
        elif owner and last == owner:
            kind = "ctor"
        elif in_type or len(parts) > 1:
            kind = "method"
        else:
            kind = "function"
        words = set(text_of(data, outer.start_byte, fn.start_byte).split())
        add(outer, kind, [".".join(scope + parts)], _head(data, outer, node), depth, ns,
            public=public and not (not in_type and "static" in words), ptypes=param_types(data, fn), decl=not defined, node=node)

    def variables(node, outer, depth: int, scope: list[str], ns: list[str], in_type: bool, public: bool) -> None:
        names = []
        for c in node.children_by_field_name("declarator"):
            n = declared_name(c)
            if n is not None:
                names.append(_name_parts(data, n)[-1])
        if not names:
            return
        kind = "field" if in_type else "variable"
        sig = squash(_t(data, outer)).rstrip(";")
        if "=" in sig and len(sig) > 80:
            sig = sig.split("=", 1)[0].rstrip()
        words = set(sig.split())
        add(outer, kind, [".".join(scope + [n]) for n in names], sig if len(sig) <= _MAX_SIG else sig[:_MAX_SIG - 1] + "…",
            depth, ns, public=public and not (not in_type and "static" in words))

    def declaration(node, outer, depth: int, scope: list[str], ns: list[str], in_type: bool, public: bool) -> None:
        """`declaration` and `field_declaration`: a function prototype, a type with a body, or variables."""
        spec = node.child_by_field_name("type")
        if spec is not None and spec.type in TYPE_SPECS and spec.child_by_field_name("body") is not None:
            has_declarator = node.child_by_field_name("declarator") is not None
            type_spec(spec, spec if has_declarator else outer, depth, scope, ns, public)
            if not has_declarator:
                return
        fns = [function_declarator(c) for c in node.children_by_field_name("declarator")]
        if fns and fns[0] is not None:
            # A pure virtual method has no body anywhere: its declaration is all there is, so it counts as defined.
            pure = squash(_t(data, node)).rstrip(";").replace(" ", "").endswith("=0")
            function(node, outer, fns[0], depth, scope, ns, in_type, public, pure)
        elif node.child_by_field_name("declarator") is not None:
            variables(node, outer, depth, scope, ns, in_type, public)

    def walk(node, depth: int, scope: list[str], ns: list[str], in_type: bool, public: bool) -> None:
        for c in node.children:
            t = c.type
            outer = c
            if t == "access_specifier":
                public = _t(data, c).strip() == "public"
                continue
            if t == "template_declaration":
                inner = next((k for k in reversed(c.named_children) if k.type != "template_parameter_list"), None)
                while inner is not None and inner.type == "template_declaration":
                    inner = next((k for k in reversed(inner.named_children) if k.type != "template_parameter_list"), None)
                if inner is None:
                    continue
                c, t = inner, inner.type
            if t == "namespace_definition":
                name = c.child_by_field_name("name")
                parts = _name_parts(data, name) if name is not None else []
                body = c.child_by_field_name("body")
                if parts:
                    add(outer, "namespace", [".".join(scope + parts)], "namespace " + "::".join(parts), depth, ns)
                if body is not None:
                    walk(body, depth + (1 if parts else 0), scope + parts, ns + parts, False, True)
            elif t in TYPE_SPECS:
                type_spec(c, outer, depth, scope, ns, public)
            elif t == "function_definition":
                fn = function_declarator(c.child_by_field_name("declarator"))
                if fn is not None:
                    function(c, outer, fn, depth, scope, ns, in_type, public, True)
            elif t in ("declaration", "field_declaration"):
                declaration(c, outer, depth, scope, ns, in_type, public)
            elif t == "alias_declaration":
                name = c.child_by_field_name("name")
                if name is not None:
                    add(outer, "alias", [".".join(scope + [_t(data, name)])], squash(_t(data, outer)).rstrip(";")[:_MAX_SIG],
                        depth, ns, public=public)
            elif t == "type_definition":
                spec = c.child_by_field_name("type")
                inline = None
                if spec is not None and spec.type in TYPE_SPECS and spec.child_by_field_name("body") is not None:
                    inline = type_spec(spec, spec, depth, scope, ns, public)
                    anonymous = spec.child_by_field_name("name") is None
                else:
                    anonymous = False
                for d in c.children_by_field_name("declarator"):
                    n = declared_name(d)
                    if n is None:
                        continue
                    label = _name_parts(data, n)[-1]
                    if anonymous and spec is not None:
                        # `typedef struct { ... } name_t;`: the typedef name is the type's only name.
                        kind = TYPE_SPECS[spec.type]
                        body = spec.child_by_field_name("body")
                        add(outer, kind, [".".join(scope + [label])], f"typedef {kind} {label}", depth, ns, public=public)
                        if kind != "enum" and body is not None:
                            walk(body, depth + 1, scope + [label], ns, True, True)
                        anonymous = False
                    elif label != inline:
                        sig = squash(_t(data, c)).rstrip(";")
                        if inline:
                            sig = f"typedef {TYPE_SPECS[spec.type]} {inline} {label}"
                        add(outer, "typedef", [".".join(scope + [label])], sig[:_MAX_SIG], depth, ns, public=public)
            elif t in ("preproc_def", "preproc_function_def"):
                name = c.child_by_field_name("name")
                if name is not None:
                    params = c.child_by_field_name("parameters")
                    value = c.child_by_field_name("value")
                    sig = "#define " + _t(data, name) + (_t(data, params) if params is not None else "")
                    if value is not None and len(_t(data, value).strip()) <= 40 and "\n" not in _t(data, value).strip():
                        sig += " " + squash(_t(data, value))
                    add(c, "macro", [_t(data, name)], sig, depth, ns, ptypes=None)
            elif t in _THROUGH or t.startswith("preproc_"):
                walk(c, depth, scope, ns, in_type, public)

    walk(root, 0, [], [], False, True)
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""
