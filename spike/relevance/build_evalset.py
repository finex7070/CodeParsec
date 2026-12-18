"""Samples ~250 real user prompts, runs the time-restricted search and stores top hit + features.

Output (private, contains prompt text): labels_tmp/evalset_private.json
"""
import json, random, re, sqlite3, sys, time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from relevance_lib import Engine, DB, tokens, STOP

OUT = Path(__file__).resolve().parent / "labels_tmp"
N_FIRST, N_LATER, SEED = 95, 165, 20261209

CONT = re.compile(r"\b(weiter\w*|mach da weiter|fortsetzen|setze? fort|letzte[nr]? (session|sitzung|chat|mal)|vorhin|gestern|wo waren wir|"
                  r"continue|carry on|where we left|last (session|time)|pick up|resume)\b", re.I)


def families(c):
    """Sessions that share an identical (ts, text) user row are forks/resumes of one conversation."""
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    groups = defaultdict(set)
    for ts, text, sid in c.execute("SELECT ts, text, session FROM chunk WHERE role='user'"):
        groups[(ts, text)].add(sid)
    for g in groups.values():
        g = list(g)
        for s in g[1:]: parent[find(s)] = find(g[0])
    fam = defaultdict(set)
    for (sid,) in c.execute("SELECT id FROM session"):
        fam[find(sid)].add(sid)
    return {s: m for m in fam.values() for s in m}


def auto_cwd(cwd):
    l = (cwd or "").lower()
    return (not l) or "\\temp\\" in l or l.endswith("\\temp") or "\\spike" in l or l.endswith("\\work")


def days(a, b):
    try:
        return (datetime.fromisoformat(a.replace("Z", "+00:00")) - datetime.fromisoformat(b.replace("Z", "+00:00"))).total_seconds() / 86400
    except Exception:
        return None


def main():
    e = Engine(); c = e.c
    fam = families(c)
    rows = c.execute("SELECT rowid, session, ts, text FROM chunk WHERE role='user' ORDER BY rowid").fetchall()
    first_seen = set(); firsts = []; laters = []
    first_prefix = Counter()
    per_session = defaultdict(list)
    for r in rows: per_session[r[1]].append(r)
    for sid, rs in per_session.items(): first_prefix[rs[0][3][:60]] += 1
    seen_uid = set()
    for sid, rs in per_session.items():
        cwd = e.sess[sid][0]
        if auto_cwd(cwd): continue
        for i, r in enumerate(rs):
            txt = r[3]
            if txt.startswith("/") or not r[2]: continue
            if (r[2], txt) in seen_uid: continue          # the same row copied into a fork
            seen_uid.add((r[2], txt))
            if i == 0:
                if first_prefix[txt[:60]] >= 4: continue  # scripted benchmark prompts
                firsts.append(r)
            else:
                laters.append(r)
    rnd = random.Random(SEED)
    print("eligible: first %d, later %d, sessions %d" % (len(firsts), len(laters), len(per_session)))

    def pick(pool, n, per_sess):
        pool = sorted(pool, key=lambda r: r[2]); out = []; used = Counter(); texts = set()
        k = 8; size = len(pool) / k
        for b in range(k):
            bucket = pool[int(b * size):int((b + 1) * size)]; rnd.shuffle(bucket); got = 0
            for r in bucket:
                if got >= n / k: break
                key = " ".join(tokens(r[3]))
                if used[r[1]] >= per_sess or key in texts: continue
                used[r[1]] += 1; texts.add(key); out.append(r); got += 1
        return out

    sample = [(r, 1) for r in pick(firsts, N_FIRST, 1)] + [(r, 0) for r in pick(laters, N_LATER, 2)]
    # no duplicate texts between the two halves
    seen = set(); items = []
    for (rowid, sid, ts, txt), is_first in sample:
        key = " ".join(tokens(txt))
        if key in seen: continue
        seen.add(key)
        cwd = e.sess[sid][0]
        hit, f = e.search(txt, cwd=cwd, before_ts=ts, exclude=fam.get(sid, {sid}))
        it = {"id": "p%05d" % rowid, "session": sid, "ts": ts, "is_first": is_first, "prompt": txt, "cwd": cwd,
              "cont_intent": int(bool(CONT.search(txt)) and len(tokens(txt)) <= 25), "features": f, "hit": None}
        # most recent earlier session of the same project (for the continuation-intent check)
        prev = [(v[1], s) for s, v in e.sess.items() if v[0] and cwd and v[0].lower() == cwd.lower() and v[1] and v[1] < ts
                and s not in fam.get(sid, {sid})]
        it["recent_same_project"] = max(prev)[1] if prev else None
        it["n_prior_sessions"] = sum(1 for s, v in e.sess.items() if v[1] and v[1] < ts)
        if hit:
            f["age_days"] = days(ts, hit["ts"])
            it["hit"] = {"session": hit["session"], "rowid": hit["rowid"], "role": hit["role"], "text": hit["text"],
                         "matched": hit["matched"], "terms": hit["terms"], "first_prompt": e.sess[hit["session"]][2]}
            it["hit_is_recent_same_project"] = int(hit["session"] == it["recent_same_project"])
        items.append(it)
    OUT.mkdir(exist_ok=True)
    (OUT / "evalset_private.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    n = len(items); h = [i for i in items if i["hit"]]
    print("sample %d (first %d) | with hit %d | <=3 terms %d | cont intent %d | same-project hits %d" % (
        n, sum(i["is_first"] for i in items), len(h), sum(1 for i in items if i["features"]["n_cand"] <= 3),
        sum(i["cont_intent"] for i in items), sum(i["features"].get("same_project", 0) for i in h)))
    sc = sorted(i["features"]["bm25"] for i in h)
    print("bm25 quantiles:", [round(sc[int(q * (len(sc) - 1))], 1) for q in (0, .1, .25, .5, .75, .9, 1)])


if __name__ == "__main__":
    main()
