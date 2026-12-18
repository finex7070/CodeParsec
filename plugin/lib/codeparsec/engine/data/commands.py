"""`codeparsec data`: structure of JSON, YAML, XML and CSV files instead of their content. Several targets in one call."""
from __future__ import annotations

import glob
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import metrics
from ...core import redaction
from . import compose, detect, dotnet, loaders, structure, table, textio, unity
from .model import DataError, View
from .unity_yaml import is_unity_yaml

USAGE = """codeparsec data <file> [<file> ...] [options]
    Shows structured files as structure instead of content: JSON (also with comments), YAML, XML, CSV and TSV.
    Recognized profiles: Unity (.unity, .prefab, .asset), Docker Compose, .NET (.csproj, .props, .targets, .slnx).

  View
    (no option)          keys, value types and nesting; long lists as a pattern with count and
                         the first entries: [×240] {id: int, name: str, tags?: [str]}  (? = missing in some)
                         long strings and Base64 blocks as kind, length and start
    --depth <N>          depth of the view (default 4, Unity 3); if not given it drops until the budget fits
    --no-fold            do not merge lists and objects of the same shape
    --raw-profile        no profile: the general view (Unity: documents as "<Type> &<fileID>")
    --format <name>      set json, yaml, xml, csv, tsv or unity instead of detecting it
  Targeted (--path and --find can be repeated)
    --path <path>        this subtree in full. Form: a.b[3].c | a["x.y"] | list[*].name | list[-1]
                         XML: element names, attributes as @name, text as #text, namespaces as prefix:name;
                           repeated elements are lists: Project.ItemGroup[1].PackageReference[0].@Include
                           (the order of differently named siblings is lost)
                         Unity: GameObject/Child/Grandchild, Name[1] for equal names; assets: m_Name or fileID
    --doc <N>            YAML with several documents: only document N (from 1)
    --find <text>        keys and values containing the text (case-insensitive), with their path
                         Unity: objects with this component, script or GUID (also shortened)
    --keys-only / --values-only     search only keys / only values
  CSV and TSV (read as a stream: columns, types, row count, per column empty and distinct values, min/max)
    --where <column><op><value>     filter rows with = != ~ (contains) < > <= >=; repeated = all must match
    --columns a,b        only these columns (name or number)       --rows <N>     show this many rows
    --delimiter <c>      set the delimiter (also: tab)             --no-header    the first row is data
  Output
    --budget <tokens>    for the whole call (default 6000)      --from <line>  continue output from this line

Unity without index: references within the file show as names, references to other files as shortened GUID
("Material 3f2a9c1b"), scripts without a class name in the file as "Script 3f2a9c1b". Nested prefabs
show as an instance with their overrides and are not opened or searched.
Values that look like secrets are redacted in every view. Not read: classic .sln,
binary files and, except CSV/TSV, files over 256 MB.
Put several files in one call."""

DEFAULT_BUDGET = 6000           # tokens for the whole call, estimated as characters / 4
MIN_TARGET_CHARS = 1200         # every target gets at least this much
GENERIC_DEPTHS = (structure.DEFAULT_DEPTH, 3, 2)

_VALUE_FLAGS = {"--path", "--find", "--depth", "--doc", "--format", "--where", "--columns", "--rows", "--delimiter",
                "--budget", "--from"}
_BOOL_FLAGS = {"--keys-only", "--values-only", "--no-fold", "--raw-profile", "--no-header"}
_REPEATABLE = {"--path", "--find", "--where"}
_NOT_CARRIED = {"--from", "--depth"}        # the continuation hint sets these itself
_TABLE_ONLY = ("--where", "--columns", "--rows", "--delimiter", "--no-header")
_KIND_NAMES = {"json": "JSON", "yaml": "YAML", "xml": "XML"}


@dataclass
class Options:
    format: str | None = None
    raw_profile: bool = False
    depth: int | None = None
    doc: int | None = None
    paths: list[str] = field(default_factory=list)
    finds: list[str] = field(default_factory=list)
    keys: bool = True
    values: bool = True
    fold: bool = True
    where: list[str] = field(default_factory=list)
    columns: list[str] | None = None
    rows: int | None = None
    delimiter: str | None = None
    header: bool = True
    from_line: int = 1
    table_flags: list[str] = field(default_factory=list)       # CSV-only flags that were given


@dataclass
class Target:
    label: str                  # as the user wrote it, for headers and hints
    path: Path | None
    error: str | None = None


