"""Reading and writing the small TOML files CodeParsec owns.

Reading uses the standard library. Writing covers only what our files contain: top-level scalars
and lists, tables of scalars and lists, and arrays of such tables.
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any


def load(path: Path) -> dict[str, Any]:
    """Return the parsed file, or an empty dict when it does not exist or is unreadable."""
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except (FileNotFoundError, tomllib.TOMLDecodeError, OSError):
        return {}


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return f'"{escaped}"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_scalar(v) for v in value) + "]"
    raise TypeError(f"unsupported TOML value: {value!r}")


def _is_table_array(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def dumps(data: dict[str, Any]) -> str:
    lines: list[str] = []
    for key, value in data.items():
        if not isinstance(value, dict) and not _is_table_array(value):
            lines.append(f"{key} = {_scalar(value)}")
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append("")
            lines.append(f"[{key}]")
            lines.extend(f"{k} = {_scalar(v)}" for k, v in value.items())
        elif _is_table_array(value):
            for item in value:
                lines.append("")
                lines.append(f"[[{key}]]")
                lines.extend(f"{k} = {_scalar(v)}" for k, v in item.items())
    return "\n".join(lines).lstrip("\n") + "\n"


def save(path: Path, data: dict[str, Any]) -> None:
    """Write atomically so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(dumps(data), encoding="utf-8", newline="\n")
    os.replace(tmp, path)
