"""Unified-diff reader prototype.

usage:
  git show <hash> | diffreader.py [--context N] [--collapse-deleted] [--max-line N] [--file PATH] [diff.txt]

Output: commit header, overview (source files individually, everything else as
"N files, +a -b" per category), then the changes of source files only.
--file PATH prints the full diff of one file (any category), untrimmed unless --context is given.
"""
import os
import re
import sys

UNITY_YAML = {".unity", ".prefab", ".asset", ".mat", ".anim", ".controller"}
LOCK_NAMES = {"packages-lock.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
              "cargo.lock", "poetry.lock", "uv.lock", "composer.lock", "gemfile.lock"}
GENERATED = re.compile(r"(\.min\.(js|css)|\.g\.cs|\.generated\.cs|\.designer\.cs)$", re.I)
MINIFIABLE = {".js", ".css", ".json", ".html", ".svg", ".map", ".xml"}
CAT_LABEL = {"meta": ".meta", "unity_yaml": "Unity YAML", "lfs": "LFS pointers",
             "binary": "binary", "lock": "lock files", "generated": "generated/minified"}
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
WS = re.compile(r"\s+")


def unquote(p):
    if len(p) >= 2 and p[0] == '"' and p[-1] == '"':
        raw = p[1:-1]
        out = bytearray()
        i = 0
        while i < len(raw):
            ch = raw[i]
            if ch == "\\" and i + 1 < len(raw):
                nx = raw[i + 1]
                if nx in "01234567":
                    out.append(int(raw[i + 1:i + 4], 8)); i += 4; continue
                out += {"n": b"\n", "t": b"\t", '"': b'"', "\\": b"\\"}.get(nx, nx.encode()); i += 2; continue
            out += ch.encode("utf-8"); i += 1
        return out.decode("utf-8", "replace")
    return p


class FileDiff:
    def __init__(self, lines):
        self.lines = lines
        self.raw_chars = sum(len(l) + 1 for l in lines)
        self.combined = not lines[0].startswith("diff --git ")
        self.old = self.new = None
        self.status = "M"
        self.similarity = None
        self.binary = False
        self.hunks = []  # (old_start, new_start, func, [lines])
        self.added = self.removed = 0
        self.lfs = False
        self.longline = False
        self._parse()

    def _parse(self):
        L = self.lines
        i = 1
        while i < len(L) and not L[i].startswith("@@"):
            l = L[i]
            if l.startswith("new file mode"):
                self.status = "A"
            elif l.startswith("deleted file mode"):
                self.status = "D"
            elif l.startswith("rename from "):
                self.old = unquote(l[12:]); self.status = "R"
            elif l.startswith("rename to "):
                self.new = unquote(l[10:])
            elif l.startswith("copy from "):
                self.old = unquote(l[10:]); self.status = "C"
            elif l.startswith("copy to "):
                self.new = unquote(l[8:])
            elif l.startswith("similarity index "):
                self.similarity = l[17:]
            elif l.startswith("Binary files ") or l.startswith("GIT binary patch"):
                self.binary = True
            elif l.startswith("--- ") and self.old is None and l[4:] != "/dev/null":
                self.old = unquote(l[4:].rstrip("\t"))[2:]
            elif l.startswith("+++ ") and self.new is None and l[4:] != "/dev/null":
                self.new = unquote(l[4:].rstrip("\t"))[2:]
            i += 1
        if self.old is None and self.new is None:
            m = re.match(r'^diff --git ("a/.*"|a/.*?) ("b/.*"|b/.*)$', L[0])
            if m:
                self.old, self.new = unquote(m.group(1))[2:], unquote(m.group(2))[2:]
            else:
                self.new = L[0].split(" ", 2)[-1]
        self.path = self.new or self.old
        self.old = self.old or self.path
        if self.combined:
            return
        cur = None
        while i < len(L):
            l = L[i]
            m = HUNK.match(l)
            if m:
                cur = (int(m.group(1)), int(m.group(3)), m.group(5), [])
                self.hunks.append(cur)
            elif cur is not None:
                cur[3].append(l)
                if l.startswith("+"):
                    self.added += 1
                    if "git-lfs.github.com/spec" in l or l.startswith("+oid sha256:"):
                        self.lfs = True
                    if len(l) > 2000:
                        self.longline = True
                elif l.startswith("-"):
                    self.removed += 1
                    if l.startswith("-oid sha256:"):
                        self.lfs = True
            i += 1

    @property
    def category(self):
        p = self.path.lower()
        base = os.path.basename(p)
        ext = os.path.splitext(p)[1]
        if self.binary:
            return "binary"
        if ext == ".meta":
            return "meta"
        if self.lfs:
            return "lfs"
        if base in LOCK_NAMES or ext == ".lock":
            return "lock"
        if ext in UNITY_YAML:
            return "unity_yaml"
        # long-line heuristic only for formats that get minified; prose (.md) has long lines too
        if GENERATED.search(p) or (self.longline and ext in MINIFIABLE):
            return "generated"
        return "source"

    @property
    def pure_rename(self):
        return self.status in ("R", "C") and not self.hunks and not self.binary


def counts(a, r):
    return " ".join(x for x in (f"+{a}" if a else "", f"−{r}" if r else "") if x) or "±0"


def hunk_ws_only(lines):
    rem = [l[1:] for l in lines if l.startswith("-")]
    add = [l[1:] for l in lines if l.startswith("+")]
    return WS.sub("", "".join(rem)) == WS.sub("", "".join(add))


