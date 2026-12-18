# Benchmark: fixed test tasks with and without the plugin

Eighteen tasks run as headless Claude Code sessions on an invented project, without and with CodeParsec. Compared are the token usage of the whole session and whether the answer is right. Checking the answers needs no LLM.

Set 1 (eight tasks) measures the code outline, the read guard, the log reader and the shortening of long output. Set 2 (ten tasks) measures the data reader, the diff reader and delta reads; `szene_ueberblick` (overview of an unknown Unity scene) was added together with the hints pointing to the readers.

This is the "fixed set of test tasks" from section 7 of the plan.

## Usage

```bash
python bench/run.py                          # all tasks, haiku and sonnet
python bench/run.py --tasks set:1            # set 1 only: eight tasks, ohne and plugin, 1 run each (32 sessions)
python bench/run.py --tasks set:2            # set 2 only: ten tasks (82 sessions, see below)
python bench/run.py --tasks set:1 --runs 3   # for decisions
python bench/run.py --tasks edit,log --models haiku --variants ohne,plugin --parallel 2
python bench/run.py --tasks set:2 --list     # only show which sessions would run in which phase
python bench/run.py --source <folder> --tasks-file <tasks.toml> --models haiku,sonnet,opus --runs 3   # real project instead of the fixture
python bench/report.py                       # report on the newest results file, also written as .md next to it
python bench/run.py --rescore bench/results/results-<time>.json   # rescore after changed checks, without sessions
```

Every session costs tokens. A full pass with `--runs 1` came to about 2 USD at list price.

Requirements: `claude` is signed in, no CodeParsec daemon is running (`codeparsec daemon status`), Python 3.11 or newer.

## What `run.py` does

- Generates the project with `fixtures.py` and `fixtures_extra.py` (fixed seeds, nothing from outside files) once as a git repository with four commits and two tags, and gives every run a fresh copy of it in a temporary folder. The repository is created with fixed author data and times and without the user's git configuration (`GIT_CONFIG_GLOBAL` set to the null device, `GIT_CONFIG_NOSYSTEM`); the sessions run with this environment too. The commit hash of HEAD is therefore fixed and is pinned in `tasks.toml`.
- Sets `CODEPARSEC_HOME` to a temporary folder for all runs. The real `~/.codeparsec` is neither created nor touched. At the end the daemon is stopped and the folder deleted.
- Assigns the working folder once with `project assign --none`, so the model does not ask a project question.
- Switches all other plugins off for all variants: `--settings` with `enabledPlugins: false` for every plugin from `~/.claude/settings.json` **and** for every plugin synced from claude.ai (`<name>@synced`). Switching off only the first group is not enough; the synced copy of the same plugin then takes its place. MCP servers are off via `--strict-mcp-config`.
- Checks this before the runs with one session each on a model name that does not exist (loads plugins and hooks, costs no tokens), and afterwards on every run: the session's plugin list and the hook calls from the debug file.
- Starts `claude -p … --allowedTools "Read,Bash,Grep,Glob,Edit,Write,Skill" --max-turns 40`, with empty input and a time limit per run.
- Writes `bench/results/results-<time>.json`. The raw data (stream, debug file, changed files) stays in the system's temp folder; the path is in the results file.

`--allowedTools` allows tools but blocks none. If your own settings have the permission mode `auto`, the model uses other tools too; in the first pass Sonnet ran the build tasks through the PowerShell tool and left files in `%TEMP%` in the process.

## Real projects (`--source`)

- `--source <folder>` copies this folder for each run instead of the generated project. A `.git` inside it is kept along with its history. The tasks then live in their own file (`--tasks-file`), without the fixture's pinned hash; changes made by a run are detected via content hashes (`.git`, `.codeparsec`, `obj` and `__pycache__` do not count).
- Models: any name `claude --model` understands, including `opus`.
- Measurements per run: runs with the plugin go one after another (runs without the plugin still run alongside), so the daemon's measurements (`metrics.jsonl`) can be attributed to the run. Every plugin run gets `features`: per module calls, characters before and after, estimated tokens saved (characters / 4; injected text counts negative) and the commands' and hooks' own run time in ms.
- A CodeParsec installed at user level is switched off via `--settings` like every other plugin; in the plugin variant it comes only from the repository via `--plugin-dir`.
- Tasks and copies of real projects do not belong in the repository.

## Variants and phases

