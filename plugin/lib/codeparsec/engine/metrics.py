"""Append-only record of what the engine did, for measuring its effect.

One JSON line per event in the data home. Only counts and sizes are recorded, never content.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from ..core import paths

OUTPUT_CAP = 30_000         # chars of one shell result Claude Code lets through on its own

_lock = threading.Lock()


def record(event: str, **fields: Any) -> None:
    line = json.dumps({"t": round(time.time(), 3), "event": event, **fields}, ensure_ascii=False)
    try:
        with _lock, (paths.data_home() / "metrics.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass                    # measuring must never break the work


def summary(days: float | None = None) -> str:
    """What the engine did, in a few lines. Token figures are estimates: characters divided by four."""
    path = paths.data_home() / "metrics.jsonl"
    cutoff = time.time() - days * 86400 if days else 0.0
    count: dict[str, int] = {}
    total: dict[str, float] = {}
    first = None
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict) or item.get("t", 0) < cutoff:
                    continue
                first = item["t"] if first is None else min(first, item["t"])
                event = str(item.get("event"))
                count[event] = count.get(event, 0) + 1
                if event == "compress":         # Claude Code itself cuts an output at this size
                    item["before"] = max(min(item.get("before", 0), OUTPUT_CAP), item.get("after", 0))
                for key, value in item.items():
                    if isinstance(value, (int, float)) and not isinstance(value, bool) and key != "t":
                        total[f"{event}.{key}"] = total.get(f"{event}.{key}", 0) + value
    except OSError:
        pass
    if not any(event not in ("command", "hook") for event in count):     # only own timings: nothing done yet
        return "No measurements yet" + (f" in the last {days:g} days." if days else ".")

    def n(key: str) -> float:
        return total.get(key, 0)

    def tok(chars: float) -> str:
        return f"{int(chars) // 4:,}"

    def num(value: float) -> str:
        return f"{int(value):,}"

    since = time.strftime("%d.%m.%Y", time.localtime(first))
    lines = [f"CodeParsec since {since}" + (f" (last {days:g} days)" if days else "") + ", tokens estimated as chars / 4:"]
    away, repeat, passed = count.get("guard_turn_away", 0), count.get("guard_repeat", 0), count.get("guard_pass", 0)
    if away or repeat or passed:
        lines.append(f"  Read guard: turned away {away}x, then the same file read in full {repeat}x, "
                     f"later raw reads let through {passed}x")
    if count.get("code_outline"):
        raw, out = n("code_outline.raw_chars"), n("code_outline.out_chars")
        lines.append(f"  Code outline: {count['code_outline']} calls for {n('code_outline.files')} files, "
                     f"{num(out)} instead of {num(raw)} chars (about {tok(max(raw - out, 0))} tokens less than the whole files)")
    if count.get("code_read"):
        lines.append(f"  Symbol reads: {count['code_read']} calls for {n('code_read.symbols')} symbols, {num(n('code_read.out_chars'))} chars")
    if count.get("compress"):
        before, after = n("compress.before"), n("compress.after")
        lines.append(f"  Outputs shortened: {count['compress']}x, {num(after)} instead of {num(before)} chars (about {tok(before - after)} tokens)")
    if count.get("logs"):
        raw, out = n("logs.raw_chars"), n("logs.out_chars")
        lines.append(f"  Log reader: {count['logs']} calls for {n('logs.files')} files, {num(out)} instead of {num(raw)} chars "
                     f"(about {tok(max(raw - out, 0))} tokens)")
    for event, label in (("data", "Data reader"), ("diff", "Diff reader")):
        if count.get(event):
            raw, out = n(f"{event}.raw_chars"), n(f"{event}.out_chars")
            lines.append(f"  {label}: {count[event]} calls, {num(out)} instead of {num(raw)} chars (about {tok(max(raw - out, 0))} tokens)")
    if count.get("image_scaled"):
        lines.append(f"  Images scaled: {count['image_scaled']}x, about {num(n('image_scaled.tokens_saved'))} tokens less "
                     f"(w*h/750), full image (Read with offset) {count.get('image_forced', 0)}x")
    if count.get("pdf_text"):
        lines.append(f"  PDFs as text: {count['pdf_text']}x, {num(n('pdf_text.pages'))} pages, about "
                     f"{num(n('pdf_text.tokens_saved'))} tokens less, Read with pages {count.get('pdf_forced', 0)}x")
    memory_out = n("memory_search.out_chars") + n("memory_digest.chars") + n("memory_recall.chars")
    if count.get("memory_add") or memory_out:
        lines.append(f"  Memory: {n('memory_add.entries')} entries saved, {count.get('memory_search', 0)} searches; "
                     f"injected {num(memory_out)} chars (start digest, prompt hits, searches)")
    if count.get("sessions"):
        lines.append(f"  Session recall: {count['sessions']} queries or hints")
    if count.get("auto_search"):
        lines.append(f"  Automatic search on every prompt: {count['auto_search']} prompts, injected {num(n('auto_search.chars'))} "
                     f"chars (costs about {tok(n('auto_search.chars'))} tokens), "
                     f"{n('auto_search.ms') / count['auto_search']:.1f} ms on average")
    if count.get("hook") or count.get("command"):
        hooks, cmds = count.get("hook", 0), count.get("command", 0)
        lines.append(f"  Own run time: {num(hooks)} hook calls, {n('hook.ms') / max(hooks, 1):.1f} ms on average; "
                     f"{num(cmds)} commands, {n('command.ms') / max(cmds, 1):.0f} ms on average")
    lines.append("  Saved per session: codeparsec stats --sessions")
    return "\n".join(lines)
