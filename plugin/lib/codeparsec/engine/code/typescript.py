"""TypeScript and JavaScript collector (one module for both grammars, TSX included).

Functions are found in all the shapes the languages allow: declarations, `const f = () => …`,
`const f = function …`, class fields holding a function, methods of a top-level object literal
and the CommonJS forms `module.exports = {…}`, `exports.f = function …` and `F.prototype.m = …`.
Bodies of functions are not descended into.
"""
from __future__ import annotations

import re

from .model import Entry, squash, strip_ws, text_of

CLASS_DECLS = {"class_declaration", "abstract_class_declaration", "class"}
FUNCTION_DECLS = {"function_declaration", "generator_function_declaration", "function_signature"}
FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}
_BODIES = frozenset({"statement_block", "class_body", "interface_body", "object_type", "enum_body"})
# Declarations at the start of a line, for files the grammar gives up on (see `_recover`).
_DECLARATION = re.compile(
    rb"^(?P<head>(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?(?:async[ \t]+)?"
    rb"(?P<word>class|interface|type|enum|function\*?|const|namespace)[ \t]+(?P<name>[A-Za-z_$][\w$]*))[^\n]*", re.M)


def _name(node, data: bytes) -> str:
    n = node.child_by_field_name("name")
    if n is None:
        return ""
    text = text_of(data, n.start_byte, n.end_byte)
    if n.type == "string":
        return text.strip("'\"`")
    if n.type == "computed_property_name":
        return text
    return text


def _head(data: bytes, start: int, node) -> str:
    """Text from `start` up to the body of `node` (or its end), on one line."""
    body = node.child_by_field_name("body")
    if body is None or body.type not in _BODIES:
        body = next((c for c in node.children if c.type in _BODIES), None)
    end = body.start_byte if body is not None else node.end_byte
    return squash(text_of(data, start, end)).rstrip(";{").rstrip()


def _value_head(data: bytes, start: int, value) -> str:
    """Signature of `name = (a, b) => …` or `name = function (a) {…}`: everything before the body."""
    body = value.child_by_field_name("body")
    end = body.start_byte if body is not None else value.end_byte
    return squash(text_of(data, start, end)).rstrip("{").rstrip()


def _param_types(node, data: bytes) -> list[str] | None:
    params = node.child_by_field_name("parameters")
    if params is None:
        single = node.child_by_field_name("parameter")           # `x => …`
        return ["?"] if single is not None else None
    out = []
    for p in params.named_children:
        if p.type in ("required_parameter", "optional_parameter", "rest_parameter"):
            t = p.child_by_field_name("type")
            out.append(strip_ws(text_of(data, t.start_byte, t.end_byte)).lstrip(":") if t is not None else "?")
        elif p.type not in ("comment", "decorator"):
            out.append("?")                                     # plain JavaScript parameter
    return out


def _doc_start(node, data: bytes) -> int:
    """First byte including a `/** … */` block or `//` lines directly above the declaration."""
    first, line = node.start_byte, node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and prev.type == "comment" and prev.end_point[0] + 1 >= line:
        first, line = prev.start_byte, prev.start_point[0]
        prev = prev.prev_sibling
    return first


def _is_import(value, data: bytes) -> bool:
    """`require('x')`, `require('x').y`, `await import('x')`."""
    while value is not None and value.type in ("await_expression", "member_expression", "parenthesized_expression"):
        value = value.child_by_field_name("object") or (value.named_children[0] if value.named_children else None)
    if value is None or value.type != "call_expression":
        return False
    fn = value.child_by_field_name("function")
    return fn is not None and (fn.type == "import" or text_of(data, fn.start_byte, fn.end_byte) == "require")


def _words(node, data: bytes) -> set[str]:
    """Modifier keywords in front of a member's name."""
    out = set()
    for c in node.children:
        if c.type == "accessibility_modifier":
            out.add(text_of(data, c.start_byte, c.end_byte))
        elif not c.is_named and c.type in ("static", "abstract", "readonly", "get", "set", "async", "override", "declare"):
            out.add(c.type)
        elif c.type in ("override_modifier",):
            out.add("override")
    return out


