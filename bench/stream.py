"""Reads what one headless Claude Code run left behind: the `stream-json` output and the debug file.

Pure functions of the raw files, so a results file can be recomputed without running a session again.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

DAEMON_URL = "127.0.0.1:47821"
# Each mark in the plugin's English wording and in the earlier German one, so older raw files still count.
SHORTENED_MARK = ("[CodeParsec: output shortened", "[CodeParsec: Ausgabe gekürzt")
DIFF_MARK = ("[CodeParsec: Diff summarised", "[CodeParsec: Diff zusammengefasst")   # compress.py: output of git diff / git show replaced
DATA_MARK = ("data as structure", "Daten als Struktur")                            # compress.py: step named in the footer of a shortened output
DELTA_UNCHANGED_MARK = ("[CodeParsec: file unchanged since your read", "[CodeParsec: Datei unverändert seit dem Lesen")   # delta.py
DELTA_DIFF_MARK = ("[CodeParsec: only the changes since your read", "[CodeParsec: Nur die Änderungen seit dem Lesen")    # delta.py, diff_text
GUARD_MARK = "CodeParsec:"


def _has(marks: tuple[str, ...], text: str) -> bool:
    return any(m in text for m in marks)


def _last(marks: tuple[str, ...], text: str) -> int:
    """Position of the last mark in the text, -1 without one."""
    return max(text.rfind(m) for m in marks)

# One letter per tool call, for a compact view of the order of calls.
LEGEND = ("R = Read whole file, r = Read with range, O = codeparsec code outline, S = codeparsec code read, "
          "L = codeparsec logs, D = codeparsec data, V = codeparsec diff, A = codeparsec get, "
          "c = other codeparsec command, "
          "G = git diff/show/log, b = other Bash, p = PowerShell, g = Grep, "
          "f = Glob, E = Edit, W = Write, K = Skill, ? = other tool; ! after it = turned away by the read guard, "
          "~ after it = output shortened or summarised by the plugin, = after it = Read replaced by the \"unchanged\" note, "
          "Δ after it = Read replaced by a diff, x after it = Edit failed")

_CP_KINDS = [("outline", r"\bcodeparsec\s+code\s+outline\b", "O"), ("read", r"\bcodeparsec\s+code\s+read\b", "S"),
             ("logs", r"\bcodeparsec\s+logs\b", "L"), ("data", r"\bcodeparsec\s+data\b", "D"),
             ("diff", r"\bcodeparsec\s+diff\b", "V"), ("get", r"\bcodeparsec\s+get\b", "A")]
_GIT_VIEW = re.compile(r"\bgit\s+(?:--no-pager\s+|-C\s+\S+\s+|-c\s+\S+\s+)*(?:diff|show|log)\b")
# Why an Edit failed, from the text Claude Code answers with.
_EDIT_FAILURES = [("not_found", r"String to replace not found|not found in file"),
                  ("not_unique", r"Found \d+ matches|not unique|multiple matches|replace_all"),
                  ("not_read", r"has not been read yet|Read it first"),
                  ("modified", r"modified since read|has been modified"),
                  ("same", r"exactly the same|No changes to make")]


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def _describe(name: str, tool_input: dict[str, Any]) -> tuple[str, str, str | None]:
    """(letter, short description, CodeParsec command kind or None) of one tool call."""
    if name == "Read":
        partial = bool(tool_input.get("offset") or tool_input.get("limit"))
        where = Path(str(tool_input.get("file_path", ""))).name
        if partial:
            where += f"[{tool_input.get('offset', 1)}+{tool_input.get('limit', '')}]"
        return ("r" if partial else "R"), where, None
    if name in ("Bash", "PowerShell"):
        command = str(tool_input.get("command", ""))
        for kind, pattern, letter in _CP_KINDS:
            if re.search(pattern, command):
                return letter, command[:200], kind
        if re.search(r"(?:^|[\s;&|(])codeparsec\s+\w", command):       # as a command word, not inside a path
            return "c", command[:200], "other"
        if _GIT_VIEW.search(command):
            return "G", command[:200], None
        return ("b" if name == "Bash" else "p"), command[:200], None
    if name == "Grep":
        return "g", str(tool_input.get("pattern", ""))[:120], None
    if name == "Glob":
        return "f", str(tool_input.get("pattern", ""))[:120], None
    if name == "Edit":
        return "E", Path(str(tool_input.get("file_path", ""))).name, None
    if name == "Write":
        return "W", Path(str(tool_input.get("file_path", ""))).name, None
    if name == "Skill":
        return "K", str(tool_input.get("skill", "")), None
    return "?", name, None


def parse_stream(path: Path) -> dict[str, Any]:
    """Everything the benchmark records about a run, from its stream file."""
    init: dict[str, Any] = {}
    usage_by_id: dict[str, dict[str, Any]] = {}
    calls: list[dict[str, Any]] = []
    by_tool_id: dict[str, dict[str, Any]] = {}
    result: dict[str, Any] | None = None
    result_chars = 0
    last_text = ""

    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                init = event
            elif kind == "assistant":
                message = event.get("message") or {}
                if message.get("usage") and message.get("id"):
                    usage_by_id[message["id"]] = message["usage"]       # repeated per content block; the last one counts
                for part in message.get("content") or []:
                    if part.get("type") == "tool_use":
                        letter, what, cp_kind = _describe(part.get("name", ""), part.get("input") or {})
                        tool_input = part.get("input") or {}
                        call = {"tool": part.get("name"), "letter": letter, "what": what, "codeparsec": cp_kind,
                                "result_chars": None, "turned_away": False, "shortened": False, "error": False,
                                "file": Path(str(tool_input.get("file_path") or tool_input.get("path") or "")).name or None,
                                "offset": tool_input.get("offset"), "limit": tool_input.get("limit"),
                                "delta": None, "summarised": None, "edit_failure": None, "result_head": None}
                        calls.append(call)
                        by_tool_id[part.get("id")] = call
                    elif part.get("type") == "text" and part.get("text", "").strip():
                        last_text = part["text"]
            elif kind == "user":
                content = (event.get("message") or {}).get("content")
                for part in content if isinstance(content, list) else []:
                    if not isinstance(part, dict) or part.get("type") != "tool_result":
                        continue
                    text = _result_text(part.get("content"))
                    result_chars += len(text)
                    call = by_tool_id.get(part.get("tool_use_id"))
                    if call is not None:
                        call["result_chars"] = len(text)
                        call["error"] = bool(part.get("is_error"))
                        call["shortened"] = _has(SHORTENED_MARK, text) or _has(DIFF_MARK, text)
                        if _has(DIFF_MARK, text):
                            call["summarised"] = "diff"
                        elif _has(SHORTENED_MARK, text) and _has(DATA_MARK, text[_last(SHORTENED_MARK, text):]):
                            call["summarised"] = "data"
                        if call["tool"] == "Read":
                            # The replacement stands at the start of the result, behind the line number Claude Code puts there.
                            head = text[:400]
                            call["delta"] = ("unchanged" if _has(DELTA_UNCHANGED_MARK, head) else
                                             "diff" if _has(DELTA_DIFF_MARK, head) else None)
                        if call["tool"] == "Edit" and part.get("is_error"):
                            call["edit_failure"] = next((kind for kind, pattern in _EDIT_FAILURES if re.search(pattern, text)), "other")
                        if part.get("is_error") or len(text) < 700:
                            call["result_head"] = text[:300]
                        # The guard answers a Read or a plain `cat` instead of the tool; its text starts with the plugin's name.
                        call["turned_away"] = (GUARD_MARK in text and not call["shortened"] and not call["delta"]
                                               and call["letter"] in ("R", "b", "p") and bool(part.get("is_error")))
            elif kind == "result":
                result = event

    def ctx(u: dict[str, Any]) -> int:
        return (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)

    summed = {
        "input": sum(u.get("input_tokens") or 0 for u in usage_by_id.values()),
        "cache_creation": sum(u.get("cache_creation_input_tokens") or 0 for u in usage_by_id.values()),
        "cache_read": sum(u.get("cache_read_input_tokens") or 0 for u in usage_by_id.values()),
        "output": sum(u.get("output_tokens") or 0 for u in usage_by_id.values()),
    }
    final_usage = (result or {}).get("usage") or {}
    if final_usage:
        tokens = {
            "input": final_usage.get("input_tokens") or 0,
            "cache_creation": final_usage.get("cache_creation_input_tokens") or 0,
            "cache_read": final_usage.get("cache_read_input_tokens") or 0,
            "output": final_usage.get("output_tokens") or 0,
        }
        source = "result"
    else:
        tokens, source = summed, "summed"

    plugins = sorted((p.get("source") or p.get("name", "?")) if isinstance(p, dict) else str(p)
                     for p in init.get("plugins") or [])
    return {
        "completed": result is not None and not result.get("is_error") and result.get("subtype") == "success",
        "result_subtype": (result or {}).get("subtype"),
        "answer": (result or {}).get("result") or last_text,
        "api_calls": len(usage_by_id),
        "tokens": tokens,
        "tokens_source": source,
        "tokens_summed": summed,
        "max_context": max((ctx(u) for u in usage_by_id.values()), default=0),
        "first_context": next((ctx(u) for u in usage_by_id.values()), 0),
        "cost_usd": (result or {}).get("total_cost_usd"),
        "duration_ms": (result or {}).get("duration_ms"),
        "num_turns": (result or {}).get("num_turns"),
        "permission_denials": len((result or {}).get("permission_denials") or []),
        "model_resolved": init.get("model"),
        "plugins_loaded": plugins,
        # Plugins that are part of Claude Code itself (`@builtin`) are in every session and are not counted.
        "foreign_plugins_loaded": [p for p in plugins if not p.endswith("@builtin") and p != "codeparsec@inline"],
        "mcp_servers": sorted(s.get("name", "?") if isinstance(s, dict) else str(s) for s in init.get("mcp_servers") or []),
        "tool_calls": calls,
        "tool_sequence": "".join(c["letter"] + ("!" if c["turned_away"] else "") + ("~" if c["shortened"] else "")
                                 + {"unchanged": "=", "diff": "Δ", None: ""}[c["delta"]] + ("x" if c["edit_failure"] else "")
                                 for c in calls),
        "tool_result_chars": result_chars,
        "codeparsec_commands": {kind: sum(1 for c in calls if c["codeparsec"] == kind)
                                for kind in ("outline", "read", "logs", "data", "diff", "get", "other")},
        "skills_loaded": [c["what"] for c in calls if c["tool"] == "Skill"],
        "diffs_summarised": sum(1 for c in calls if c["summarised"] == "diff"),
        "data_structured": sum(1 for c in calls if c["summarised"] == "data"),
        "delta_unchanged": sum(1 for c in calls if c["delta"] == "unchanged"),
        "delta_diff": sum(1 for c in calls if c["delta"] == "diff"),
        "edit_failures": [c["edit_failure"] for c in calls if c["edit_failure"]],
        "guard_turned_away": sum(1 for c in calls if c["turned_away"]),
        "output_shortened": sum(1 for c in calls if c["shortened"]),
    }


_LOOK = re.compile(r"(?:^|[\s;&|(])(?:cat|sed|head|tail|awk|grep|rg|nl|less|more|type|Get-Content|gc|Select-String)\b")


def file_activity(calls: list[dict[str, Any]], path: str) -> dict[str, Any]:
    """What a run did with one file, for the delta scenarios: how often it was read in full and in
    part, searched or printed by a shell command, and what happened after the first read that the
    plugin replaced (re-reads in part, forced full reads, searches: the ways around a replaced read).

    A forced full read is a Read with `offset` at the start and no `limit`, the way delta.py's hint names it.
    """
    name = Path(path).name
    stats = {"full_reads": 0, "partial_reads": 0, "forced_full_reads": 0, "greps": 0, "shell_looks": 0, "edits": 0,
             "edit_failures": 0, "replaced_unchanged": 0, "replaced_diff": 0,
             "after_replacement": {"partial_reads": 0, "forced_full_reads": 0, "greps": 0, "shell_looks": 0, "edit_failures": 0}}
    replaced = False
    for c in calls:
        kind = None
        if c["tool"] == "Read" and c.get("file") == name:
            if c.get("offset") is None and c.get("limit") is None:
                kind = "full_reads"
            elif c.get("offset") in (0, 1) and c.get("limit") is None:
                kind = "forced_full_reads"
            else:
                kind = "partial_reads"
        elif c["tool"] == "Grep" and (c.get("file") == name or name in str(c.get("what"))):
            kind = "greps"
        elif c["tool"] in ("Bash", "PowerShell") and name in str(c.get("what")) and _LOOK.search(str(c.get("what"))):
            kind = "shell_looks"
        elif c["tool"] == "Edit" and c.get("file") == name:
            stats["edits"] += 1
            if c.get("edit_failure"):
                kind = "edit_failures"
        if kind:
            stats[kind] += 1
            if replaced and kind in stats["after_replacement"]:
                stats["after_replacement"][kind] += 1
        if c.get("delta") and c.get("file") == name:
            stats["replaced_" + c["delta"]] += 1
            replaced = True
    return stats


# A command or HTTP hook being run. Modules built into Claude Code log as "hooks module ..." and do not match.
_HOOK_RUN = re.compile(r"\[DEBUG\] (?:Hooks: (?:HTTP hook POST to |[\w:]+ \[)|(?:SessionEnd|SessionStart)[\w:]* \[)")
_HOOKS_FROM = re.compile(r"Loading hooks from plugin: (\S+)")


def parse_debug(path: Path) -> dict[str, Any]:
    """Which hooks were registered and ran, as far as the debug file tells.

    A hook counts as CodeParsec's when its line names the daemon's address or the plugin's hook
    script; every other command or HTTP hook is foreign.
    """
    out: dict[str, Any] = {"debug_file": path.exists(), "hooks_registered_from": [], "codeparsec_hook_runs": 0,
                           "foreign_hook_runs": 0, "foreign_hook_examples": []}
    if not path.exists():
        return out
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = _HOOKS_FROM.search(line)
            if m and m.group(1) not in out["hooks_registered_from"]:
                out["hooks_registered_from"].append(m.group(1))
            if not _HOOK_RUN.search(line):
                continue
            if DAEMON_URL in line or "codeparsec-hook" in line:
                out["codeparsec_hook_runs"] += 1
            else:
                out["foreign_hook_runs"] += 1
                if len(out["foreign_hook_examples"]) < 2:
                    out["foreign_hook_examples"].append(line.strip()[:240])
    return out
