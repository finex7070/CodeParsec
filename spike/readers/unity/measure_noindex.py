"""Phase 0: Unity-Leser ohne GUID-Index messen und mit dem Lauf mit Index vergleichen.

Gibt nur Zahlen aus. Der Index fuer den Vergleich wird im Speicher gebaut und nicht gespeichert.
Aufruf: measure_noindex.py <Projektordner>
"""
import os
import re
import sys
import time

import unity_reader as ur

root = sys.argv[1]
files = {".unity": [], ".prefab": [], ".asset": []}
for base, dirs, names in os.walk(os.path.join(root, "Assets")):
    for n in names:
        ext = os.path.splitext(n)[1]
        if ext in files:
            files[ext].append(os.path.join(base, n))

t = time.perf_counter()
index, _ = ur.build_guid_index(root)
print("Index fuer den Vergleich im Speicher gebaut: %d GUIDs in %.1f s" % (len(index), time.perf_counter() - t))
project = ur.Project(root, index)

UNRES = re.compile(r"Script\?[0-9a-f]{8}|<unresolved guid [0-9a-f]{8}>|MonoBehaviour\?")


def measure(path, proj):
    uf = ur.UFile(path, proj)
    ov = uf.overview(depth=3, budget_tokens=3000, collapse=True)
    gos = uf.go_nodes()
    det = ""
    if gos:
        mid = sorted(gos, key=lambda g: len(g.comps))[len(gos) // 2]
        det = "\n".join(uf.detail_node(mid)) if isinstance(uf.detail_node(mid), list) else str(uf.detail_node(mid))
    mono = eci = byidx = 0
    for d in uf.docs.values():
        if d.type == "MonoBehaviour":
            mono += 1
            name = uf.script_name(d)
            if not UNRES.fullmatch(name):
                byidx += 1
            e = d.data.get("m_EditorClassIdentifier")
            if isinstance(e, str) and e:
                eci += 1
    return uf.chars, len(ov), len(det), len(UNRES.findall(ov)), len(UNRES.findall(det)), mono, byidx, eci


for ext, label in ((".unity", "Szenen"), (".prefab", "Prefabs"), (".asset", "Assets")):
    tot = {"raw": 0, "ov0": 0, "ov1": 0, "det0": 0, "det1": 0, "un_ov0": 0, "un_ov1": 0, "un_det0": 0, "un_det1": 0,
           "mono": 0, "named0": 0, "named1": 0, "eci": 0}
    n = skipped = 0
    t0 = t1 = 0.0
    for p in files[ext]:
        try:
            a = time.perf_counter()
            r0 = measure(p, None)
            b = time.perf_counter()
            r1 = measure(p, project)
            c = time.perf_counter()
        except ValueError:
            skipped += 1
            continue
        t0 += b - a
        t1 += c - b
        n += 1
        tot["raw"] += r0[0]
        tot["ov0"] += r0[1]; tot["ov1"] += r1[1]
        tot["det0"] += r0[2]; tot["det1"] += r1[2]
        tot["un_ov0"] += r0[3]; tot["un_ov1"] += r1[3]
        tot["un_det0"] += r0[4]; tot["un_det1"] += r1[4]
        tot["mono"] += r0[5]; tot["named0"] += r0[6]; tot["named1"] += r1[6]; tot["eci"] += r0[7]
    print("== %s: %d Dateien (%d uebersprungen), roh %.1f Mio. Zeichen" % (label, n, skipped, tot["raw"] / 1e6))
    print("   Uebersicht ohne Index: %d Zeichen (roh/Uebersicht %.0fx) | mit Index: %d Zeichen (%.0fx)" % (
        tot["ov0"], tot["raw"] / max(tot["ov0"], 1), tot["ov1"], tot["raw"] / max(tot["ov1"], 1)))
    print("   Detail eines Objekts je Datei, Summe: ohne Index %d Zeichen | mit Index %d Zeichen" % (tot["det0"], tot["det1"]))
    print("   Unaufgeloeste Stellen in den Uebersichten: ohne Index %d | mit Index %d ; in den Details: ohne %d | mit %d" % (
        tot["un_ov0"], tot["un_ov1"], tot["un_det0"], tot["un_det1"]))
    print("   MonoBehaviours: %d | mit Namen ohne Index: %d (%.0f%%) | mit Index: %d (%.0f%%) | Klassenname steht in der Datei: %d" % (
        tot["mono"], tot["named0"], 100 * tot["named0"] / max(tot["mono"], 1), tot["named1"], 100 * tot["named1"] / max(tot["mono"], 1), tot["eci"]))
    print("   Laufzeit: ohne Index %.1f s | mit Index %.1f s" % (t0, t1))
