"""`codeparsec memory …`: store, find and maintain memory entries. Several targets in one call.

Exit codes as elsewhere: 0 when at least one target worked, 1 when every target failed, 2 for
a call that cannot be understood. A search without hits is not a failure.
"""
from __future__ import annotations

import os
import re
import time

from .. import metrics
from ...core import project as projects
from ...core import redaction
from ...core.store import StoreError
from . import entries as en
from . import rank
from . import text as tx
from .context import Context
from .entries import Entry, MemoryProblem, Snapshot

MAX_TEXT_CHARS = 2000           # longer texts are refused: an entry is a fact, not a document
DEFAULT_SEARCH_LIMIT = 8
DEFAULT_LIST_LIMIT = 30
DEFAULT_BUDGET = 1500           # tokens for the whole call, estimated as characters / 4
MIN_QUERY_CHARS = 400           # every query of a call gets at least this much
HEADLINE_CHARS = 110

_LINES = {
    "add": f"""codeparsec memory add [--type {tx.TYPE_CHOICES}] [--global] [--anchor <file>[::<Symbol>]]... [--tag <t>]... [--title <short>] "<text>" ["<text>" ...]
    Stores each text as its own entry (default: type insight, in the project; --global: across projects).
    Anchors tie the entry to files; when a file changes, the entry counts as possibly stale.""",
    "search": f"""codeparsec memory search "<terms>" ["<terms>" ...] [--type …] [--global|--project] [--limit N] [--budget tokens]
    Hits per query, project hits first.""",
    "get": """codeparsec memory get <id> [<id> ...]
    Full text with origin, anchors and links.""",
    "neighbors": """codeparsec memory neighbors <id> [--depth 1..2]
    Linked entries (replaces, contradicts, fixes, justifies) and entries on the same files.""",
    "list": """codeparsec memory list [--type …] [--global|--project] [--stale] [--limit N]
    Entries by importance; --stale: only possibly stale ones.""",
    "anchors": """codeparsec memory anchors <file> [<file> ...]
    All entries anchored at these files.""",
    "update": """codeparsec memory update <id> "<new text>" [--title <short>] [--type …] [--tag <t>]...
    New version that replaces the old one; the old one stays readable with get.""",
    "link": """codeparsec memory link <id> <contradicts|replaces|fixes|justifies> <id>""",
    "promote": """codeparsec memory promote <id> [<id> ...]
    Moves project entries to global memory.""",
    "demote": """codeparsec memory demote <id> [<id> ...] [--project <name>]
    Moves global entries into this project (or the named one).""",
    "forget": """codeparsec memory forget <id> [<id> ...]
    Marks entries as deleted.""",
}

USAGE = "\n".join(_LINES.values()) + f"""

IDs may be shortened while they stay unique (at least {en.MIN_PREFIX_CHARS} characters).
Put several texts, queries, IDs or files in one call."""

_LINK_WORDS = {
    "widerspricht": "contradicts", "contradicts": "contradicts",
    "ersetzt": "replaces", "replaces": "replaces",
    "behebt": "fixes", "fixes": "fixes",
    "begründet": "justifies", "begruendet": "justifies", "justifies": "justifies",
}
_LINK_OUT = {"replaces": "replaces", "contradicts": "contradicts", "fixes": "fixes", "justifies": "justifies"}
_LINK_IN = {"replaces": "replaced by", "contradicts": "contradicted by", "fixes": "fixed by",
            "justifies": "justified by"}


class _Usage(Exception):
    pass


def _parse(args: list[str], values: set[str], switches: set[str], repeatable: set[str] = frozenset()
           ) -> tuple[list[str], dict[str, list[str]]]:
    """Positional arguments and flags. After a bare `--` everything is positional."""
    positional: list[str] = []
    flags: dict[str, list[str]] = {}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            positional.extend(args[i + 1:])
            break
        if arg in values:
            if i + 1 >= len(args):
                raise _Usage(f"{arg} needs a value.")
            if arg in flags and arg not in repeatable:
                raise _Usage(f"{arg} may only be given once.")
            flags.setdefault(arg, []).append(args[i + 1])
            i += 2
        elif arg in switches:
            flags[arg] = []
            i += 1
        elif arg.startswith("--") and " " not in arg:
            raise _Usage(f"Unknown option: {arg}")
        else:
            positional.append(arg)
            i += 1
    return positional, flags


