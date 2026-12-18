"""Text for the model: the sequence of bundles and markers, the overview and the sum line."""
from __future__ import annotations

from .bundle import FOLD_KEEP_COUNT, FOLD_MIN_RUN, LOW, Bundle, Bundler, First, Gap, Repeat
from .formats import LEVELS, RANK, UNKNOWN

OVERVIEW_TOP = 30               # bundles in the overview
SUM_TOP = 12                    # bundles named in the sum line
MARKER_IDS = 10                 # ids named in one marker line
FOLD_SAMPLE_CHARS = 80
LEVEL_NAME = {**{name: name for name in LEVELS}, UNKNOWN: "unknown"}


def counted(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def lines_text(first: int, last: int) -> str:
    return f"line {first}" if first >= last else f"lines {first}–{last}"


def fold(bundler: Bundler, min_run: int = FOLD_MIN_RUN) -> tuple[list, set[str]]:
    """Fold sections of one-line entries below warning that do not bundle into one gap each.

    Returns the new sequence and the ids of the bundles whose first occurrence is inside a fold.
    Foldable are first occurrences of one-line bundles below warning seen fewer than
    `FOLD_KEEP_COUNT` times, and marker groups that name only one-line bundles below warning (in
    Unity Editor logs such markers sit between almost all unique lines). A section is folded when
    it would otherwise take at least `min_run` lines of output. Multi-line entries, frequent
    bundles and everything from warning upwards always stay.
    """
    by_id = {bundle.id: bundle for bundle in bundler.bundles.values()}
    out: list = []
    hidden: set[str] = set()
    run: list[First | Repeat] = []

    def noise(bundle: Bundle) -> bool:
        return bundle.single and bundle.level in LOW

    def flush() -> None:
        firsts = [item.bundle for item in run if isinstance(item, First)]
        if len(run) >= min_run and firsts:
            involved = firsts + [by_id[ident] for item in run if isinstance(item, Repeat) for ident in item.counts]
            count = len(firsts) + sum(sum(item.counts.values()) for item in run if isinstance(item, Repeat))
            start = run[0].bundle.start if isinstance(run[0], First) else run[0].first_line
            end = run[-1].bundle.end if isinstance(run[-1], First) else run[-1].last_line
            out.append(Gap("fold", count, start, end, run[0].index, firsts[0].shown[0][:FOLD_SAMPLE_CHARS],
                           all(bundle.level == UNKNOWN for bundle in involved)))
            hidden.update(bundle.id for bundle in firsts)
        else:
            out.extend(run)
        run.clear()

    for item in bundler.sequence:
        if isinstance(item, First):
            foldable = noise(item.bundle) and item.bundle.count < FOLD_KEEP_COUNT
        else:
            foldable = isinstance(item, Repeat) and all(noise(by_id[ident]) for ident in item.counts)
        if foldable:
            run.append(item)
        else:
            flush()
            out.append(item)
    flush()
    return out, hidden


def _first(bundle: Bundle) -> str:
    note = lines_text(bundle.start, bundle.end)
    if bundle.count > 1:
        note += f"; ×{bundle.count}{' similar' if bundle.varied else ''}, last line {bundle.last_line}"
        if bundle.last_time:
            note += f", {bundle.last_time}"
    return "\n".join([f"[{bundle.id}] {bundle.shown[0]} ({note})", *("  " + line for line in bundle.shown[1:])])


def _repeat(item: Repeat, hidden: set[str]) -> str:
    counts = [(ident, count) for ident, count in item.counts.items() if ident not in hidden]
    parts = [f"↻ {ident} ×{count}" if count > 1 else f"↻ {ident}" for ident, count in counts[:MARKER_IDS]]
    if len(counts) > MARKER_IDS:
        parts.append(f"… {len(counts) - MARKER_IDS} more ids ×{sum(c for _, c in counts[MARKER_IDS:])}")
    folded = sum(count for ident, count in item.counts.items() if ident in hidden)
    if folded:
        parts.append(f"↻ ×{folded} from folded lines")
    note = lines_text(item.first_line, item.last_line)
    if item.time:
        note += f", until {item.time}"
    return f"{', '.join(parts)} ({note})"


def _gap(item: Gap) -> str:
    where = lines_text(item.first_line, item.last_line)
    if item.kind == "fold":
        what = "without level" if item.unknown_only else "below warning"
        return f'… {item.count} lines {what} hidden ({where}), e.g. "{item.sample}"'
    return f"… {item.count} more distinct entries not listed one by one ({where}); narrow with --match, --level or --since"


def sequence(items: list, limit: int, hidden: set[str] = frozenset()) -> tuple[list[str], int | None]:
    """Rendered items in file order up to `limit` characters, and the entry number to continue from
    when the limit cut the output. `hidden` are the ids `fold` took out of sight."""
    out: list[str] = []
    used = 0
    previous = None
    for item in items:
        if isinstance(item, First):
            text = _first(item.bundle)
        elif isinstance(item, Repeat):
            if (isinstance(previous, First) and list(item.counts) == [previous.bundle.id]
                    and previous.bundle.count == 1 + item.counts[previous.bundle.id]):
                previous = item             # all repeats follow the first occurrence directly: its line says it all
                continue
            text = _repeat(item, hidden)
        else:
            text = _gap(item)
        if out and used + len(text) + 1 > limit:
            return out, item.index
        out.append(text)
        used += len(text) + 1
        previous = item
    return out, None


def overview(bundler: Bundler, limit: int) -> list[str]:
    """The most frequent bundles, without the order in the file."""
    ranked = sorted(bundler.bundles.values(), key=lambda b: (-b.count, b.start))
    out: list[str] = []
    used = 0
    for bundle in ranked[:OVERVIEW_TOP]:
        text = f"[{bundle.id}] ×{bundle.count} {lines_text(bundle.start, bundle.last_line)}: {bundle.shown[0][:200]}"
        if bundle.frame:
            text += f"\n    @ {bundle.frame}"
        if out and used + len(text) + 1 > limit:
            break
        out.append(text)
        used += len(text) + 1
    more = len(ranked) - len(out)
    if more > 0:
        out.append(f"… {more} more bundles with {sum(b.count for b in ranked[len(out):])} entries in total; "
                   "narrow with --level, --only or --match")
    return out


def level_counts(counts: dict[str, int]) -> str:
    order = [*reversed(LEVELS), UNKNOWN]
    return ", ".join(f"{LEVEL_NAME[name]} {counts[name]}" for name in order if counts.get(name))


def sum_line(bundler: Bundler) -> str:
    """The bundles with their totals, the most severe and most frequent first."""
    ranked = sorted(bundler.bundles.values(), key=lambda b: (-RANK.get(b.level, -1), -b.count, b.start))
    parts = [f"{b.id} ×{b.count}" for b in ranked[:SUM_TOP]]
    if len(ranked) > SUM_TOP:
        parts.append(f"… {len(ranked) - SUM_TOP} more bundles")
    return f"Sum: {', '.join(parts)} ({counted(bundler.entries, 'entry', 'entries')} in {counted(len(ranked), 'bundle', 'bundles')})"
