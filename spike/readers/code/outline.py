"""C# code outline / symbol reader prototype (tree-sitter, no project load).

usage:
  outline.py outline <file> [--attrs none|unity|all] [--docs none|first]
  outline.py read <file> <Symbol> [--all]
     Symbol:  Name | Type.Name | Name(int,string) | Name:LINE
"""
import re
import sys

import tree_sitter_c_sharp
from tree_sitter import Language, Parser

LANG = Language(tree_sitter_c_sharp.language())
UNITY_ATTRS = {"SerializeField", "Networked", "Rpc", "Header"}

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
BODY_TYPES = {"block", "arrow_expression_clause", "accessor_list",
              "declaration_list", "enum_member_declaration_list"}
WS = re.compile(r"\s+")


def parse(data: bytes):
    if data.startswith(b"\xef\xbb\xbf"):
        data = b"   " + data[3:]  # keep offsets, hide BOM from the parser
    return Parser(LANG).parse(data), data


def txt(data, a, b):
    return data[a:b].decode("utf-8", "replace")


def squash(s):
    return WS.sub(" ", s).strip()


class Entry:
    __slots__ = ("kind", "name", "qual", "sig", "start", "end", "full_start",
                 "depth", "ptypes", "attrs", "doc", "body_chars")


def attr_names(node, data):
    out = []
    for a in node.children:
        if a.type == "attribute":
            n = a.child_by_field_name("name")
            out.append((txt(data, n.start_byte, n.end_byte) if n else "?",
                        squash(txt(data, a.start_byte, a.end_byte))))
    return out


def doc_first_sentence(lines):
    s = " ".join(l.lstrip("/").strip() for l in lines)
    m = re.search(r"<summary>(.*?)</summary>", s, re.S)
    if m:
        s = m.group(1)
    s = re.sub(r'<(?:see|paramref|typeparamref)\s+\w+="([^"]*)"\s*/>', r"\1", s)
    s = squash(re.sub(r"<[^>]+>", " ", s))
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    if m:
        s = m.group(1)
    return s[:140]


def leading_docs(node, data):
    """returns (doc_lines, first_byte_including_comments)"""
    lines, first = [], node.start_byte
    p = node.prev_sibling
    while p is not None and p.type == "comment":
        t = txt(data, p.start_byte, p.end_byte)
        if not t.startswith("///"):
            break
        lines.append(t)
        first = p.start_byte
        p = p.prev_sibling
    lines.reverse()
    return lines, first


def signature(node, data, kind):
    kids = [c for c in node.children if c.type != "attribute_list"]
    if not kids:
        return squash(txt(data, node.start_byte, node.end_byte))
    start = kids[0].start_byte
    if kind in ("field", "event") and node.type != "event_declaration":
        vd = next((c for c in kids if c.type == "variable_declaration"), None)
        if vd is not None:
            head = squash(txt(data, start, vd.start_byte))
            is_const = " const " in f" {head} "
            ty = vd.child_by_field_name("type")
            names = []
            for d in vd.children:
                if d.type == "variable_declarator":
                    t = squash(txt(data, d.start_byte, d.end_byte))
                    if "=" in t:
                        n, v = t.split("=", 1)
                        t = t if (is_const and len(v) <= 40) else n.strip()
                    names.append(t)
            tys = squash(txt(data, ty.start_byte, ty.end_byte)) if ty else ""
            return squash(f"{head} {tys} {', '.join(names)}")
    body = next((c for c in kids if c.type in BODY_TYPES), None)
    end = body.start_byte if body is not None else node.end_byte
    sig = squash(txt(data, start, end)).rstrip(";").rstrip()
    if kind in ("property", "indexer", "event") and body is not None:
        if body.type == "accessor_list":
            acc = []
            for a in body.children:
                if a.type == "accessor_declaration":
                    ab = next((c for c in a.children
                               if c.type in ("block", "arrow_expression_clause")), None)
                    ae = ab.start_byte if ab is not None else a.end_byte
                    ak = [c for c in a.children if c.type != "attribute_list"]
                    acc.append(squash(txt(data, ak[0].start_byte, ae)).rstrip(";").strip())
            sig += " { " + "; ".join(acc) + "; }"
        else:
            sig += " { get; }"
    if kind == "enum" and body is not None:
        mem = []
        for m in body.children:
            if m.type == "enum_member_declaration":
                mk = [c for c in m.children if c.type != "attribute_list"]
                mem.append(squash(txt(data, mk[0].start_byte, m.end_byte)))
        sig += " { " + ", ".join(mem) + " }"
    return sig


def decl_name(node, data, kind):
    n = node.child_by_field_name("name")
    if n is not None:
        return [txt(data, n.start_byte, n.end_byte)]
    if kind in ("field", "event"):
        out = []
        for vd in node.children:
            if vd.type == "variable_declaration":
                for d in vd.children:
                    if d.type == "variable_declarator":
                        dn = d.child_by_field_name("name") or d.children[0]
                        out.append(txt(data, dn.start_byte, dn.end_byte))
        return out or ["?"]
    if kind == "indexer":
        return ["this"]
    if kind == "operator":
        return ["operator"]
    if kind == "dtor":
        return ["~"]
    return ["?"]