def _number(flags: dict[str, list[str]], name: str, default: int, low: int = 1, high: int = 100000) -> int:
    if name not in flags:
        return default
    try:
        value = int(flags[name][0])
    except ValueError:
        raise _Usage(f"{name} needs a number.") from None
    if not low <= value <= high:
        raise _Usage(f"{name} must be between {low} and {high}.")
    return value


def _kind(flags: dict[str, list[str]], default: str | None) -> str | None:
    if "--type" not in flags:
        return default
    word = flags["--type"][0].strip().casefold()
    if word not in tx.KIND_WORDS:
        raise _Usage(f"Unknown type: {flags['--type'][0]}. Known: {tx.TYPE_CHOICES.replace('|', ', ')}.")
    return tx.KIND_WORDS[word]


def _tags(flags: dict[str, list[str]]) -> list[str]:
    tags = [t.strip() for t in flags.get("--tag", []) if t.strip()]
    for tag in tags:
        if tag.startswith((en.SYMBOL_TAG, "auto-memory")):
            raise _Usage(f"The tag {tag!r} is reserved.")
    return list(dict.fromkeys(tags))


def _scope(ctx: Context, flags: dict[str, list[str]]) -> str | None:
    """"project", "global" or None for both."""
    if "--global" in flags and "--project" in flags:
        raise _Usage("--global and --project exclude each other.")
    if "--project" in flags:
        if not ctx.project_id:
            raise MemoryProblem("This session has no project; only global memory exists.")
        return "project"
    return "global" if "--global" in flags else None


def _pool(snap: Snapshot, scope: str | None, kind: str | None) -> list[Entry]:
    return [e for e in snap.live()
            if (kind is None or e.kind == kind)
            and (scope is None or e.is_global == (scope == "global"))]


def _check_text(text: str) -> str | None:
    """Why a text cannot become an entry, or None."""
    if not text:
        return "empty text, nothing saved"
    if len(text) > MAX_TEXT_CHARS:
        return (f"too long ({len(text)} characters, at most {MAX_TEXT_CHARS}), nothing saved: "
                "shorten it to the essentials or split it into several entries")
    return None


def _hit_line(ctx: Context, snap: Snapshot, entry: Entry, stale: bool | None = None) -> str:
    line = f"{snap.short_id(entry.id)}  {en.describe(ctx, entry, stale)}: {entry.headline(HEADLINE_CHARS)}"
    names = list(dict.fromkeys(a.path.rsplit("/", 1)[-1] for a in sorted(entry.anchors, key=lambda a: a.path)))
    if names:
        line += f"  [{', '.join(names[:4])}{', …' if len(names) > 4 else ''}]"
    return line