@dataclass
class Outcome:
    block: str
    raw_chars: int = 0
    profile: str = ""
    failed: bool = False


def _split(args: list[str]) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Targets, flags with their values, and the flags to repeat in a continuation hint."""
    targets: list[str] = []
    flags: dict[str, list[str]] = {}
    carried: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _VALUE_FLAGS:
            if i + 1 >= len(args):
                raise ValueError(f"Missing value after {arg}.")
            if arg in flags and arg not in _REPEATABLE:
                raise ValueError(f"{arg} given more than once.")
            flags.setdefault(arg, []).append(args[i + 1])
            if arg not in _NOT_CARRIED:
                carried += [arg, _quote(args[i + 1])]
            i += 2
        elif arg in _BOOL_FLAGS:
            flags[arg] = []
            carried.append(arg)
            i += 1
        elif arg.startswith("--"):
            raise ValueError(f"Unknown option {arg}.\n\n{USAGE}")
        else:
            targets.append(arg)
            i += 1
    return targets, flags, carried


def _quote(value: str) -> str:
    return value if re.fullmatch(r"[\w.,:/\\@%+=~-]+", value) else '"' + value.replace('"', '\\"') + '"'


def _number(flags: dict, name: str, default: int | None, minimum: int) -> int | None:
    if name not in flags:
        return default
    try:
        value = int(flags[name][0])
    except ValueError:
        raise ValueError(f"{name} needs a number.") from None
    if value < minimum:
        raise ValueError(f"{name} needs a number of at least {minimum}.")
    return value


def _options(flags: dict[str, list[str]]) -> Options:
    fmt = flags["--format"][0].lower() if "--format" in flags else None
    if fmt is not None and fmt not in detect.FORMAT_NAMES:
        raise ValueError(f"Unknown format {fmt}. Known: {', '.join(detect.FORMAT_NAMES)}.")
    if "--keys-only" in flags and "--values-only" in flags:
        raise ValueError("--keys-only and --values-only exclude each other.")
    delimiter = flags["--delimiter"][0] if "--delimiter" in flags else None
    if delimiter is not None:
        delimiter = {"tab": "\t", "\\t": "\t"}.get(delimiter.lower(), delimiter)
        if len(delimiter) != 1:
            raise ValueError("--delimiter needs exactly one character or tab.")
    table.conditions(flags.get("--where", []))                  # reject malformed filters once, not per file
    columns = [name.strip() for name in flags["--columns"][0].split(",") if name.strip()] if "--columns" in flags else None
    return Options(
        format=fmt, raw_profile="--raw-profile" in flags,
        depth=_number(flags, "--depth", None, 1), doc=_number(flags, "--doc", None, 1),
        paths=flags.get("--path", []), finds=flags.get("--find", []),
        keys="--values-only" not in flags, values="--keys-only" not in flags, fold="--no-fold" not in flags,
        where=flags.get("--where", []), columns=columns, rows=_number(flags, "--rows", None, 0),
        delimiter=delimiter, header="--no-header" not in flags,
        from_line=_number(flags, "--from", 1, 1) or 1,
        table_flags=[name for name in _TABLE_ONLY if name in flags])


def _targets(names: list[str], cwd: str) -> list[Target]:
    out: list[Target] = []
    for name in names:
        path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
        if glob.has_magic(name) and not path.exists():          # the Windows shell does not expand patterns itself
            hits = sorted(hit for hit in glob.glob(str(path), recursive=True) if Path(hit).is_file())
            for hit in hits:
                relative = Path(hit).is_relative_to(cwd) and not Path(name).is_absolute()
                out.append(Target(Path(hit).relative_to(cwd).as_posix() if relative else hit, Path(hit)))
            if not hits:
                out.append(Target(name, None, "No file matches this pattern."))
            continue
        out.append(Target(name, path))
    return out


# ---------------------------------------------------------------------------------------------- views

def _queries(docs: list, opts: Options) -> list[str]:
    """--path and --find over the documents. Raises when no query found anything it could show."""
    lines: list[str] = []
    problems = 0
    several = len(docs) > 1
    for text in opts.paths:
        segments = structure.parse_path(text)
        lines.append(f"-- path {text}")
        found = 0
        problem = ""
        for number, doc in docs:
            try:
                results = structure.resolve(doc, segments)
            except DataError as exc:
                problem = problem or str(exc)
                continue
            found += len(results)
            if several:
                lines.append(f"Document {number}:")
            for concrete, value in results:
                block = structure.full(value, 1 if len(results) > 1 else 0)
                if len(results) == 1:
                    lines += block
                elif len(block) == 1:
                    lines.append(f"{concrete}: {block[0].strip()}")
                else:
                    lines += [f"{concrete}:", *block]
        if not found:
            lines.append(problem)
            problems += 1
    for text in opts.finds:
        total = 0
        hits: list[str] = []
        for number, doc in docs:
            count, found_lines = structure.find(doc, text, opts.keys, opts.values)
            total += count
            if count and several:
                hits.append(f"Document {number}:")
            hits += found_lines
        scope = "" if opts.keys and opts.values else " in keys" if opts.keys else " in values"
        lines.append(f"-- find {text}: {total} {'hit' if total == 1 else 'hits'}{scope}")
        lines += hits
    if problems and problems == len(opts.paths) and not opts.finds:
        raise DataError("\n".join(lines))
    return lines


def _generic(loaded: loaders.Loaded, name: str, raw_chars: int, opts: Options, encoding: str = "") -> View:
    kind = _KIND_NAMES.get(loaded.kind, loaded.kind)
    count = len(loaded.docs)
    docs = list(enumerate(loaded.docs, 1))
    if count > 1:
        kind += f", {count} documents"
    if opts.doc is not None:
        if opts.doc > count:
            raise DataError(f"There is no document {opts.doc}; the file has {count} {'document' if count == 1 else 'documents'}.")
        docs = [docs[opts.doc - 1]]
    if encoding and not encoding.startswith("UTF-8"):
        kind += f", {encoding}"
    notes = list(loaded.notes)
    if opts.paths or opts.finds:
        return View(kind, lambda _depth: _queries(docs, opts), raw_chars, loaded.kind, notes=notes)
    if not opts.raw_profile:
        if loaded.root is not None and dotnet.is_solution(loaded.root):
            profile, lines = dotnet.solution(loaded.root)
            return View(f"{kind}, {profile}", lambda _depth: lines, raw_chars, "dotnet")
        if loaded.root is not None and dotnet.is_project(loaded.root):
            profile, lines = dotnet.project(loaded.root)
            return View(f"{kind}, {profile}", lambda _depth: lines, raw_chars, "dotnet")
        if len(docs) == 1 and loaded.root is None and compose.matches(name, docs[0][1]):
            data = docs[0][1]
            return View(f"{kind}, {compose.kind(data)}", lambda _depth: compose.overview(data), raw_chars, "compose", notes=notes)

    def render(depth: int | None) -> list[str]:
        lines: list[str] = []
        cut = False
        for number, doc in docs:
            if count > 1:
                lines.append(f"--- document {number} of {count}")
            rendered = structure.structure(doc, depth or structure.DEFAULT_DEPTH, opts.fold)
            lines += rendered.lines
            cut = cut or rendered.cut
        if not docs:
            lines.append("(empty: no document)")
        if cut:
            lines.append(structure.cut_note(depth or structure.DEFAULT_DEPTH))
        return lines

    return View(kind, render, raw_chars, loaded.kind, (opts.depth,) if opts.depth else GENERIC_DEPTHS, notes)


def _view(path: Path, opts: Options) -> View:
    if path.suffix.lower() == ".sln":
        raise DataError("The classic .sln format is not XML and is not supported. Read .slnx "
                        "or the project files (.csproj) themselves.")
    head = textio.read_head(path)
    if not head:
        raise DataError("The file is empty.")
    fmt = opts.format or detect.format_of(path, head)
    if fmt in ("csv", "tsv"):
        return table.view(path, fmt == "tsv", table.conditions(opts.where), opts.columns, opts.rows, opts.delimiter, opts.header)
    if fmt == "unity":
        if not is_unity_yaml(head):
            what = "Binary Unity asset" if textio.is_binary(head) else "Not Unity YAML (the header lines are missing)"
            raise DataError(f"{what}, {path.stat().st_size} bytes. Not read; only files serialized as text "
                            "are readable (Asset Serialization: Force Text).")
        text = textio.read_bytes(path).decode("utf-8", errors="replace")
        if not opts.raw_profile:
            return unity.view(text, opts.paths, opts.finds, opts.depth, opts.fold)
        raw = unity.UnityFile(text).raw()
        view = _generic(loaders.Loaded("unity", [raw]), path.name, len(text), opts)
        view.kind = f"Unity YAML without profile, {len(raw)} {'document' if len(raw) == 1 else 'documents'}"
        view.profile = "unity"
        return view
    data = textio.read_bytes(path)
    text, encoding = textio.decode(data, loaders.declared_encoding(data) if fmt == "xml" else None)
    loaded = {"json": loaders.load_json, "yaml": loaders.load_yaml, "xml": loaders.load_xml}[fmt](text)
    return _generic(loaded, path.name, len(text), opts, encoding)


def _cut(lines: list[str], limit: int, start: int) -> tuple[list[str], int | None]:
    """The lines from `start` (1-based) that fit into `limit` characters, and the line to continue with."""
    shown: list[str] = []
    size = 0
    longest = max(200, limit // 2)
    for index in range(start - 1, len(lines)):
        line = lines[index]
        if len(line) > longest:
            line = f"{line[:longest]}… (line cut, {len(line)} chars)"
        if shown and size + len(line) + 1 > limit:
            return shown, index + 1
        shown.append(line)
        size += len(line) + 1
    return shown, None


def _process(target: Target, opts: Options, limit: int, carried: list[str]) -> Outcome:
    label = target.label
    if target.path is None:
        return Outcome(f"== {label}\n{target.error}", failed=True)
    path = target.path
    try:
        if path.is_dir():
            return Outcome(f"== {label}\nThis is a folder. Give files one by one or as a pattern, e.g. {label}/*.json", failed=True)
        if not path.exists():
            return Outcome(f"== {label}\nFile not found.", failed=True)
        view = _view(path, opts)
        depth = view.depths[0]
        body: list[str] = []
        for depth in view.depths:
            body = view.render(depth)
            if opts.from_line > 1 or sum(len(line) + 1 for line in body) <= limit:
                break
    except DataError as exc:
        return Outcome(redaction.redact(f"== {label}\n{exc}")[0], failed=True)
    except OSError as exc:
        return Outcome(f"== {label}\nUnreadable: {exc.strerror or exc}", failed=True)
    except RecursionError:
        return Outcome(f"== {label}\nThe file is nested too deeply for this reader.", failed=True)

    lines = [f"== {label} ({view.raw_chars} chars, {view.kind})"]
    if opts.from_line > len(body) and body:
        lines.append(f"(--from {opts.from_line} is past the end; the output has {len(body)} lines)")
    shown, resume = _cut(body, limit, opts.from_line)
    lines += shown
    if not body:
        lines.append("(nothing to show)")
    if resume is not None:
        again = [_quote(label), *carried] + (["--depth", str(depth)] if depth is not None else [])
        lines.append(f"… cut at line {resume} of {len(body)}. Continue: codeparsec data {' '.join(again)} --from {resume}"
                     "  (or narrow with --path, --find, --depth)")
    if depth is not None and depth != view.depths[0]:
        before = f" instead of {view.depths[0]}" if view.depths[0] is not None else ""
        lines.append(f"Depth {depth}{before} so the view fits the budget; more with --depth or --path.")
    lines += view.notes
    if opts.table_flags and view.profile != "csv":
        lines.append(f"Note: {', '.join(opts.table_flags)} {'applies' if len(opts.table_flags) == 1 else 'apply'} only to CSV and TSV.")
    return Outcome(redaction.redact("\n".join(lines))[0], view.raw_chars, view.profile)


def run(args: list[str], cwd: str) -> tuple[int, str]:
    try:
        names, flags, carried = _split(args)
        opts = _options(flags)
        targets = _targets(names, cwd)
        if not targets:
            return 2, USAGE
        budget_chars = (_number(flags, "--budget", DEFAULT_BUDGET, 1) or DEFAULT_BUDGET) * 4
    except ValueError as exc:
        return 2, str(exc)
    per_target = max(MIN_TARGET_CHARS, budget_chars // len(targets))
    outcomes = [_process(target, opts, per_target, carried) for target in targets]
    failed = sum(1 for outcome in outcomes if outcome.failed)
    text = "\n\n".join(outcome.block for outcome in outcomes)
    profiles = ",".join(sorted({outcome.profile for outcome in outcomes if outcome.profile}))
    metrics.record("data", files=len(targets), failed=failed, raw_chars=sum(o.raw_chars for o in outcomes),
                   out_chars=len(text), profile=profiles)
    return (1 if failed == len(targets) else 0), text
