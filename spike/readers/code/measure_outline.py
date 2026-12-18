"""Part A measurements. Reads the Unity project read-only; writes results_outline.json here."""
import json, os, statistics, sys, time
from outline import render_outline, read_symbol, collect, parse

REPO = os.environ.get("SPIKE_UNITY_PROJECT", "").rstrip("/") + "/"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(encoding="utf-8")

files = []
for line in open(os.path.join(HERE, "sizes.txt"), encoding="utf-8"):
    size, path = line.rstrip("\n").split(" ", 1)
    files.append((int(size), path))
files.sort()
n = len(files)
largest = files[-10:][::-1]
mid = files[n // 2 - 5:n // 2 + 5]


def tok(c):
    return round(c / 4)


def measure(path):
    data = open(os.path.join(REPO, path), "rb").read()
    raw = data.decode("utf-8-sig", "replace")
    t0 = time.perf_counter()
    tree, d2 = parse(data)
    t_parse = time.perf_counter() - t0
    t0 = time.perf_counter()
    o_def, err = render_outline(data, "unity", "none")
    t_outline = time.perf_counter() - t0
    o_bare, _ = render_outline(data, "none", "none")
    o_doc, _ = render_outline(data, "unity", "first")
    ents = collect(tree.root_node, d2)
    methods = sorted((e for e, _ in ents if e.kind == "method" and e.body_chars > 0),
                     key=lambda e: e.body_chars)
    m_chars = 0
    m_name = None
    if methods:
        m = methods[len(methods) // 2]
        text, rc = read_symbol(data, f"{m.qual[0]}:{m.start}")
        m_chars, m_name = len(text), f"{m.qual[0]}:{m.start} rc={rc}"
    return dict(path=path, raw_chars=len(raw), raw_lines=raw.count("\n") + 1,
                bare=len(o_bare), default=len(o_def), doc=len(o_doc),
                outline_lines=o_def.count("\n"), has_error=err,
                parse_ms=t_parse * 1000, outline_ms=t_outline * 1000,
                method_chars=m_chars, method=m_name, n_methods=len(methods))


def table(title, rows):
    print(f"\n## {title}")
    print("file | raw chars | lines | ~tok | outline(bare) | outline(unity attrs) | +doc 1st sentence | ratio | outline+method | ratio | parse ms | total ms")
    for r in rows:
        om = r["default"] + r["method_chars"]
        print(f"{os.path.basename(r['path'])} | {r['raw_chars']} | {r['raw_lines']} | {tok(r['raw_chars'])} | "
              f"{r['bare']} | {r['default']} | {r['doc']} | {r['default']/r['raw_chars']:.1%} | {om} | {om/r['raw_chars']:.1%} | "
              f"{r['parse_ms']:.1f} | {r['outline_ms']:.1f}")
    s = lambda k: sum(r[k] for r in rows)
    om = s("default") + s("method_chars")
    print(f"SUM | {s('raw_chars')} | {s('raw_lines')} | {tok(s('raw_chars'))} | {s('bare')} ({s('bare')/s('raw_chars'):.1%}) | "
          f"{s('default')} ({s('default')/s('raw_chars'):.1%}) | {s('doc')} ({s('doc')/s('raw_chars'):.1%}) | | {om} ({om/s('raw_chars'):.1%}) | | "
          f"{s('parse_ms'):.0f} | {s('outline_ms'):.0f}")


res_large = [measure(p) for _, p in largest]
res_mid = [measure(p) for _, p in mid]
table("10 largest", res_large)
table("10 around median", res_mid)

t0 = time.perf_counter()
allres = [measure(p) for _, p in files]
t_all = time.perf_counter() - t0
S = lambda k: sum(r[k] for r in allres)
print(f"\n## ALL {len(allres)} files  (wall {t_all:.1f}s incl. 3 outline variants + read)")
print(f"raw {S('raw_chars')} chars (~{tok(S('raw_chars'))} tok), {S('raw_lines')} lines")
for k in ("bare", "default", "doc"):
    print(f"outline {k}: {S(k)} chars (~{tok(S(k))} tok) = {S(k)/S('raw_chars'):.1%} of raw")
print(f"parse total {S('parse_ms'):.0f} ms, median {statistics.median(r['parse_ms'] for r in allres):.2f} ms, max {max(r['parse_ms'] for r in allres):.0f} ms")
errs = [r for r in allres if r["has_error"]]
print(f"files with has_error: {len(errs)}")
for r in errs:
    print("  ERR", r["path"], r["raw_chars"])

print("\n## ratio by raw size bucket (default outline / raw)")
buckets = [0, 500, 1000, 1500, 2000, 3000, 4000, 6000, 8000, 12000, 20000, 40000, 100000, 10**9]
for a, b in zip(buckets, buckets[1:]):
    rs = [r for r in allres if a <= r["raw_chars"] < b]
    if not rs:
        continue
    ratios = sorted(r["default"] / r["raw_chars"] for r in rs)
    ge60 = sum(1 for x in ratios if x >= 0.6)
    print(f"{a:>6}-{b:<10} n={len(rs):3} median={statistics.median(ratios):.0%} p90={ratios[int(len(ratios)*0.9)-1 if len(ratios)>1 else 0]:.0%} "
          f"max={ratios[-1]:.0%} files>=60%: {ge60} ({ge60/len(rs):.0%})  agg={sum(r['default'] for r in rs)/sum(r['raw_chars'] for r in rs):.0%}")
ge = [r for r in allres if r["default"] / r["raw_chars"] >= 0.6]
print(f"files with outline>=60% of raw: {len(ge)}; their raw sizes: median {statistics.median(r['raw_chars'] for r in ge) if ge else 0}, max {max((r['raw_chars'] for r in ge), default=0)}")
for r in sorted(ge, key=lambda r: -r["raw_chars"])[:6]:
    print("   ", r["raw_chars"], f"{r['default']/r['raw_chars']:.0%}", r["path"])
json.dump(dict(largest=res_large, median=res_mid, all=allres), open(os.path.join(HERE, "results_outline.json"), "w"), indent=1)