def _split_limit(project: list, global_: list, limit: int) -> tuple[int, int]:
    """How many project and global rows to show: about 2:1, what one side leaves goes to the other."""
    n_global = min(len(global_), max(limit // 3, limit - len(project)))
    n_project = min(len(project), limit - n_global)
    return n_project, n_global


# ---------------------------------------------------------------------------
# add / update / promote / forget / link
# ---------------------------------------------------------------------------

def _add(ctx: Context, args: list[str]) -> tuple[int, str]:
    texts, flags = _parse(args, {"--type", "--anchor", "--tag", "--title"}, {"--global"}, {"--anchor", "--tag"})
    if not texts:
        raise _Usage("The text is missing.")
    kind = _kind(flags, "insight")
    tags = _tags(flags)
    title = flags["--title"][0].strip() if "--title" in flags else ""
    if title and len(texts) > 1:
        raise _Usage("--title only fits a single text.")
    to_global = "--global" in flags or not ctx.project_id
    named = to_global and ctx.project_id and _names_project(ctx.project_name, [title, *texts])
    if named:
        to_global = False                   # a rule that names this project belongs to it
    target = "" if to_global else ctx.project_id
    try:
        anchors = [en.file_anchor(ctx, given) for given in flags.get("--anchor", [])]
    except MemoryProblem as problem:
        return 1, f"Nothing saved. {problem}"
    snap = en.snapshot(ctx)
    lines: list[str] = []
    added = duplicates = failed = redacted = 0
    commit: str | None = None
    for raw in texts:
        text = raw.strip()
        problem = _check_text(text)
        if problem:
            lines.append(f"{tx.one_line(text, 40) or '(empty)'}: {problem}")
            failed += 1
            continue
        text, masked = redaction.redact(text)
        clean_title, masked_title = redaction.redact(title)
        known = snap.duplicate_of(target, text)
        if known:
            lines.append(f"already exists: {snap.short_id(known)}  ({tx.one_line(text, 60)})")
            duplicates += 1
            continue
        if commit is None:
            commit = en.head_commit(ctx)
        entry = en.create(ctx, snap, project_id=target, kind=kind, text=text, title=clean_title, tags=tags,
                          anchors=anchors, commit=commit)
        line = f"saved: {snap.short_id(entry.id)}  ({tx.KIND_LABEL[kind]}, {en.scope_label(entry)}) {entry.headline(60)}"
        if masked or masked_title:
            line += "  - a secret in the text was masked"
            redacted += 1
        lines.append(line)
        added += 1
    if added and not ctx.project_id:
        lines.append("No project: saved globally.")
    if added and named:
        lines.append(f"Names {ctx.project_name}: saved in project. "
                     "Global: codeparsec memory promote <id>.")
    if added and anchors:
        lines.append("anchored at: " + ", ".join(a.label for a in anchors))
    metrics.record("memory_add", entries=added, duplicates=duplicates, failed=failed, redacted=redacted,
                   anchors=len(anchors) * added)
    return (1 if failed == len(texts) else 0), "\n".join(lines)


def _names_project(name: str, texts: list[str]) -> bool:
    """Whether a text mentions the project by name (as a whole word, case ignored)."""
    if len(name) < 3:
        return False
    pattern = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])", re.IGNORECASE)
    return any(pattern.search(t or "") for t in texts)


def _newest(snap: Snapshot, entry: Entry) -> Entry:
    seen = {entry.id}
    while entry.replaced_by:
        following = snap.entries.get(entry.replaced_by[-1])
        if following is None or following.id in seen:
            break
        seen.add(following.id)
        entry = following
    return entry


def _writable(snap: Snapshot, given: str) -> Entry:
    """A live entry by id, or a MemoryProblem saying why it cannot be changed."""
    entry = snap.resolve(given)
    if entry.deleted:
        raise MemoryProblem(f"{given}: was forgotten.")
    if entry.replaced_by:
        newest = _newest(snap, entry)
        hint = "" if newest.deleted else f" Current: {snap.short_id(newest.id)}."
        raise MemoryProblem(f"{given}: replaced by a newer version.{hint}")
    return entry


