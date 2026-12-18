"""Decides pass or fail for one run without an LLM: regular expressions on the final answer and
checks on the files the run left behind."""
from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any


def check_answer(task: dict[str, Any], answer: str) -> list[str]:
    """Reasons why the answer fails; empty when it passes."""
    problems: list[str] = []
    if not answer.strip():
        return ["no final answer"]
    for pattern in task.get("answer_all", []):
        if not re.search(pattern, answer):
            problems.append(f"missing from the answer: {pattern}")
    for pattern in task.get("answer_none", []):
        m = re.search(pattern, answer)
        if m:
            problems.append(f"must not be in the answer: {m.group(0)}")
    # The names must occur in this order somewhere in the answer. Looking only at the first mention
    # of each name is too strict: an introduction may list them in another order.
    position = 0
    for pattern in task.get("answer_order", []):
        m = re.compile(pattern).search(answer, position)
        if not m:
            problems.append("wrong order in the answer: " + " < ".join(task["answer_order"]))
            break
        position = m.end()
    # Every id of one kind that the answer names must be an expected one, and none may be missing.
    ids = task.get("answer_ids")
    if ids:
        found, wanted = set(re.findall(ids["pattern"], answer)), set(ids["expected"])
        if wanted - found:
            problems.append("missing from the answer: " + ", ".join(sorted(wanted - found)))
        if found - wanted:
            problems.append("must not be in the answer: " + ", ".join(sorted(found - wanted)))
    return problems


def changed_files(original: dict[str, str], workdir: Path) -> dict[str, str]:
    """{relative path: "modified" | "deleted" | "added"} compared with the generated project."""
    changes: dict[str, str] = {}
    for rel, text in original.items():
        path = workdir / rel
        if not path.exists():
            changes[rel] = "deleted"
        elif path.read_bytes() != text.encode("utf-8"):
            changes[rel] = "modified"
    for path in workdir.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or "obj" in path.parts:      # obj/: left by a C# restore
            continue
        rel = path.relative_to(workdir).as_posix()
        if rel.startswith((".git/", ".codeparsec/")):   # the repository's own data, and a project marker
            continue
        if rel not in original:
            changes[rel] = "added"
    return changes


def _balanced(text: str) -> bool:
    """Braces, brackets and parentheses pair up. String and comment contents are not parsed; the
    generated files contain no unpaired bracket inside them."""
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    for ch in text:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
    return not stack


def check_exact(path: str, expected: str, after: str) -> list[str]:
    """The file must be the expected one, line for line. The reason shows the first differences and says
    when only white space differs, so a failure can be told from a too strict check."""
    want, got = expected.replace("\r\n", "\n").split("\n"), after.replace("\r\n", "\n").split("\n")
    if want == got:
        return []
    diff = [l for l in difflib.unified_diff(want, got, "expected", "run", n=0, lineterm="") if not l.startswith(("---", "+++", "@@"))]
    squeeze = lambda lines: [re.sub(r"\s+", "", l) for l in lines if l.strip()]
    note = " (only white space differs)" if squeeze(want) == squeeze(got) else ""
    shown = " | ".join(l.strip()[:110] if len(l) > 1 else l for l in diff[:6])
    return [f"{path}: differs from the expected content{note}, {len(diff)} diff lines: {shown}"]


def check_file(spec: dict[str, Any], before: str, after: str | None, expected: str | None = None) -> list[str]:
    """Reasons why the edited file fails. `after` is None when the file is gone."""
    if after is None:
        return [f"{spec['path']} missing after the run"]
    problems: list[str] = []
    if spec.get("exact"):
        if expected is None:
            return [f"{spec['path']}: no expected content stored"]
        problems += check_exact(spec["path"], expected, after)
    scope = after
    if spec.get("region"):
        m = re.search(spec["region"], after, re.S)
        if not m:
            return [f"{spec['path']}: region not found ({spec['region']})"]
        scope = m.group(1)
    for pattern in spec.get("must_match", []):
        if not re.search(pattern, scope):
            problems.append(f"{spec['path']}: expected change missing ({pattern})")
    for pattern in spec.get("must_not_match", []):
        if re.search(pattern, scope):
            problems.append(f"{spec['path']}: faulty code still present ({pattern})")
    if spec.get("balanced_braces") and not _balanced(after):
        problems.append(f"{spec['path']}: brackets no longer balanced")
    a, b = before.replace("\r\n", "\n").split("\n"), after.replace("\r\n", "\n").split("\n")
    if "max_line_count_delta" in spec and abs(len(a) - len(b)) > spec["max_line_count_delta"]:
        problems.append(f"{spec['path']}: line count {len(a)} -> {len(b)}")
    if "max_changed_lines" in spec:
        removed = added = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag != "equal":
                removed += i2 - i1
                added += j2 - j1
        if max(removed, added) > spec["max_changed_lines"]:
            problems.append(f"{spec['path']}: {removed} lines removed, {added} added (allowed: {spec['max_changed_lines']})")
    return problems


def evaluate(task: dict[str, Any], answer: str, completed: bool, original: dict[str, str],
             changes: dict[str, str], read_after, expected: dict[str, str] | None = None) -> list[str]:
    """All reasons why a run fails. `read_after(rel)` returns the text of a file after the run, or None.
    `expected` holds the exact content for files checked with `exact = true`."""
    problems: list[str] = []
    if not completed:
        problems.append("run did not end normally")
    problems += check_answer(task, answer)
    spec = task.get("file")
    if spec:
        problems += check_file(spec, original[spec["path"]], read_after(spec["path"]), (expected or {}).get(spec["path"]))
        if spec.get("others_unchanged"):
            others = sorted(rel for rel in changes if rel != spec["path"])
            if others:
                problems.append("other files changed: " + ", ".join(others))
    if not task.get("may_edit") and changes:
        problems.append("files changed although the task rules that out: " + ", ".join(sorted(changes)))
    return problems
