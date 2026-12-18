"""Log formats as data.

A format is a small declarative definition; the engine contains no code per format. The built-in
definitions below use exactly the schema that users write as TOML files in
`<data home>/logformats/*.toml` (global) and `<project root>/.codeparsec/logformats/*.toml`
(project; wins over global, both win over built-in definitions of the same name):

    name = "myapp"                  # default: the file name without ".toml"
    kind = "lines"                  # "lines" (default) or "json" (one JSON object per line)
    detect = ['^\\d{4}-.* \\[\\w+\\] ']   # regexes; the share of the first lines matching one of them
    detect_share = 0.5              #   must reach this value for automatic detection
    detect_any = ['^MyApp v\\d']    # regexes; a single matching line is enough
    names = ["*myapp*.log"]         # globs on the lower-cased path; only break ties
    prefix = '^\\S+ +\\| '          # optional wrapper removed from every line before parsing
    start = ['^(?P<time>\\S+ \\S+) \\[(?P<level>\\w+)\\] (?P<tag>\\w+): (?P<message>.*)$']
                                    # a line matching one of these begins an entry; the named groups
                                    # time, level, tag, status and message are all optional
    continuation = "until-start"    # what happens to lines that do not begin an entry:
                                    #   "until-start"  they belong to the entry before (default with start);
                                    #                  after a start line without timestamp only as "indent"
                                    #   "indent"       only indented lines and stack frames do
                                    #   "blocks"       message lines, then stack frames, closed by a blank
                                    #                  line or the trailer (logs without a line prefix)
                                    #   "none"         every line is an entry
    continue = ['^\\[[^\\]]+\\] PHP Stack trace:']   # lines that always belong to the entry before
    trailer = '^\\(Filename: .*\\)$'                 # "blocks": this line closes the entry
    merge_frames = false            # stack lines that carry the full line prefix (logcat) are merged
                                    # into the entry before when tag and level are the same

    [levels]                        # text of the level group -> debug | info | warning | error | fatal
    WARN = "warning"                # compared without case and punctuation; common words such as
                                    # ERROR, WARNING, INFO, DEBUG, FATAL are known without a table

    [[level_rules]]                 # evidence for entries without a level group, first hit wins
    where = "message"               # "message" (first line), "stack" (frames), "text" (all lines),
    pattern = '^Assertion failed'   #   "status" or "tag" (the captured group)
    level = "error"
    needs_stack = false             # true: only when a stack trace follows

    [json]                          # kind = "json": keys to look at, in this order ("a.b" = nested)
    time = ["time", "ts"]
    level = ["level"]
    message = ["message", "msg"]
    tag = ["logger"]
    stack = ["stack"]

An entry whose level is neither captured nor shown by a rule has the level "unknown"; the reader
never guesses.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core import paths, tomlio
from ...core.project import MARKER_DIR

LEVELS = ("debug", "info", "warning", "error", "fatal")
UNKNOWN = "unknown"
RANK = {name: i for i, name in enumerate(LEVELS)}

CONTINUATIONS = ("until-start", "indent", "blocks", "none")
RULE_PLACES = ("message", "stack", "text", "status", "tag")
JSON_FIELDS = ("time", "level", "message", "tag", "stack")
USER_DIR = "logformats"
GENERIC = "generic"

_NORM = re.compile(r"[^a-z0-9]")

# Level words that mean the same in every log. Single letters and numbers are not in here: they
# are ambiguous (30 is "info" for one library and "warning" for another).
COMMON_LEVELS = {
    "trace": "debug", "verbose": "debug", "debug": "debug", "dbg": "debug", "fine": "debug",
    "finer": "debug", "finest": "debug",
    "info": "info", "information": "info", "notice": "info",
    "warn": "warning", "warning": "warning",
    "error": "error", "err": "error", "severe": "error",
    "fatal": "fatal", "critical": "fatal", "crit": "fatal", "emerg": "fatal", "emergency": "fatal",
    "alert": "fatal", "panic": "fatal",
}

_JSON_DEFAULT: dict[str, list[str]] = {
    "time": ["time", "timestamp", "@timestamp", "ts", "datetime", "date", "asctime", "t"],
    "level": ["level", "severity", "lvl", "levelname", "loglevel", "log.level"],
    "message": ["message", "msg", "event", "text", "log"],
    "tag": ["logger", "name", "module", "component", "tag"],
    "stack": ["stack", "stack_trace", "stacktrace", "exc_info", "traceback", "exception", "err.stack", "error.stack"],
}


class FormatError(ValueError):
    """A format definition that cannot be used. The message goes to the user."""


def norm_level(raw: str) -> str:
    return _NORM.sub("", raw.lower())


@dataclass(frozen=True)
class LevelRule:
    where: str
    pattern: re.Pattern[str]
    level: str
    needs_stack: bool


@dataclass(frozen=True)
class Format:
    name: str
    source: str                                 # "eingebaut" or the path of the TOML file
    kind: str
    detect: tuple[re.Pattern[str], ...]
    detect_any: tuple[re.Pattern[str], ...]
    detect_share: float
    names: tuple[str, ...]
    prefix: re.Pattern[str] | None
    start: tuple[re.Pattern[str], ...]
    continuation: str
    cont: tuple[re.Pattern[str], ...]
    trailer: re.Pattern[str] | None
    merge_frames: bool
    levels: dict[str, str]
    level_rules: tuple[LevelRule, ...]
    json_keys: dict[str, tuple[str, ...]]

    def name_matches(self, path: str) -> bool:
        low = path.replace("\\", "/").lower()
        return any(fnmatch.fnmatchcase(low, glob.lower()) for glob in self.names)

    def level_for(self, raw: str) -> str | None:
        key = norm_level(raw)
        return self.levels.get(key) or COMMON_LEVELS.get(key)


def _regex(value: Any, key: str) -> re.Pattern[str]:
    if not isinstance(value, str):
        raise FormatError(f"{key}: pattern must be a string")
    try:
        return re.compile(value)
    except re.error as exc:
        raise FormatError(f"{key}: invalid regex ({exc})")


def _regexes(data: dict, key: str) -> tuple[re.Pattern[str], ...]:
    value = data.get(key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise FormatError(f"{key}: list of patterns expected")
    return tuple(_regex(v, key) for v in value)


def _level(value: Any, key: str) -> str:
    if value not in LEVELS:
        raise FormatError(f"{key}: level must be one of {', '.join(LEVELS)}, not {value!r}")
    return value


def _strings(data: dict, key: str, default: list[str]) -> tuple[str, ...]:
    value = data.get(key, default)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise FormatError(f"{key}: list of strings expected")
    return tuple(value)


def from_dict(data: dict[str, Any], default_name: str, source: str) -> Format:
    """Compile one definition. Raises `FormatError` when it cannot be used."""
    name = data.get("name", default_name)
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]+", name):
        raise FormatError("name: only letters, digits, dot, hyphen and underscore")
    kind = data.get("kind", "lines")
    if kind not in ("lines", "json"):
        raise FormatError('kind: "lines" or "json"')
    start = _regexes(data, "start")
    continuation = data.get("continuation", "until-start" if start else "none")
    if continuation not in CONTINUATIONS:
        raise FormatError(f"continuation: one of {', '.join(CONTINUATIONS)}")
    if continuation == "until-start" and not start and kind == "lines":
        raise FormatError('continuation = "until-start" needs at least one pattern in start')
    levels_in = data.get("levels", {})
    if not isinstance(levels_in, dict):
        raise FormatError("levels: table expected")
    levels = {norm_level(str(k)): _level(v, f"levels.{k}") for k, v in levels_in.items()}
    rules_in = data.get("level_rules", [])
    if not isinstance(rules_in, list) or not all(isinstance(r, dict) for r in rules_in):
        raise FormatError("level_rules: list of tables expected")
    rules = []
    for rule in rules_in:
        where = rule.get("where", "message")
        if where not in RULE_PLACES:
            raise FormatError(f"level_rules.where: one of {', '.join(RULE_PLACES)}")
        rules.append(LevelRule(where, _regex(rule.get("pattern"), "level_rules.pattern"),
                               _level(rule.get("level"), "level_rules.level"), bool(rule.get("needs_stack", False))))
    json_in = data.get("json", {})
    if not isinstance(json_in, dict):
        raise FormatError("json: table expected")
    json_keys = {fld: _strings(json_in, fld, _JSON_DEFAULT[fld]) for fld in JSON_FIELDS}
    share = data.get("detect_share", 0.5)
    if not isinstance(share, (int, float)) or isinstance(share, bool) or not 0 < share <= 1:
        raise FormatError("detect_share: number above 0 and at most 1")
    return Format(
        name=name, source=source, kind=kind,
        detect=_regexes(data, "detect"), detect_any=_regexes(data, "detect_any"), detect_share=float(share),
        names=_strings(data, "names", []),
        prefix=_regex(data["prefix"], "prefix") if "prefix" in data else None,
        start=start, continuation=continuation, cont=_regexes(data, "continue"),
        trailer=_regex(data["trailer"], "trailer") if "trailer" in data else None,
        merge_frames=bool(data.get("merge_frames", False)),
        levels=levels, level_rules=tuple(rules), json_keys=json_keys)


# ---------------------------------------------------------------- built-in definitions

_ISO = r"\d{4}[-/]\d\d[-/]\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?"
_TS = (r"(?:" + _ISO + r"|\d\d:\d\d:\d\d(?:[.,]\d+)?|[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d"
       r"|\d\d[-/.]\d\d[-/.]\d{4} \d\d:\d\d:\d\d(?:[.,]\d+)?|\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d(?: [+-]\d{4})?)")
_WORDS = "|".join(sorted(COMMON_LEVELS, key=len, reverse=True))
# A level word counts only where it is clearly a label: in brackets, before a colon, as level=...,
# or written in capitals. "no error found" must not become an error.
_LV = rf"(?:\[(?i:{_WORDS})\]|<(?i:{_WORDS})>|(?i:{_WORDS}):|(?i:level=(?:{_WORDS}))\b|(?:{_WORDS.upper()})\b)"
_PY_LEVELS = "DEBUG|INFO|WARNING|ERROR|CRITICAL"
_LOGCAT_TIME = r"(?:\d{4}-)?\d\d-\d\d \d\d:\d\d:\d\d\.\d+"
_ACCESS = (r'^(?P<client>\S+) \S+ \S+ \[(?P<time>\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4})\] '
           r'(?P<message>"(?P<request>[^"]*)" (?P<status>\d{3})) (?:\d+|-)')
_ACCESS_RULES = [
    {"where": "status", "pattern": r"^5", "level": "error"},
    {"where": "status", "pattern": r"^4", "level": "warning"},
    {"where": "status", "pattern": r"^[123]", "level": "info"},
]

BUILTIN: list[dict[str, Any]] = [
    {
        # Unity Editor and Player. No level and no timestamp in the line: the level comes only from
        # the logging call in the stack trace, an exception line with a stack, or a compiler message.
        "name": "unity",
        "names": ["*/editor.log", "*/editor-prev.log", "*/player.log", "*/player-prev.log"],
        "detect_any": [
            r"^Mono path\[0\] = ", r"^Initialize engine version: ", r"^\(Filename: .* Line: -?\d+\)$",
            r"^UnityEngine\.Debug:Log", r"^UnityEngine\.StackTraceUtility:", r"^\[Licensing::",
            r"^Built from '.*' branch; Version is", r"^LICENSE SYSTEM \[", r"^GfxDevice: creating device client",
            r"^Loading player data from ", r"^\[UnityMemory\] ", r"^\[Subsystems\] ",
            r"^Unloading \d+ unused Assets", r"^Begin MonoManager ReloadAssembly",
        ],
        "continuation": "blocks",
        "trailer": r"^(?:\(Filename: .*\)|\[.* line -?\d+\])\s*$",
        "level_rules": [
            {"where": "stack", "pattern": r"UnityEngine\.Debug:(?:LogException|LogError|LogAssertion|Assert)", "level": "error"},
            {"where": "stack", "pattern": r"UnityEngine\.Debug:LogWarning", "level": "warning"},
            {"where": "stack", "pattern": r"UnityEngine\.Debug:Log(?:Format)?\s?\(", "level": "info"},
            {"where": "message", "pattern": r"^Assertion failed", "level": "error"},
            {"where": "message", "pattern": r"^(?:[\w.`]+\.)?\w*Exception\b[^:]{0,40}:|^(?:[\w.`]+\.)?\w*Exception$",
             "level": "error", "needs_stack": True},
            {"where": "message", "pattern": r"\(\d+,\d+\): error [A-Z]{2,4}\d+:", "level": "error"},
            {"where": "message", "pattern": r"\(\d+,\d+\): warning [A-Z]{2,4}\d+:", "level": "warning"},
            {"where": "message", "pattern": r"^Crash!!!|^Caught fatal signal|^Received signal SIG", "level": "fatal"},
        ],
    },
    {
        "name": "php",
        "detect": [r"^\[\d\d-[A-Z][a-z]{2}-\d{4} \d\d:\d\d:\d\d[^\]]*\] "],
        "start": [r"^\[(?P<time>\d\d-[A-Z][a-z]{2}-\d{4} \d\d:\d\d:\d\d)[^\]]*\] "
                  r"(?:PHP (?P<level>[A-Z][A-Za-z ]{3,30}?):\s+)?(?P<message>.*)$"],
        "continue": [r"^\[[^\]]+\] PHP Stack trace:", r"^\[[^\]]+\] PHP\s+\d+\. "],
        "levels": {
            "Fatal error": "fatal", "Parse error": "fatal", "Compile error": "fatal", "Core error": "fatal",
            "Recoverable fatal error": "error", "Catchable fatal error": "error", "User error": "error",
            "Warning": "warning", "Core warning": "warning", "Compile warning": "warning", "User warning": "warning",
            "Notice": "info", "User notice": "info", "Deprecated": "info", "User deprecated": "info",
            "Strict Standards": "info",
        },
    },
    {
        # Apache and nginx write the same "combined" access line; only the path tells them apart.
        "name": "apache-access",
        "names": ["*apache*", "*httpd*"],
        "detect": [_ACCESS],
        "start": [_ACCESS],
        "continuation": "none",
        "level_rules": _ACCESS_RULES,
    },
    {
        "name": "nginx-access",
        "names": ["*nginx*"],
        "detect": [_ACCESS],
        "start": [_ACCESS],
        "continuation": "none",
        "level_rules": _ACCESS_RULES,
    },
    {
        "name": "apache-error",
        "names": ["*apache*", "*httpd*"],
        "detect": [r"^\[[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d(?:\.\d+)? \d{4}\] \[[\w-]*:?\w+\] "],
        "start": [r"^\[(?P<time>[A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d(?:\.\d+)? \d{4})\] "
                  r"\[(?:(?P<tag>[\w-]*):)?(?P<level>\w+)\] (?:\[pid [^\]]*\] )?(?P<message>.*)$"],
        "levels": {f"trace{i}": "debug" for i in range(1, 9)},
    },
    {
        "name": "nginx-error",
        "names": ["*nginx*"],
        "detect": [r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \[\w+\] \d+#\d+: "],
        "start": [r"^(?P<time>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \[(?P<level>\w+)\] \d+#\d+: (?:\*\d+ )?(?P<message>.*)$"],
    },
    {
        # Android logcat: threadtime (default), time and brief. A Java stack trace repeats the prefix
        # on every line; merge_frames puts it back together.
        "name": "logcat",
        "names": ["*logcat*"],
        "detect": [rf"^{_LOGCAT_TIME}\s+\d+\s+\d+\s+[VDIWEFA]\s", rf"^(?:{_LOGCAT_TIME}\s+)?[VDIWEFA]/[^(]*\(\s*\d+\): ",
                   r"^--------- beginning of \w+"],
        "start": [
            rf"^(?P<time>{_LOGCAT_TIME})\s+(?P<pid>\d+)\s+(?P<tid>\d+)\s+(?P<level>[VDIWEFA])\s+(?P<tag>[^:]*?)\s*: ?(?P<message>.*)$",
            rf"^(?:(?P<time>{_LOGCAT_TIME})\s+)?(?P<level>[VDIWEFA])/(?P<tag>[^(]*?)\s*\(\s*(?P<pid>\d+)\): ?(?P<message>.*)$",
        ],
        "merge_frames": True,
        "levels": {"V": "debug", "D": "debug", "I": "info", "W": "warning", "E": "error", "F": "fatal", "A": "fatal"},
    },
    {
        # Python `logging`: the usual formatter layouts and the bare default "LEVEL:logger:message".
        "name": "python",
        "detect": [rf"^\[?\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d,\d{{3}}\b.{{0,80}}?\b(?:{_PY_LEVELS})\b",
                   rf"^(?:{_PY_LEVELS}):[\w.]*:"],
        "start": [
            rf"^\[?(?P<time>\d{{4}}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[,.]\d+)?)\]?[ \t]+(?:[-|][ \t]+)?"
            rf"(?:(?P<tag>[\w.]+)[ \t]+[-|:][ \t]+)?(?P<level>{_PY_LEVELS})\b[ \t]*(?:[-|:][ \t]*)?(?P<message>.*)$",
            rf"^(?P<level>{_PY_LEVELS}):(?P<tag>[\w.]*):(?P<message>.*)$",
        ],
    },
    {"name": "jsonl", "kind": "json", "names": ["*.jsonl", "*.ndjson"]},
    {
        # Fallback for everything else; never chosen by detection patterns, always usable.
        "name": GENERIC,
        "start": [
            rf"^[\[(]?(?P<time>{_TS})[\])]?[ \t:|-]*(?:(?:[\w.\-/#]+|\[[^\]]{{0,40}}\]|\([^)]{{0,40}}\))[ \t:|-]+){{0,3}}?"
            rf"(?P<level>{_LV})[ \t:|\]-]*(?P<message>.*)$",
            rf"^[\[(]?(?P<time>{_TS})[\])]?[ \t:|-]*(?P<message>.*)$",
            rf"^(?P<level>{_LV})[ \t:|-]*(?P<message>.*)$",
        ],
    },
]


def builtin() -> list[Format]:
    return [from_dict(d, d["name"], "eingebaut") for d in BUILTIN]


def user_dirs(cwd: str | Path) -> list[Path]:
    """Folders with user definitions: global first, then the project (found by walking up from `cwd`)."""
    dirs = [paths.data_home() / USER_DIR]
    here = Path(cwd).resolve()
    for folder in (here, *here.parents):
        candidate = folder / MARKER_DIR / USER_DIR
        if (folder / MARKER_DIR).is_dir():
            if candidate.resolve() != dirs[0].resolve():
                dirs.append(candidate)
            break
    return dirs


def load(dirs: list[Path]) -> tuple[list[Format], list[str]]:
    """All formats in detection order (user definitions first, `generic` last) and warnings
    for definitions that were skipped. Later folders win over earlier ones and over built-ins."""
    by_name: dict[str, Format] = {f.name: f for f in builtin()}
    user: list[str] = []
    warnings: list[str] = []
    for folder in dirs:
        try:
            files = sorted(Path(folder).glob("*.toml"))
        except OSError:
            continue
        for file in files:
            data = tomlio.load(file)
            if not data:
                warnings.append(f"Format definition {file} skipped: empty or not valid TOML")
                continue
            try:
                fmt = from_dict(data, file.stem, str(file))
            except FormatError as exc:
                warnings.append(f"Format definition {file} skipped: {exc}")
                continue
            by_name[fmt.name] = fmt
            if fmt.name in user:
                user.remove(fmt.name)
            user.append(fmt.name)
    order = [n for n in user if n != GENERIC] + [n for n in by_name if n not in user and n != GENERIC] + [GENERIC]
    return [by_name[n] for n in order], warnings
