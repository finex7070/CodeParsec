"""Completeness: every declaration node in the syntax tree must appear in the outline (all files).
Also finds files with overloads / nested types for the read test."""
import os, sys, collections
from outline import parse, collect, TYPE_DECLS, MEMBER_DECLS, NS_DECLS
REPO = os.environ.get("SPIKE_UNITY_PROJECT", "").rstrip("/") + "/"
want = set(TYPE_DECLS) | set(MEMBER_DECLS) | set(NS_DECLS)
tot_tree = tot_out = bad = 0
over = []
for line in open("sizes.txt", encoding="utf-8"):
    size, p = line.rstrip("\n").split(" ", 1)
    tree, d = parse(open(REPO + p, "rb").read())
    cnt = 0
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type in want: cnt += 1
        stack.extend(n.children)
    ents = collect(tree.root_node, d)
    tot_tree += cnt; tot_out += len(ents)
    if cnt != len(ents):
        bad += 1; print("MISMATCH", p, cnt, len(ents))
    c = collections.Counter(e.qual[0] for e, _ in ents if e.kind == "method")
    nested = sum(1 for e, _ in ents if e.depth >= 2 and e.kind in ("class", "struct", "enum"))
    ov = sum(1 for v in c.values() if v > 1)
    if ov >= 2 and nested >= 1 and 15000 < int(size) < 60000: over.append((ov, nested, size, p))
print("decl nodes in trees:", tot_tree, "outline entries:", tot_out, "files mismatching:", bad)
for o in sorted(over, reverse=True)[:5]: print(o)
