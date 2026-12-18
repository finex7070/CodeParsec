"""About how many tokens the plugin saved in the last sessions, from its own measurements and Claude Code's
local transcripts. Estimates: characters divided by four. Numbers and session titles only.

Saved is what did not enter the context:
- shortened outputs: original minus shortened text. Claude Code itself cuts shell output at 30,000 chars,
  so an original never counts with more than that.
- readers (code, log, data, diff): the whole file or diff minus what the reader printed, capped the same
  way at what one Read or shell call would have delivered. Assumes the model would have read it raw.
- scaled images: tokens of the image Claude Code would have sent minus those of the scaled one (w*h/750).
- PDFs as text: estimated tokens of the document (text plus ~1.6k per page image) minus those of the text.
Taken off are the plugin's own costs: injected text (start digest, prompt hits, skill descriptions), originals
fetched back in full, and one extra model call for every turned-away Read or Write.

Text in the context is written to the cache once and read again by every later call until a compaction. So
each saved token is followed through the calls after it. "Weighted" stands for cost without naming prices:
cache write 1.25, cache read 0.1, output 5 times an input token.

Not counted, because nothing measures them: memory, recall and the /compact hint.
"""
from __future__ import annotations

import bisect
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..core import paths
from .metrics import OUTPUT_CAP as SHELL_CAP
from .sessions.transcript import timestamp

WEIGHTS = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0}
CHARS_PER_TOKEN = 4
READ_CAP = 100_000           # chars one Read delivers at most (25,000 tokens)
SKILL_CHARS = 1500           # the skill descriptions, in every session
CACHE_VERSION = 5
DEFAULT_SESSIONS = 10

# event in the measurements -> (kind of saving, cap per target)
_READERS = {"code_outline": ("code", READ_CAP), "data": ("data", READ_CAP), "logs": ("logs", SHELL_CAP), "diff": ("diff", SHELL_CAP)}
KINDS = {"outputs": "outputs", "code": "code outline", "logs": "logs", "data": "data", "diff": "diffs", "images": "images", "pdf": "PDFs"}
_TURNED_AWAY = re.compile(r"CodeParsec: (?:large file \(|\S.* exists \([\d,]+ chars\))")
_FETCHED = re.compile(r"\bcodeparsec\s+get\s+[0-9a-f]{6,}\b(?!.*--(?:lines|grep))")
_OURS = re.compile(r"codeparsec", re.I)


@dataclass
class SessionSavings:
    id: str = ""
    title: str = ""
    project: str = ""
    start: float = 0.0
    last: float = 0.0
    calls: int = 0
    actual: float = 0.0                                      # weighted tokens the session really used
    saved: dict[str, float] = field(default_factory=dict)    # kind -> tokens kept out of the context
    saved_weighted: float = 0.0
    overhead: float = 0.0                                    # tokens the plugin itself put into the context
    overhead_weighted: float = 0.0

    @property
    def net(self) -> float:
        return sum(self.saved.values()) - self.overhead

    @property
    def net_weighted(self) -> float:
        return self.saved_weighted - self.overhead_weighted


def share(sessions: list[SessionSavings]) -> float:
    """Net saving as a share of what the sessions would have cost without the plugin."""
    net = sum(s.net_weighted for s in sessions)
    without = sum(s.actual for s in sessions) + net
    return net / without if without > 0 else 0.0


def transcripts_root() -> Path:
    override = os.environ.get("CODEPARSEC_TRANSCRIPTS")
    return Path(override) if override else Path.home() / ".claude" / "projects"


def _measurements() -> tuple[float | None, list[dict]]:
    """When the plugin started working on this machine, and the reader events in order of time."""
    first, events = None, []
    try:
        with (paths.data_home() / "metrics.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    t = float(item["t"])
                except (ValueError, KeyError, TypeError):
                    continue
                first = t if first is None else min(first, t)
                if item.get("event") in _READERS or item.get("event") in ("code_read", "compress", "image_scaled", "pdf_text"):
                    events.append(item)
    except OSError:
        pass
    events.sort(key=lambda e: e["t"])
    return first, events


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b if isinstance(b, str) else str(b.get("text") or "") for b in content
                         if isinstance(b, str) or (isinstance(b, dict) and b.get("type") == "text"))
    return ""


