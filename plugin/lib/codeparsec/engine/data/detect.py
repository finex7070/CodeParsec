"""Which files the data reader takes, which format a file has, and the structure view for command output."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ...core import redaction
from . import loaders, structure, textio
from .model import DataError
from .unity_yaml import is_unity_yaml

UNITY_EXTENSIONS = frozenset({".unity", ".prefab", ".asset"})
MSBUILD_EXTENSIONS = frozenset({".csproj", ".vbproj", ".fsproj", ".props", ".targets", ".slnx"})
_FORMATS = {
    ".json": "json", ".jsonc": "json", ".geojson": "json",
    ".yaml": "yaml", ".yml": "yaml",
    ".xml": "xml", **{ext: "xml" for ext in MSBUILD_EXTENSIONS},
    ".csv": "csv", ".tsv": "tsv",
    **{ext: "unity" for ext in UNITY_EXTENSIONS},
}
SUPPORTED_EXTENSIONS = frozenset(_FORMATS)
# Read by the command when asked, but not claimed by `supported`: Unity's .meta files are small plain YAML.
_ALSO_READABLE = {".meta": "yaml"}
FORMAT_NAMES = ("json", "yaml", "xml", "csv", "tsv", "unity")

SUMMARY_MIN_GAIN = 0.8          # a summary must be at most this share of the original
SUMMARY_DEPTHS = (4, 3, 2, 1)
_YAML_LINE = re.compile(r"\s*(?:#.*|-(?: .*)?|---.*|\.\.\.|[^\s:#][^:]*:(?: .*)?)$")
_YAML_START = re.compile(r"(?:---|[A-Za-z_][\w.\-/]*:(?: |$)|- )")
_XML_START = re.compile(r"<(?:\?xml|[A-Za-z_])")


def supported(path) -> bool:
    """Whether the data reader shows this file better than a plain read. Cheap: the extension and,
    for the check against binary content, the first bytes. Unity's `.meta` files are left out on purpose."""
    path = Path(path)
    extension = path.suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        return False
    try:
        head = textio.read_head(path)
    except OSError:
        return False
    if not head:
        return False
    if extension in UNITY_EXTENSIONS:
        return is_unity_yaml(head)
    return not textio.is_binary(head)


def format_of(path: Path, head: bytes) -> str:
    """Format by extension, for unknown extensions by the first bytes. Unity's header wins over a YAML extension."""
    extension = path.suffix.lower()
    known = _FORMATS.get(extension) or _ALSO_READABLE.get(extension)
    if is_unity_yaml(head) and known in (None, "yaml", "unity"):
        return "unity"
    if known == "unity":
        if textio.is_binary(head):
            return "unity"                      # reported as a binary asset by the caller
        known = None                            # a .asset without Unity's header: judge by content
    if known:
        return known
    text = textio.decode(head)[0].lstrip()
    if text[:1] in ("{", "["):
        return "json"
    if _XML_START.match(text):
        return "xml"
    if extension in UNITY_EXTENSIONS or _YAML_START.match(text):
        return "yaml"
    raise DataError("Format not recognizable from extension or content. Set it with --format "
                    f"<{'|'.join(FORMAT_NAMES)}>.")


# ---------------------------------------------------------------------------------------------- command output

def _nested(value: Any) -> bool:
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return any(isinstance(item, (dict, list)) and item for item in items)


def _parse_output(text: str) -> tuple[str, list] | None:
    """Kind and documents when the whole text is JSON, JSON lines, XML or YAML; None for anything else."""
    first = text[:1]
    if first in ("{", "["):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            lines = [line for line in text.splitlines() if line.strip()]
            if len(lines) < 3 or not all(line.lstrip().startswith("{") for line in lines):
                return None
            try:
                data = [json.loads(line) for line in lines]
            except (ValueError, RecursionError):
                return None
            return "JSON lines", [data]
        return ("JSON", [data]) if isinstance(data, (dict, list)) and data else None
    if first == "<":
        if not _XML_START.match(text):
            return None
        try:
            return "XML", loaders.load_xml(text).docs
        except DataError:
            return None
    if not _YAML_START.match(text) or not loaders.yaml_available():
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 5 or sum(1 for line in lines if _YAML_LINE.match(line)) < 0.8 * len(lines):
        return None
    try:
        docs = loaders.load_yaml(text).docs
    except DataError:
        return None
    if not docs or not all(isinstance(doc, (dict, list)) for doc in docs) or not any(_nested(doc) for doc in docs):
        return None
    return "YAML", docs


def summarize_text(text: str, max_chars: int) -> str | None:
    """Structure view of JSON, YAML or XML that came out of a command, at most `max_chars` long.
    None when the text is not structured data, already fits, or the view would not be clearly shorter."""
    if len(text) <= max_chars or max_chars < 200:
        return None
    parsed = _parse_output(text.strip())
    if parsed is None:
        return None
    kind, docs = parsed
    head = f"[{kind}, {len(text)} chars: structure instead of content]"
    body: list[str] = []
    for depth in SUMMARY_DEPTHS:
        body = []
        cut = False
        for number, doc in enumerate(docs, 1):
            if len(docs) > 1:
                body.append(f"--- document {number} of {len(docs)}")
            rendered = structure.structure(doc, depth)
            body += rendered.lines
            cut = cut or rendered.cut
        if cut:
            body.append(f"⤵ = deeper content left out (depth {depth}).")
        if len(head) + sum(len(line) + 1 for line in body) <= max_chars:
            break
    out = redaction.redact("\n".join([head, *body]))[0]
    if len(out) > max_chars:
        tail = "\n… cut"
        kept = out[:max_chars - len(tail)]
        out = kept[:kept.rfind("\n")] + tail if "\n" in kept else kept + tail
    return out if len(out) <= SUMMARY_MIN_GAIN * len(text) else None
