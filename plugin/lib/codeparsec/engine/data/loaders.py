"""Parsing JSON, YAML and XML into plain dicts, lists and scalars. Errors carry the parser's position."""
from __future__ import annotations

import datetime
import io
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

from .model import DataError

NO_YAML = ("YAML needs the package PyYAML, which is missing in this environment. "
           "Install with: pip install \"PyYAML>=6\" (the engine environment brings it via requirements.txt).")
TOO_DEEP = "{} is nested too deeply for this reader."


@dataclass
class Loaded:
    kind: str                                   # "json", "yaml" or "xml"
    docs: list                                  # one entry per document; only YAML has several
    notes: list[str] = field(default_factory=list)
    root: ET.Element | None = None              # XML only, for the profiles
    namespaces: dict[str, str] = field(default_factory=dict)       # XML only: URI -> prefix ("" = default)


# ---------------------------------------------------------------------------------------------- JSON

_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.S)
_TRAILING_COMMA = re.compile(r'"(?:\\.|[^"\\\n])*"|,(\s*[}\]])')


def strip_jsonc(text: str) -> str:
    """Blank out // and /* */ comments and trailing commas. Strings stay untouched, and so do line
    and column of everything else, so a later error still points at the right place."""
    def comment(match: re.Match[str]) -> str:
        found = match.group(0)
        return found if found[0] == '"' else re.sub(r"[^\n]", " ", found)

    def comma(match: re.Match[str]) -> str:
        return match.group(0) if match.group(1) is None else " " + match.group(1)

    return _TRAILING_COMMA.sub(comma, _COMMENT.sub(comment, text))


def load_json(text: str) -> Loaded:
    try:
        try:
            return Loaded("json", [json.loads(text)])
        except ValueError as first:
            try:
                data = json.loads(strip_jsonc(text))
            except ValueError:
                raise DataError(_json_error(first)) from None
            return Loaded("json", [data], ["Comments or trailing commas were skipped (not strict JSON)."])
    except RecursionError:
        raise DataError(TOO_DEEP.format("JSON")) from None


def _json_error(exc: ValueError) -> str:
    if isinstance(exc, json.JSONDecodeError):
        return f"Invalid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})."
    return f"Invalid JSON: {exc}."


# ---------------------------------------------------------------------------------------------- YAML

def yaml_available() -> bool:
    try:
        import yaml  # noqa: F401
    except ImportError:
        return False
    return True


_loader_class = None


def _loader():
    """Safe loader that also accepts tags it does not know (`!Ref`, `!reference`): the tag is dropped."""
    global _loader_class
    if _loader_class is None:
        import yaml
        base = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

        class Tolerant(base):                   # type: ignore[misc, valid-type]
            pass

        def unknown(loader, node):
            if isinstance(node, yaml.MappingNode):
                return loader.construct_mapping(node, deep=True)
            if isinstance(node, yaml.SequenceNode):
                return loader.construct_sequence(node, deep=True)
            return loader.construct_scalar(node)

        Tolerant.add_constructor(None, unknown)
        _loader_class = Tolerant
    return _loader_class


def _plain(value: Any) -> Any:
    """Keys as text, sets and tuples as lists, so the views only meet dicts, lists and scalars."""
    if isinstance(value, dict):
        return {_key(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    return value


def _key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    if isinstance(key, (datetime.date, datetime.time)):
        return key.isoformat()
    return str(key)


def load_yaml(text: str) -> Loaded:
    try:
        import yaml
    except ImportError:
        raise DataError(NO_YAML) from None
    try:
        docs = [_plain(doc) for doc in yaml.load_all(text, Loader=_loader())]
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        raise DataError(f"Invalid YAML: {problem}{where}.") from None
    except RecursionError:
        raise DataError(TOO_DEEP.format("YAML")) from None
    except (TypeError, ValueError) as exc:      # e.g. a mapping used as a key, or an impossible date
        raise DataError(f"Unreadable YAML: {exc}.") from None
    while docs and docs[-1] is None:
        docs.pop()
    return Loaded("yaml", docs)


# ---------------------------------------------------------------------------------------------- XML

_XML_DECL = re.compile(r"\s*<\?xml[^>]*\?>")
_DECLARED = re.compile(rb"""<\?xml[^>]*encoding\s*=\s*["']([A-Za-z0-9._\-]+)["']""")
_DOCTYPE_SUBSET = re.compile(r"<!DOCTYPE[^\[>]*\[(.*?)\]\s*>", re.S)


def declared_encoding(head: bytes) -> str | None:
    match = _DECLARED.search(head[:400])
    return match.group(1).decode("ascii") if match else None


def load_xml(text: str) -> Loaded:
    """Parse with the standard library. External entities are never fetched (expat does not do that
    unasked); documents that declare their own entities are refused, which rules out expansion bombs."""
    subset = _DOCTYPE_SUBSET.search(text[:200_000])
    if subset and "<!ENTITY" in subset.group(1):
        raise DataError("The XML declares its own entities (DTD). Such files are not read for security reasons.")
    # The text is already decoded; an encoding named in the declaration would no longer be true.
    body = _XML_DECL.sub(lambda match: " " * len(match.group(0)), text.lstrip("\ufeff"), count=1)
    namespaces: dict[str, str] = {}
    try:
        parser = ET.iterparse(io.BytesIO(body.encode("utf-8", "replace")), events=("start-ns",))
        for _, (prefix, uri) in parser:
            namespaces.setdefault(uri, prefix)
        root = parser.root                      # type: ignore[attr-defined]
        data = {xml_name(root.tag, namespaces): _element(root, namespaces)}
    except ET.ParseError as exc:
        line, column = getattr(exc, "position", (0, 0))
        problem = str(exc).split(": line ")[0]
        raise DataError(f"Invalid XML: {problem} (line {line}, column {column + 1}).") from None
    except RecursionError:
        raise DataError(TOO_DEEP.format("XML")) from None
    notes = []
    if namespaces:
        shown = ", ".join(f"{prefix or '(default)'} = {uri}" for uri, prefix in namespaces.items())
        notes.append(f"Namespaces: {shown}")
    return Loaded("xml", [data], notes, root, namespaces)


def xml_name(tag: str, namespaces: dict[str, str]) -> str:
    """`{uri}name` -> `prefix:name`; names of the default namespace stay bare."""
    if not tag.startswith("{"):
        return tag
    uri, _, local = tag[1:].partition("}")
    prefix = namespaces.get(uri)
    if prefix is None:
        return tag
    return f"{prefix}:{local}" if prefix else local


def local_name(tag: str) -> str:
    return tag.rpartition("}")[2]


def _element(element: ET.Element, namespaces: dict[str, str]) -> Any:
    """Attributes as `@name`, children by element name (a repeated name becomes a list), text as `#text`.
    An element with nothing but text is just that text."""
    out: dict[str, Any] = {}
    for name, value in element.attrib.items():
        out["@" + xml_name(name, namespaces)] = value
    text = [element.text.strip()] if element.text and element.text.strip() else []
    repeated: set[str] = set()
    for child in element:
        if not isinstance(child.tag, str):      # comments and processing instructions
            continue
        name = xml_name(child.tag, namespaces)
        value = _element(child, namespaces)
        if name in repeated:
            out[name].append(value)
        elif name in out:
            out[name] = [out[name], value]
            repeated.add(name)
        else:
            out[name] = value
        if child.tail and child.tail.strip():
            text.append(child.tail.strip())
    if not out:
        return " ".join(text)
    if text:
        out["#text"] = " ".join(text)
    return out
