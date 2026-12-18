"""Evaluates simple rule sets on labels_tmp/labels.json (numbers only, no text).

Two decisions: "content" (positive = high) and "hint" (positive = medium or high).
Protocol: 300 random stratified half splits; parameters are chosen on the tuning half (max F-beta),
precision / recall are measured on the other half; firing rate = share of ALL sampled prompts that trigger.
"""
import itertools, json, math, random, statistics, sys
from pathlib import Path

D = json.loads((Path(__file__).resolve().parent / "labels_tmp" / "labels.json").read_text())
if "--no-trivial" in sys.argv:      # sensitivity: drop verbatim repeats of scripted test prompts
    D = [d for d in D if not d["trivial_dup"]]
for d in D:
    f = d["features"]
    d["x"] = dict(f, long=int(f["n_cand"] >= 4), hit=d["has_hit"])
    if d["has_hit"]:
        d["x"]["lin"] = None

SPLITS, SEED = 300, 11


def rng(a, b, step):
    n = int(round((b - a) / step)); return [round(a + i * step, 3) for i in range(n + 1)]


def lin(x, a_proj, a_id, a_bi, a_age):
    return (x["idf_sum"] + a_proj * x["same_project"] + a_id * min(x["n_ident_match"], 2) + a_bi * min(x["bigrams"], 2)
            - a_age * math.log10(1 + max(x["age_days"] or 0, 0)))


# name -> (description, parameter grid, predicate(x, params)); every rule requires a hit
FAM = {
    "B0 raw bm25 <= T (no skip)": ([(t,) for t in rng(-60, -4, 1)], lambda x, p: x["bm25"] <= p[0]),
    "B1 raw bm25 <= T, >=4 terms": ([(t,) for t in rng(-60, -4, 1)], lambda x, p: x["long"] and x["bm25"] <= p[0]),
    "B2 bm25/term <= T, >=4 terms": ([(t,) for t in rng(-8, -0.5, 0.25)], lambda x, p: x["long"] and x["bm25_per_term"] <= p[0]),
    "R1 idf_sum >= T": ([(t,) for t in rng(6, 60, 1)], lambda x, p: x["long"] and x["idf_sum"] >= p[0]),
    "R2 idf_sum >= T & n_match >= k": ([(t, k) for t in rng(6, 50, 2) for k in (2, 3, 4)],
                                       lambda x, p: x["long"] and x["idf_sum"] >= p[0] and x["n_match"] >= p[1]),
    "R3 idf_sum >= T & same project": ([(t,) for t in rng(6, 50, 1)], lambda x, p: x["long"] and x["same_project"] and x["idf_sum"] >= p[0]),
    "R4 idf_sum >= T (same proj) / T+d (other)": ([(t, d) for t in rng(6, 40, 2) for d in (4, 8, 12, 16, 24)],
                                                  lambda x, p: x["long"] and x["idf_sum"] >= p[0] + (0 if x["same_project"] else p[1])),
    "R5 idf_sum >= T & age <= A days": ([(t, a) for t in rng(6, 40, 2) for a in (3, 7, 14, 30, 60)],
                                        lambda x, p: x["long"] and x["idf_sum"] >= p[0] and (x["age_days"] or 0) <= p[1]),
    "R6 idf_sum >= T & (ident or bigram match)": ([(t,) for t in rng(6, 40, 1)],
                                                  lambda x, p: x["long"] and x["idf_sum"] >= p[0] and (x["n_ident_match"] >= 1 or x["bigrams"] >= 1)),
    "R7 n_match >= k & idf_share >= s": ([(k, s) for k in (2, 3, 4, 5) for s in rng(0.1, 0.9, 0.1)],
                                         lambda x, p: x["long"] and x["n_match"] >= p[0] and x["idf_share"] >= p[1]),
    "R8 idf_sum >= T & gap2 >= g": ([(t, g) for t in rng(6, 40, 2) for g in (0, 1, 2, 4, 6)],
                                    lambda x, p: x["long"] and x["idf_sum"] >= p[0] and x["gap2"] >= p[1]),
    "R9 idf_sum >= T & same project & chunks in session >= c": ([(t, c) for t in rng(6, 40, 1) for c in (2, 3, 5)],
        lambda x, p: x["long"] and x["same_project"] and x["idf_sum"] >= p[0] and x["sess_chunks"] >= p[1]),
    "R10 idf_sum >= T & chunks in session >= c": ([(t, c) for t in rng(6, 40, 1) for c in (2, 3, 5)],
        lambda x, p: x["long"] and x["idf_sum"] >= p[0] and x["sess_chunks"] >= p[1]),
    "L1 idf_sum + a*proj + b*ident + c*bigram - d*log10(1+age) >= T":
        ([(t, a, b, c, d) for t in rng(6, 44, 2) for a in (0, 4, 8) for b in (0, 3) for c in (0, 3) for d in (0, 3, 6)],
         lambda x, p: x["long"] and lin(x, *p[1:]) >= p[0]),
    "L2 idf_sum + 6*proj - 4*log10(1+age) >= T (fixed weights)":
        ([(t,) for t in rng(0, 44, 1)], lambda x, p: x["long"] and lin(x, 6, 0, 0, 4) >= p[0]),
}


