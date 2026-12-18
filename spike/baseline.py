"""Phase 0: Baseline des Token-Verbrauchs aus den lokalen Claude-Code-Verlaeufen.

Liest ~/.claude/projects/*/*.jsonl (nur Hauptsessions, keine Subagenten-Dateien) und gibt nur Zahlen aus.
Aufruf: baseline.py [Tage]   (Standard: alle Verlaeufe)
"""
import collections
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path.home() / ".claude" / "projects"
DAYS = float(sys.argv[1]) if len(sys.argv) > 1 else None
NOW = time.time()


def text_len(content):
    if isinstance(content, str):
        return len(content)
    n = 0
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    n += len(b.get("text", ""))
                elif b.get("type") == "tool_result":
                    n += text_len(b.get("content"))
            elif isinstance(b, str):
                n += len(b)
    return n


def pct(sorted_vals, q):
    if not sorted_vals:
        return 0
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))]


def bash_kind(cmd):
    c = cmd.strip()
    c = re.sub(r"^(cd\s+\S+\s*(&&|;)\s*)+", "", c)
    first = c.split()[:2]
    if not first:
        return "?"
    if first[0] == "git" and len(first) > 1:
        return "git " + first[1]
    return first[0][:20]


sessions = []
tool_sizes = collections.defaultdict(list)
read_ext = collections.Counter()
read_ext_n = collections.Counter()
bash_kinds = collections.Counter()
bash_kinds_n = collections.Counter()
cat = collections.Counter()
big_results = collections.Counter()

for p in ROOT.glob("*/*.jsonl"):
    st = p.stat()
    if DAYS and (NOW - st.st_mtime) / 86400 > DAYS:
        continue
    usage = {}
    order = []
    tool_name = {}
    tool_input = {}
    s_cat = collections.Counter()
    with p.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"type":"assistant"' not in line and '"type":"user"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("isSidechain"):
                continue
            m = d.get("message")
            if not isinstance(m, dict):
                continue
            t = d.get("type")
            c = m.get("content")
            if t == "assistant":
                u = m.get("usage")
                mid = m.get("id") or d.get("uuid")
                if isinstance(u, dict) and mid:
                    if mid not in usage:
                        order.append(mid)
                    usage[mid] = u
                if isinstance(c, list):
                    for b in c:
                        if not isinstance(b, dict):
                            continue
                        k = b.get("type")
                        if k == "text":
                            s_cat["Antworttext"] += len(b.get("text", ""))
                        elif k == "thinking":
                            s_cat["Denken"] += len(b.get("thinking", ""))
                        elif k == "tool_use":
                            tool_name[b.get("id")] = b.get("name", "?")
                            tool_input[b.get("id")] = b.get("input") or {}
                            s_cat["Tool-Aufrufe"] += len(json.dumps(b.get("input") or {}))
            elif t == "user":
                if isinstance(c, str):
                    s_cat["Nutzer-Prompts"] += len(c)
                elif isinstance(c, list):
                    for b in c:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text":
                            s_cat["Nutzer-Prompts"] += len(b.get("text", ""))
                        elif b.get("type") == "tool_result":
                            n = text_len(b.get("content"))
                            name = tool_name.get(b.get("tool_use_id"), "?")
                            if name.startswith("mcp__"):
                                name = "MCP-Tools"
                            s_cat["Tool-Ergebnisse"] += n
                            tool_sizes[name].append(n)
                            inp = tool_input.get(b.get("tool_use_id"), {})
                            if name == "Read":
                                ext = os.path.splitext(str(inp.get("file_path", "")))[1].lower() or "(ohne)"
                                read_ext[ext] += n
                                read_ext_n[ext] += 1
                            elif name in ("Bash", "PowerShell"):
                                k = bash_kind(str(inp.get("command", "")))
                                bash_kinds[k] += n
                                bash_kinds_n[k] += 1
                            for lim in (2000, 10000, 40000):
                                if n > lim:
                                    big_results[lim] += n
    if not usage:
        continue
    calls = [usage[i] for i in order]
    ctx = [(u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) for u in calls]
    sessions.append({
        "calls": len(calls),
        "first_ctx": ctx[0],
        "peak_ctx": max(ctx),
        "in_fresh": sum(u.get("input_tokens") or 0 for u in calls),
        "cache_write": sum(u.get("cache_creation_input_tokens") or 0 for u in calls),
        "cache_read": sum(u.get("cache_read_input_tokens") or 0 for u in calls),
        "out": sum(u.get("output_tokens") or 0 for u in calls),
        "cat": s_cat,
    })
    cat.update(s_cat)

n = len(sessions)
print("Sessions mit Verbrauchsdaten: %d%s" % (n, " (letzte %g Tage)" % DAYS if DAYS else ""))
if not n:
    sys.exit(0)


def row(label, key):
    v = sorted(s[key] for s in sessions)
    print("  %-34s Median %10s | 90 %% %10s | groesste %11s | Summe %14s" % (
        label, f"{pct(v, 0.5):,}", f"{pct(v, 0.9):,}", f"{v[-1]:,}", f"{sum(v):,}"))


print("Je Session (Tokens laut Verlauf):")
row("API-Aufrufe", "calls")
row("Kontext beim ersten Aufruf", "first_ctx")
row("groesster Kontext", "peak_ctx")
row("Eingabe neu (nicht aus Cache)", "in_fresh")
row("Eingabe in den Cache geschrieben", "cache_write")
row("Eingabe aus dem Cache gelesen", "cache_read")
row("Ausgabe", "out")

tot = sum(cat.values())
print("\nWas in den Kontext kam (Zeichen, alle Sessions): %s" % f"{tot:,}")
for k, v in cat.most_common():
    print("  %-18s %14s  %5.1f %%" % (k, f"{v:,}", 100 * v / tot))

tr = cat["Tool-Ergebnisse"]
print("\nTool-Ergebnisse nach Tool:")
print("  %-14s %8s %14s %7s %9s %9s %10s" % ("Tool", "Aufrufe", "Zeichen", "Anteil", "Median", "90 %", "groesstes"))
for name, v in sorted(tool_sizes.items(), key=lambda kv: -sum(kv[1]))[:12]:
    v = sorted(v)
    print("  %-14s %8d %14s %6.1f%% %9s %9s %10s" % (name[:14], len(v), f"{sum(v):,}", 100 * sum(v) / tr, f"{pct(v, 0.5):,}", f"{pct(v, 0.9):,}", f"{v[-1]:,}"))

print("\nAnteil der Tool-Ergebnis-Zeichen in grossen Ergebnissen:")
for lim in (2000, 10000, 40000):
    print("  ueber %6d Zeichen: %5.1f %%" % (lim, 100 * big_results[lim] / tr))

print("\nRead nach Dateiendung (Top 12 nach Zeichen):")
rt = sum(read_ext.values())
for ext, v in read_ext.most_common(12):
    print("  %-10s %7d Aufrufe %13s Zeichen %5.1f %%" % (ext, read_ext_n[ext], f"{v:,}", 100 * v / rt))

print("\nBash und PowerShell nach Befehl (Top 15 nach Zeichen):")
bt = sum(bash_kinds.values())
for k, v in bash_kinds.most_common(15):
    print("  %-22s %7d Aufrufe %13s Zeichen %5.1f %%" % (k, bash_kinds_n[k], f"{v:,}", 100 * v / bt))
