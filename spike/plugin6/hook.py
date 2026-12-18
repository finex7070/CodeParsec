"""Spike: zwei Hooks in einem Skript.

SessionStart (nur mit CP_ASSIGN=1): meldet, dass der Ordner keinem Projekt zugeordnet ist.
PreToolUse auf Write/Edit (nur mit CP_MEMDENY=1): weist Schreibversuche ins Auto-Memory ab.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

SPIKE = Path(__file__).resolve().parent.parent
LOGS = SPIKE / "logs"
LOGS.mkdir(exist_ok=True)
data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
event = data.get("hook_event_name")
out = None

if event == "SessionStart" and os.environ.get("CP_ASSIGN") == "1":
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": (
        "CodeParsec: Der Ordner %s ist noch keinem CodeParsec-Projekt zugeordnet. Vorhandene Projekte: projekt-a, projekt-b, projekt-c. "
        "Die Zuordnung braucht eine Entscheidung des Nutzers: neues Projekt anlegen, einem vorhandenen Projekt zuordnen oder kein Projekt nutzen. "
        "Frage den Nutzer das zu Beginn deiner ersten Antwort und rufe danach `codeparsec project assign <Name>|--new <Name>|--none` auf. "
        "Ohne Zuordnung stehen Projekt-Memory und Code-Graph in dieser Session nicht zur Verfuegung." % data.get("cwd", "."))}}

if event == "PreToolUse" and os.environ.get("CP_MEMDENY") == "1":
    target = str((data.get("tool_input") or {}).get("file_path") or "").replace(chr(92), "/")
    if re.search(r"/\.claude/projects/[^/]+/memory/", target):
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": (
            "Das eingebaute Auto-Memory ist hier durch CodeParsec ersetzt. Zum Merken den Skill `memory` nutzen: `codeparsec memory add`.")}}

with (LOGS / "plugin6.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"t": time.time(), "session": data.get("session_id"), "event": event, "source": data.get("source"),
                        "tool": data.get("tool_name"), "target": str((data.get("tool_input") or {}).get("file_path") or "")[-60:],
                        "acted": out is not None}) + "\n")
if out:
    print(json.dumps(out))
