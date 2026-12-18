"""Part B measurements on the last 40 commits (read-only git show / git diff)."""
import collections, json, os, re, statistics, subprocess, sys
from diffreader import render, CAT_LABEL

REPO = os.environ.get("SPIKE_UNITY_PROJECT", "").rstrip("/") + "/"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(encoding="utf-8")
HIDDEN_EXT = {".meta", ".unity", ".prefab", ".asset", ".mat", ".anim", ".controller"}


def git(*a):
    return subprocess.run(["git", "--no-optional-locks", "-C", REPO, *a], capture_output=True, check=True).stdout.decode("utf-8", "replace")


def tok(c):
    return round(c / 4)


def raw_changes(text):
    """independent, count-driven parse: path -> Counter of +/- lines; plus set of binary/LFS paths"""
    files, special = {}, set()
    cur = None
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        l = lines[i]
        if l.startswith("diff --git "):
            cur = None
            j = i + 1
            path = None
            while j < len(lines) and not lines[j].startswith("@@ ") and not lines[j].startswith("diff --git "):
                if lines[j].startswith("+++ b/"): path = lines[j][6:].rstrip("\t")
                elif lines[j].startswith("--- a/") and path is None: path = lines[j][6:].rstrip("\t")
                elif lines[j].startswith("Binary files") or lines[j].startswith("GIT binary"): path = "\0bin"
                j += 1
            if path and path != "\0bin":
                cur = files.setdefault(path, collections.Counter())
                curpath = path
            i = j
            continue
        m = re.match(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", l)
        if m and cur is not None:
            o = int(m.group(1) or 1); n = int(m.group(2) or 1)
            i += 1
            while (o > 0 or n > 0) and i < len(lines):
                t = lines[i][:1]
                if t == "+": n -= 1; cur[lines[i]] += 1
                elif t == "-": o -= 1; cur[lines[i]] += 1
                elif t == "\\": pass
                else: o -= 1; n -= 1
                if "git-lfs.github.com/spec" in lines[i] or lines[i][1:].startswith("oid sha256:"): special.add(curpath)
                i += 1
            continue
        i += 1
    return files, special


def out_changes(out):
    files = {}
    cur = None
    ws = 0
    for l in out.split("\n"):
        if l.startswith("== "):
            cur = files.setdefault(l[3:], collections.Counter())
        elif cur is not None and l[:1] in ("+", "-"):
            cur[l] += 1
        elif "whitespace-only" in l:
            ws += 1
    return files, ws


def verify(raw, out):
    rf, special = raw_changes(raw)
    of, ws = out_changes(out)
    exp_files = exp_lines = missing_lines = missing_files = 0
    for p, c in rf.items():
        if os.path.splitext(p)[1].lower() in HIDDEN_EXT or p in special:
            continue
        exp_files += 1
        exp_lines += sum(c.values())
        got = of.get(p)
        if got is None:
            missing_files += 1; missing_lines += sum(c.values()); continue
        missing_lines += sum((c - got).values())
    return dict(src_files=exp_files, src_lines=exp_lines, missing_files=missing_files, missing_lines=missing_lines, ws_collapsed=ws)


def measure(raw):
    r = dict(raw=len(raw))
    for ctx in (0, 1, 3):
        out, stats = render(raw, ctx)
        r[f"ctx{ctx}"] = len(out)
        if ctx == 1:
            r["stats"] = stats
            r["verify1"] = verify(raw, out)
        if ctx == 0:
            r["verify0"] = verify(raw, out)
    out, _ = render(raw, 1, collapse_deleted=True)
    r["ctx1_nodel"] = len(out)
    r["ctx1_ml400"] = len(render(raw, 1, max_line=400)[0])
    r["ctx1_nodel_ml400"] = len(render(raw, 1, collapse_deleted=True, max_line=400)[0])
    r["longline_chars"] = sum(len(l) for l in raw.split(chr(10)) if len(l) > 400)
    return r


hashes = git("log", "-40", "--format=%H").split()
rows = []
for h in hashes:
    r = measure(git("show", h))
    r["hash"] = h[:9]
    rows.append(r)

print("hash | raw chars | ~tok | ctx0 | ctx1 | ctx3 | ctx1+collapse-deleted | ctx1/raw | src files | missing lines ctx1/ctx0 | ws hunks")
for r in rows:
    v = r["verify1"]
    print(f"{r['hash']} | {r['raw']} | {tok(r['raw'])} | {r['ctx0']} | {r['ctx1']} | {r['ctx3']} | {r['ctx1_nodel']} | {r['ctx1']/r['raw']:.0%} | {v['src_files']} | {v['missing_lines']}/{r['verify0']['missing_lines']} | {v['ws_collapsed']}")


def dist(k):
    xs = [r[k] for r in rows]
    return f"min {min(xs)} / median {statistics.median(xs):.0f} / max {max(xs)} / total {sum(xs)} (~{tok(sum(xs))} tok)"


print("\n## distribution over 40 commits (chars)")
print("raw chars sitting in lines >400 chars:", sum(r["longline_chars"] for r in rows))
for k in ("raw", "ctx0", "ctx1", "ctx3", "ctx1_nodel", "ctx1_ml400", "ctx1_nodel_ml400"):
    print(f"{k:17} {dist(k)}  = {sum(r[k] for r in rows)/sum(r['raw'] for r in rows):.1%} of raw")
ratios = sorted(r["ctx1"] / r["raw"] for r in rows)
print(f"per-commit ratio ctx1/raw: min {ratios[0]:.0%} median {statistics.median(ratios):.0%} max {ratios[-1]:.0%}; commits where reader output > raw: {sum(1 for x in ratios if x > 1)}")

print("\n## raw volume share by category (40 commits)")
tot = sum(r["raw"] for r in rows)
agg = collections.Counter(); nfiles = collections.Counter()
for r in rows:
    for k, s in r["stats"].items():
        if k == "_header_chars": agg["(commit header)"] += s
        else: agg[k] += s["raw_chars"]; nfiles[k] += s["files"]
for k, v in agg.most_common():
    print(f"{k:16} {v:>9} chars {v/tot:6.1%}  files={nfiles.get(k,'')}")
print("verification all 40 commits: src lines expected", sum(r['verify1']['src_lines'] for r in rows),
      "missing ctx1", sum(r['verify1']['missing_lines'] for r in rows), "missing ctx0", sum(r['verify0']['missing_lines'] for r in rows),
      "ws-collapsed hunks", sum(r['verify1']['ws_collapsed'] for r in rows))

raw = git("diff", "HEAD~40", "HEAD")
rr = measure(raw)
print("\n## range diff HEAD~40..HEAD")
print({k: v for k, v in rr.items() if k != "stats"})
for k, s in rr["stats"].items():
    if k != "_header_chars": print(f"  {k:12} files={s['files']} +{s['added']} -{s['removed']} raw_chars={s['raw_chars']} ({s['raw_chars']/rr['raw']:.1%})")
rr["hash"] = "HEAD~40..HEAD"
json.dump(dict(commits=rows, range=rr), open(os.path.join(HERE, "results_diff.json"), "w"), indent=1)