def _update(ctx: Context, args: list[str]) -> tuple[int, str]:
    positional, flags = _parse(args, {"--title", "--type", "--tag"}, set(), {"--tag"})
    if len(positional) != 2:
        raise _Usage("update needs exactly one ID and a new text.")
    snap = en.snapshot(ctx)
    old = _writable(snap, positional[0])
    text = positional[1].strip()
    problem = _check_text(text)
    if problem:
        return 1, f"{snap.short_id(old.id)}: {problem}"
    text, masked = redaction.redact(text)
    kind = _kind(flags, old.kind)
    title = redaction.redact(flags["--title"][0].strip())[0] if "--title" in flags else old.node["title"]
    tags = list(dict.fromkeys([*(t for t in old.tags if t != en.AUTO_DELETED_TAG and not t.startswith(en.SYMBOL_TAG)),
                               *_tags(flags)]))
    known = snap.duplicate_of(old.project_id, text)
    if known == old.id and kind == old.kind and title == old.node["title"] and set(tags) <= set(old.tags):
        return 0, f"unchanged: {snap.short_id(old.id)}"
    if known and known != old.id:
        return 1, f"already exists: {snap.short_id(known)}  (nothing changed)"
    entry = en.create(ctx, snap, project_id=old.project_id, kind=kind, text=text, title=title, tags=tags,
                      anchors=_fresh_anchors(ctx, old), commit=en.head_commit(ctx),
                      origin_project=old.node["origin_project"], replaces=[old.id])
    line = f"updated: {snap.short_id(entry.id)} replaces {snap.short_id(old.id)}"
    if masked:
        line += "  - a secret in the text was masked"
    metrics.record("memory_update", entries=1)
    return 0, line


def _fresh_anchors(ctx: Context, old: Entry) -> list[en.Anchor]:
    """The anchors of an entry for its new version: files of this project at their current content."""
    out: list[en.Anchor] = []
    for anchor in old.anchors:
        digest = None
        if anchor.table == "CodeFile" and anchor.project_id == ctx.project_id and ctx.project_root is not None:
            digest = en.content_hash(ctx.project_root / anchor.path)
        symbols = old.symbols(anchor.path) if anchor.table == "CodeFile" else [anchor.symbol]
        for symbol in symbols or [""]:
            out.append(en.Anchor(anchor.table, anchor.node_id, anchor.project_id, anchor.path, symbol,
                                 digest or anchor.anchor_hash, anchor.confidence))
    return out


def _carried_anchors(old: Entry) -> list[en.Anchor]:
    """The anchors of an entry unchanged, symbols included."""
    out: list[en.Anchor] = []
    for anchor in old.anchors:
        symbols = old.symbols(anchor.path) if anchor.table == "CodeFile" else [anchor.symbol]
        for symbol in symbols or [""]:
            out.append(en.Anchor(anchor.table, anchor.node_id, anchor.project_id, anchor.path, symbol,
                                 anchor.anchor_hash, anchor.confidence))
    return out


def _each(ctx: Context, given: list[str], action) -> tuple[int, str]:
    """Run `action(snap, id)` for every id; a problem with one id does not stop the others."""
    if not given:
        raise _Usage("The ID is missing.")
    snap = en.snapshot(ctx)
    lines: list[str] = []
    failed = 0
    for one in given:
        try:
            lines.append(action(snap, one))
        except MemoryProblem as problem:
            lines.append(str(problem))
            failed += 1
    return (1 if failed == len(given) else 0), "\n".join(lines)


def _promote(ctx: Context, args: list[str]) -> tuple[int, str]:
    ids, _ = _parse(args, set(), set())

    def one(snap: Snapshot, given: str) -> str:
        old = _writable(snap, given)
        if old.is_global:
            raise MemoryProblem(f"{given}: is already global.")
        known = snap.duplicate_of("", old.text)
        if known:
            raise MemoryProblem(f"{given}: already global as {snap.short_id(known)}; nothing changed.")
        entry = en.create(
            ctx, snap, project_id="", kind=old.kind, text=old.text, title=old.node["title"],
            tags=[t for t in old.tags if not t.startswith(en.SYMBOL_TAG)], anchors=_carried_anchors(old),
            commit=old.node["valid_from_commit"], author=old.node["author"],
            origin_session=old.node["origin_session"],
            origin_project=old.node["origin_project"] or old.project_id, replaces=[old.id])
        return f"promoted: {snap.short_id(entry.id)} (global) replaces {snap.short_id(old.id)}"

    code, out = _each(ctx, ids, one)
    metrics.record("memory_promote", entries=len(ids))
    return code, out


