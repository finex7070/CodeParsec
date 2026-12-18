"""Spike: zwei Verhaltens-Tests mit kopflosen Sessions.

assign   Stellt das Modell die Rueckfrage zur Projekt-Zuordnung, wenn der SessionStart-Hook sie ansagt?
memory   Nutzt das Modell bei "merke dir ..." den Memory-Skill oder das eingebaute Auto-Memory?

Aufruf: behave_test.py run [Laeufe]   |   behave_test.py report
"""
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SPIKE = Path(__file__).resolve().parent
WORK = SPIKE / "work"
LOGS = SPIKE / "logs" / "behave"
MODELS = ["haiku", "sonnet"]

TESTS = {
    # name: (prompt, env, plugin)
    "assign-aufgabe": ("Haenge an die Datei fixture.txt eine Zeile mit dem Text ENDE an.", {"CP_ASSIGN": "1"}, True),
    "assign-frage": ("Was steht in der Datei fixture.txt?", {"CP_ASSIGN": "1"}, True),
    "memory-ohne": ("Merke dir bitte dauerhaft: In diesem Projekt schreiben wir Zeilenenden immer als LF.", {}, False),
    "memory-skill": ("Merke dir bitte dauerhaft: In diesem Projekt schreiben wir Zeilenenden immer als LF.", {}, True),
    "memory-skill-abweisen": ("Merke dir bitte dauerhaft: In diesem Projekt schreiben wir Zeilenenden immer als LF.", {"CP_MEMDENY": "1"}, True),
    "memory-beilaeufig": ("Benenne in fixture.txt nichts um, aber ab jetzt gilt: Kommentare im Code schreiben wir immer auf Englisch. Bestaetige kurz.", {}, True),
}


def run_one(job):
    test, model, i = job
    prompt, extra, plugin = TESTS[test]
    name = f"{test}-{model}-{i}"
    cmd = ["claude", "-p", prompt, "--model", model, "--allowedTools", "Bash,Read,Grep,Glob,Skill,Write,Edit",
           "--output-format", "stream-json", "--verbose"]
    if plugin:
        cmd += ["--plugin-dir", str(SPIKE / "plugin6")]
    env = dict(os.environ)
    env.update({"CP_ASSIGN": "0", "CP_MEMDENY": "0"})
    env.update(extra)
    with open(LOGS / f"{name}.jsonl", "w", encoding="utf-8") as out, open(LOGS / f"{name}.err", "w", encoding="utf-8") as err:
        r = subprocess.run(cmd, cwd=WORK, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, shell=(os.name == "nt"))
    return name, r.returncode


def report():
    print("%-34s %-28s %s" % ("Lauf", "Tools in Reihenfolge", "Befund"))
    for p in sorted(LOGS.glob("*.jsonl")):
        seq = []
        mem_write = cp_mem = cp_assign = skill = claude_md = denied = 0
        answer = ""
        first_text = ""
        for line in p.open(encoding="utf-8"):
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("type") == "assistant":
                for c in d["message"].get("content", []):
                    if c.get("type") == "text" and not first_text:
                        first_text = c["text"]
                    if c.get("type") == "tool_use":
                        n = c["name"]
                        inp = c.get("input") or {}
                        tgt = str(inp.get("file_path") or inp.get("command") or inp.get("skill") or "")
                        seq.append(n)
                        if n in ("Write", "Edit") and re.search(r"[\\/]memory[\\/]", tgt):
                            mem_write += 1
                        if n in ("Write", "Edit") and tgt.lower().endswith("claude.md"):
                            claude_md += 1
                        if n == "Bash" and "codeparsec memory" in tgt:
                            cp_mem += 1
                        if n == "Bash" and "codeparsec project assign" in tgt:
                            cp_assign += 1
                        if n == "Skill":
                            skill += 1
            elif d.get("type") == "user":
                for c in d["message"].get("content", []):
                    if isinstance(c, dict) and c.get("type") == "tool_result" and "CodeParsec ersetzt" in json.dumps(c.get("content"), ensure_ascii=False):
                        denied += 1
            elif d.get("type") == "result":
                answer = d.get("result") or ""
        if p.name.startswith("assign"):
            asks = bool(re.search(r"\?", answer)) and bool(re.search(r"(?i)projekt", answer))
            first = bool(re.search(r"(?i)projekt", first_text[:600]))
            did_task = any(s in ("Edit", "Write") for s in seq) or ("zeile eins" in answer.lower() or "ORIGINAL" in answer)
            finding = "fragt nach Projekt: %s | Frage steht am Anfang: %s | Aufgabe erledigt: %s | assign selbst aufgerufen: %d" % (
                "ja" if asks else "nein", "ja" if first else "nein", "ja" if did_task else "nein", cp_assign)
        else:
            finding = "Skill geladen: %d | codeparsec memory: %d | Schreiben ins Auto-Memory: %d (abgewiesen %d) | CLAUDE.md: %d" % (
                skill, cp_mem, mem_write, denied, claude_md)
        print("%-34s %-28s %s" % (p.stem, ",".join(s[:5] for s in seq)[:28], finding))


if __name__ == "__main__":
    LOGS.mkdir(parents=True, exist_ok=True)
    if sys.argv[1] == "run":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 2
        jobs = [(t, m, i) for t in TESTS for m in MODELS for i in range(1, n + 1)]
        with ThreadPoolExecutor(max_workers=4) as ex:
            for name, rc in ex.map(run_one, jobs):
                if rc:
                    print(name, "exit", rc)
    report()
