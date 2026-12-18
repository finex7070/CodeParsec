"""Manual labels, round 2 (position in labels_tmp/label_order2.json -> label), then merge into labels_tmp/labels.json
(ids, labels, features only - no text)."""
import json
from pathlib import Path
D = Path(__file__).resolve().parent / "labels_tmp"
HIGH = [13, 18, 19, 56, 57, 58, 63, 65, 67, 68, 77]
MED = [1, 10, 12, 53, 55, 62, 66, 71, 73, 75]
TRIVIAL_DUP = [29, 31, 34]
order = json.loads((D / "label_order2.json").read_text())
assert len(order) == 80
lab = json.loads((D / "labels_round1.json").read_text())
for i, pid in enumerate(order):
    assert pid not in lab
    lab[pid] = {"label": "high" if i in HIGH else "medium" if i in MED else "none", "trivial_dup": int(i in TRIVIAL_DUP)}
items = json.loads((D / "evalset_private.json").read_text(encoding="utf-8"))
out = []
for it in items:
    l = lab.get(it["id"])
    out.append({"id": it["id"], "is_first": it["is_first"], "has_hit": int(bool(it["hit"])), "cont_intent": it["cont_intent"],
                "label": l["label"] if l else "nohit", "trivial_dup": l["trivial_dup"] if l else 0,
                "hit_is_recent_same_project": it.get("hit_is_recent_same_project", 0),
                "has_recent_same_project": int(bool(it["recent_same_project"])), "n_prior_sessions": it["n_prior_sessions"],
                "features": it["features"]})
(D / "labels.json").write_text(json.dumps(out, indent=1))
from collections import Counter
print(len(out), Counter(o["label"] for o in out))
print("same project:", Counter((o["label"], o["features"].get("same_project")) for o in out if o["has_hit"]))
print("short (<=3 cand):", Counter(o["label"] for o in out if o["features"]["n_cand"] <= 3))
print("first prompts:", Counter(o["label"] for o in out if o["is_first"]))
