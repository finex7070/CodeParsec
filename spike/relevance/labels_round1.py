"""Manual labels, round 1 (position in labels_tmp/label_order.json -> label). No text."""
import json
from pathlib import Path
D = Path(__file__).resolve().parent / "labels_tmp"
HIGH = [7, 9, 12, 29, 41, 51, 58, 59, 70, 84, 85, 88, 92, 100, 101, 103, 124, 125, 130, 163]
MED = [24, 25, 27, 28, 34, 39, 40, 46, 52, 56, 69, 71, 80, 87, 94, 97, 98, 105, 119, 123, 127, 132, 149, 151, 154, 165]
TRIVIAL_DUP = [10, 135, 158, 159, 155]   # scripted / boilerplate prompt repeated verbatim: labelled none
order = json.loads((D / "label_order.json").read_text())
assert len(order) == 168
lab = {pid: {"label": "high" if i in HIGH else "medium" if i in MED else "none", "trivial_dup": int(i in TRIVIAL_DUP)} for i, pid in enumerate(order)}
(D / "labels_round1.json").write_text(json.dumps(lab, indent=0))
print(len(lab))
