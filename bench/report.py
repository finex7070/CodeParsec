"""Turns a results file of `run.py` into a Markdown report: one table per model, totals, the relative
difference between the variants, a plain list of where the plugin is better or worse, and a section
of its own for the delta-read scenarios."""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
NOTABLE = 0.10      # relative differences below this are called "about equal"; single runs vary more than that

METRICS = [                                  # key, column title, getter
    ("api_calls", "API calls", lambda r: r["api_calls"]),
    ("cache_read", "cache read", lambda r: r["tokens"]["cache_read"]),
    ("cache_creation", "cache write", lambda r: r["tokens"]["cache_creation"]),
    ("output", "output", lambda r: r["tokens"]["output"]),
    ("max_context", "largest context", lambda r: r["max_context"]),
    ("tool_result_chars", "tool results (chars)", lambda r: r["tool_result_chars"]),
    ("cost_usd", "cost (USD)", lambda r: r["cost_usd"] or 0.0),
]
# Which variant each variant is compared with.
BASELINE = {"plugin": "ohne", "plugin+delta": "plugin"}


def num(value: float, key: str = "") -> str:
    if key == "cost_usd":
        return f"{value:.4f}"
    return f"{round(value):,}"


def rel(new: float, old: float) -> str:
    if not old:
        return "–"
    return f"{(new - old) / old * 100:+.0f} %"


def with_plugin(variant: str) -> bool:
    return variant.startswith("plugin")


