#!/usr/bin/env python3
"""Measure the prototype reader against raw / grep+tail on real logs.
Prints numbers only (plus masked, truncated bundle heads for manual judging
when --judge is given). Reads logs in place."""
import glob, io, json, os, re, sys, time
from collections import deque
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logreader as lr

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
GREP = re.compile(r"error|exception|warning|failed", re.I)

# --- independent error extraction (line regexes, no entry splitting) -------
R_EXC = re.compile(r"^[\w.]*(?:Exception|Error): |^[A-Z]\w*(?:\.\w+)*Exception\b")
R_CS = re.compile(r"\berror [A-Z]{1,4}\d+:")
R_LOGERR = re.compile(r"Debug:Log(?:Error|Exception|Assert)\w*\s?\(")
R_PLUMB = re.compile(r"^UnityEngine\.[\w.]+:\w+ ?\(")
R_FRAMEISH = re.compile(r"^\s+at \S|^[\w.`<>/+$]+[:.][\w<>.`|$]+ ?\(.*\)")
R_NUM = re.compile(r"[0-9a-fA-F]{8,}|\d+")


def smask(s, cap=120):
    return R_NUM.sub("#", s.strip())[:cap]


def independent_errors(path):
    """-> dict masked_msg -> masked first following frame-ish line (or None)"""
    errs = {}
    buf = deque(maxlen=60)
    pending = None
    for _, s in lr.read_lines(path):
        if pending is not None:
            if R_FRAMEISH.search(s) and errs.get(pending) is None:
                errs[pending] = smask(s)
            pending = None
        if R_EXC.search(s) or R_CS.search(s):
            k = smask(s)
            errs.setdefault(k, None)
            pending = k
        elif R_LOGERR.search(s):
            # walk back over logging plumbing to the message line
            msg = None
            b = list(buf)
            i = len(b) - 1
            while i >= 0 and (R_PLUMB.search(b[i]) or b[i].startswith("  at ")):
                i -= 1
            if i >= 0 and b[i].strip():
                msg = b[i]
                k = smask(msg)
                if errs.get(k) is None:
                    errs[k] = smask(b[i + 1]) if i + 1 < len(b) else smask(s)
        buf.append(s)
    return errs


def grep_tail(path):
    hits = []
    tail = deque(maxlen=200)
    chars = lines = 0
    for no, s in lr.read_lines(path):
        chars += len(s) + 1
        lines += 1
        if GREP.search(s):
            hits.append("%d:%s" % (no, s))
        tail.append(s)
    return chars, lines, "\n".join(hits) + "\n" + "\n".join(tail) + "\n"


def masked_text(t):
    return "\n".join(smask(l, 4000) for l in t.split("\n"))


def check(errs, text):
    mt = masked_text(text)
    # lines in reader output carry a "[E1] L12 x3 (last L9) " prefix -> substring search
    miss = [k for k in errs if k not in mt]
    with_stack = [k for k, f in errs.items() if f]
    stack_ok = sum(1 for k in with_stack if k in mt and errs[k] in mt)
    return miss, len(with_stack), stack_ok