def _scan(path: Path, since: float, events: list[dict], out: SessionSavings, main: bool) -> None:
    """Add one transcript (the session's own or a subagent's) to `out`."""
    from .hooks import user_words
    times = [e["t"] for e in events]
    usage: dict[str, dict] = {}
    pending: dict[str, tuple[float, str, str]] = {}      # tool call -> when, tool, command
    items: list[tuple[float, int, int, str]] = []       # tokens, calls made before it, context period, kind ("" = overhead)
    ends: list[int] = []                                # calls made when each context period ended
    outline = read = 0.0
    outline_at: tuple[int, int] | None = None
    started = False
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or (main and entry.get("isSidechain")):
                continue
            ts = timestamp(entry.get("timestamp"))
            kind = entry.get("type")
            if main:
                if kind in ("ai-title", "custom-title"):
                    out.title = str(entry.get("aiTitle") or entry.get("customTitle") or entry.get("title") or out.title)
                if not out.project and entry.get("cwd"):
                    out.project = Path(str(entry["cwd"])).name
            message = entry.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            if main and kind == "user" and not out.title and not entry.get("isMeta"):
                out.title = " ".join(user_words(_text(content)).split())[:90]
            if ts is None or ts < since:
                continue
            if main:
                out.start = out.start or ts
                out.last = max(out.last, ts)
            if not started:
                started = True
                if main:
                    items.append((SKILL_CHARS / CHARS_PER_TOKEN, len(usage), 0, ""))
            now = (len(usage), len(ends))
            if kind == "system" and entry.get("subtype") == "compact_boundary":
                ends.append(len(usage))
            elif kind == "assistant":
                if isinstance(message.get("usage"), dict):
                    usage[message.get("id") or f"line{len(usage)}"] = message["usage"]     # streamed blocks repeat it
                for block in content if isinstance(content, list) else ():
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_input = block.get("input") or {}
                        pending[str(block.get("id"))] = (ts, str(block.get("name") or ""), str(tool_input.get("command") or ""))
            elif kind == "attachment":
                attachment = entry.get("attachment") or {}
                if attachment.get("type") == "hook_additional_context":
                    text = _text(attachment.get("content"))
                    if _OURS.search(text):
                        items.append((len(text) / CHARS_PER_TOKEN, *now, ""))
            elif kind == "user" and isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    asked, tool, command = pending.pop(str(block.get("tool_use_id")), (ts, "", ""))
                    text = _text(block.get("content"))
                    # The measurements carry no session: an event belongs to the call it happened during.
                    during = [ev for ev in events[bisect.bisect_left(times, asked - 1):bisect.bisect_right(times, ts + 1)]
                              if not ev.get("_used")]
                    cut = [ev for ev in during if ev["event"] == "compress" and ev.get("tool") == tool
                           and abs(len(text) - float(ev.get("after") or 0)) <= 400]
                    if cut:                                      # calls can overlap: the one with the matching length
                        ev = min(cut, key=lambda ev: abs(len(text) - float(ev.get("after") or 0)))
                        ev["_used"] = True
                        gain = min(float(ev.get("before") or 0), SHELL_CAP) - float(ev.get("after") or 0)
                        if gain > 0:
                            items.append((gain / CHARS_PER_TOKEN, *now, "outputs"))
                    if tool == "Read":
                        for event, kind in (("image_scaled", "images"), ("pdf_text", "pdf")):
                            swapped = [ev for ev in during if ev["event"] == event]
                            if swapped:
                                swapped[0]["_used"] = True
                                items.append((float(swapped[0].get("tokens_saved") or 0), *now, kind))
                    if block.get("is_error") and _TURNED_AWAY.search(text[:400]):
                        last = next(reversed(usage.values()), {})
                        context = sum(int(last.get(k) or 0) for k in
                                      ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                        out.overhead_weighted += context * WEIGHTS["cache_read"]      # the repeated call re-reads everything
                        items.append((len(text) / CHARS_PER_TOKEN, *now, ""))
                    if "codeparsec" not in command:
                        continue
                    if _FETCHED.search(command):
                        items.append((len(text) / CHARS_PER_TOKEN, *now, ""))
                    for event in during:
                        if event["event"] not in _READERS and event["event"] != "code_read":
                            continue
                        event["_used"] = True                    # parallel sessions must not count it twice
                        if event["event"] == "code_read":
                            read += float(event.get("out_chars") or 0)
                            continue
                        label, cap = _READERS[event["event"]]
                        targets = max(int(event.get("targets" if label == "diff" else "files") or 1), 1)
                        gain = min(float(event.get("raw_chars") or 0), cap * targets) - float(event.get("out_chars") or 0)
                        if gain <= 0:
                            continue
                        if label == "code":
                            outline, outline_at = outline + gain, outline_at or now
                        else:
                            items.append((gain / CHARS_PER_TOKEN, *now, label))
    if outline > read and outline_at:            # symbols read after the outline come off the saving
        items.append(((outline - read) / CHARS_PER_TOKEN, *outline_at, "code"))
    ends.append(len(usage))
    for tokens, before, period, kind in items:
        later = ends[period] - before
        if later <= 0:
            continue                             # no call followed: it never reached the model
        weighted = tokens * (WEIGHTS["cache_write"] + WEIGHTS["cache_read"] * (later - 1))
        if kind:
            out.saved[kind] = out.saved.get(kind, 0.0) + tokens
            out.saved_weighted += weighted
        else:
            out.overhead += tokens
            out.overhead_weighted += weighted
    for u in usage.values():
        out.calls += 1
        out.actual += (int(u.get("input_tokens") or 0) * WEIGHTS["input"]
                       + int(u.get("cache_creation_input_tokens") or 0) * WEIGHTS["cache_write"]
                       + int(u.get("cache_read_input_tokens") or 0) * WEIGHTS["cache_read"]
                       + int(u.get("output_tokens") or 0) * WEIGHTS["output"])


def read_session(path: Path, since: float, events: list[dict]) -> SessionSavings | None:
    out = SessionSavings(id=path.stem)
    _scan(path, since, events, out, main=True)
    for sub in sorted((path.with_suffix("") / "subagents").glob("**/*.jsonl")):
        try:
            _scan(sub, since, events, out, main=False)
        except OSError:
            continue
    return out if out.calls else None


def collect(count: int = DEFAULT_SESSIONS, root: Path | None = None) -> list[SessionSavings]:
    """The last `count` sessions with work since the installation, newest first. Read through a cache."""
    since, events = _measurements()
    if since is None:
        return []
    root = root or transcripts_root()
    cache_file = paths.cache_home() / "savings.json"
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
        files = cache["files"] if cache.get("version") == CACHE_VERSION else {}
    except (OSError, ValueError, KeyError, AttributeError):
        files = {}
    found = []
    for path in root.glob("*/*.jsonl"):
        stat = path.stat()
        if stat.st_mtime >= since:
            found.append((stat.st_mtime, path, stat))
    out: list[SessionSavings] = []
    for _, path, stat in sorted(found, key=lambda f: f[0], reverse=True):
        if len(out) >= count:
            break
        subs = sum(p.stat().st_size for p in (path.with_suffix("") / "subagents").glob("**/*.jsonl"))
        state = [stat.st_mtime_ns, stat.st_size, subs]
        known = files.get(str(path))
        if not known or known[0] != state:
            try:
                session = read_session(path, since, events)
            except OSError:
                continue
            known = files[str(path)] = [state, asdict(session) if session else None]
        if known[1]:
            out.append(SessionSavings(**known[1]))
    alive = {str(path) for _, path, _ in found}
    try:
        paths.ensure_dir(cache_file.parent)
        cache_file.write_text(json.dumps({"version": CACHE_VERSION, "files": {k: v for k, v in files.items() if k in alive}}),
                              encoding="utf-8")
    except OSError:
        pass
    return out


def short(tokens: float) -> str:
    """12,345,678 -> 12.3M, 45,678 -> 46k"""
    size = abs(tokens)
    if size >= 999_500:
        return f"{tokens / 1e6:.1f}M"
    return f"{tokens / 1000:.0f}k" if size >= 10_000 else f"{tokens / 1000:.1f}k" if size >= 1000 else f"{tokens:.0f}"


NOTE = ("Estimates, chars / 4. Saved = text kept out of the context minus what CodeParsec put in. Weighted = input-token "
        "equivalents, including the re-reads by every later call. Memory and the /compact hint are not counted.")


def report(count: int = DEFAULT_SESSIONS) -> tuple[int, str]:
    sessions = collect(count)
    if not sessions:
        return 1, "No sessions with CodeParsec yet."
    lines = [f"Saved by CodeParsec in the last {len(sessions)} sessions: about {short(sum(s.net for s in sessions))} tokens, "
             f"weighted {short(sum(s.net_weighted for s in sessions))} ({share(sessions):.1%} of the cost).", "",
             f"{'Last active':<17} {'Project':<18} {'Calls':>6} {'Saved':>7} {'Weighted':>9} {'Share':>7}  Mostly from"]
    for s in sessions:
        top = ", ".join(KINDS[k] for k in sorted(s.saved, key=lambda k: -s.saved[k])[:2]) or "-"
        lines.append(f"{time.strftime('%d.%m.%Y %H:%M', time.localtime(s.last)):<17} {s.project[:18]:<18} {s.calls:>6} "
                     f"{short(s.net):>7} {short(s.net_weighted):>9} {share([s]):>7.1%}  {top}")
    return 0, "\n".join(lines + ["", NOTE])
