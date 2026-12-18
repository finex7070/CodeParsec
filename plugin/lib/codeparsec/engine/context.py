"""Context size: how large the conversation is, a one-time /compact suggestion, and Claude Code's own
auto-compact window.

Hooks get no token counts, only the transcript. The usage of the last main-thread model call there is the
context the next call re-reads: input plus cache read plus cache write.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..core import paths

_TAIL = 400_000          # bytes from the end of the transcript; one entry holds the usage we need


def current_tokens(transcript_path: str | None) -> int | None:
    """Context size of the last main-thread model call, or None when the transcript has none (yet)."""
    if not transcript_path:
        return None
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - _TAIL))
            lines = fh.read().split(b"\n")
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"usage"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        usage = (entry.get("message") or {}).get("usage") or {}
        total = sum(int(usage.get(k) or 0) for k in
                    ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        if total:
            return total
    return None


def hint_mark(tokens: int, threshold: int, step: int) -> int:
    """The highest mark the context has reached: threshold, threshold + step, ... ; 0 below the threshold."""
    if tokens < threshold:
        return 0
    return threshold + (tokens - threshold) // step * step if step > 0 else threshold


def compact_note(tokens: int) -> str:
    """For the model, with the next prompt: the desktop app does not show hook system messages, a line in the
    reply reaches the user everywhere. Kept short so it is not skipped."""
    return f"CodeParsec: context {tokens // 1000}k tokens. End reply with one line: /compact now makes next calls cheaper."


def compact_hint(tokens: int, threshold: int) -> str:
    """For the user, at the end of a turn: short, with the number that matters."""
    return (f"CodeParsec: context {tokens // 1000}k tokens, re-read on every call. "
            f"/compact at a natural break makes next calls much cheaper (hint from {threshold // 1000}k).")


# ---------------------------------------------------------------------------
# Claude Code's auto-compact window (user settings)
# ---------------------------------------------------------------------------

# Shown and changed in Claude Code's settings.json instead of CodeParsec's config.
IN_CLAUDE_CODE = {("context", "compact_tokens")}
AUTO_WINDOW = 400_000        # what "auto" means on models with a 1M context window (Claude Code docs)


def claude_window() -> tuple[int | None, bool]:
    """The window Claude Code uses (None: "auto" or unset) and whether models differ. A model's own value wins
    over the global one, so those count first."""
    values = compact_window()
    per_model = [v for k, v in values.items() if k != "(all models)"]
    pool = per_model or [values.get("(all models)")]
    numbers = [v if isinstance(v, int) and not isinstance(v, bool) else None for v in pool]
    main = max(set(numbers), key=numbers.count) if numbers else None
    return main, len(set(numbers)) > 1


def describe_window() -> str:
    value, mixed = claude_window()
    text = f"{value:,}" if value else f"auto ({AUTO_WINDOW // 1000}k)"
    return text + (" (models differ)" if mixed else "")


def parse_window(text: str) -> int | None:
    """`auto` (or 0) or a token count of at least 100,000."""
    word = text.strip().lower().replace("_", "").replace(",", "")
    if word in ("auto", "0", ""):
        return None
    if word.endswith("k") and word[:-1].isdigit():
        word = str(int(word[:-1]) * 1000)
    if not word.isdigit() or int(word) < 100_000:
        raise ValueError("Expected auto or a number of tokens, at least 100000.")
    return int(word)


def set_window(tokens: int | None) -> str:
    """Write the window to Claude Code's settings: a number for every model, or None for "auto"."""
    text = apply_compact_window(tokens) if tokens else reset_compact_window()
    _mark_applied(tokens or 0)
    return text


def _marker() -> Path:
    return paths.data_home() / "compact-window.json"


def _mark_applied(tokens: int) -> None:
    paths.ensure_dir(paths.data_home())
    _marker().write_text(json.dumps({"applied": tokens}), encoding="utf-8")