def _recover(data: bytes, entries: list[Entry]) -> list[Entry]:
    """Top-level declarations the syntax tree lost; `entries` is corrected in place and the found ones are returned.

    The grammar lags behind the language. One construct it does not know can turn the rest of a
    file into an error node without statements, or make one declaration swallow the ones after
    it, and then hundreds of declarations are gone. Declarations that start a line are easy to
    see without a tree: each one that is not the start of an entry the tree gave becomes an entry
    of its own, reaching to the next declaration. An entry that swallowed one ends before it.
    Members are not recovered.
    """
    tops = sorted((e for e in entries if e.depth == 0), key=lambda e: e.start_byte)
    starts = set()
    for e in tops:                                                  # the declaration itself, after its doc comment
        m = _DECLARATION.search(data, e.start_byte, e.end_byte)
        if m is not None and data.count(b"\n", 0, m.start()) + 1 <= e.start:
            starts.add(m.start())
    found = [m for m in _DECLARATION.finditer(data) if m.start() not in starts]
    if not found:
        return []
    cut: list[tuple[int, int]] = []                                 # byte ranges taken away from entries of the tree
    for e in tops:                                                  # an entry that swallowed a declaration ends before it
        inside = [m.start() for m in found if e.start_byte < m.start() < e.end_byte]
        if inside:
            body = data[e.start_byte:min(inside)].rstrip()
            cut.append((e.start_byte + len(body), e.end_byte))
            e.end_byte = e.start_byte + len(body)
            e.end = data.count(b"\n", 0, e.end_byte) + 1
    entries[:] = [e for e in entries if e.depth == 0 or not any(start <= e.start_byte < end for start, end in cut)]
    limits = sorted([t.start_byte for t in tops] + [m.start() for m in found])
    out = []
    for m in found:
        end = next((limit for limit in limits if limit > m.start()), len(data))
        body = data[m.start():end].rstrip()
        word = m.group("word").decode()
        kind = "function" if word == "function*" else word
        line = data.count(b"\n", 0, m.start()) + 1
        out.append(Entry(
            kind=kind, names=[m.group("name").decode("utf-8", "replace")],
            sig=squash(m.group(0).decode("utf-8", "replace")).rstrip("{=(<").rstrip(),
            start=line, end=line + body.count(b"\n"), depth=0, start_byte=m.start(), end_byte=m.start() + len(body),
            public=m.group("head").startswith(b"export"), is_type=kind in ("class", "interface", "type", "enum", "namespace"),
        ))
    return out


