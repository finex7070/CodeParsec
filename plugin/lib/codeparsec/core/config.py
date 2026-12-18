"""Switches and settings.

Order of precedence: built-in defaults, then the global file in the data home, then the project
file `.codeparsec/config.toml` in the project root.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from . import paths, tomlio

DEFAULTS: dict[str, dict[str, Any]] = {
    # One switch per module. Switching a module off pauses it; its data stays.
    "switches": {
        "token_saving": True,
        "log_reader": True,
        "code_outline": True,
        "data_reader": True,
        "diff_reader": True,
        "read_guard": True,
        "delta_reads": True,    # a repeated read of a file returns only what changed
        "image_reader": True,   # a Read of a large image comes back scaled down; command `codeparsec image`
        "pdf_reader": True,     # a Read of a whole PDF comes back as its text; command `codeparsec pdf`
        "memory": True,
        "sessions": True,
        "team_sync": False,
    },
    "read_guard": {
        "min_chars": 8000,     # files below this size are never turned away
        "rearm_hours": 5,      # turn a raw read away again after this long in the same session
        "overwrite": True,     # turn the first full rewrite (Write) of an existing large file away and point to Edit
    },
    "image_reader": {
        "scale_above": 1600,   # images whose long edge is above this many pixels are scaled down
        "target_edge": 1568,   # long edge after scaling; also the default of `codeparsec image --max`
    },
    "pdf_reader": {
        "min_page_chars": 200,  # a page with less text counts as visual; more than half visual: the PDF stays as it is
        "max_pages": 100,       # PDFs with more pages stay as they are (0 = no limit)
    },
    "context": {
        "hint_tokens": 300000,     # at the end of a turn above this context size, suggest /compact (0 = never)
        "repeat_tokens": 50000,    # suggest it again each time the context grew by this much more (0 = only once)
        # Claude Code's own autoCompactWindow, read from and written to its settings.json, not kept here. The
        # default is what Claude Code's "auto" means on 1M-context models; the first start lowers larger values to it.
        "compact_tokens": 400000,
    },
    "token_saving": {
        "min_chars": 2000,     # tool output below this size is passed through unchanged
        "max_chars": 6000,     # longer output loses its middle, except lines that look like errors
        "max_line": 1000,      # longer lines are cut, unless they make up most of the output
        "archive_days": 7,     # how long the originals of shortened outputs are kept
        # Run build and test commands through `codeparsec run` (engine/rewrite.py), via a command hook with curl:
        # in auto mode Claude Code refuses calls an http hook has changed, but not those of a command hook.
        "rewrite_builds": True,
    },
    "memory": {
        # What happens to Claude Code's built-in auto memory: "replace" turns its writes away and
        # points to the memory skill, "mirror" copies every entry into memory, "off" leaves it alone.
        "auto_memory": "replace",
    },
    "auto_search": {
        "memory": True,        # look in memory on every prompt
        "sessions": True,      # look in earlier sessions on every prompt (hint line only)
        "max_chars": 600,      # upper limit for what one prompt may get injected
    },
    "daemon": {
        "idle_minutes": 30,    # the daemon stops itself after this long without a request
    },
}


# Settings that take one of a few words.
CHOICES: dict[tuple[str, str], tuple[str, ...]] = {
    ("memory", "auto_memory"): ("replace", "mirror", "off"),
}
# Earlier German values in existing config files keep working.
LEGACY = {
    ("memory", "auto_memory"): {"ersetzen": "replace", "spiegeln": "mirror", "aus": "off"},
}


class Config:
    """Merged settings for one project (or for no project)."""

    def __init__(self, values: dict[str, dict[str, Any]], sources: dict[tuple[str, str], str] | None = None):
        self._values = values
        self._sources = sources or {}

    def enabled(self, switch: str) -> bool:
        return bool(self._values["switches"].get(switch, False))

    def get(self, section: str, key: str) -> Any:
        return self._values[section][key]

    def source(self, section: str, key: str) -> str:
        """Where a value comes from: "default", "plugin options", "global" or "project"."""
        return self._sources.get((section, key), "default")

    def as_dict(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._values)


# Switches the plugin offers in Claude Code's own settings dialog (`userConfig` in plugin.json).
# Only modules that exist are offered there.
PLUGIN_OPTIONS = ("token_saving", "code_outline", "log_reader", "data_reader", "diff_reader", "read_guard", "delta_reads",
                  "image_reader", "pdf_reader", "memory", "sessions")


def plugin_options_file() -> Path:
    return paths.data_home() / "plugin-options.toml"


def project_config_file(project_root: Path) -> Path:
    return project_root / ".codeparsec" / "config.toml"


def _merge(base: dict[str, dict[str, Any]], override: dict[str, Any], sources: dict[tuple[str, str], str], label: str) -> None:
    """Take over known sections and keys with a matching type; ignore everything else, such as
    settings of removed modules that older files still contain."""
    for section, values in override.items():
        if section not in base or not isinstance(values, dict):
            continue
        for key, value in values.items():
            if key in base[section] and isinstance(value, type(base[section][key])):
                allowed = CHOICES.get((section, key))
                value = LEGACY.get((section, key), {}).get(value, value)
                if allowed and value not in allowed:
                    continue
                base[section][key] = value
                sources[(section, key)] = label


def load(project_root: Path | None = None) -> Config:
    """Defaults, then the plugin's settings dialog, then the global file, then the project file."""
    values = copy.deepcopy(DEFAULTS)
    sources: dict[tuple[str, str], str] = {}
    _merge(values, tomlio.load(plugin_options_file()), sources, "plugin options")
    _merge(values, tomlio.load(paths.config_file()), sources, "global")
    if project_root is not None:
        _merge(values, tomlio.load(project_config_file(project_root)), sources, "project")
    return Config(values, sources)


