"""Build and test commands are rewritten to `codeparsec run -- <Befehl>` before they run.

The model then gets errors, warnings and the end instead of the whole output, also when the command
fails (a failed call cannot be shortened after the fact). Only plain commands are rewritten: one
command, optionally after `cd <dir> &&`, without pipes, redirects or command substitution.

Claude Code checks permission rules against the rewritten command. A deny or ask rule written for
the original command would then no longer match, so nothing is rewritten while such a rule names the
program. The hook gives no permission decision of its own; the normal flow applies.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

_CD = re.compile(r"^\s*(?P<cd>cd\s+(?:\"[^\"]+\"|'[^']+'|[^\s;&|]+)\s*&&\s*)?(?P<cmd>.+?)\s*$", re.S)
_BUILD_OR_TEST = re.compile(
    r"^(?:dotnet\s+(?:build|test|publish)|msbuild(?:\.exe)?|"
    r"npm\s+(?:test|t|run\s+(?:build|test)\S*)|yarn\s+(?:test|build)|pnpm\s+(?:test|build|run\s+(?:build|test)\S*)|"
    r"pytest|py\.test|python[0-9.]*\s+-m\s+(?:pytest|unittest)|py\s+-m\s+(?:pytest|unittest)|"
    r"go\s+(?:test|build|vet)|cargo\s+(?:test|build|check|clippy)|mvn\w*|gradlew?(?:\.bat)?|\./gradlew|"
    r"make|cmake\s+--build|ctest|tsc|npx\s+(?:tsc|jest|vitest)|jest|vitest|phpunit|vendor/bin/phpunit)\b", re.I)
_UNSAFE = re.compile(r"[|<>;`]|&&|\$\(|\|\|")
# A trailing "show me the end" is what `run` does anyway (errors and the last lines), so it is dropped.
_TAIL = re.compile(r"\s*(?:2>&1\s*)?\|\s*(?:tail\s+(?:-n\s*)?-?\d+|Select-Object\s+-Last\s+\d+)\s*$", re.I)
_MERGE = re.compile(r"\s+2>&1\s*$")


def _program(cmd: str) -> str:
    return cmd.split()[0].lower() if cmd.split() else ""


def _rules(cwd: str) -> list[str]:
    """Deny and ask rules from the user and project settings."""
    files = [Path.home() / ".claude" / "settings.json", Path.home() / ".claude" / "settings.local.json"]
    here = Path(cwd)
    for folder in (here, *here.parents):
        if (folder / ".claude").is_dir():
            files += [folder / ".claude" / "settings.json", folder / ".claude" / "settings.local.json"]
            break
    rules: list[str] = []
    for f in files:
        try:
            perms = json.loads(f.read_text(encoding="utf-8")).get("permissions") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for key in ("deny", "ask"):
            rules += [str(r) for r in perms.get(key) or []]
    return rules


def _blocked_by_rules(tool: str, program: str, cwd: str) -> bool:
    for rule in _rules(cwd):
        m = re.match(r"^\s*(Bash|PowerShell)\s*(?:\((?P<arg>.*)\))?\s*$", rule)
        if not m:
            continue
        arg = (m.group("arg") or "").strip().lower()
        if not arg or arg in ("*", ":*") or program in arg:
            return True
    return False


def rewrite(tool: str, tool_input: dict, cwd: str) -> dict | None:
    """The changed tool input, or None to leave the call as it is."""
    if tool not in ("Bash", "PowerShell"):
        return None
    command = str(tool_input.get("command") or "")
    if not command or "\n" in command.strip() or "codeparsec" in command:
        return None
    m = _CD.match(command)
    if not m:
        return None
    cmd = _MERGE.sub("", _TAIL.sub("", m.group("cmd")))
    if _UNSAFE.search(cmd) or not _BUILD_OR_TEST.match(cmd):
        return None
    if os.environ.get("CODEPARSEC_NO_REWRITE"):
        return None
    if _blocked_by_rules(tool, _program(cmd), cwd):
        return None
    updated = dict(tool_input)                                  # the whole input is replaced, so keep every field
    updated["command"] = f"{m.group('cd') or ''}codeparsec run -- {cmd}"
    return updated