def trim_hunk(old0, new0, func, lines, ctx):
    """re-emit a hunk with at most ctx context lines around each change run"""
    n = len(lines)
    changed = [l[:1] in "+-\\" and l != "" for l in lines]
    keep = list(changed)
    if ctx > 0:
        for i, c in enumerate(changed):
            if c:
                for j in range(max(0, i - ctx), min(n, i + ctx + 1)):
                    keep[j] = True
    out = []
    o, nw = old0, new0
    i = 0
    first = True
    while i < n:
        if not keep[i]:
            if lines[i][:1] not in "+\\":
                o += 1
            if lines[i][:1] not in "-\\":
                nw += 1
            i += 1
            continue
        j = i
        so, sn, co, cn = o, nw, 0, 0
        while j < n and keep[j]:
            t = lines[j][:1]
            if t == "+":
                cn += 1
            elif t == "-":
                co += 1
            elif t != "\\":
                co += 1; cn += 1
            j += 1
        o, nw = so + co, sn + cn
        out.append(f"@@ -{so},{co} +{sn},{cn} @@{func if first else ''}")
        out.extend(lines[i:j])
        first = False
        i = j
    return out


def render_file(fd, ctx, max_line=None):
    """changes of one source file -> list of lines"""
    out = _render_file(fd, ctx)
    if max_line:
        out = [l if len(l) <= max_line else f"{l[:max_line]}…[+{len(l) - max_line} chars]" for l in out]
    return out


def _render_file(fd, ctx):
    out = []
    if fd.combined:
        return fd.lines[1:]
    for old0, new0, func, lines in fd.hunks:
        while lines and lines[-1] == "":
            lines = lines[:-1]
        a = sum(1 for l in lines if l.startswith("+"))
        r = sum(1 for l in lines if l.startswith("-"))
        if a and r and hunk_ws_only(lines):
            out.append(f"@@ -{old0} +{new0} @@ whitespace-only change ({counts(a, r)})")
        elif ctx is None:
            out.append(f"@@ -{old0} +{new0} @@{func}")
            out.extend(lines)
        else:
            out.extend(trim_hunk(old0, new0, func, lines, ctx))
    return out


def split(text):
    lines = text.split("\n")
    idx = [i for i, l in enumerate(lines)
           if l.startswith("diff --git ") or l.startswith("diff --cc ") or l.startswith("diff --combined ")]
    if not idx:
        return lines, []
    head = lines[:idx[0]]
    files = []
    for a, b in zip(idx, idx[1:] + [len(lines)]):
        files.append(FileDiff(lines[a:b]))
    return head, files


def render(text, context=1, collapse_deleted=False, file=None, max_line=None):
    head, files = split(text)
    if file is not None:
        want = file.replace("\\", "/")
        hits = [f for f in files if f.path == want or f.old == want] or \
               [f for f in files if want in f.path]
        if not hits:
            return f"# no file matching '{file}' in this diff\n", {}
        out = []
        for f in hits:
            if context is None:
                out.extend(l for l in f.lines)
            else:
                out.append(f"== {f.path} ({counts(f.added, f.removed)}) [{f.category}]")
                out.extend(["(binary)"] if f.binary else render_file(f, context))
        return "\n".join(out) + "\n", {}

    while head and head[-1] == "":
        head.pop()
    out = list(head)
    stats = {}
    for f in files:
        s = stats.setdefault(f.category, dict(files=0, added=0, removed=0, raw_chars=0))
        s["files"] += 1; s["added"] += f.added; s["removed"] += f.removed; s["raw_chars"] += f.raw_chars
    stats["_header_chars"] = sum(len(l) + 1 for l in head)
    ta = sum(f.added for f in files); tr = sum(f.removed for f in files)
    out.append(f"== {len(files)} files changed, {counts(ta, tr)}")
    src = [f for f in files if f.category == "source"]
    body = []
    if src:
        out.append(f"source ({len(src)}):")
    for f in src:
        ws_all = bool(f.hunks) and all(
            any(l.startswith("+") for l in h[3]) and any(l.startswith("-") for l in h[3]) and hunk_ws_only(h[3])
            for h in f.hunks)
        c = counts(f.added, f.removed)
        if f.pure_rename:
            out.append(f" {f.status} {f.old} → {f.new}")
        elif ws_all:
            out.append(f" M {f.path} {c} whitespace-only")
        elif f.status == "D" and collapse_deleted:
            out.append(f" D {f.path} {c} (deleted, content not shown)")
        elif not f.hunks and not f.combined:
            out.append(f" {f.status} {f.path} (mode/empty change)")
        else:
            name = f"{f.old} → {f.new} ({f.similarity})" if f.status in ("R", "C") else f.path
            out.append(f" {f.status} {name} {c}")
            body.append(f"== {f.path}")
            body.extend(render_file(f, context, max_line))
    hidden = [k for k in CAT_LABEL if k in stats]
    if hidden:
        out.append("not shown (request one with --file <path>):")
        for k in hidden:
            s = stats[k]
            out.append(f" {CAT_LABEL[k]}: {s['files']} files, {counts(s['added'], s['removed'])}")
    out.extend(body)
    return "\n".join(out) + "\n", stats


def main(argv):
    args = argv[1:]
    ctx, cd, file, path, ml = 1, False, None, None, None
    ctx_given = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--context":
            ctx = int(args[i + 1]); ctx_given = True; i += 2
        elif a == "--file":
            file = args[i + 1]; i += 2
        elif a == "--max-line":
            ml = int(args[i + 1]); i += 2
        elif a == "--collapse-deleted":
            cd = True; i += 1
        elif a in ("-h", "--help"):
            print(__doc__); return 0
        else:
            path = a; i += 1
    data = open(path, "rb").read() if path and path != "-" else sys.stdin.buffer.read()
    text = data.decode("utf-8", "replace")
    if file is not None and not ctx_given:
        ctx = None
    out, _ = render(text, ctx, cd, file, ml)
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