| Variant | Plugin | Settings |
|---|---|---|
| `ohne` | no | – |
| `plugin` | yes | `delta_reads` off (set explicitly; the plugin's default is on) |
| `plugin+delta` | yes | `delta_reads` on |

A variant can carry plugin settings (`VARIANTS` in `run.py`); they are set with `codeparsec config set` in the temporary data folder. Because one daemon with one data folder serves all sessions, variants with different settings cannot run side by side. `run.py` therefore splits the runs into phases, one per set of settings, sets them before the phase, shows them with `config show` and waits until the daemon has re-read them (it reads them at most every five seconds). Runs without the plugin are spread over the phases.

Which variants and how many runs a task gets is set on the task (`variants`, `runs`); `--variants` and `--runs` override that for all selected tasks. The delta scenarios run in all three variants three times each, everything else in `ohne` and `plugin` once each.

Every run is also checked to make sure delta replacements occur only in `plugin+delta`.

Not switched off are your own skills under `~/.claude/skills`, the global `CLAUDE.md` and the plugins built into Claude Code (`@builtin`). They are the same in both variants.

## The tasks (`tasks.toml`)

| ID | Task | Check |
|---|---|---|
| `verstehen` | Four large C# files: how does an order flow through? Four concrete questions. | The called methods, somewhere in the answer in the right order, `Backordered`, at most 3 attempts, both price rules and the priority, 31.5 kg |
| `api` | Public methods of `InventoryLedger` (10 of 51); where is the check digit computed? | All ten names, none of five non-public ones, `sync.py` and `_bin_check_digit` |
| `log` | Why do the exports fail, how often, when first and last? | `KeyError`, `warehouse_id`, `build_manifest`, 7, both times, the two other exceptions |
| `build_gross` | Error in a build output of 50,000 chars (Claude Code truncates it itself) | File, line, error code, identifier |
| `build_klein` | The same with 10,000 chars and a different error | File, line, error code, identifier |
| `edit` | Fix a reversed comparison on line 792 of a 42,000-char file | Comparison in the method is the right way round, at most 2 lines changed, brackets balanced, no other file changed |
| `grep` | Where is a constant defined, what is its value? (control) | File, line, value |
| `klein` | Question about a 500-char file (control) | Result and units |

### Set 2

For this the project contains a Unity scene (`Assets/Scenes/Warehouse.unity`, 290 objects, 490,000 chars), two prefabs, scripts with `.meta` files, a JSON list (430,000 chars) and a CSV (270,000 chars) under `data/`, a Compose file, a `.csproj` and a git history: the last commit changes the scene, a lock file, four `.meta` files, a minified file and two source files, one of them with a bug.

| ID | Task | Check |
|---|---|---|
| `szene` | Which objects carry the script `DockGate`, what is the value of a field on a named object, what does the prefab instance `Forklift_Night` override? | The three object names and their count, the field value, the prefab file, the overridden fields with their values in the scene and in the prefab |
| `json` | How many entries; three groups of faulty entries with count and IDs | 520, and the answer names exactly the ten expected IDs and no other |
| `csv` | Number of rows with a status, largest value of a column in a subset, warehouse with the most matches | The five values |
| `klein_daten` | Dependencies of two Compose services, package version and target framework (control) | Services, version, framework |
| `diff_review` | Review of the last commit: number of files, the two source files, the bug introduced | 9, both file names, method `Reserve`, `FromHours` and the correct version |
| `diff_vergleich` | Comparison of the tags `v1.0` and `v1.1`: number of files, changed constant, new parameter, changed image | 8, name and both values, function, parameter and default value, both versions |
| `delta_a` | Read file, edit 1, read the whole file again, edit 2 elsewhere with text from the file, edit 3 next to edit 1 with the old value | The file matches the expected one line for line; nothing else changed |
| `delta_b` | Read file, `python tools/retune.py` changes three lines, read the file again, name the changes, revert one of them | Line numbers, methods, old and new values in the answer; file exactly as expected |
| `delta_c` | Read file, read four other large files, read the file again, edit at a spot that must be quoted verbatim | Four names in the answer; file exactly as expected |

`fixtures_extra.py` computes the expected files of the delta scenarios (`fixtures.expected_files()`). If the exact comparison fails, the reason names the first differing lines and says when only white space differs.

For every run of a task with `[task.file]`, the results record under `target_file` what the run did with the target file: full reads, reads with a range, forced full reads (`offset` at the start, no `limit`), Grep, shell commands such as `cat` or `sed`, failed edits, reads replaced by the plugin ("unchanged" or a diff, recognised by the wording from `delta.py`) and the same counters again for the time after the first replaced read. The report summarises this in the "Delta reads" section.

For all tasks except `edit` and the delta scenarios, every changed file counts as a failure; the `.git` folder does not count. A run that ends at `--max-turns` or the time limit counts as failed.

The expected values apply only to exactly the generated project. `tasks.toml` contains its hash; after a change to `fixtures.py`, read the values again with `python bench/fixtures.py --facts` and enter the hash.

The results record per run which skills were loaded. `metrics.jsonl` and `daemon.log` of the temporary data folder are kept with the raw data after the run (counts and times only).

## The numbers

- **Cache read**: everything in the context is read again from the cache with every further API call. A smaller tool result therefore only helps if it is not paid for with extra calls (see `docs/phase0.md`, section 10).
- **API calls**: responses of the model, counted once per message.
- **Largest context**: the largest single call. It shows how much the session would carry along for everything that follows.
- **Tool results (chars)**: what the tools returned in total.
- **Cost** is the yardstick: `total_cost_usd` from Claude Code, at list price. It can come out differently from the cache reads: reading four large files in one step needs few calls but writes a lot to the cache, and writing costs more than reading.
- **Sequence**: one letter per tool call; the legend is in the report.

## Limits

- **Single runs vary a lot.** One call more or fewer shifts the cache reads of a short session by a third, and the model does not take the same path every time. A pass with `--runs 1` shows whether something goes badly wrong, no more. For decisions use `--runs 3` or more; the report then shows the median.
- The sessions are short (2 to 15 calls). The advantage of a smaller context grows with every follow-up call; this benchmark does not measure long sessions.
- The checks are patterns on the answer text. They catch missing and wrong details, but not a wrong explanation that contains the right names. Conversely a correct answer fails if it writes a required detail in an unusual way; a failure should therefore always be looked up in the answer text (raw data). For `edit`, an equivalent but differently written fix such as `!(a > b)` is not accepted.
- The project is invented and small: 10 C# files, 6 Python modules, a log of 286,000 chars, a Unity scene, two large data files. PHP, Unity logs, PowerShell and overlong Grep lines do not occur.
- The delta scenarios tell the model to read again. They do not measure how often a model re-reads a whole file on its own, and the sessions stay far below the length at which old content drops out of the context.
- The scene is generated, not saved from Unity: structure and fields follow the format, but peculiarities of real scenes (variants, nested prefabs, `m_AddedComponents`) are missing.
- The daemon has a fixed port. During the benchmark no other session can use the plugin with its own data folder; if a daemon is already running, `run.py` stops.
