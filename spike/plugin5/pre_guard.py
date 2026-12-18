"""Spike: Variante des Lese-Waechters, die das erste rohe Lesen einer grossen Code-Datei einmal abweist.

Aktiv nur mit CP_GUARD=2. Ein zweites Read auf dieselbe Datei in derselben Session geht durch.
"""
import json
import os
import sys
import time
from pathlib import Path

SPIKE = Path(__file__).resolve().parent.parent
LOGS = SPIKE / "logs"
THRESHOLD = 8000
CODE_EXT = (".cs", ".py", ".php", ".js", ".ts", ".java", ".go", ".cpp", ".h")

data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
if os.environ.get("CP_GUARD") != "2" or data.get("tool_name") != "Read":
    sys.exit(0)
ti = data.get("tool_input") or {}
target = str(ti.get("file_path") or "")
raw = not ti.get("offset") and not ti.get("limit")
try:
    size = Path(target).stat().st_size
except OSError:
    size = 0
sid = data.get("session_id", "x")
LOGS.mkdir(exist_ok=True)
state = LOGS / ("preguard_%s.json" % sid)
seen = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
deny = raw and size > THRESHOLD and target.lower().endswith(CODE_EXT) and target not in seen
with (LOGS / "preguard.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"t": time.time(), "session": sid, "target": target, "size": size, "deny": deny}) + "\n")
if deny:
    seen.append(target)
    state.write_text(json.dumps(seen), encoding="utf-8")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": (
            "CodeParsec: Diese Datei hat %d Zeichen. Sparsamer: `codeparsec code outline %s` gibt nur Typen und Signaturen mit "
            "Zeilennummern aus, `codeparsec code read %s <Symbol>` eine einzelne Methode oder Klasse. "
            "Wird die ganze Datei gebraucht, zum Beispiel zum Editieren, denselben Read-Aufruf einfach wiederholen; er geht dann durch."
            % (size, target, target))}}))
