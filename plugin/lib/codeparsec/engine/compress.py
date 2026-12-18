"""Shortening long tool outputs before they reach the model.

The rules are conservative. Content the model asked for verbatim is never touched: file reads,
diffs, structured data. What is removed is noise: colour codes, progress updates, runs of similar
lines, passed tests, and the middle of very long outputs, where lines that look like errors or
warnings are always kept. The original goes to the archive and can be fetched by id.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any

from ..core.config import Config
from . import archive, diagnostics, grepgroup, metrics
from .data import detect as data_detect
from .diff import reader as diff_reader

# Commands whose output is the content the model wants word for word.
_VERBATIM = re.compile(
    r"(?:^|[|;&(]\s*|\bxargs\s+)(?:cat|sed|head|tail|awk|nl|less|more|type|bat|Get-Content|gc|jq|yq|codeparsec)\b"
    r"|\bgit\s+(?:--no-pager\s+)?(?:diff|show|blame|log\b[^|;&]*\s-p\b)", re.I)
_GIT_DIFF = re.compile(r"\bgit\s+(?:--no-pager\s+)?(?:diff|show|log\b[^|;&]*\s-p\b)(?![^|;&]*[|>])", re.I)
_TEST_COMMAND = re.compile(r"\b(?:pytest|unittest|dotnet\s+test|npm\s+(?:run\s+)?test|yarn\s+test|pnpm\s+test|jest|vitest|phpunit|go\s+test|cargo\s+test|ctest|mvn\s+test|gradle\w*\s+test)\b", re.I)
_BUILD_COMMAND = re.compile(r"\b(?:dotnet\s+(?:build|publish|restore)|msbuild|npm\s+run\s+build|yarn\s+build|pnpm\s+build|tsc|cargo\s+build|go\s+build|gradle\w*|mvn|make|cmake\s+--build|ninja)\b", re.I)
_SEARCH_COMMAND = re.compile(r"^\s*(?:grep|rg|egrep|findstr|git\s+grep)\b", re.I)
_PASSED = re.compile(
    r"(?:\bPASSED\b|\bpassed\b(?!.*\bfailed\b)|\.\.\.\s*ok\s*$|^\s*(?:✓|✔|√)\s|^\s*---\s+PASS\b|^\s*ok\s+\S+|^\s*(?:Passed|Bestanden)\s+\S|\[\s*OK\s*\]\s*$)")
_SUMMARY = re.compile(r"(?i)\b\d+\s+(?:passed|failed|errors?|skipped|tests?)\b|^=+ .* =+$|^(?:Ran|Tests?:|Total tests|Test Run|Bestanden!|Fehler!)")
_IMPORTANT = re.compile(
    r"(?i)\b(?:error|errors|exception|fatal|fail|failed|failure|failures|traceback|panic|assert|assertion|warn|warning|warnings|"
    r"denied|not found|cannot|can't|undefined|unhandled|unresolved|segfault|timed out|timeout|fehler|warnung|fehlgeschlagen|"
    r"(?-i:[A-Z]\w*(?:Error|Exception)))\b")    # KeyError, System.NullReferenceException: no word boundary before "Error"
# A stack frame: .NET/Java `at X`, Python `File "x", line 3`, Go `\t/path/x.go:12`. Tells where an error happened.
_FRAME = re.compile(r'^\s*(?:at\s+\S|File "[^"]+", line \d+)|^\t\S+\.go:\d+')
_GO_RUN = re.compile(r"^\s*=== (?:RUN|PAUSE|CONT|NAME)\s")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]")
_VARIABLE = re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-f]{7,40}\b|\d+(?:[.,:]\d+)*")


@dataclass
class Result:
    text: str
    steps: list[str]


def _clean(text: str) -> tuple[str, bool]:
    """Remove colour codes and keep only the last state of lines overwritten with carriage returns."""
    normalized = text.replace("\r\n", "\n")          # Windows line ends are not noise worth reporting
    cleaned = _ANSI.sub("", normalized)
    if "\r" in cleaned:
        cleaned = "\n".join(line.rsplit("\r", 1)[-1] for line in cleaned.split("\n"))
    return cleaned, cleaned != normalized


def _cap_lines(lines: list[str], max_line: int) -> tuple[list[str], int]:
    total = sum(len(l) for l in lines) or 1
    if sum(len(l) for l in lines if len(l) > max_line) > total * 0.6:
        # The long lines are the output itself, for example data on a single line. Cutting them
        # would drop what the model asked for.
        return lines, 0
    capped = 0
    out = []
    for line in lines:
        if len(line) > max_line:
            out.append(f"{line[:max_line]} … [+{len(line) - max_line} chars]")
            capped += 1
        else:
            out.append(line)
    return out, capped


def _fold_similar(lines: list[str]) -> tuple[list[str], int]:
    """Runs of at least four lines that differ only in numbers or ids become first, a count, last."""
    out: list[str] = []
    folded = 0
    i = 0
    while i < len(lines):
        key = _VARIABLE.sub("#", lines[i]).strip()
        j = i + 1
        if key:
            while j < len(lines) and _VARIABLE.sub("#", lines[j]).strip() == key:
                j += 1
        run = j - i
        if run >= 4:
            out.append(lines[i])
            out.append(f"  … {run - 2} similar lines hidden")
            out.append(lines[j - 1])
            folded += run - 2
        else:
            out.extend(lines[i:j])
        i = j
    return out, folded


def _fold_passed(lines: list[str]) -> tuple[list[str], int]:
    """Lines reporting a passed test are counted instead of shown. Failures and summaries stay."""
    out: list[str] = []
    hidden = 0
    run = 0
    for line in lines:
        if _PASSED.search(line) and not _IMPORTANT.search(line) and not _SUMMARY.search(line):
            run += 1
            continue
        if _GO_RUN.match(line):
            continue                # `go test -v` announces every test; the PASS or FAIL line names it again
        if run:
            out.append(f"  … {run} passed tests hidden")
            hidden += run
            run = 0
        out.append(line)
    if run:
        out.append(f"  … {run} passed tests hidden")
        hidden += run
    return out, hidden


def nearest_frames(lines: list[str], n: int, lo: int, hi: int, reach: int = 4) -> list[int]:
    """The stack frames closest before and after line `n` (Python puts them before the error,
    .NET, Java and Go after it), searched within `reach` lines and the range lo..hi."""
    found = []
    for step in (-1, 1):
        k = n + step
        while lo <= k < hi and abs(k - n) <= reach:
            if _FRAME.match(lines[k]):
                found.append(k)
                break
            k += step
    return found


def _elide_middle(lines: list[str], max_chars: int) -> tuple[list[str], int]:
    """Keep the start and the end; from the middle keep only lines that look like errors or warnings."""
    total = sum(len(l) + 1 for l in lines)
    if total <= max_chars:
        return lines, 0
    head_budget, tail_budget, mid_budget = int(max_chars * 0.35), int(max_chars * 0.45), int(max_chars * 0.20)
    head_end = 0
    used = 0
    while head_end < len(lines) and used + len(lines[head_end]) + 1 <= head_budget:
        used += len(lines[head_end]) + 1
        head_end += 1
    tail_start = len(lines)
    used = 0
    while tail_start > head_end and used + len(lines[tail_start - 1]) + 1 <= tail_budget:
        used += len(lines[tail_start - 1]) + 1
        tail_start -= 1
    if tail_start - head_end < 5:
        return lines, 0
    picked: list[int] = []
    for n in range(head_end, tail_start):
        if _IMPORTANT.search(lines[n]):
            picked.append(n)
            picked.extend(nearest_frames(lines, n, head_end, tail_start))
    # A line already on screen is not shown again, and lines of a new kind (differing in more than
    # numbers) get the budget first: otherwise one message repeated a hundred times would push out
    # the rare error further down.
    outside = lines[:head_end] + lines[tail_start:]
    seen = {l.strip() for l in outside}
    shapes = {_VARIABLE.sub("#", l).strip() for l in outside}
    new_kind: list[int] = []
    same_kind: list[int] = []
    repeats = 0
    for n in sorted(set(picked)):
        key = lines[n].strip()
        if key in seen:
            repeats += 1
            continue
        seen.add(key)
        shape = _VARIABLE.sub("#", key)
        (same_kind if shape in shapes else new_kind).append(n)
        shapes.add(shape)
    chosen: list[int] = []
    used = 0
    more = 0
    for n in new_kind + same_kind:
        size = len(f"{n + 1}: {lines[n]}") + 1
        if used + size <= mid_budget:
            chosen.append(n)
            used += size
        else:
            more += 1
    kept = [f"{n + 1}: {lines[n]}" for n in sorted(chosen)]
    hidden = (tail_start - head_end) - len(kept)
    note = f"  … lines {head_end + 1}-{tail_start} cut: {hidden} hidden"
    if kept:
        note += ", error/warning lines kept (numbered)"
    if repeats:
        note += f", {repeats} repeats of lines shown"
    if more:
        note += f", {more} more in original"
    return lines[:head_end] + [note] + kept + lines[tail_start:], hidden


def shorten(text: str, *, max_chars: int, max_line: int, is_test: bool = False, structural: bool = True) -> Result | None:
    """Shortened text and the steps that applied, or None when nothing changed.

    `structural=False` limits the work to cleaning and capping overlong lines, for outputs where
    every line is a result the model asked for (search hits).
    """
    steps: list[str] = []
    cleaned, changed = _clean(text)
    if changed:
        steps.append("control codes")
    lines = cleaned.split("\n")
    lines, capped = _cap_lines(lines, max_line)
    if capped:
        steps.append(f"{capped} overlong lines")
    if structural:
        if is_test or sum(1 for l in lines if _PASSED.search(l)) >= 10:
            lines, hidden = _fold_passed(lines)
            if hidden:
                steps.append(f"{hidden} passed tests")
        lines, grouped = diagnostics.group(lines)
        if grouped:
            steps.append(f"{grouped} repeated messages grouped")
        lines, folded = _fold_similar(lines)
        if folded:
            steps.append(f"{folded} similar lines")
        lines, hidden = _elide_middle(lines, max_chars)
        if hidden:
            steps.append(f"{hidden} lines from the middle")
    if not steps:
        return None
    return Result("\n".join(lines), steps)


def _looks_structured(text: str) -> bool:
    """JSON (also one document per line) or XML. Log lines that merely start with `[` are not data."""
    stripped = text.lstrip()
    if stripped[:1] in ("{", "["):
        for candidate in (stripped, stripped.split("\n", 1)[0]):
            try:
                json.loads(candidate)
                return True
            except ValueError:
                continue
        return False
    return bool(re.match(r"<\?xml\b|<[A-Za-z][\w:.\-]*[\s>/]", stripped))


_MAX_PERSISTED = 20 * 1024 * 1024


def _read_persisted(response: dict[str, Any]) -> str | None:
    path = response.get("persistedOutputPath")
    if not isinstance(path, str) or not path:
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read(_MAX_PERSISTED + 1)
    except OSError:
        return None
    if len(data) > _MAX_PERSISTED:
        return None
    return data.decode("utf-8", "replace")


def _summarize_diff(text: str) -> str | None:
    if not diff_reader.looks_like_diff(text):
        return None
    return diff_reader.summarize(text, max_chars=24000, context=1)


def _through_reader(tool: str, response: dict[str, Any], min_chars: int, label: str, summarize, hint: str) -> dict[str, Any] | None:
    """Replace `stdout` with what a reader makes of it, when that is clearly shorter."""
    full = _read_persisted(response)
    text = (full if full is not None else response["stdout"]).replace("\r\n", "\n")
    if len(text) < min_chars:
        return None
    try:
        summary = summarize(text)
    except Exception:               # a reader problem must never cost the model its output
        return None
    if summary is None or len(text) - len(summary) < max(500, len(text) * 0.2):
        return None
    ident = archive.store(text)
    updated = copy.deepcopy(response)
    updated.pop("persistedOutputPath", None)
    updated.pop("persistedOutputSize", None)
    updated["stdout"] = (f"{summary.rstrip()}\n[CodeParsec: {label} summarised. "
                         f"{hint} Original: codeparsec get {ident}]")
    metrics.record("compress", tool=tool, before=len(text), after=len(updated["stdout"]), steps=[label])
    return updated


_LIMIT = re.compile(r"\s*(?:2>&1\s*)?\|\s*(?:tail|head)(?:\s+-n)?\s+-?\d+\s*$|\s*\|\s*Select-Object\s+-(?:Last|First)\s+\d+\s*$", re.I)


def _limit_only(command: str) -> str:
    """A build or test command whose output is only cut to its end or start is still build or test output."""
    stripped = _LIMIT.sub("", command)
    if stripped != command and (_TEST_COMMAND.search(stripped) or _BUILD_COMMAND.search(stripped)) and not _VERBATIM.search(stripped):
        return stripped
    return command


def _footer(before: int, after: int, ident: str, steps: list[str]) -> str:
    return (f"\n[CodeParsec: shortened ({', '.join(steps)}). "
            f"Original: codeparsec get {ident} (--lines A-B | --grep <text>)]")


_ARCHIVE_ID = re.compile(r"Original: codeparsec get ([0-9a-f]{8})")


def signature(tool: str, tool_input: dict[str, Any]) -> str:
    """What makes two calls "the same" for remembering a lost bet."""
    if tool in ("Bash", "PowerShell"):
        return f"{tool}:" + " ".join(str(tool_input.get("command") or "").split())
    return f"{tool}:" + json.dumps(tool_input, sort_keys=True, ensure_ascii=False)


def archive_id(updated: dict[str, Any]) -> str | None:
    for value in updated.values():
        if isinstance(value, str):
            m = _ARCHIVE_ID.search(value[-400:])
            if m:
                return m.group(1)
    return None


def process(cfg: Config, tool: str, tool_input: dict[str, Any], response: Any) -> dict[str, Any] | None:
    """Replacement for a tool response in the response's own shape, or None to leave it as it is."""
    if not cfg.enabled("token_saving") or not isinstance(response, dict):
        return None
    min_chars = cfg.get("token_saving", "min_chars")
    max_chars = cfg.get("token_saving", "max_chars")
    max_line = cfg.get("token_saving", "max_line")

    persisted = False
    if tool in ("Bash", "PowerShell"):
        fields = [f for f in ("stdout", "stderr") if isinstance(response.get(f), str)]
        command = str(tool_input.get("command") or "")
        if cfg.enabled("diff_reader") and _GIT_DIFF.search(command) and isinstance(response.get("stdout"), str):
            return _through_reader(tool, response, min_chars, "Diff", _summarize_diff,
                                   "One file: codeparsec diff ... --file <path>.")
        if _VERBATIM.search(_limit_only(command)):
            return None
        # Above roughly 30,000 characters Claude Code stores the output in a file and shows the model
        # only the first two kilobytes. The complete text lets us keep the errors from further down.
        full = _read_persisted(response)
        if full is not None and "stdout" in fields:
            response = {**response, "stdout": full}
            persisted = True
        structural = True
        is_test = bool(_TEST_COMMAND.search(command))
    elif tool == "Grep":
        if response.get("mode") != "content" or not isinstance(response.get("content"), str):
            return None
        fields = ["content"]
        structural = False                      # every line is a hit; only overlong lines are capped
        is_test = False
    else:
        return None

    # Count and archive with plain line ends, so the numbers in the note match what `get` returns.
    response = {**response, **{f: response[f].replace("\r\n", "\n") for f in fields}}
    total_before = sum(len(response[f]) for f in fields)
    if total_before < min_chars:
        return None
    updated = copy.deepcopy(response)
    if persisted:
        # Without these fields Claude Code shows our text instead of its own preview of the file.
        updated.pop("persistedOutputPath", None)
        updated.pop("persistedOutputSize", None)
    steps_all: list[str] = []
    for f in fields:
        text = response[f]
        if len(text) < min_chars // 2:
            continue
        if structural and _looks_structured(text):
            # Data, not prose: show its structure, when the data reader is on. Never cut it like text.
            summary = None
            if cfg.enabled("data_reader"):
                try:
                    summary = data_detect.summarize_text(text, max_chars)
                except Exception:
                    summary = None
            if summary is not None and len(summary) < len(text):
                updated[f] = summary
                steps_all.append("data as structure")
            continue
        grouped_hits = False
        if tool == "Grep" or (f == "stdout" and _SEARCH_COMMAND.search(str(tool_input.get("command") or ""))):
            grouped = grepgroup.group(text)
            if grouped is not None:
                text = grouped
                grouped_hits = True
                updated[f] = grouped
                if "hits grouped by file" not in steps_all:
                    steps_all.append("hits grouped by file")
        result = shorten(text, max_chars=max_chars, max_line=max_line, is_test=is_test, structural=structural and not grouped_hits)
        if result is None:
            continue
        updated[f] = result.text
        steps_all.extend(s for s in result.steps if s not in steps_all)
    total_after = sum(len(updated[f]) for f in fields)
    saved = total_before - total_after
    # Not worth an archive entry and a footer when little is gained.
    if not steps_all or saved < 500 or saved < total_before * 0.2:
        return None
    filled = [f for f in fields if response[f]]
    original = "\n".join(f"--- {f} ---\n{response[f]}" if len(filled) > 1 else response[f] for f in filled)
    ident = archive.store(original)
    footer = _footer(total_before, total_after, ident, steps_all)
    updated[fields[0]] = updated[fields[0]].rstrip("\n") + "\n" + footer.lstrip("\n")
    metrics.record("compress", tool=tool, before=total_before, after=sum(len(updated[f]) for f in fields), steps=steps_all)
    return updated