def param_types(node, data):
    pl = node.child_by_field_name("parameters")
    if pl is None:
        return None
    out = []
    for p in pl.children:
        if p.type == "parameter":
            t = p.child_by_field_name("type")
            out.append(WS.sub("", txt(data, t.start_byte, t.end_byte)) if t else "?")
    return out


def collect(root, data):
    entries = []

    def add(node, kind, depth, scope):
        e = Entry()
        e.kind, e.depth = kind, depth
        names = decl_name(node, data, kind)
        e.name = names[0]
        e.qual = [".".join(scope + [n]) for n in names]
        e.sig = signature(node, data, kind)
        e.start, e.end = node.start_point[0] + 1, node.end_point[0] + 1
        docs, first = leading_docs(node, data)
        e.doc = docs
        e.full_start = first
        e.ptypes = param_types(node, data)
        e.attrs = [a for c in node.children if c.type == "attribute_list"
                   for a in attr_names(c, data)]
        body = next((c for c in node.children
                     if c.type in ("block", "arrow_expression_clause")), None)
        e.body_chars = (node.end_byte - node.start_byte) if body is not None else 0
        entries.append((e, node))
        return e

    def walk(node, depth, scope):
        for c in node.children:
            t = c.type
            if t in NS_DECLS:
                e = add(c, "namespace", depth, scope)
                if t == "file_scoped_namespace_declaration":
                    walk(c, depth, scope)  # members may be nested or siblings
                else:
                    walk(c, depth + 1, scope)
            elif t in TYPE_DECLS:
                e = add(c, TYPE_DECLS[t], depth, scope)
                if t != "enum_declaration":
                    walk(c, depth + 1, scope + [e.name])
            elif t in MEMBER_DECLS:
                add(c, MEMBER_DECLS[t], depth, scope)
            elif t == "declaration_list" or t.startswith("preproc_") or t == "ERROR":
                walk(c, depth, scope)

    walk(root, 0, [])
    return entries


def render_outline(data: bytes, attrs="unity", docs="none"):
    tree, data = parse(data)
    out = []
    for e, _ in collect(tree.root_node, data):
        ind = "  " * e.depth
        if docs == "first" and e.doc:
            d = doc_first_sentence(e.doc)
            if d:
                out.append(f"{ind}// {d}")
        a = ""
        if attrs != "none":
            keep = [full if attrs == "all" or name in ("Rpc", "Header") else name
                    for name, full in e.attrs
                    if attrs == "all" or name in UNITY_ATTRS]
            if keep:
                a = "[" + ", ".join(keep) + "] "
        rng = f"{e.start}" if e.start == e.end else f"{e.start}-{e.end}"
        out.append(f"{ind}{rng} {a}{e.sig}")
    return "\n".join(out) + "\n", tree.root_node.has_error


def find_symbol(data: bytes, symbol: str):
    tree, data = parse(data)
    line = None
    ptypes = None
    m = re.match(r"^(.*?):(\d+)$", symbol)
    if m:
        symbol, line = m.group(1), int(m.group(2))
    m = re.match(r"^(.*?)\((.*)\)$", symbol)
    if m:
        symbol = m.group(1)
        ptypes = [WS.sub("", p) for p in m.group(2).split(",") if p.strip()]
    hits = []
    for e, node in collect(tree.root_node, data):
        if e.kind == "namespace":
            continue
        if not any(q == symbol or q.endswith("." + symbol) for q in e.qual):
            continue
        if ptypes is not None and e.ptypes != ptypes:
            continue
        if line is not None and not (e.start <= line <= e.end):
            continue
        hits.append((e, node))
    if line is not None and len(hits) > 1:  # innermost
        hits = [min(hits, key=lambda h: h[0].end - h[0].start)]
    return hits, data


def render_symbol(data, e, node):
    # extend start to the beginning of the first doc-comment line
    s = e.full_start
    while s > 0 and data[s - 1:s] in (b" ", b"\t"):
        s -= 1
    first_line = data.count(b"\n", 0, s) + 1
    body = txt(data, s, node.end_byte)
    return f"# {first_line}-{e.end} {e.kind} {e.qual[0]}\n{body}\n"


def read_symbol(data: bytes, symbol: str, all_=False):
    hits, data = find_symbol(data, symbol)
    if not hits:
        return f"# no symbol '{symbol}'\n", 1
    if len(hits) > 1 and not all_:
        lines = [f"# {len(hits)} matches for '{symbol}' - pick one (Name(types) or Name:LINE):"]
        for e, _ in hits:
            lines.append(f"{e.start}-{e.end} {e.sig}")
        return "\n".join(lines) + "\n", 2
    return "".join(render_symbol(data, e, n) for e, n in hits), 0


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 1
    cmd, path = argv[1], argv[2]
    data = open(path, "rb").read()
    opt = dict(zip(argv[3::1], argv[4::1]))
    sys.stdout.reconfigure(encoding="utf-8")
    if cmd == "outline":
        text, err = render_outline(data, opt.get("--attrs", "unity"), opt.get("--docs", "none"))
        sys.stdout.write(text)
        if err:
            sys.stdout.write("# note: tree-sitter reported parse errors; outline may be incomplete\n")
        return 0
    if cmd == "read":
        text, rc = read_symbol(data, argv[3], "--all" in argv)
        sys.stdout.write(text)
        return rc
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