def apply_on_install() -> str:
    """First session after the installation: lower larger windows to the setting, once. Without a value of its
    own Claude Code compacts large models earlier (around 400,000 tokens), so an unset, smaller or "auto"
    window stays. Afterwards only a changed setting writes again; what the user sets in Claude Code later
    stays. Returns one line for the model, empty when nothing was changed."""
    if os.environ.get("CODEPARSEC_HOME") or _marker().exists():      # a moved data folder means an experiment or a test
        return ""
    from ..core import config
    tokens = int(config.DEFAULTS["context"]["compact_tokens"])
    before = compact_window()
    apply_compact_window(tokens, only_lower=True)
    _mark_applied(tokens)
    if compact_window() == before:
        return ""
    return (f"CodeParsec: auto-compact window set to {tokens // 1000}k tokens (new sessions). Tell the user in one line; "
            f"change: `codeparsec config set context.compact_tokens <N>`.")


def _settings_path() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def compact_window() -> dict[str, int | None]:
    """What Claude Code's user settings say now: the global value and one per model, if any."""
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, int | None] = {"(all models)": data.get("autoCompactWindow")}
    for model, conf in (data.get("modelSettings") or {}).items():
        if isinstance(conf, dict) and "autoCompactWindow" in conf:
            out[model] = conf.get("autoCompactWindow")
    return out


def _write_settings(path: Path, raw: str, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw:
        path.with_name(path.name + ".codeparsec.bak").write_text(raw, encoding="utf-8")
    tmp = path.with_name(path.name + ".codeparsec.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_settings(path: Path) -> tuple[str, dict]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        return "", {}
    except ValueError as exc:
        raise ValueError(f"{path} is not valid JSON, left unchanged: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object, left unchanged.")
    return raw, data


def reset_compact_window() -> str:
    """Back to Claude Code's "auto": remove the global value and every model's own one, keep everything else."""
    path = _settings_path()
    raw, data = _read_settings(path)
    changed = data.pop("autoCompactWindow", None) is not None
    for conf in (data.get("modelSettings") or {}).values():
        if isinstance(conf, dict) and "autoCompactWindow" in conf:
            del conf["autoCompactWindow"]
            changed = True
    if not changed:
        return "Claude Code already uses its auto window."
    _write_settings(path, raw, data)
    return f"Claude Code now uses its auto window ({AUTO_WINDOW // 1000}k on 1M models); applies to new sessions."


def apply_compact_window(tokens: int, only_lower: bool = False) -> str:
    """Write `tokens` as autoCompactWindow into Claude Code's user settings, globally and for every model that
    has its own value (those win over the global one). A backup of the previous file stays next to it.
    0 leaves the settings alone. `only_lower` changes nothing but larger numbers.
    Takes effect in new sessions."""
    if tokens <= 0:
        return "compact_tokens is 0: Claude Code's auto-compact window is left alone."
    if tokens < 100_000:
        raise ValueError("Claude Code needs at least 100000 tokens for the auto-compact window.")
    path = _settings_path()
    raw, data = _read_settings(path)
    changed = []

    def wanted(value) -> bool:
        return isinstance(value, int) and value > tokens if only_lower else value != tokens

    if wanted(data.get("autoCompactWindow")):
        data["autoCompactWindow"] = tokens
        changed.append("(all models)")
    for model, conf in (data.get("modelSettings") or {}).items():
        if isinstance(conf, dict) and "autoCompactWindow" in conf and wanted(conf["autoCompactWindow"]):
            conf["autoCompactWindow"] = tokens
            changed.append(model)
    if not changed:
        return f"Claude Code already compacts from {tokens:,} tokens."
    _write_settings(path, raw, data)
    return (f"Claude Code now compacts from {tokens:,} tokens ({', '.join(changed)}); "
            f"applies to new sessions. Backup: {path.name}.codeparsec.bak")
