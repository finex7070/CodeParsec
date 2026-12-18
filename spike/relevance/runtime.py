"""Runtime of search + feature computation per prompt on the full index (prints numbers only)."""
import json, statistics, subprocess, sys, time
from pathlib import Path
from relevance_lib import Engine

items = json.loads((Path(__file__).resolve().parent / "labels_tmp" / "evalset_private.json").read_text(encoding="utf-8"))

def q(v, p): v = sorted(v); return v[min(len(v) - 1, int(p * len(v)))]

if __name__ == "__main__":
    if sys.argv[1:] == ["one"]:           # cold: one process, one prompt (index in `sys.argv`-free mode: first long prompt)
        t = time.perf_counter(); e = Engine(); it = items[int(len(items) / 2)]
        e.search(it["prompt"], cwd=it["cwd"], exclude={it["session"]}); print("%.1f" % ((time.perf_counter() - t) * 1000)); sys.exit()
    e = Engine()
    print("chunks", e.n, "sessions", len(e.sess))
    warm = []; cold = []
    for rep in range(3):
        for it in items:
            t = time.perf_counter(); e.search(it["prompt"], cwd=it["cwd"], exclude={it["session"]}); warm.append((time.perf_counter() - t) * 1000)
    for it in items:                       # new connection + engine per prompt (same process, OS cache warm)
        t = time.perf_counter(); e2 = Engine(); e2.search(it["prompt"], cwd=it["cwd"], exclude={it["session"]}); cold.append((time.perf_counter() - t) * 1000)
        e2.c.close()
    lng = [w for w, it in zip(warm, items * 3) if it["features"]["n_cand"] >= 4]
    print("warm engine, all prompts   : median %.1f ms  p95 %.1f ms  max %.1f ms (n=%d)" % (statistics.median(warm), q(warm, .95), max(warm), len(warm)))
    print("warm engine, >=4 terms only: median %.1f ms  p95 %.1f ms" % (statistics.median(lng), q(lng, .95)))
    print("new engine per prompt      : median %.1f ms  p95 %.1f ms  max %.1f ms" % (statistics.median(cold), q(cold, .95), max(cold)))
    proc = []
    for _ in range(15):
        t = time.perf_counter(); out = subprocess.run([sys.executable, __file__, "one"], capture_output=True, text=True).stdout.strip()
        proc.append(((time.perf_counter() - t) * 1000, float(out)))
    print("new python process per prompt: wall median %.0f ms p95 %.0f ms (of which engine+search median %.1f ms)" % (
        statistics.median(p[0] for p in proc), q([p[0] for p in proc], .95), statistics.median(p[1] for p in proc)))