def cell(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Median of every metric over the runs of one task, model and variant."""
    out: dict[str, Any] = {key: statistics.median(get(r) for r in runs) for key, _, get in METRICS}
    out["passed"] = sum(1 for r in runs if r["passed"])
    out["n"] = len(runs)
    out["runs"] = runs
    return out


def sequence(run: dict[str, Any]) -> str:
    return run["tool_sequence"] or "–"


def sum_table(title: str, tasks: list[str], cells: dict[tuple[str, str], dict[str, Any]], variants: list[str]) -> list[str]:
    """Totals over the tasks that ran in all the given variants."""
    if not tasks or len(variants) < 2:
        return []
    lines = [f"**{title}**", "",
             "| variant | passed | " + " | ".join(t for k, t, _ in METRICS if k != "max_context") + " |",
             "|---|---|" + "---:|" * (len(METRICS) - 1)]
    sums: dict[str, dict[str, float]] = {}
    for variant in variants:
        sums[variant] = {key: sum(cells[(t, variant)][key] for t in tasks) for key, _, _ in METRICS}
        passed = sum(cells[(t, variant)]["passed"] for t in tasks)
        total = sum(cells[(t, variant)]["n"] for t in tasks)
        lines.append(f"| {variant} | {passed}/{total} | " + " | ".join(
            num(sums[variant][key], key) for key, _, _ in METRICS if key != "max_context") + " |")
    for variant in variants:
        base = BASELINE.get(variant)
        if base in sums:
            lines.append(f"| *{variant} vs {base}* | | " + " | ".join(
                rel(sums[variant][key], sums[base][key]) for key, _, _ in METRICS if key != "max_context") + " |")
    lines.append("")
    return lines


def model_section(model: str, tasks: list[str], cells: dict[tuple[str, str], dict[str, Any]], variants: list[str]) -> list[str]:
    lines = [f"## Model {model}", ""]
    head = ["task", "variant", "passed"] + [title for _, title, _ in METRICS] + ["sequence"]
    lines.append("| " + " | ".join(head) + " |")
    lines.append("|" + "---|" * 3 + "---:|" * len(METRICS) + "---|")
    for task in tasks:
        for variant in variants:
            c = cells.get((task, variant))
            if not c:
                continue
            row = [task, variant, f"{c['passed']}/{c['n']}"] + [num(c[key], key) for key, _, _ in METRICS]
            row.append(" · ".join(f"`{sequence(r)}`" for r in c["runs"]))
            lines.append("| " + " | ".join(row) + " |")
        for variant in variants:
            a, b = cells.get((task, BASELINE.get(variant, ""))), cells.get((task, variant))
            if a and b:
                row = ["", f"*{variant} vs {BASELINE[variant]}*", ""] + [rel(b[key], a[key]) for key, _, _ in METRICS] + [""]
                lines.append("| " + " | ".join(row) + " |")
    lines.append("")

    pair = [v for v in ("ohne", "plugin") if v in variants]
    both = [t for t in tasks if all((t, v) in cells for v in pair)]
    lines += sum_table("Total over all tasks, without and with the plugin (per task the median of the runs)", both, cells, pair)
    plain = [t for t in both if (t, "plugin+delta") not in cells]
    if plain and len(plain) < len(both):
        lines += sum_table("Total without the delta scenarios", plain, cells, pair)
    three = [t for t in tasks if all((t, v) in cells for v in variants)]
    if len(variants) > 2 and three:
        lines += sum_table("Total over the delta scenarios (per task the median of the runs)", three, cells, variants)
    return lines


def verdicts(models: list[str], tasks: list[str], cells: dict[str, dict[tuple[str, str], dict[str, Any]]]) -> list[str]:
    better, worse, same, quality = [], [], [], []
    for model in models:
        for task in tasks:
            a, b = cells[model].get((task, "ohne")), cells[model].get((task, "plugin"))
            if not a or not b:
                continue
            label = f"{model} / {task}"
            if b["passed"] / b["n"] < a["passed"] / a["n"]:
                quality.append(f"- **{label}: passed worse with the plugin** ({b['passed']}/{b['n']} vs {a['passed']}/{a['n']} without).")
            elif b["passed"] / b["n"] > a["passed"] / a["n"]:
                quality.append(f"- {label}: passed better with the plugin ({b['passed']}/{b['n']} vs {a['passed']}/{a['n']} without).")
            change = (b["cache_read"] - a["cache_read"]) / a["cache_read"] if a["cache_read"] else 0.0
            text = (f"- {label}: cache read {rel(b['cache_read'], a['cache_read'])} ({num(b['cache_read'])} instead of {num(a['cache_read'])}), "
                    f"API calls {num(b['api_calls'])} instead of {num(a['api_calls'])}, largest context {rel(b['max_context'], a['max_context'])}, "
                    f"cost {rel(b['cost_usd'], a['cost_usd'])}")
            (worse if change > NOTABLE else better if change < -NOTABLE else same).append(text)
    lines = ["## Where the plugin helps and where it hurts", "",
             f"The measure is the tokens read from the cache over the whole session. Differences below {NOTABLE * 100:.0f} % count as equal.", ""]
    lines += ["**Worse with the plugin**", ""] + (worse or ["- no task"]) + [""]
    lines += ["**Better with the plugin**", ""] + (better or ["- no task"]) + [""]
    lines += ["**About equal**", ""] + (same or ["- no task"]) + [""]
    if quality:
        lines += ["**Differences in the result**", ""] + quality + [""]
    return lines


def plugin_use(runs: list[dict[str, Any]]) -> list[str]:
    lines = ["## What the plugin did in the runs", "",
             "| run | guard turned away | outputs shortened | of which diff summarised | of which data as structure | reads replaced by delta | "
             "outline | code read | logs | data | diff | get | skill loaded |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in runs:
        if not with_plugin(r["variant"]):
            continue
        cp = r["codeparsec_commands"]
        skills = ", ".join(c["what"] for c in r["tool_calls"] if c["tool"] == "Skill") or "–"
        lines.append(f"| {r['name']} | {r['guard_turned_away']} | {r['output_shortened']} | {r.get('diffs_summarised', 0)} | "
                     f"{r.get('data_structured', 0)} | {r.get('delta_unchanged', 0) + r.get('delta_diff', 0)} | {cp['outline']} | {cp['read']} | "
                     f"{cp['logs']} | {cp.get('data', 0)} | {cp.get('diff', 0)} | {cp['get']} | {skills} |")
    lines.append("")
    return lines


def delta_section(models: list[str], tasks: list[str], runs: list[dict[str, Any]], variants: list[str]) -> list[str]:
    """The delta-read scenarios: results per variant, and what the runs did with the file after a
    read was replaced. Counts are sums over the runs of a cell; calls and cost are medians."""
    delta_tasks = [t for t in tasks if any(r["task"] == t and r["variant"] == "plugin+delta" for r in runs)]
    if not delta_tasks:
        return []
    lines = ["## Delta reads", "",
             "Per model, scenario and variant. \"Replaced\" counts the reads of the target file that the plugin replaced with the \"unchanged\" note "
             "or with a diff. The columns after it count what the runs did with the target file in total "
             "(in brackets: of which after the first replaced read). Counts are sums over the runs; calls and cost are medians.", "",
             "| model | scenario | variant | passed | API calls | cost (USD) | cache read | replaced: unchanged | replaced: diff | "
             "full reads | partial reads | forced full reads | Grep | shell (cat, sed, grep …) | failed edits |",
             "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for model in models:
        for task in delta_tasks:
            for variant in variants:
                group = [r for r in runs if (r["model"], r["task"], r["variant"]) == (model, task, variant)]
                if not group:
                    continue
                stats = [r.get("target_file") or {} for r in group]
                total = lambda key: sum(s.get(key, 0) for s in stats)
                after = lambda key: sum((s.get("after_replacement") or {}).get(key, 0) for s in stats)
                both = lambda key: f"{total(key)} ({after(key)})" if with_plugin(variant) and "delta" in variant else str(total(key))
                kinds: dict[str, int] = {}
                for r in group:
                    for kind in r.get("edit_failures") or []:
                        kinds[kind] = kinds.get(kind, 0) + 1
                failed = ", ".join(f"{n}× {kind}" for kind, n in sorted(kinds.items())) or "0"
                lines.append(f"| {model} | {task} | {variant} | {sum(1 for r in group if r['passed'])}/{len(group)} | "
                             f"{num(statistics.median(r['api_calls'] for r in group))} | "
                             f"{num(statistics.median(r['cost_usd'] or 0.0 for r in group), 'cost_usd')} | "
                             f"{num(statistics.median(r['tokens']['cache_read'] for r in group))} | "
                             f"{total('replaced_unchanged')} | {total('replaced_diff')} | {total('full_reads')} | {both('partial_reads')} | "
                             f"{both('forced_full_reads')} | {both('greps')} | {both('shell_looks')} | {failed} |")
    lines.append("")
    return lines


def failures(runs: list[dict[str, Any]]) -> list[str]:
    lines = ["## Failed runs", ""]
    failed = [r for r in runs if not r["passed"]]
    if not failed:
        return lines + ["None.", ""]
    for r in failed:
        lines.append(f"- **{r['name']}**: " + "; ".join(r["fail_reasons"]))
    lines.append("")
    return lines


def isolation(meta: dict[str, Any], runs: list[dict[str, Any]]) -> list[str]:
    lines = ["## Other plugins", ""]
    disabled = meta.get("other_plugins_disabled") or []
    lines.append("Switched off for all variants via `--settings`: " + (", ".join(f"`{i}`" for i in disabled) or "none installed") + ".")
    bad = []
    for r in runs:
        problems = []
        if r["foreign_plugins_loaded"]:
            problems.append("loaded: " + ", ".join(r["foreign_plugins_loaded"]))
        if r["foreign_hook_runs"]:
            problems.append(f"{r['foreign_hook_runs']} foreign hook runs")
        loaded = "codeparsec@inline" in r["plugins_loaded"]
        if with_plugin(r["variant"]) and not (loaded and r["codeparsec_hook_runs"]):
            problems.append("CodeParsec hooks did not run")
        if not with_plugin(r["variant"]) and (loaded or r["codeparsec_hook_runs"]):
            problems.append("CodeParsec was active")
        replaced = r.get("delta_unchanged", 0) + r.get("delta_diff", 0)
        if replaced and r["variant"] != "plugin+delta":
            problems.append(f"{replaced} reads replaced by a delta although delta_reads should be off")
        if problems:
            bad.append(f"- {r['name']}: " + "; ".join(problems))
    if bad:
        lines += ["", "**Warning, these runs were not cleanly isolated:**", ""] + bad
    else:
        plugin_runs = [r for r in runs if with_plugin(r["variant"])]
        lines.append(f"Checked against the plugin list of every session and its debug file: in none of the {len(runs)} runs was a foreign "
                     f"plugin loaded or a foreign hook run; in every run with the plugin ({len(plugin_runs)}) CodeParsec's hooks ran "
                     f"({sum(r['codeparsec_hook_runs'] for r in plugin_runs)} calls in all), in the runs without the plugin none. "
                     "Delta replacements occurred only in the `plugin+delta` variant.")
    for note in meta.get("config_log") or []:
        lines.append(f"- {note}")
    lines.append("")
    return lines


def render(data: dict[str, Any]) -> str:
    meta, runs = data["meta"], data["runs"]
    models = [m for m in meta["models"] if any(r["model"] == m for r in runs)]
    tasks = [t for t in meta["tasks"] if any(r["task"] == t for r in runs)]
    variants = [v for v in meta["variants"] if any(r["variant"] == v for r in runs)]
    cells: dict[str, dict[tuple[str, str], dict[str, Any]]] = {m: {} for m in models}
    for model in models:
        for task in tasks:
            for variant in variants:
                group = [r for r in runs if (r["model"], r["task"], r["variant"]) == (model, task, variant)]
                if group:
                    cells[model][(task, variant)] = cell(group)

    per_task = meta.get("runs_per_task") or {t: meta["runs"] for t in tasks}
    counts = sorted(set(per_task.get(t, 1) for t in tasks))
    how = (f"{counts[0]} run per task, variant and model." if counts == [1] else
           f"{counts[0]} runs per task, variant and model; the tables show the median." if len(counts) == 1 else
           "Runs per variant and model: " + ", ".join(f"{t} {per_task.get(t, 1)}" for t in tasks) + "; with several runs the tables show the median.")
    lines = ["# CodeParsec benchmark", "",
             f"Run of {meta['started'].replace('T', ' ')}, Claude Code {meta['claude_version'].split()[0]}, {len(runs)} sessions, "
             f"variants {', '.join(variants)}. {how}", ""]
    if min(counts) < 3:
        lines += ["**Single runs vary a lot.** The same task can need one call more or fewer next time, "
                  "and that shifts the cache reads by a third. For decisions use `--runs 3` or more.", ""]
    for model in models:
        lines += model_section(model, tasks, cells[model], variants)
    lines += verdicts(models, tasks, cells)
    lines += delta_section(models, tasks, runs, variants)
    lines += plugin_use(runs)
    lines += failures(runs)
    lines += isolation(meta, runs)
    lines += ["## How to read this", "",
              "- Cache read, cache write and output are tokens, summed over the whole session. "
              "Largest context is the largest single API call (input including cache).",
              "- Sequence: " + meta.get("legend", ""), ""]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    if argv:
        path = Path(argv[0])
    else:
        found = sorted((BENCH / "results").glob("results-*.json"))
        if not found:
            print("No results file under bench/results/. Usage: python bench/report.py <results.json>")
            return 2
        path = found[-1]
    text = render(json.loads(path.read_text(encoding="utf-8")))
    out = path.with_suffix(".md")
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"Written: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