def measure(label, path, judge=False):
    r = {"file": label, "bytes": os.path.getsize(path)}
    chars, lines, b_text = grep_tail(path)
    r["raw_chars"], r["raw_lines"], r["raw_tok"] = chars, lines, chars // 4
    r["b_chars"] = len(b_text)
    outs = {}
    for name, kw in [("c_full", {}), ("d_warn", {"level": "warning"}), ("e_overview", {"overview": True}),
                     ("x_exact", {"exact": True}), ("x_relpaths", {"relpaths": True}),
                     ("x_allframes", {"max_frames": 0}), ("x_nomulti", {"multiline": False})]:
        buf = io.StringIO()
        t = time.perf_counter()
        res = lr.run(path, out=buf, **kw)
        res["wall"] = time.perf_counter() - t
        outs[name] = (buf.getvalue(), res)
        r[name + "_chars"] = len(buf.getvalue())
        if name in ("c_full", "d_warn", "e_overview"):
            with open(os.path.join(OUT, "%s.%s.txt" % (label, name)), "w", encoding="utf-8") as f:
                f.write(buf.getvalue())
    full = outs["c_full"][1]
    r.update(entries=full["entries"], bundles=full["bundles"],
             repeat_share=round(full["repeats"] / max(1, full["entries"]), 3),
             runtime_s=round(full["wall"], 2), levels=full["level_cnt"], level_how=full["level_how"],
             exact_bundles=outs["x_exact"][1]["bundles"], relpath_bundles=outs["x_relpaths"][1]["bundles"])
    r["entries_nomulti"] = outs["x_nomulti"][1]["entries"]
    bo = full["bundle_objs"]
    r["nonlog_by_stack"] = sum(b.count for b in bo if b.level != "log" and b.how == "stack")
    r["nonlog_by_text"] = sum(b.count for b in bo if b.level != "log" and b.how == "text")
    r["orphan_stack_entries"] = sum(b.count for b in bo if b.nmsg == 0)
    r["entries_with_stack"] = sum(b.count for b in bo if len(b.lines) > b.nmsg)
    r["median_first_chars"] = sorted(len("\n".join(b.lines)) for b in bo)[len(bo) // 2] if bo else 0

    errs = independent_errors(path)
    r["distinct_errors"] = len(errs)
    for name, text in [("b", b_text), ("c", outs["c_full"][0]), ("d", outs["d_warn"][0]),
                       ("c_allframes", outs["x_allframes"][0])]:
        miss, ws, ok = check(errs, text)
        r["miss_" + name] = len(miss)
        r["errors_with_stack"] = ws
        r["stack_ok_" + name] = ok
        if judge and miss and name in ("c", "d"):
            print("  MISSING in (%s): %d, e.g." % (name, len(miss)))
            for k in miss[:6]:
                print("     ", lr.mask(k)[:110])
    for k in ("b", "c_full", "d_warn", "e_overview", "x_exact", "x_relpaths", "x_allframes"):
        key = "b_chars" if k == "b" else k + "_chars"
        r["ratio_" + k] = round(chars / max(1, r[key]), 1)
    if judge:
        print("  top bundles of", label)
        for b in sorted(bo, key=lambda b: -b.count)[:5]:
            vs = sorted(b.variants)
            print("   [%s] x%d variants(first line, cap 50)=%d stack=%s" % (b.id, b.count, len(vs), len(b.lines) > b.nmsg))
            for v in vs[:3]:
                print("       ", lr.mask(v, True)[:120])
    return r


def pick_files():
    files = []
    la = os.environ.get("LOCALAPPDATA", "")
    for n in ("Editor.log", "Editor-prev.log"):
        p = os.path.join(la, "Unity", "Editor", n)
        if os.path.exists(p):
            files.append((n.replace(".log", ""), p))
    pl = glob.glob(os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "LocalLow", "*", "*", "Player*.log"))
    pl.sort(key=os.path.getsize, reverse=True)
    if pl:
        newest = max(pl, key=os.path.getmtime)
        chosen = [("Player-big", pl[0])]
        mid = [p for p in pl if 1_000_000 < os.path.getsize(p) < 6_000_000]
        if mid: chosen.append(("Player-mid", mid[-1]))
        if newest not in [c[1] for c in chosen]: chosen.append(("Player-new", newest))
        files += chosen
    return files, len(pl)


if __name__ == "__main__":
    judge = "--judge" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    files, npl = pick_files()
    print("player logs found:", npl)
    allr = []
    for label, path in files:
        r = measure(label, path, judge)
        allr.append(r)
        print(json.dumps(r))
    with open(os.path.join(OUT, "results.json"), "w") as f:
        json.dump(allr, f, indent=1)
