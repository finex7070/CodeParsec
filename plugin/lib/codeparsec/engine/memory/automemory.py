"""Claude Code's built-in auto-memory, taken over into memory.

Auto-memory lives in `~/.claude/projects/<project>/memory/`: `MEMORY.md` is the index, every other
`*.md` a topic file with front matter (`name`, `description`, `metadata.type`). The index is
never imported; it only repeats the topics.

Mapping (decided here):
    type user       -> global memory, kind insight (a fact about the user), always private
    type feedback   -> project memory, kind convention (how the user wants things done)
    type project    -> project memory, kind insight
    type reference  -> project memory, kind concept (where to look something up)
    anything else   -> project memory, kind insight
Without a project only `user` topics are taken (into global memory); the others stay in
Claude Code's auto memory of that folder, since a global entry would show up in every project.
All entries are private.

One topic is one entry: title = `description`, text = the body (the description when there is
no body). The entry carries the tag `auto-memory:<name>` and, when the file is named otherwise,
`auto-memory-file:<stem>`; a later import or mirror finds it by these. Global entries are only
matched when they arose in the same project, since two projects can both have a `user_role.md`.
A changed file creates a new entry that `replaces` the old one. A deleted file adds the tag
`auto-memory-deleted`, which shows the entry as "possibly stale"; nothing is deleted.
When an entry with the same text already exists in the target scope (the model also used the
memory skill), that entry is adopted by tagging it instead of storing the text twice.

Anchors (confidence INFERRED): paths in the text that exist under the project root, bare file
names that occur exactly once in the project (found by walking the tree: at most
MAX_INDEXED_FILES files, build and cache folders skipped, index kept for INDEX_SECONDS).

Texts are redacted like every other entry and cut at MAX_AUTO_CHARS.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .. import metrics
from ...core import redaction
from ...core.store import StoreError
from . import entries as en
from . import text as tx
from .context import Context

MAX_AUTO_CHARS = 8000
MAX_INDEXED_FILES = 50000
INDEX_SECONDS = 120.0
MAX_MENTIONS = 30               # file names and identifiers of one text that are looked up
INDEX_NAME = "MEMORY.md"

_TYPE_MAP = {"user": (True, "insight"), "feedback": (False, "convention"),
             "project": (False, "insight"), "reference": (False, "concept")}
_SKIP_DIRS = {"node_modules", "Library", "Temp", "Logs", "obj", "bin", "build", "dist", "__pycache__", "venv",
              "target", "vendor"}

_AUTO_PATH = re.compile(r"(?:^|/)\.claude/projects/[^/]+/memory/[^/]", re.I if os.name == "nt" else 0)


def is_auto_memory_path(file_path: str) -> bool:
    """True for a path inside `~/.claude/projects/<x>/memory/`, in either slash direction.

    Case does not matter on Windows. A relocated Claude folder (`CLAUDE_CONFIG_DIR`) is only
    recognised when its path still contains `.claude/projects/<x>/memory/`.
    """
    return bool(_AUTO_PATH.search(str(file_path).replace("\\", "/")))


# ---------------------------------------------------------------------------
# topic files
# ---------------------------------------------------------------------------

@dataclass
class Topic:
    name: str
    description: str
    type: str
    body: str


_KEY = re.compile(r"^(\s*)([\w.\-]+)\s*:\s*(.*)$")


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip()


def parse_front_matter(content: str) -> tuple[dict[str, str], str]:
    """Front matter as a flat dict (`metadata.type` for nested keys) and the body. Tolerant, not YAML:
    it knows `key: value`, one level of nesting and block scalars (`key: >` or `|` with indented lines)."""
    text = content.lstrip("﻿")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), None)
    if end is None:
        return {}, text.strip()
    fields: dict[str, str] = {}
    parent = ""
    block: str | None = None
    block_indent = 0
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and indent > block_indent:
            fields[block] = (fields[block] + " " + line.strip()).strip()
            continue
        block = None
        match = _KEY.match(line)
        if match is None:
            continue
        key, value = match.group(2), match.group(3).strip()
        if indent == 0:
            parent = ""
        full = f"{parent}.{key}" if indent > 0 and parent else key
        if value in (">", "|", ">-", "|-", ">+", "|+"):
            fields[full] = ""
            block, block_indent = full, indent
        elif value == "" and indent == 0:
            parent = key
        else:
            fields[full] = _scalar(value)
    return fields, "\n".join(lines[end + 1:]).strip()


def parse_topic(content: str, stem: str) -> Topic | None:
    """A topic file as name, description, type and body; None when it holds no text at all."""
    fields, body = parse_front_matter(content)
    name = fields.get("name") or stem
    description = tx.one_line(fields.get("description", ""), 200)
    kind = (fields.get("metadata.type") or fields.get("type") or "").casefold()
    body = body or description
    if not body:
        return None
    return Topic(name, description, kind, body)


# ---------------------------------------------------------------------------
# inferred anchors
# ---------------------------------------------------------------------------

_PATHISH = re.compile(r"[\w.\-/\\]*[\w\-]\.[A-Za-z][A-Za-z0-9]{0,7}\b")
_FILE_INDEX: dict[str, tuple[float, dict[str, list[str]]]] = {}


def _file_index(root: Path) -> dict[str, list[str]]:
    """File name (lower case) -> relative paths, for looking up bare file names."""
    key = str(root)
    known = _FILE_INDEX.get(key)
    if known is not None and time.monotonic() - known[0] < INDEX_SECONDS:
        return known[1]
    index: dict[str, list[str]] = {}
    count = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        base = Path(folder).relative_to(root).as_posix()
        for name in files:
            index.setdefault(name.casefold(), []).append(name if base == "." else f"{base}/{name}")
            count += 1
        if count >= MAX_INDEXED_FILES:
            break
    _FILE_INDEX[key] = (time.monotonic(), index)
    return index


def mentioned_anchors(ctx: Context, text: str) -> list[en.Anchor]:
    """Files named in a text that exist in the project, as anchors with confidence INFERRED."""
    if not ctx.project_id or ctx.project_root is None:
        return []
    root = Path(os.path.realpath(ctx.project_root))
    anchors: dict[str, en.Anchor] = {}

    def add_file(rel: str) -> None:
        try:
            anchor = en.file_anchor(ctx, str(root / rel), "INFERRED")
        except en.MemoryProblem:
            return
        anchors.setdefault(anchor.node_id, anchor)

    for mention in list(dict.fromkeys(_PATHISH.findall(text)))[:MAX_MENTIONS]:
        candidate = mention.replace("\\", "/").lstrip("./")
        if not candidate or ".." in candidate.split("/") or re.match(r"^[A-Za-z]:", candidate):
            continue
        if "/" in candidate:
            if (root / candidate).is_file():
                add_file(candidate)
            continue
        found = _file_index(root).get(candidate.casefold(), [])
        if len(found) == 1:
            add_file(found[0])
    return list(anchors.values())


# ---------------------------------------------------------------------------
# import and mirror
# ---------------------------------------------------------------------------

def _is_topic_file(path: Path) -> bool:
    return path.suffix.casefold() == ".md" and path.name.casefold() != INDEX_NAME.casefold()


def _find(ctx: Context, snap: en.Snapshot, stem: str, name: str | None) -> en.Entry | None:
    """The live entry that mirrors this topic file, if any."""
    wanted = {en.AUTO_FILE_TAG + stem, en.AUTO_TAG + stem}
    if name:
        wanted.add(en.AUTO_TAG + name)
    for entry in snap.live():
        if entry.is_global and ctx.project_id and entry.node["origin_project"] != ctx.project_id:
            continue
        if wanted.intersection(entry.tags):
            return entry
    return None


def _mirror(ctx: Context, snap: en.Snapshot, path: Path, content: str | None) -> str:
    if not _is_topic_file(path):
        return "ignored"
    stem = path.stem
    if content is None:
        current = _find(ctx, snap, stem, None)
        if current is None:
            return "ignored"
        if en.AUTO_DELETED_TAG in current.tags:
            return "unchanged"
        en.set_fields(ctx, snap, current, tags=[*current.tags, en.AUTO_DELETED_TAG])
        return "stale"
    topic = parse_topic(content, stem)
    if topic is None:
        return "ignored"
    to_global, kind = _TYPE_MAP.get(topic.type, (False, "insight"))
    if not to_global and not ctx.project_id:
        return "ignored"            # would leak into every project as a global entry
    target = "" if to_global else ctx.project_id
    text = redaction.redact(topic.body)[0]
    if len(text) > MAX_AUTO_CHARS:
        text = text[:MAX_AUTO_CHARS].rstrip() + f"\n… (cut; the full note is in the auto-memory file {path.name})"
    title = redaction.redact(topic.description)[0] if topic.description != tx.one_line(topic.body, 200) else ""
    tags = [en.AUTO_TAG + topic.name] + ([en.AUTO_FILE_TAG + stem] if stem != topic.name else [])
    current = _find(ctx, snap, stem, topic.name)
    if current is None:
        known = snap.duplicate_of(target, text)
        if known:
            twin = snap.entries[known]
            en.set_fields(ctx, snap, twin, tags=list(dict.fromkeys([*twin.tags, *tags])))
            return "unchanged"
        en.create(ctx, snap, project_id=target, kind=kind, text=text, title=title, tags=tags,
                  anchors=mentioned_anchors(ctx, text), commit=en.head_commit(ctx))
        return "created"
    same = (tx.duplicate_key(current.text) == tx.duplicate_key(text) and current.kind == kind
            and current.project_id == target and current.node["title"] == title)
    if same:
        if en.AUTO_DELETED_TAG in current.tags:          # the file is back
            en.set_fields(ctx, snap, current, tags=[t for t in current.tags if t != en.AUTO_DELETED_TAG])
            return "updated"
        return "unchanged"
    en.create(ctx, snap, project_id=target, kind=kind, text=text, title=title,
              tags=list(dict.fromkeys([*tags, *current.visible_tags])), anchors=mentioned_anchors(ctx, text),
              commit=en.head_commit(ctx), replaces=[current.id])
    return "updated"


def mirror(ctx: Context, file_path: str, content: str | None) -> str:
    """Take over one topic file that Claude wrote, changed or (content None) deleted.

    Returns "created", "updated" (new version that replaces the old one), "unchanged", "stale"
    (file deleted: the entry is marked, not removed) or "ignored" (the index, not a topic file,
    no text, or a deleted file that was never mirrored).
    """
    with en.LOCK:
        try:
            result = _mirror(ctx, en.snapshot(ctx), Path(str(file_path).replace("\\", "/")), content)
        except StoreError:
            en.forget_snapshot(ctx)
            raise
    metrics.record("memory_mirror", result=result)
    return result


def import_existing(ctx: Context, memory_dir: Path) -> int:
    """Import every topic file of an auto-memory folder once. Returns how many entries were written.

    Idempotent: a second run finds the entries by their tags and writes nothing.
    """
    try:
        files = sorted(p for p in Path(memory_dir).iterdir() if p.is_file() and _is_topic_file(p))
    except OSError:
        return 0
    imported = 0
    with en.LOCK:
        try:
            for path in files:
                try:
                    content = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if _mirror(ctx, en.snapshot(ctx), path, content) in ("created", "updated"):
                    imported += 1
        except StoreError:
            en.forget_snapshot(ctx)
            raise
    metrics.record("memory_import", files=len(files), imported=imported)
    return imported
