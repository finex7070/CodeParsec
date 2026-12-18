"""`codeparsec code outline` and `codeparsec code read`. Both take several targets in one call."""
from __future__ import annotations

import os
from pathlib import Path

from .. import metrics
from . import outline as ol

USAGE = """codeparsec code outline <file> [<file> ...] [--public] [--types] [--match <text>] [--from <line>] [--budget <tokens>]
    Types and signatures with line numbers, no bodies.
    --public   public members only        --types   types only
    --match    only members whose signature contains the text (also as --grep)
    --from     continue from this line (after a cut)

codeparsec code read <file>::<symbol> [<file>::<symbol> ...] [--all] [--grep <text>] [--budget <tokens>]
codeparsec code read <file> <symbol> [<symbol> ...]
    Single methods or classes verbatim.
    <symbol>: Name | Type.Name | Name(int,string) | Name:LINE        --all   print all when several match
    Markdown (.md): the outline lists headings; <symbol> is a heading (or part of it), read with its subsections
    --grep    only matching lines in the symbol, with line numbers (text or regex; --context N lines around, default 1)
codeparsec code read <file> --grep <text> [--context <N>]
    Hits in the whole file, each under the symbol that holds it.

Put several files and symbols in one call."""

DEFAULT_BUDGET = 6000          # tokens for the whole call, estimated as characters / 4
# An unfiltered outline above this size costs more than a targeted search would: the types with their member
# counts come instead, and the model narrows with --match, --public or --from.
OVERVIEW_ABOVE = 8000
_VALUE_FLAGS = {"--match", "--from", "--budget", "--grep", "--context"}


def _split(args: list[str]) -> tuple[list[str], dict[str, str | bool]]:
    targets: list[str] = []
    flags: dict[str, str | bool] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a in _VALUE_FLAGS:
            if i + 1 >= len(args):
                raise ValueError(f"Missing value after {a}.")
            flags[a] = args[i + 1]
            i += 2
        elif a.startswith("--"):
            flags[a] = True
            i += 1
        else:
            targets.append(a)
            i += 1
    return targets, flags


def _int(flags: dict, name: str, default: int) -> int:
    try:
        return max(1, int(flags.get(name, default)))
    except (TypeError, ValueError):
        raise ValueError(f"{name} needs a number.")


def _resolve(cwd: str, target: str) -> Path:
    p = Path(target)
    return p if p.is_absolute() else Path(cwd) / p


def _header(target: str, parsed: ol.Parsed) -> str:
    note = ", with parse errors, the outline may be incomplete" if parsed.has_error else ""
    return f"== {target} ({parsed.lines} lines, {len(parsed.data)} chars{note})"