def _demote(ctx: Context, args: list[str]) -> tuple[int, str]:
    ids, flags = _parse(args, {"--project"}, set())
    if "--project" in flags:
        wanted = flags["--project"][0]
        found = projects.Registry().by_name(wanted)
        if found is None:
            raise MemoryProblem(f"Unknown project: {wanted}")
        target, label = found.id, found.name
    elif ctx.project_id:
        target, label = ctx.project_id, ctx.project_name
    else:
        raise MemoryProblem("This session has no project; name one with --project <name>.")

    def one(snap: Snapshot, given: str) -> str:
        old = _writable(snap, given)
        if not old.is_global:
            raise MemoryProblem(f"{given}: is already in a project.")
        known = snap.duplicate_of(target, old.text)
        if known:
            raise MemoryProblem(f"{given}: already in {label} as {snap.short_id(known)}; nothing changed.")
        entry = en.create(
            ctx, snap, project_id=target, kind=old.kind, text=old.text, title=old.node["title"],
            tags=[t for t in old.tags if not t.startswith(en.SYMBOL_TAG)], anchors=_carried_anchors(old),
            commit=old.node["valid_from_commit"], author=old.node["author"],
            origin_session=old.node["origin_session"], origin_project=old.node["origin_project"] or target,
            replaces=[old.id])
        return f"demoted: {snap.short_id(entry.id)} ({label}) replaces {snap.short_id(old.id)}"

    code, out = _each(ctx, ids, one)
    if target != ctx.project_id:
        en.invalidate(ctx.store)        # `create` put the entries into this project's view
    metrics.record("memory_demote", entries=len(ids))
    return code, out


def _forget(ctx: Context, args: list[str]) -> tuple[int, str]:
    ids, _ = _parse(args, set(), set())

    def one(snap: Snapshot, given: str) -> str:
        entry = snap.resolve(given)
        if entry.deleted:
            raise MemoryProblem(f"{given}: was already forgotten.")
        en.forget(ctx, snap, entry)
        return f"forgotten: {snap.short_id(entry.id)}  ({entry.headline(60)})"

    code, out = _each(ctx, ids, one)
    metrics.record("memory_forget", entries=len(ids))
    return code, out


def _link(ctx: Context, args: list[str]) -> tuple[int, str]:
    positional, _ = _parse(args, set(), set())
    if len(positional) != 3:
        raise _Usage("link needs: <id> <contradicts|replaces|fixes|justifies> <id>.")
    kind = _LINK_WORDS.get(positional[1].strip().casefold())
    if kind is None:
        raise _Usage(f"Unknown link: {positional[1]}. Known: contradicts, replaces, fixes, justifies.")
    snap = en.snapshot(ctx)
    src, dst = snap.resolve(positional[0]), snap.resolve(positional[2])
    for given, entry in ((positional[0], src), (positional[2], dst)):
        if entry.deleted:
            raise MemoryProblem(f"{given}: was forgotten.")
    if src.id == dst.id:
        raise MemoryProblem("An entry cannot be linked to itself.")
    if kind == "replaces" and src.id in _history(snap, dst):
        raise MemoryProblem(f"{positional[2]} is itself a newer version of {positional[0]}; that would make a cycle.")
    en.link(ctx, snap, kind, src, dst)
    line = f"linked: {snap.short_id(src.id)} {_LINK_OUT[kind]} {snap.short_id(dst.id)}"
    if kind == "replaces":
        line += f"  ({snap.short_id(dst.id)} no longer appears in search, digest and recall)"
    return 0, line


def _history(snap: Snapshot, entry: Entry) -> set[str]:
    """Ids of everything an entry replaces, directly or over older versions."""
    seen: set[str] = set()
    todo = list(entry.replaces)
    while todo:
        one = todo.pop()
        if one not in seen and one in snap.entries:
            seen.add(one)
            todo.extend(snap.entries[one].replaces)
    return seen


# ---------------------------------------------------------------------------
# search / list / get / neighbors / anchors
# ---------------------------------------------------------------------------

