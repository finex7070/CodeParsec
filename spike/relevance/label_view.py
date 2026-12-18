"""Prints prompt/top-hit pairs for manual labelling (private output, console only). Usage: label_view.py START COUNT"""
import json, random, sys, re
from pathlib import Path
from relevance_lib import fold
D = Path(__file__).resolve().parent / "labels_tmp"
items = json.loads((D / "evalset_private.json").read_text(encoding="utf-8"))
N_LABEL = 168

def selection():
    h = [i for i in items if i["hit"]]
    h.sort(key=lambda i: i["features"]["bm25"])
    rnd = random.Random(7); strata = {}
    for k, it in enumerate(h):
        strata.setdefault((k * 6 // len(h), it["features"]["same_project"]), []).append(it)
    for s in strata.values(): rnd.shuffle(s)
    out = []
    while len(out) < N_LABEL and any(strata.values()):
        for key in sorted(strata):
            if strata[key] and len(out) < N_LABEL: out.append(strata[key].pop())
    rnd.shuffle(out)
    return out

def window(text, matched, width=420):
    f = fold(text)
    if len(text) <= width: return text
    pos = [m.start() for t in set(matched) for m in re.finditer(re.escape(t), f)]
    best = 0; bn = -1
    for p in pos:
        n = len({t for t in matched if f.find(t, max(0, p - 40), p - 40 + width) >= 0})
        if n > bn: bn = n; best = max(0, p - 40)
    return ("…" if best else "") + text[best:best + width] + "…"

if __name__ == "__main__":
    sel = selection()
    (D / "label_order.json").write_text(json.dumps([i["id"] for i in sel]))
    a, n = int(sys.argv[1]), int(sys.argv[2])
    for k, it in enumerate(sel[a:a + n], a):
        h = it["hit"]; sp = "SAME" if it["features"]["same_project"] else "other"
        base = lambda p: (p or "?").replace("/", "\\").rstrip("\\").split("\\")[-1]
        print("=== #%d %s [%s] %s%s" % (k, it["id"], sp, base(it["cwd"]), " FIRST" if it["is_first"] else ""))
        print("PROMPT:", " ".join(it["prompt"].split())[:320])
        print("HIT(%s) terms=%s:" % (h["role"], ",".join(h["matched"])), " ".join(window(h["text"], h["matched"]).split()))
        print("HIT-SESSION-FIRST:", " ".join((h["first_prompt"] or "").split())[:110])

def rest():
    """Second round: all remaining pairs with a hit (private console output)."""
    done = set(json.loads((D / "label_order.json").read_text()))
    r = [i for i in items if i["hit"] and i["id"] not in done]
    r.sort(key=lambda i: i["id"])
    return r