def fire(rows, pred, p):
    return [bool(r["has_hit"] and pred(r["x"], p)) for r in rows]


def prf(rows, fired, pos, beta):
    tp = sum(1 for r, f in zip(rows, fired) if f and r["label"] in pos)
    fp = sum(1 for r, f in zip(rows, fired) if f and r["label"] not in pos)
    fn = sum(1 for r, f in zip(rows, fired) if not f and r["label"] in pos)
    P = tp / (tp + fp) if tp + fp else 0.0; R = tp / (tp + fn) if tp + fn else 0.0
    F = (1 + beta * beta) * P * R / (beta * beta * P + R) if P + R else 0.0
    return P, R, F, tp, fp, fn


def wilson(k, n, z=1.96):
    if not n: return (0.0, 1.0)
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d, (c + h) / d)


def best(rows, grid, pred, pos, beta):
    b = None
    for p in grid:
        F = prf(rows, fire(rows, pred, p), pos, beta)[2]
        if b is None or F > b[0] + 1e-12: b = (F, p)
    return b[1]


def run(pos, beta, title):
    print("\n=== %s (positives: %s; tuned for F%.1f) ===" % (title, "+".join(pos), beta))
    print("%-62s | %-22s | %-17s | %s" % ("rule", "held-out P / R (mean±sd)", "fire% all (mean)", "whole sample at its best params: P R fire% [tp fp fn] params"))
    rnd = random.Random(SEED)
    strata = {}
    for r in D: strata.setdefault(r["label"], []).append(r)
    splits = []
    for _ in range(SPLITS):
        a, b = [], []
        for s in strata.values():
            s = s[:]; rnd.shuffle(s); h = len(s) // 2 + (rnd.random() < 0.5 and len(s) % 2)
            a += s[:h]; b += s[h:]
        splits.append((a, b))
    res = {}
    for name, (grid, pred) in FAM.items():
        Ps, Rs, Fr = [], [], []
        for a, b in splits:
            p = best(a, grid, pred, pos, beta)
            P, R, F, tp, fp, fn = prf(b, fire(b, pred, p), pos, beta)
            if tp + fp: Ps.append(P)
            Rs.append(R); Fr.append(sum(fire(D, pred, p)) / len(D))
        p = best(D, grid, pred, pos, beta)
        fa = fire(D, pred, p); P, R, F, tp, fp, fn = prf(D, fa, pos, beta)
        lo, hi = wilson(tp, tp + fp)
        res[name] = (statistics.mean(Ps), statistics.mean(Rs))
        print("%-62s | P %.2f±%.2f R %.2f±%.2f | %5.1f%%            | P %.2f [%.2f-%.2f] R %.2f fire %4.1f%% [%d %d %d] %s" % (
            name[:62], statistics.mean(Ps), statistics.pstdev(Ps), statistics.mean(Rs), statistics.pstdev(Rs),
            100 * statistics.mean(Fr), P, lo, hi, R, 100 * sum(fa) / len(D), tp, fp, fn, p))
    return res


def fixed(name, pred, pos):
    fa = [bool(r["has_hit"] and pred(r["x"])) for r in D]
    P, R, F, tp, fp, fn = prf(D, fa, pos, 1)
    lo, hi = wilson(tp, tp + fp); rl, rh = wilson(tp, tp + fn)
    print("%-74s P %.2f [%.2f-%.2f]  R %.2f [%.2f-%.2f]  fire %4.1f%%  tp/fp/fn %d/%d/%d" % (name, P, lo, hi, R, rl, rh, 100 * sum(fa) / len(D), tp, fp, fn))


if __name__ == "__main__":
    from collections import Counter
    print("sample:", len(D), Counter(d["label"] for d in D))
    if "--fixed" not in sys.argv:
        run(("high",), 0.5, "CONTENT")
        run(("high", "medium"), 0.5, "HINT (precision-weighted)")
    S = lambda x: lin(x, 6, 0, 0, 4)
    print("--- fixed rules on the whole sample (Wilson 95 % intervals) ---")
    for pos, nm in ((("high",), "content"), (("high", "medium"), "hint")):
        print("decision:", nm)
        fixed(" baseline raw bm25 <= -18 (all prompts)", lambda x: x["bm25"] <= -18, pos)
        fixed(" baseline raw bm25 <= -17, >= 4 terms", lambda x: x["long"] and x["bm25"] <= -17, pos)
        fixed(" idf_sum >= 13 & same project", lambda x: x["long"] and x["same_project"] and x["idf_sum"] >= 13, pos)
        fixed(" idf_sum >= 13 & same project & >= 3 chunks", lambda x: x["long"] and x["same_project"] and x["idf_sum"] >= 13 and x["sess_chunks"] >= 3, pos)
        fixed(" score >= 16", lambda x: x["long"] and S(x) >= 16, pos)
        fixed(" score >= 18", lambda x: x["long"] and S(x) >= 18, pos)
        fixed(" score >= 20", lambda x: x["long"] and S(x) >= 20, pos)
        fixed(" score >= 12", lambda x: x["long"] and S(x) >= 12, pos)
