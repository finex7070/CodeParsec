"""Spike: Lese-Waechter. Blockiert nie. Nach einem rohen Lesen einer grossen Code-Datei haengt er einen Hinweis an.

Aktiv nur mit CP_GUARD=1 in der Umgebung, damit sich die Variante "nur Skill" mit demselben Plugin testen laesst.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

SPIKE = Path(__file__).resolve().parent.parent
LOGS = SPIKE / "logs"
THRESHOLD = 8000  # Zeichen
CODE_EXT = (".cs", ".py", ".php", ".js", ".ts", ".java", ".go", ".cpp", ".h")

data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
tool = data.get("tool_name")
ti = data.get("tool_input") or {}
sid = data.get("session_id", "x")
LOGS.mkdir(exist_ok=True)

target = None
raw = False
if tool == "Read":
    target = ti.get("file_path")
    raw = not ti.get("offset") and not ti.get("limit")
elif tool == "Bash":
    cmd = str(ti.get("command", ""))
    if "codeparsec" not in cmd:
        m = re.search(r"\b(?:cat|head|tail|sed|less|more)\b[^|;&]*?([\w./\\:-]+\.(?:cs|py|php|js|ts|java|go|cpp|h))\b", cmd)
        if m:
            target = m.group(1)
            raw = True

size = 0
if target:
    p = Path(target)
    if not p.is_absolute():
        p = Path(data.get("cwd", ".")) / p
    try:
        size = p.stat().st_size
    except OSError:
        size = 0

hint = ""
state = LOGS / ("guard_%s.txt" % sid)
if (os.environ.get("CP_GUARD") == "1" and target and raw and size > THRESHOLD
        and str(target).lower().endswith(CODE_EXT) and not state.exists()):
    state.write_text("1", encoding="utf-8")
    hint = ("Hinweis von CodeParsec: Die gerade gelesene Datei hat %d Zeichen. Fuer grosse Code-Dateien gibt es einen sparsameren Weg: "
            "`codeparsec code outline <Datei>` gibt nur Typen und Signaturen mit Zeilennummern aus (hier etwa ein Zehntel der Groesse), "
            "`codeparsec code read <Datei> <Symbol>` gibt eine einzelne Methode oder Klasse aus." % size)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": hint}}))

with (LOGS / "guard.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"t": time.time(), "session": sid, "tool": tool, "target": str(target), "raw": raw, "size": size,
                        "guard_on": os.environ.get("CP_GUARD") == "1", "hint": bool(hint)}) + "\n")