def store_plugin_options(options: dict[str, Any]) -> bool:
    """Remember what the user chose in Claude Code's settings dialog. Returns True when it changed.

    Hooks receive these values as environment variables; the daemon serves many sessions and
    cannot see them, so the session start hands them over and they are kept in a file.
    """
    switches = {k: v for k, v in options.items() if k in PLUGIN_OPTIONS and isinstance(v, bool)}
    current = tomlio.load(plugin_options_file()).get("switches", {})
    if switches == current:
        return False
    tomlio.save(plugin_options_file(), {"switches": switches})
    return True


def parse_value(section: str, key: str, text: str) -> Any:
    """Turn command line text into the type of the setting. Raises ValueError with a message for the user."""
    if section not in DEFAULTS or key not in DEFAULTS[section]:
        raise ValueError(f"Unknown setting \"{section}.{key}\".")
    default = DEFAULTS[section][key]
    if isinstance(default, bool):
        word = text.strip().lower()
        if word in ("on", "an", "ein", "true", "ja", "1"):
            return True
        if word in ("off", "aus", "false", "nein", "0"):
            return False
        raise ValueError("Expected on or off.")
    if isinstance(default, str):
        allowed = CHOICES.get((section, key))
        if not allowed:
            return text.strip()             # free text (paths) keeps its case
        word = text.strip().lower()
        word = LEGACY.get((section, key), {}).get(word, word)
        if word not in allowed:
            raise ValueError("Expected one of: " + ", ".join(allowed) + ".")
        return word
    try:
        number = int(text)
    except ValueError:
        raise ValueError("Expected a whole number.") from None
    if number < 0:
        raise ValueError("Expected a number of 0 or more.")
    return number


def set_value(section: str, key: str, value: Any, project_root: Path | None = None) -> Path:
    """Write one setting to the global file, or to the project file when a root is given."""
    path = project_config_file(project_root) if project_root is not None else paths.config_file()
    data = tomlio.load(path)
    table = data.get(section)
    if not isinstance(table, dict):
        table = {}
    table[key] = value
    data[section] = table
    tomlio.save(path, data)
    return path


def unset_value(section: str, key: str, project_root: Path | None = None) -> Path:
    """Remove one setting from the global file, or from the project file when a root is given."""
    path = project_config_file(project_root) if project_root is not None else paths.config_file()
    data = tomlio.load(path)
    table = data.get(section)
    if isinstance(table, dict) and key in table:
        del table[key]
        if table:
            data[section] = table
        else:
            data.pop(section, None)
        tomlio.save(path, data)
    return path