def _search(ctx: Context, args: list[str]) -> tuple[int, str]:
    queries, flags = _parse(args, {"--type", "--limit", "--budget"}, {"--global", "--project"})
    if not queries:
        raise _Usage("The search terms are missing.")
    limit = _number(flags, "--limit", DEFAULT_SEARCH_LIMIT, 1, 200)
    budget = max(MIN_QUERY_CHARS, _number(flags, "--budget", DEFAULT_BUDGET) * 4 // len(queries))
    snap = en.snapshot(ctx)
    pool = _pool(snap, _scope(ctx, flags), _kind(flags, None))
    now = ctx.now()
    blocks: list[str] = []
    total = 0
    cut = False
    for query in queries:
        groups = tx.query_groups(query)
        hits = rank.search(snap, now, groups, pool)
        if not hits:
            why = "" if groups else " (the query holds only stop words)"
            blocks.append(f"== \"{query}\": no hits{why}")
            continue
        project = [h for h in hits if not h[0].is_global]
        global_ = [h for h in hits if h[0].is_global]
        n_project, n_global = _split_limit(project, global_, limit)
        shown = project[:n_project] + global_[:n_global]
        lines: list[str] = []
        used = 0
        for entry, *_ in shown:
            line = _hit_line(ctx, snap, entry)
            if lines and used + len(line) > budget:
                break
            lines.append(line)
            used += len(line) + 1
            cut = cut or len(tx.one_line(entry.node["title"] or entry.text)) > HEADLINE_CHARS or bool(entry.node["title"])
        count = f"{len(hits)} {'hit' if len(hits) == 1 else 'hits'}" if len(lines) == len(hits) else f"{len(lines)} of {len(hits)} hits"
        block = f"== \"{query}\": {count}\n" + "\n".join(lines)
        if len(lines) < len(hits):
            block += f"\n… {len(hits) - len(lines)} more with --limit{' or --budget' if len(lines) < len(shown) else ''}"
        blocks.append(block)
        total += len(lines)
    out = "\n\n".join(blocks)
    if cut:
        out += "\n\nFull: codeparsec memory get <id> [<id> ...]"
    metrics.record("memory_search", queries=len(queries), hits=total, out_chars=len(out))
    return 0, out


def _list(ctx: Context, args: list[str]) -> tuple[int, str]:
    positional, flags = _parse(args, {"--type", "--limit"}, {"--global", "--project", "--stale"})
    if positional:
        raise _Usage(f"list takes no further arguments: {positional[0]}")
    limit = _number(flags, "--limit", DEFAULT_LIST_LIMIT, 1, 1000)
    snap = en.snapshot(ctx)
    pool = rank.by_prior(snap, ctx.now(), _pool(snap, _scope(ctx, flags), _kind(flags, None)))
    only_stale = "--stale" in flags
    if only_stale:
        pool = [e for e in pool if en.stale_reasons(ctx, e)]
    if not pool:
        return 0, "No possibly stale entries." if only_stale else "No entries."
    n_project = sum(1 for e in pool if not e.is_global)
    where = []
    if n_project:
        where.append(f"project {ctx.project_name or ctx.project_id}: {n_project}")
    if len(pool) - n_project:
        where.append(f"global: {len(pool) - n_project}")
    head = f"{len(pool)} {'possibly stale ' if only_stale else ''}{'entry' if len(pool) == 1 else 'entries'} ({', '.join(where)})"
    lines = [_hit_line(ctx, snap, e, True if only_stale else None) for e in pool[:limit]]
    if len(pool) > limit:
        lines.append(f"… {len(pool) - limit} more with --limit")
    return 0, head + "\n" + "\n".join(lines)


def _date(stamp: str) -> str:
    moment = tx.parse_stamp(stamp)
    return time.strftime("%d.%m.%Y", time.localtime(moment)) if moment is not None else "?"


def _links_of(snap: Snapshot, entry: Entry) -> list[tuple[str, Entry]]:
    """(relation as seen from the entry, other entry) for every link, forgotten ends left out."""
    out: list[tuple[str, Entry]] = []
    for kind, src, dst in snap.links:
        if src == entry.id:
            relation, other = _LINK_OUT[kind], snap.entries[dst]
        elif dst == entry.id:
            relation, other = _LINK_IN[kind], snap.entries[src]
        else:
            continue
        if not other.deleted:
            out.append((relation, other))
    return out


def _full(ctx: Context, snap: Snapshot, entry: Entry) -> str:
    node = entry.node
    if entry.is_global:
        origin = node["origin_project"]
        name = ctx.project_name if origin and origin == ctx.project_id and ctx.project_name else origin
        scope = f"global (from {name})" if name else "global"
    else:
        scope = f"project {ctx.project_name or entry.project_id}"
    head = [snap.short_id(entry.id), tx.KIND_LABEL.get(entry.kind, entry.kind), scope]
    if node["author"]:
        head.append(f"by {node['author']}")
    head.append(f"{tx.age(ctx.now() - entry.created)} ({_date(node['created_at'])})")
    lines = ["== " + " · ".join(head)]
    if entry.replaced_by:
        newest = _newest(snap, entry)
        lines.append("Outdated: replaced by " + ", ".join(snap.short_id(i) for i in entry.replaced_by)
                     + (f" (current: {snap.short_id(newest.id)})" if newest.id not in entry.replaced_by else ""))
    reasons = en.stale_reasons(ctx, entry)
    if reasons:
        lines.append(f"{tx.STALE_MARK.capitalize()}: {', '.join(reasons)}")
    if node["title"]:
        lines.append(f"Title: {node['title']}")
    lines.append(entry.text)
    if entry.visible_tags:
        lines.append("Tags: " + ", ".join(entry.visible_tags))
    if entry.anchors:
        changed = {r.rsplit(" ", 1)[0] for r in reasons}
        lines.append("Anchors: " + ", ".join(
            label + (" (stale?)" if label.split("::", 1)[0] in changed else "") for label in entry.anchor_labels()))
    if node["valid_from_commit"]:
        lines.append(f"Valid from commit: {node['valid_from_commit'][:12]}")
    related = [(relation, other) for relation, other in _links_of(snap, entry) if relation != "replaced by"]
    if related:
        lines.append("Links: " + "; ".join(f"{relation} {snap.short_id(other.id)}" for relation, other in related))
    tail = []
    if node["origin_session"]:
        tail.append(f"Session: {node['origin_session']}")
    tail.append(f"Uses: {node['uses']}")
    lines.append("   ".join(tail))
    return "\n".join(lines)


def _get(ctx: Context, args: list[str]) -> tuple[int, str]:
    ids, _ = _parse(args, set(), set())
    if not ids:
        raise _Usage("The ID is missing.")
    snap = en.snapshot(ctx)
    blocks: list[str] = []
    failed = 0
    seen: set[str] = set()
    for given in ids:
        try:
            entry = snap.resolve(given)
            if entry.deleted:
                raise MemoryProblem(f"{given}: was forgotten.")
        except MemoryProblem as problem:
            blocks.append(str(problem))
            failed += 1
            continue
        if entry.id in seen:
            continue
        seen.add(entry.id)
        en.count_use(ctx, snap, entry)
        blocks.append(_full(ctx, snap, entry))
    metrics.record("memory_get", entries=len(seen), failed=failed)
    return (1 if failed == len(ids) else 0), "\n\n".join(blocks)


def _adjacent(snap: Snapshot, entry: Entry) -> list[tuple[str, Entry]]:
    out = _links_of(snap, entry)
    files = {(a.table, a.node_id): a.path for a in entry.anchors}
    if files:
        for other in snap.live():
            if other.id == entry.id:
                continue
            shared = sorted({files[(a.table, a.node_id)] for a in other.anchors if (a.table, a.node_id) in files})
            if shared:
                out.append((f"same file {', '.join(shared)}", other))
    return out


def _neighbors(ctx: Context, args: list[str]) -> tuple[int, str]:
    positional, flags = _parse(args, {"--depth"}, set())
    if len(positional) != 1:
        raise _Usage("neighbors needs exactly one ID.")
    depth = _number(flags, "--depth", 1, 1, 2)
    snap = en.snapshot(ctx)
    start = snap.resolve(positional[0])
    if start.deleted:
        raise MemoryProblem(f"{positional[0]}: was forgotten.")
    seen = {start.id}
    lines: list[str] = []
    frontier = [start]
    for distance in range(1, depth + 1):
        following: list[Entry] = []
        for origin in frontier:
            for relation, other in _adjacent(snap, origin):
                if other.id in seen:
                    continue
                seen.add(other.id)
                following.append(other)
                via = f" (via {snap.short_id(origin.id)})" if distance > 1 else ""
                state = "" if other.live else ", outdated"
                lines.append(f"{'  ' * (distance - 1)}{relation}{via}: {snap.short_id(other.id)}  "
                             f"{en.describe(ctx, other)}{state}: {other.headline(90)}")
        frontier = following
    head = f"== Neighbors of {snap.short_id(start.id)} ({start.headline(60)})"
    return 0, head + "\n" + ("\n".join(lines) if lines else "none")


def _anchors(ctx: Context, args: list[str]) -> tuple[int, str]:
    files, _ = _parse(args, set(), set())
    if not files:
        raise _Usage("The file is missing.")
    snap = en.snapshot(ctx)
    blocks: list[str] = []
    failed = 0
    for given in files:
        try:
            rel, _ = en.relative_path(ctx, given)
        except MemoryProblem as problem:
            blocks.append(f"== {given}\n{problem}")
            failed += 1
            continue
        found = entries_at(ctx, snap, rel)
        if not found:
            blocks.append(f"== {rel}: no entries")
            continue
        lines = []
        for entry in found:
            symbols = entry.symbols(next(a.path for a in entry.anchors if _same_path(a.path, rel)))
            lines.append(_hit_line(ctx, snap, entry).split("  [", 1)[0]
                         + (f"  (symbol: {', '.join(symbols)})" if symbols else ""))
        blocks.append(f"== {rel}: {len(found)} {'entry' if len(found) == 1 else 'entries'}\n" + "\n".join(lines))
    return (1 if failed == len(files) else 0), "\n\n".join(blocks)


def _same_path(a: str, b: str) -> bool:
    return a == b or (os.name == "nt" and a.casefold() == b.casefold())


def entries_at(ctx: Context, snap: Snapshot, rel: str) -> list[Entry]:
    """Live entries anchored at a file of the session's project (path relative to its root), most important first.

    This is the lookup an impact query for a file uses.
    """
    found = [e for e in snap.live()
             if any(a.project_id == ctx.project_id and _same_path(a.path, rel) for a in e.anchors)]
    return rank.by_prior(snap, ctx.now(), found)


_COMMANDS = {"add": _add, "search": _search, "get": _get, "neighbors": _neighbors, "list": _list,
             "anchors": _anchors, "update": _update, "link": _link, "promote": _promote,
             "demote": _demote, "forget": _forget}


def run(ctx: Context, args: list[str]) -> tuple[int, str]:
    """Run `codeparsec memory <args>` and return (exit code, text for the model)."""
    if not args or args[0] in ("help", "--help", "-h"):
        return (0 if args else 2), USAGE
    name = args[0]
    handler = _COMMANDS.get(name)
    if handler is None:
        return 2, f"Unknown command: memory {name}\n\n{USAGE}"
    with en.LOCK:
        try:
            return handler(ctx, args[1:])
        except _Usage as problem:
            return 2, f"{problem}\n\n{_LINES[name]}"
        except MemoryProblem as problem:
            return 1, str(problem)
        except StoreError as problem:
            en.forget_snapshot(ctx)
            return 1, f"The memory database reports an error: {problem}"