def outline(args: list[str], cwd: str) -> tuple[int, str]:
    targets, flags = _split(args)
    if not targets:
        return 2, USAGE
    budget_chars = _int(flags, "--budget", DEFAULT_BUDGET) * 4
    per_file = max(800, budget_chars // len(targets))
    blocks: list[str] = []
    failed = 0
    raw_total = out_total = 0
    for target in targets:
        path = _resolve(cwd, target)
        try:
            parsed = ol.parse(path)
        except ol.Unsupported as exc:
            blocks.append(f"== {target}\n{exc}")
            failed += 1
            continue
        except OSError as exc:
            blocks.append(f"== {target}\nUnreadable: {exc.strerror or exc}")
            failed += 1
            continue
        opts = ol.OutlineOptions(
            public_only=bool(flags.get("--public")), types_only=bool(flags.get("--types")),
            match=str(flags["--match"]) if "--match" in flags else None,
            from_line=_int(flags, "--from", 1), max_chars=per_file)
        text, cont = ol.render_outline(parsed, opts)
        filtered = any(f in flags for f in ("--public", "--types", "--match", "--from", "--budget"))
        if not filtered and len(text) > OVERVIEW_ABOVE:
            block = _header(target, parsed) + "\n" + _overview(parsed, target, per_file)
            blocks.append(block)
            raw_total += len(parsed.data)
            out_total += len(block)
            continue
        block = _header(target, parsed) + "\n" + (text or "(no matching entries)")
        if cont is not None:
            block += f"\n… cut. Continue: codeparsec code outline {target} --from {cont}  (or --public, --types, --match)"
        blocks.append(block)
        raw_total += len(parsed.data)
        out_total += len(block)
    metrics.record("code_outline", files=len(targets), failed=failed, raw_chars=raw_total, out_chars=out_total)
    return (1 if failed == len(targets) else 0), "\n\n".join(blocks)


def _overview(parsed: ol.Parsed, target: str, max_chars: int) -> str:
    """Types with line ranges and member counts, for a file whose full outline would be too long."""
    members = [e for e in parsed.entries if not e.is_type and e.kind != "namespace"]
    lines = []
    used = 0
    for entry in parsed.entries:
        if not entry.is_type:
            continue
        count = sum(1 for m in members if entry.start <= m.start <= entry.end and m.depth == entry.depth + 1)
        line = f"{'  ' * entry.depth}{entry.start}-{entry.end} {parsed.collector.attr_prefix(entry)}{entry.sig}  [{count} {'member' if count == 1 else 'members'}]"
        if used + len(line) > max_chars and lines:
            lines.append("…")
            break
        lines.append(line)
        used += len(line) + 1
    lines.append(f"{len(members)} members, too long; types only. Narrow: "
                 f"codeparsec code outline {target} --match <text> | --public | --from <line>, "
                 f"or codeparsec code read {target}::<symbol>")
    return "\n".join(lines)


def _read_targets(targets: list[str], cwd: str) -> list[tuple[str, str]]:
    """Pairs of (file, symbol). Accepts `file::symbol` and `file symbol symbol ...`."""
    pairs: list[tuple[str, str]] = []
    current: str | None = None
    for t in targets:
        if "::" in t:
            file, symbol = t.split("::", 1)
            current = file
            pairs.append((file, symbol))
        elif current is None or (ol.supported(t) and os.path.isfile(_resolve(cwd, t))):
            current = t
        else:
            pairs.append((current, t))
    return pairs


def _grep_symbol(parsed: ol.Parsed, entry, match, context: int, max_chars: int) -> str:
    from .. import grepping
    text = parsed.data.decode("utf-8", "replace").split("\n")
    chosen = grepping.lines(text[entry.start - 1:entry.end], match, context, first=entry.start)
    body, cut_at = grepping.render(chosen, max_chars)
    hits = sum(1 for n in chosen if n is not None and match(n[1]))
    head = f"# {entry.start}-{entry.end} {entry.kind} {entry.names[0]}, {hits} matching lines"
    if not chosen:
        return f"{head}"
    tail = f"\n# … cut at line {cut_at}" if cut_at else ""
    return f"{head}\n{body}{tail}"


def _grep_file(file: str, parsed: ol.Parsed, match, context: int, max_chars: int) -> str:
    """Hits in the whole file, grouped under the innermost symbol that holds them."""
    from .. import grepping
    text = parsed.data.decode("utf-8", "replace").split("\n")
    chosen = grepping.lines(text, match, context)
    hits = sum(1 for n in chosen if n is not None and match(n[1]))
    out = [f"== {file} --grep: {hits} matching lines"]
    used = len(out[0])
    current = None
    for item in chosen:
        if item is None:
            continue
        n, line = item
        holders = [e for e in parsed.entries if e.start <= n <= e.end and not e.kind == "namespace"]
        owner = max(holders, key=lambda e: (e.depth, e.start)) if holders else None
        if owner is not current:
            label = f"# {owner.start}-{owner.end} {owner.kind} {owner.names[0]}" if owner else "# (outside symbols)"
            out.append(label)
            used += len(label) + 1
            current = owner
        row = f"{n}: {line}"
        if used + len(row) + 1 > max_chars:
            out.append(f"# … cut at line {n}; search narrower or raise --budget")
            break
        out.append(row)
        used += len(row) + 1
    return "\n".join(out)


def read(args: list[str], cwd: str) -> tuple[int, str]:
    targets, flags = _split(args)
    grep = str(flags["--grep"]) if "--grep" in flags else None
    if grep is not None:
        from .. import grepping
        match = grepping.matcher(grep)
        try:
            context = max(0, min(20, int(flags.get("--context", 1))))
        except (TypeError, ValueError):
            raise ValueError("--context needs a number.")
        whole = [t for t in targets if "::" not in t and ol.supported(t) and os.path.isfile(_resolve(cwd, t))]
        if whole and len(whole) == len(targets):
            budget_chars = _int(flags, "--budget", DEFAULT_BUDGET) * 4
            blocks = []
            for file in whole:
                try:
                    blocks.append(_grep_file(file, ol.parse(_resolve(cwd, file)), match, context, max(1200, budget_chars // len(whole))))
                except (ol.Unsupported, OSError) as exc:
                    blocks.append(f"== {file}\n{exc}")
            metrics.record("code_read", symbols=0, failed=0, out_chars=sum(len(b) for b in blocks), grep=True)
            return 0, "\n\n".join(blocks)
    else:
        match = None
        context = 0
    pairs = _read_targets(targets, cwd)
    if not pairs:
        return 2, USAGE
    budget_chars = _int(flags, "--budget", DEFAULT_BUDGET) * 4
    per_symbol = max(1200, budget_chars // len(pairs))
    cache: dict[str, ol.Parsed | str] = {}
    blocks: list[str] = []
    failed = 0
    out_total = 0
    for file, symbol in pairs:
        if file not in cache:
            try:
                cache[file] = ol.parse(_resolve(cwd, file))
            except ol.Unsupported as exc:
                cache[file] = str(exc)
            except OSError as exc:
                cache[file] = f"Unreadable: {exc.strerror or exc}"
        parsed = cache[file]
        label = f"== {file}::{symbol}"
        if isinstance(parsed, str):
            blocks.append(f"{label}\n{parsed}")
            failed += 1
            continue
        hits = ol.find(parsed, symbol)
        if not hits:
            blocks.append(f"{label}\nNo symbol with this name. List: codeparsec code outline {file}")
            failed += 1
        elif len(hits) > 1 and not flags.get("--all"):
            lines = [f"{label}\n{len(hits)} matches. Be more specific: Type.Name, Name(types) or Name:LINE, or --all:"]
            lines += [f"  {e.start}-{e.end} {e.sig}" for e in hits]
            blocks.append("\n".join(lines))
            failed += 1
        else:
            share = max(1200, per_symbol // len(hits))
            if match is not None:
                blocks.append(label + "\n" + "\n".join(_grep_symbol(parsed, e, match, context, share) for e in hits))
            else:
                blocks.append(label + "\n" + "\n".join(ol.render_symbol(parsed, e, share) for e in hits))
        out_total += len(blocks[-1])
    metrics.record("code_read", symbols=len(pairs), failed=failed, out_chars=out_total)
    return (1 if failed == len(pairs) else 0), "\n\n".join(blocks)


def run(args: list[str], cwd: str) -> tuple[int, str]:
    sub = args[0] if args else ""
    try:
        if sub == "outline":
            return outline(args[1:], cwd)
        if sub == "read":
            return read(args[1:], cwd)
    except ValueError as exc:
        return 2, str(exc)
    return 2, USAGE
