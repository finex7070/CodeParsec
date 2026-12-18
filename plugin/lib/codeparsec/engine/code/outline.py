"""Outline of a code file and reading single symbols.

Works on the file alone: no project load, no index. Languages are picked by file extension.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .model import Entry, strip_ws, text_of

# extension -> (collector module name, grammar module, grammar function)
_LANGUAGES = {
    ".cs": ("csharp", "tree_sitter_c_sharp", "language"),
    ".py": ("python_lang", "tree_sitter_python", "language"),
    ".pyi": ("python_lang", "tree_sitter_python", "language"),
    ".php": ("php", "tree_sitter_php", "language_php"),
    ".java": ("java", "tree_sitter_java", "language"),
    ".go": ("golang", "tree_sitter_go", "language"),
    ".ts": ("typescript", "tree_sitter_typescript", "language_typescript"),
    ".mts": ("typescript", "tree_sitter_typescript", "language_typescript"),
    ".cts": ("typescript", "tree_sitter_typescript", "language_typescript"),
    ".tsx": ("typescript", "tree_sitter_typescript", "language_tsx"),
    ".js": ("typescript", "tree_sitter_typescript", "language_tsx"),      # the TSX grammar reads plain JavaScript and JSX as well
    ".jsx": ("typescript", "tree_sitter_typescript", "language_tsx"),
    ".mjs": ("typescript", "tree_sitter_typescript", "language_tsx"),
    ".cjs": ("typescript", "tree_sitter_typescript", "language_tsx"),
    ".cpp": ("cpp", "tree_sitter_cpp", "language"),
    ".cc": ("cpp", "tree_sitter_cpp", "language"),
    ".cxx": ("cpp", "tree_sitter_cpp", "language"),
    ".c": ("cpp", "tree_sitter_cpp", "language"),
    ".h": ("cpp", "tree_sitter_cpp", "language"),
    ".hpp": ("cpp", "tree_sitter_cpp", "language"),
    ".hh": ("cpp", "tree_sitter_cpp", "language"),
    ".hxx": ("cpp", "tree_sitter_cpp", "language"),
}
# extension -> collector module that reads the text itself (no grammar)
_TEXT_LANGUAGES = {".md": "markdown", ".markdown": "markdown", ".mdx": "markdown"}
_parsers: dict[str, tuple[object, ModuleType]] = {}
_lock = threading.Lock()


class Unsupported(Exception):
    """No collector for this file type, or the grammar is not installed."""


def supported(path: str | Path) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in _LANGUAGES or suffix in _TEXT_LANGUAGES


def supported_extensions() -> tuple[str, ...]:
    return tuple(_LANGUAGES) + tuple(_TEXT_LANGUAGES)


def _parser_for(suffix: str):
    """Parser and collector for a file type. Parsers are created once and reused."""
    spec = _LANGUAGES.get(suffix)
    if spec is None:
        raise Unsupported(f"No outline for files with extension \"{suffix or '(none)'}\". "
                          f"Supported: {', '.join(supported_extensions())}.")
    with _lock:
        if suffix not in _parsers:
            import importlib
            try:
                from tree_sitter import Language, Parser
                grammar = importlib.import_module(spec[1])
            except ImportError as exc:
                raise Unsupported(f"The grammar for \"{suffix}\" is not installed ({exc.name}).") from exc
            collector = importlib.import_module(f"{__package__}.{spec[0]}")
            _parsers[suffix] = (Parser(Language(getattr(grammar, spec[2])())), collector)
        return _parsers[suffix]


@dataclass
class Parsed:
    data: bytes
    entries: list[Entry]
    collector: ModuleType
    has_error: bool
    lines: int


def parse(path: str | Path) -> Parsed:
    path = Path(path)
    text_lang = _TEXT_LANGUAGES.get(path.suffix.lower())
    if text_lang:
        import importlib
        collector = importlib.import_module(f"{__package__}.{text_lang}")
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            data = b"   " + data[3:]
        return Parsed(data, collector.collect_text(data), collector, False, data.count(b"\n") + 1)
    parser, collector = _parser_for(path.suffix.lower())
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = b"   " + data[3:]            # hide the BOM from the parser, keep byte offsets
    with _lock:                             # a parser object is not safe for concurrent use
        tree = parser.parse(data)
    return Parsed(data, collector.collect(tree.root_node, data), collector, tree.root_node.has_error, data.count(b"\n") + 1)


# ---------------------------------------------------------------------------
# outline
# ---------------------------------------------------------------------------

@dataclass
class OutlineOptions:
    public_only: bool = False
    types_only: bool = False
    match: str | None = None
    from_line: int = 1
    max_chars: int = 20000


def _wanted(entry: Entry, opts: OutlineOptions) -> bool:
    if entry.is_type:
        return True                         # types stay as context for their members
    if opts.types_only:
        return False
    if opts.public_only and not entry.public:
        return False
    if opts.match and opts.match.lower() not in entry.sig.lower():
        return False
    return True


def render_outline(parsed: Parsed, opts: OutlineOptions) -> tuple[str, int | None]:
    """Outline text and, when the budget cut it short, the line to continue from."""
    out: list[str] = []
    used = 0
    for entry in parsed.entries:
        if entry.start < opts.from_line and not (entry.is_type and entry.end >= opts.from_line):
            continue
        if not _wanted(entry, opts):
            continue
        rng = str(entry.start) if entry.start == entry.end else f"{entry.start}-{entry.end}"
        line = f"{'  ' * entry.depth}{rng} {parsed.collector.attr_prefix(entry)}{entry.sig}"
        if used + len(line) + 1 > opts.max_chars and out:
            return "\n".join(out), entry.start
        out.append(line)
        used += len(line) + 1
    return "\n".join(out), None


# ---------------------------------------------------------------------------
# single symbols
# ---------------------------------------------------------------------------

def find(parsed: Parsed, symbol: str) -> list[Entry]:
    """Symbol forms: `Name`, `Type.Name`, `Name(int,string)`, `Name:LINE`; for Markdown a heading."""
    if hasattr(parsed.collector, "find"):
        return parsed.collector.find(parsed.entries, symbol)
    line = None
    ptypes = None
    m = re.match(r"^(.*?):(\d+)$", symbol)
    if m:
        symbol, line = m.group(1), int(m.group(2))
    m = re.match(r"^(.*?)\((.*)\)$", symbol)
    if m:
        symbol = m.group(1)
        ptypes = [strip_ws(p) for p in m.group(2).split(",") if p.strip()]
    hits = []
    for entry in parsed.entries:
        if entry.kind == "namespace":
            continue
        if symbol and not any(q == symbol or q.endswith("." + symbol) for q in entry.names):
            continue
        if ptypes is not None and entry.ptypes != ptypes:
            continue
        if line is not None and not (entry.start <= line <= entry.end):
            continue
        hits.append(entry)
    if line is not None and len(hits) > 1:
        hits = [min(hits, key=lambda e: e.end - e.start)]      # innermost declaration at that line
    if len(hits) > 1 and ptypes is None and any(e.is_type for e in hits):
        # `Service` means the class, not its constructor `Service.Service`.
        without_ctors = [e for e in hits if e.kind != "ctor"]
        hits = without_ctors or hits
    return hits


def render_symbol(parsed: Parsed, entry: Entry, max_chars: int) -> str:
    start = entry.start_byte
    while start > 0 and parsed.data[start - 1:start] in (b" ", b"\t"):
        start -= 1                                              # keep the indentation of the first line
    first_line = parsed.data.count(b"\n", 0, start) + 1
    body = text_of(parsed.data, start, entry.end_byte)
    header = f"# {first_line}-{entry.end} {entry.kind} {entry.names[0]}"
    if len(body) > max_chars:
        cut = body[:max_chars]
        cut = cut[:cut.rfind("\n")] if "\n" in cut else cut
        last = first_line + cut.count("\n")
        return (f"{header}\n{cut}\n# … cut at line {last} of {entry.end}. "
                f"Read single members, or continue with Read and offset/limit.")
    return f"{header}\n{body}"
