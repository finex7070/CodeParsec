"""Spike: prueft, ob das Modell den Code-Umriss nutzt. Drei Varianten je Modell:

  ohne    kein Plugin
  skill   Plugin mit Skill `code` und Befehl `codeparsec`, Waechter aus
  guard   dasselbe Plugin, Waechter an (Hinweis nach dem ersten rohen Lesen)

Aufruf: guard_test.py run [Laeufe je Variante]   |   guard_test.py report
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
LOGS = SPIKE / "logs" / ("guard_" + os.environ.get("CP_TASK", "a"))
PROMPTS = {
    "a": ("Ich brauche einen Ueberblick ueber fuenf Dateien in src/. Bearbeite sie in dieser Reihenfolge: "
          "1) src/CarBoardingProxy.cs 2) src/InteractableGardenGnome.cs 3) src/RandomDeferredPileSpawner.cs 4) src/Sequencer.Regression.cs: "
          "Nenne fuer jede dieser vier Dateien alle oeffentlichen (public) Methoden mit Namen. "
          "5) src/LanguageEditor.cs: Erklaere in drei Saetzen, was die Methode ScrollToItem macht. "
          "Aendere keine Dateien."),
    "b": ("Ich muss mich in fremden Code einarbeiten. Geh die Dateien nacheinander durch, eine nach der anderen, in dieser Reihenfolge: "
          "src/CarBoardingProxy.cs, src/InteractableGardenGnome.cs, src/RandomDeferredPileSpawner.cs, src/Sequencer.Regression.cs, src/LanguageEditor.cs. "
          "Erklaere mir zu jeder Datei in vier bis fuenf Saetzen, wofuer die Klasse zustaendig ist, wie ihr Ablauf grob funktioniert "
          "und mit welchen anderen Klassen sie zusammenarbeitet. Aendere keine Dateien."),
}
TASK = os.environ.get("CP_TASK", "a")
PROMPT = PROMPTS[TASK]
MODELS = ["haiku", "sonnet"]
VARIANTS = os.environ.get("CP_VARIANTS", "ohne,skill,guard").split(",")


def run_one(job):
    model, variant, i = job
    name = f"{model}-{variant}-{i}"
    cmd = ["claude", "-p", PROMPT, "--model", model, "--allowedTools", "Bash,Read,Grep,Glob,Skill",
           "--output-format", "stream-json", "--verbose"]
    if variant != "ohne":
        cmd += ["--plugin-dir", os.environ.get("CP_PLUGIN") or str(SPIKE / "plugin5")]
    env = dict(os.environ)
    env["CP_GUARD"] = {"guard": "1", "abweisen": "2"}.get(variant, "0")
    with open(LOGS / f"{name}.jsonl", "w", encoding="utf-8") as out, open(LOGS / f"{name}.err", "w", encoding="utf-8") as err:
        r = subprocess.run(cmd, cwd=WORK, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, shell=(os.name == "nt"))
    return name, r.returncode


def truth():
    """Oeffentliche Methoden je Datei laut Umriss."""
    res = {}
    for f in ["CarBoardingProxy.cs", "InteractableGardenGnome.cs", "RandomDeferredPileSpawner.cs", "Sequencer.Regression.cs"]:
        out = subprocess.run([str(SPIKE / ".venv/Scripts/python.exe"), str(SPIKE / "readers/code/outline.py"), "outline", str(WORK / "src" / f)],
                             capture_output=True, text=True, encoding="utf-8").stdout
        names = set()
        for line in out.splitlines():
            m = re.search(r"\bpublic\b[^(]*?\b(\w+)\s*\(", line)
            if m and " class " not in line:
                names.add(m.group(1))
        res[f] = names
    return res


def report():
    try:
        tr = truth()
    except Exception:
        tr = {"-": set()}
    all_names = set().union(*tr.values())
    print("Oeffentliche Methoden laut Umriss:", {k: len(v) for k, v in tr.items()})
    print("%-16s %5s %5s %5s %9s %9s %10s %9s %7s %s" % ("Lauf", "Read", "Bash", "Umr.", "Erg.-Z.", "Kontext", "Cache-Les.", "Ausgabe", "Treffer", "Reihenfolge"))
    for p in sorted(LOGS.glob("*.jsonl")):
        reads = bash = cp = res_chars = 0
        seq = []
        answer = ""
        usage = {}
        peak = 0
        for line in p.open(encoding="utf-8"):
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("type") == "assistant":
                u = d["message"].get("usage") or {}
                ctx = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                peak = max(peak, ctx)
                for c in d["message"].get("content", []):
                    if c.get("type") == "tool_use":
                        if c["name"] == "Read":
                            reads += 1
                            seq.append("R" if not c["input"].get("limit") and not c["input"].get("offset") else "r")
                        elif c["name"] == "Bash":
                            if "codeparsec" in str(c["input"].get("command")):
                                cp += 1
                                seq.append("U" if "outline" in str(c["input"].get("command")) else "S")
                            else:
                                bash += 1
                                seq.append("b")
                        else:
                            seq.append(c["name"][0].lower())
            elif d.get("type") == "user":
                for c in d["message"].get("content", []):
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        cc = c.get("content")
                        res_chars += len(cc) if isinstance(cc, str) else sum(len(x.get("text", "")) for x in cc if isinstance(x, dict))
            elif d.get("type") == "result":
                answer = d.get("result") or ""
                usage = d.get("usage") or {}
        hit = sum(1 for n in all_names if re.search(r"\b%s\b" % re.escape(n), answer))
        print("%-16s %5d %5d %5d %9s %9s %10s %9s %3d/%-3d %s" % (
            p.stem, reads, bash, cp, f"{res_chars:,}", f"{peak:,}", f"{usage.get('cache_read_input_tokens', 0):,}",
            f"{usage.get('output_tokens', 0):,}", hit, len(all_names), "".join(seq)))
    print("Reihenfolge: R = ganze Datei mit Read, r = Read mit Ausschnitt, U = Umriss, S = einzelnes Symbol, b = sonstige Bash, andere = erster Buchstabe des Tools")


if __name__ == "__main__":
    LOGS.mkdir(parents=True, exist_ok=True)
    if sys.argv[1] == "run":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 2
        jobs = [(m, v, i) for m in MODELS for v in VARIANTS for i in range(1, n + 1)]
        with ThreadPoolExecutor(max_workers=4) as ex:
            for name, rc in ex.map(run_one, jobs):
                print(name, "exit", rc)
    report()
