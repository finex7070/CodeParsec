"""Phase 1.3: Kompression an den Bash-, PowerShell- und Grep-Ergebnissen der eigenen Verlaeufe nachspielen.

Gibt nur Zahlen aus. Die Originale landen in einem temporaeren Archiv, das am Ende geloescht wird.
Aufruf (mit der Entwicklungs-Umgebung): replay_compress.py
"""
import collections
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))
tmp = tempfile.TemporaryDirectory()
os.environ["CODEPARSEC_HOME"] = tmp.name
os.environ.pop("CLAUDE_PLUGIN_DATA", None)

from codeparsec.core import config  # noqa: E402
from codeparsec.engine import compress  # noqa: E402

cfg = config.load()
ROOT = Path.home() / ".claude" / "projects"


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


stats = collections.Counter()
steps = collections.Counter()
by_tool = collections.defaultdict(collections.Counter)
for p in ROOT.glob("*/*.jsonl"):
    calls = {}
    with p.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"tool_use"' not in line and '"tool_result"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            m = d.get("message")
            c = m.get("content") if isinstance(m, dict) else None
            if not isinstance(c, list):
                continue
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") in ("Bash", "PowerShell", "Grep"):
                    calls[b.get("id")] = (b["name"], b.get("input") or {})
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                    tool, inp = calls[b["tool_use_id"]]
                    text = text_of(b.get("content"))
                    n = len(text)
                    t = by_tool[tool]
                    t["aufrufe"] += 1
                    t["zeichen"] += n
                    if n < cfg.get("token_saving", "min_chars"):
                        continue
                    t["gross"] += 1
                    t["gross_zeichen"] += n
                    if tool == "Grep":
                        response = {"mode": "content", "content": text}
                    else:
                        response = {"stdout": text, "stderr": ""}
                        if compress._VERBATIM.search(str(inp.get("command") or "")):
                            t["woertlich"] += 1
                            t["woertlich_zeichen"] += n
                    updated = compress.process(cfg, tool, inp, response)
                    if updated is None:
                        continue
                    field = "content" if tool == "Grep" else "stdout"
                    after = len(updated[field])
                    t["gekuerzt"] += 1
                    t["vorher"] += n
                    t["nachher"] += after
                    footer = updated[field].rsplit("[CodeParsec: Ausgabe gekürzt", 1)[-1]
                    for name in ("Steuerzeichen", "überlange Zeilen", "bestandene Tests", "ähnliche Zeilen", "Zeilen aus der Mitte"):
                        if name in footer:
                            steps[name] += 1

for tool, t in by_tool.items():
    print(f"== {tool}: {t['aufrufe']:,} Ergebnisse, {t['zeichen']:,} Zeichen")
    print(f"   ab {cfg.get('token_saving', 'min_chars')} Zeichen: {t['gross']:,} Ergebnisse mit {t['gross_zeichen']:,} Zeichen ({100 * t['gross_zeichen'] / max(t['zeichen'], 1):.0f} % der Menge)")
    if tool != "Grep":
        print(f"   davon woertlich durchgelassen (Dateien lesen, Diffs): {t['woertlich']:,} Ergebnisse, {t['woertlich_zeichen']:,} Zeichen")
    print(f"   gekuerzt: {t['gekuerzt']:,} Ergebnisse, von {t['vorher']:,} auf {t['nachher']:,} Zeichen")
    saved = t["vorher"] - t["nachher"]
    print(f"   gespart: {saved:,} Zeichen = {100 * saved / max(t['zeichen'], 1):.1f} % aller Zeichen dieses Tools")
print("Schritte (Zahl der Ergebnisse, in denen der Schritt griff):", dict(steps.most_common()))
tmp.cleanup()