def collect(root, data: bytes) -> list[Entry]:
    entries: list[Entry] = []
    exported_names: set[str] = set()
    top: dict[str, list[Entry]] = {}

    def add(node, outer, kind: str, name: str, sig: str, depth: int, scope: list[str], public: bool, *,
            is_type: bool = False, params=None) -> Entry | None:
        if not name:
            return None
        entry = Entry(
            kind=kind, names=[".".join(scope + [name])], sig=sig,
            start=outer.start_point[0] + 1, end=outer.end_point[0] + 1, depth=depth,
            start_byte=_doc_start(outer, data), end_byte=outer.end_byte,
            public=public, is_type=is_type,
            ptypes=_param_types(params, data) if params is not None else None,
        )
        entries.append(entry)
        if not scope:
            top.setdefault(name, []).append(entry)
        return entry

    # -- members of classes, interfaces, enums, object literals ----------------

    def class_members(body, depth: int, scope: list[str], in_interface: bool) -> None:
        accessors: dict[str, Entry] = {}
        for m in body.named_children:
            t = m.type
            if t in ("method_definition", "method_signature", "abstract_method_signature"):
                name = _name(m, data)
                words = _words(m, data)
                public = not (words & {"private", "protected"}) and not name.startswith("#")
                sig = _head(data, m.start_byte, m)
                if name == "constructor":
                    add(m, m, "ctor", name, sig, depth, scope, public, params=m)
                    parameter_properties(m, depth, scope)
                elif words & {"get", "set"}:
                    known = accessors.get(name)
                    if known is None:
                        made = add(m, m, "property", name, sig, depth, scope, public)
                        if made is not None:
                            accessors[name] = made
                    else:                                           # getter and setter are one property: it spans both
                        known.start, known.start_byte = min(known.start, m.start_point[0] + 1), min(known.start_byte, m.start_byte)
                        known.end, known.end_byte = max(known.end, m.end_point[0] + 1), max(known.end_byte, m.end_byte)
                else:
                    add(m, m, "method", name, sig, depth, scope, public, params=m)
            elif t in ("public_field_definition", "field_definition", "property_signature"):
                name = _name(m, data) or text_of(data, (m.child_by_field_name("property") or m).start_byte,
                                                 (m.child_by_field_name("property") or m).end_byte)
                words = _words(m, data)
                public = not (words & {"private", "protected"}) and not name.startswith("#")
                value = m.child_by_field_name("value")
                if value is not None and value.type in FUNCTION_VALUES:
                    add(m, m, "method", name, _value_head(data, m.start_byte, value), depth, scope, public, params=value)
                else:
                    sig = squash(text_of(data, m.start_byte, value.start_byte if value is not None else m.end_byte)).rstrip("=;, ").rstrip()
                    add(m, m, "property" if in_interface else "field", name, sig, depth, scope, public)

    def parameter_properties(ctor, depth: int, scope: list[str]) -> None:
        """`constructor(private readonly repo: Repo)` declares the field `repo`."""
        params = ctor.child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            if p.type not in ("required_parameter", "optional_parameter"):
                continue
            words = _words(p, data)
            if not words & {"private", "protected", "public", "readonly"}:
                continue
            pattern = p.child_by_field_name("pattern")
            if pattern is None or pattern.type != "identifier":
                continue
            value = p.child_by_field_name("value")
            sig = squash(text_of(data, p.start_byte, value.start_byte if value is not None else p.end_byte)).rstrip("= ")
            add(p, p, "field", text_of(data, pattern.start_byte, pattern.end_byte), sig, depth, scope,
                not (words & {"private", "protected"}))

    def enum_members(body, depth: int, scope: list[str]) -> None:
        for m in body.named_children:
            if m.type == "property_identifier":
                add(m, m, "enum_member", text_of(data, m.start_byte, m.end_byte), text_of(data, m.start_byte, m.end_byte), depth, scope, True)
            elif m.type == "enum_assignment":
                name = _name(m, data)
                add(m, m, "enum_member", name, squash(text_of(data, m.start_byte, m.end_byte))[:80], depth, scope, True)

    def object_members(obj, depth: int, scope: list[str], public: bool) -> None:
        """Function-valued members of an object literal: `{ run() {…}, stop: () => …, go: function () {…} }`."""
        for m in obj.named_children:
            if m.type == "method_definition":
                add(m, m, "function", _name(m, data), _head(data, m.start_byte, m), depth, scope, public, params=m)
            elif m.type == "pair":
                key, value = m.child_by_field_name("key"), m.child_by_field_name("value")
                if key is not None and value is not None and value.type in FUNCTION_VALUES:
                    name = text_of(data, key.start_byte, key.end_byte).strip("'\"")
                    add(m, m, "function", name, _value_head(data, m.start_byte, value), depth, scope, public, params=value)

    # -- declarations ----------------------------------------------------------

    def class_like(node, outer, name: str, depth: int, scope: list[str], public: bool, sig_start: int) -> None:
        e = add(node, outer, "class", name, _head(data, sig_start, node), depth, scope, public, is_type=True)
        body = node.child_by_field_name("body")
        if e is not None and body is not None:
            class_members(body, depth + 1, scope + [name], False)

    def function_value(value, outer, name: str, depth: int, scope: list[str], public: bool, sig_start: int, kind: str = "function") -> None:
        add(value, outer, kind, name, _value_head(data, sig_start, value), depth, scope, public, params=value)

    def declarators(node, outer, depth: int, scope: list[str], public: bool) -> None:
        keyword = node.children[0].type if node.children else "const"
        many = sum(1 for c in node.named_children if c.type == "variable_declarator") > 1
        for d in node.named_children:
            if d.type != "variable_declarator":
                continue
            name_node = d.child_by_field_name("name")
            if name_node is None or name_node.type != "identifier":
                continue                                            # destructuring: no single name
            name = text_of(data, name_node.start_byte, name_node.end_byte)
            value = d.child_by_field_name("value")
            own = d if many else outer
            sig_start = d.start_byte if many else outer.start_byte
            prefix = f"{keyword} " if many else ""
            if value is not None and value.type in FUNCTION_VALUES:
                e = add(value, own, "function", name, prefix + _value_head(data, sig_start, value), depth, scope, public, params=value)
            elif value is not None and value.type in CLASS_DECLS:
                e = add(value, own, "class", name, prefix + _head(data, sig_start, value), depth, scope, public, is_type=True)
                body = value.child_by_field_name("body")
                if e is not None and body is not None:
                    class_members(body, depth + 1, scope + [name], False)
            elif value is not None and _is_import(value, data):
                continue                                            # `const x = require('x')`: an import, not a declaration
            else:
                end = value.start_byte if value is not None else d.end_byte
                sig = prefix + squash(text_of(data, sig_start, end)).rstrip("=; ").rstrip()
                short = squash(text_of(data, value.start_byte, value.end_byte)) if value is not None else ""
                if value is not None and len(short) <= 40 and value.type in ("number", "string", "true", "false", "null", "unary_expression"):
                    sig += " = " + short                            # keep short constants, as the other collectors do
                e = add(d, own, "const" if keyword == "const" else "field", name, sig, depth, scope, public)
                if value is not None and value.type == "object":
                    object_members(value, depth + 1, scope + [name], public)
                elif value is not None and value.type in ("as_expression", "satisfies_expression") and value.named_children \
                        and value.named_children[0].type == "object":
                    object_members(value.named_children[0], depth + 1, scope + [name], public)

    def commonjs(assign, outer, depth: int, scope: list[str]) -> None:
        """`module.exports = …`, `exports.name = …`, `module.exports.name = …`, `Type.prototype.name = …`."""
        left, right = assign.child_by_field_name("left"), assign.child_by_field_name("right")
        if left is None or right is None or left.type != "member_expression":
            return
        target = strip_ws(text_of(data, left.start_byte, left.end_byte))
        if target == "module.exports":
            if right.type == "object":
                object_members(right, depth, scope, True)
                for m in right.named_children:                      # `{ a, b }`: names declared above are exported
                    if m.type == "shorthand_property_identifier":
                        exported_names.add(text_of(data, m.start_byte, m.end_byte))
                    elif m.type == "pair":
                        value = m.child_by_field_name("value")
                        if value is not None and value.type == "identifier":
                            exported_names.add(text_of(data, value.start_byte, value.end_byte))
            elif right.type in FUNCTION_VALUES:
                function_value(right, outer, _name(right, data) or "exports", depth, scope, True, outer.start_byte)
            elif right.type in CLASS_DECLS:
                class_like(right, outer, _name(right, data) or "exports", depth, scope, True, outer.start_byte)
            elif right.type == "identifier":
                exported_names.add(text_of(data, right.start_byte, right.end_byte))
            return
        owner, _, name = target.rpartition(".")
        if owner in ("exports", "module.exports"):
            if right.type in FUNCTION_VALUES:
                function_value(right, outer, name, depth, scope, True, outer.start_byte)
            elif right.type in CLASS_DECLS:
                class_like(right, outer, name, depth, scope, True, outer.start_byte)
            elif right.type == "identifier":
                exported_names.add(text_of(data, right.start_byte, right.end_byte))
        elif owner.endswith(".prototype") and right.type in FUNCTION_VALUES and "." not in owner[:-len(".prototype")]:
            function_value(right, outer, name, depth + 1, scope + [owner[:-len(".prototype")]], True, outer.start_byte, "method")

    def statement(c, depth: int, scope: list[str], exported: bool, outer=None, in_namespace: bool = False) -> None:
        t = c.type
        outer = outer or c
        public = exported
        if t == "export_statement":
            decl = c.child_by_field_name("declaration")
            if decl is not None:
                statement(decl, depth, scope, True, c, in_namespace)
                return
            value = c.child_by_field_name("value")
            if value is not None:                                   # export default <expression>
                if value.type in FUNCTION_VALUES:
                    function_value(value, c, _name(value, data) or "default", depth, scope, True, c.start_byte)
                elif value.type in CLASS_DECLS:
                    class_like(value, c, _name(value, data) or "default", depth, scope, True, c.start_byte)
                elif value.type == "identifier":
                    exported_names.add(text_of(data, value.start_byte, value.end_byte))
                return
            if c.child_by_field_name("source") is None:             # export { a, b as c }
                for clause in c.named_children:
                    if clause.type == "export_clause":
                        for spec in clause.named_children:
                            n = spec.child_by_field_name("name")
                            if n is not None:
                                exported_names.add(text_of(data, n.start_byte, n.end_byte))
        elif t == "ambient_declaration":
            for inner in c.named_children:
                statement(inner, depth, scope, exported, outer, in_namespace)
        elif t in CLASS_DECLS:
            class_like(c, outer, _name(c, data), depth, scope, public, outer.start_byte)
        elif t == "interface_declaration":
            name = _name(c, data)
            e = add(c, outer, "interface", name, _head(data, outer.start_byte, c), depth, scope, public, is_type=True)
            body = c.child_by_field_name("body")
            if e is not None and body is not None:
                class_members(body, depth + 1, scope + [name], True)
        elif t == "type_alias_declaration":
            text = squash(text_of(data, outer.start_byte, c.end_byte)).rstrip(";")
            name = _name(c, data)
            e = add(c, outer, "type", name, text if len(text) <= 160 else text[:157] + "…", depth, scope, public, is_type=True)
            value = c.child_by_field_name("value")
            if e is not None and value is not None and value.type == "object_type":      # `type X = { a: string; run(): void }`
                e.sig = _head(data, outer.start_byte, c).rstrip("= ").rstrip() + " = {…}"
                class_members(value, depth + 1, scope + [name], True)
        elif t == "enum_declaration":
            name = _name(c, data)
            e = add(c, outer, "enum", name, _head(data, outer.start_byte, c), depth, scope, public, is_type=True)
            body = c.child_by_field_name("body")
            if e is not None and body is not None:
                enum_members(body, depth + 1, scope + [name])
        elif t in FUNCTION_DECLS:
            add(c, outer, "function", _name(c, data), _head(data, outer.start_byte, c), depth, scope, public, params=c)
        elif t in ("internal_module", "module"):
            name = _name(c, data)
            e = add(c, outer, "namespace", name, _head(data, outer.start_byte, c), depth, scope, public or not in_namespace, is_type=True)
            body = c.child_by_field_name("body")
            if e is not None and body is not None:
                for inner in body.named_children:
                    statement(inner, depth + 1, scope + [name], False, None, True)
        elif t in ("lexical_declaration", "variable_declaration"):
            declarators(c, outer, depth, scope, public)
        elif t == "expression_statement":
            for inner in c.named_children:
                if inner.type in ("internal_module", "module"):
                    statement(inner, depth, scope, exported, outer, in_namespace)
                elif inner.type == "assignment_expression":
                    commonjs(inner, c, depth, scope)
        elif t == "ERROR":
            for inner in c.named_children:
                statement(inner, depth, scope, exported, None, in_namespace)

    for child in root.named_children:
        statement(child, 0, [], False)
    for name in exported_names:
        for entry in top.get(name, ()):
            entry.public = True
            if entry.kind in ("const", "field"):                    # an exported object literal: its functions are reachable
                for inner in entries:
                    if inner.kind == "function" and inner.names[0].startswith(name + "."):
                        inner.public = True
    if root.has_error:
        entries.extend(_recover(data, entries))
    entries.sort(key=lambda e: (e.start_byte, -e.end_byte))
    return entries


def attr_prefix(entry: Entry) -> str:
    return ""
