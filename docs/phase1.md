# Phase 1: Status and measurements

As of 09.12.2026; later changes are noted where they matter. The plan is in [plan.md](plan.md), the preliminary check in [phase0.md](phase0.md).

| Section | Content | Status |
|---|---|---|
| 1.1 Scaffold | plugin, bootstrap, daemon, CLI, switches, redaction, project assignment | done |
| 1.2 Reading code | code outline, symbol reading, `code` skill, read guard | done |
| 1.3 Shortening output | compression of Bash, Grep and test output, archive | done |
| 1.4 Log reader | `logs` skill | done |
| 1.5 Wrap-up | storage schema, metrics, `userConfig`, test tasks | done |
| 1b Delta reads | behind a switch, tested separately | done, on by default since 17.12.2026 |
| 1c More readers | data reader with profiles, diff reader, read guard for data | done |

Tests: 340. Without the development environment (`.venv`), 54 are skipped that need Tree-sitter, PyYAML or the Ladybug database used at the time.

## 1.1 Scaffold

Checked in a real headless session with Haiku and `--plugin-dir plugin`:

- The `SessionStart` hook started the daemon in 475 ms.
- `codeparsec status` ran in the session's Bash.
- The model asked the project-assignment question.
- The `SessionEnd` hook signed the session off.

| Operation | Duration |
|---|---|
| first start including setting up the environment with `uv` | 0.9 s |
| start with an existing environment | 0.4 s |
| one `codeparsec` call | about 185 ms |

## 1.2 Reading code

**What exists**

- `codeparsec code outline <files>` for C#, Python and PHP, with `--public`, `--types`, `--match`, `--from` and `--budget`.
- `codeparsec code read <file>::<symbol> …` with the forms `Name`, `Type.Name`, `Name(Types)` and `Name:LINE`.
- Both commands accept several targets in one call.
- The read guard as a `PreToolUse` hook: once per file type and session, all calls of the same step, again after 5 hours. A Read with a range always goes through.
- The `code` skill.

**Measurement**

The same task as in Phase 0: getting familiar with five C# files (168,000 characters together), headless sessions, two runs each.

| Variant | Model | Whole files read | Tool results (characters) | largest context (tokens) | read from cache (tokens) |
|---|---|---|---|---|---|
| without plugin (Phase 0) | both | 5 | 177,000 | 118,000 to 123,000 | 83,000 to 415,000 |
| turning away without batch (Phase 0) | both | 0 to 5 | 51,000 to 81,000 | 75,000 to 86,000 | 391,000 to 846,000 |
| plugin 1.2 | Haiku | 0 | 86,000 | 85,000 to 86,000 | 244,000 to 328,000 |
| plugin 1.2 | Sonnet | 0 | 52,000 to 59,000 | 71,000 to 75,000 | 306,000 to 312,000 |

- In all four runs the model read no file in full after being turned away. In one run Sonnet sent five Reads in one step; all five were turned away, followed by outline and symbols.
- The models batch: 5 outline calls covered 22 files, 16 read calls 98 symbols.
- The largest context is about a third below the value without the plugin.
- Cache reads are now in the range of the runs without the plugin and about half as high as when turning away without batch. So in this short session the plugin saves nothing net yet; the advantage is the smaller context for everything that follows later in the session.
- The outlines together were 10 % of the size of the files (74,890 of 744,282 characters).

Not checked: the quality of the answers, long sessions, Opus, turning away `cat`, Python and PHP in a real session.

**Deviations from the plan**

- Through the shell only a plain `cat <file>` is turned away. `sed -n`, `head` and `tail` read ranges and go through, just like a Read with `offset` and `limit`. Since 17.12.2026 shell reads of several files and ranges over 150 lines count as full reads too (plan, section 4.6).
- The notation for batch reading is `<file>::<symbol>`, because a single colon collides with `Name:LINE` and with Windows paths.
- The guard's state lives only in the daemon's memory. After a daemon restart it starts fresh for every session.

## 1.3 Shortening output

**What exists**

- A `PostToolUse` hook for Bash, PowerShell and Grep replaces long output with a short version via `updatedToolOutput`. At the end it states from how many to how many characters it was shortened and which command fetches the original.
- The original goes into the archive, redacted. `codeparsec get <ID> …` fetches it back, targeted with `--lines A-B` or `--grep text`, also for several IDs in one call. Originals are deleted after 7 days.
- The rules, in this order:
  1. Remove colour codes; of lines that overwrite themselves via carriage return (progress bars), the last state remains.
  2. Shorten lines over 1,000 characters, unless they make up most of the output.
  3. In test runs, count the lines of passed tests instead of showing them. Failed tests and summaries stay.
  4. Collapse runs of at least four lines that differ only in numbers or IDs into first line, count and last line.
  5. If the output is then still longer than 6,000 characters, hide the middle. Lines that look like errors or warnings stay, with their line number.
- Never touched: output under 2,000 characters, commands that print files or diffs verbatim (`cat`, `sed`, `head`, `tail`, `git diff`, `git show`, `jq` and similar), JSON and XML (the data reader handles those), and output where shortening gains less than 20 %.
- For Grep only overlong lines are shortened. Every match line stays.

**Large output that Claude Code truncates itself**

From about 30,000 characters, Claude Code stores Bash output in a file and shows the model only the first 2 KB. Whatever comes further down, the model does not see, not even an error. In this case the hook receives the file's path, reads the full output and delivers its own short version. That saves no tokens compared with the preview, but at a similar size it delivers the beginning, the end and the error lines from the middle.

Checked in a real session (Haiku): an output with 903 lines and an error in line 432 arrived with 5,096 instead of 55,629 characters. The model named the error with file and line and then fetched the original lines with `codeparsec get <ID> --lines 431-433`.

**Measurement on my own transcripts** (`spike/replay_compress.py`, prints numbers only)

The rules were applied to all Bash, PowerShell and Grep results in the local transcripts.

| Tool | Results | Characters | from 2,000 characters | of which passed through verbatim | shortened | saved |
|---|---|---|---|---|---|---|
| Bash | 16,234 | 21.6 M | 3,017 results, 14.5 M characters | 2,687 results, 12.9 M characters | 75 results | 415,000 characters, 1.9 % |
| PowerShell | 5,045 | 4.9 M | 588 results, 3.0 M characters | 178 results, 1.0 M characters | 102 results | 566,000 characters, 11.5 % |
| Grep | 3,562 | 5.1 M | 748 results, 3.4 M characters | | 0 | 0 |

- Where shortening happens, about 40 % remains. But it rarely happens: across all three tools it is about 3 % of the characters.
- The reason is in the "passed through verbatim" column: 89 % of the volume in large Bash results comes from commands that print files or diffs. That is content the model asked for verbatim.
- For Grep nothing applies, because the transcripts contain no overlong match lines.
- Hiding the middle applied most often (116 results), then similar lines (59), control characters (19), passed tests (11) and overlong lines (9).

Limitation: the transcripts contain the text the model received. Output over 30,000 characters has already been truncated there by Claude Code; for it, the measurement underestimates the effect.

**Consequences**

- Shortening output is a small lever on this machine. The benefit lies more in keeping errors from the middle of long output.
- The big block remains reading files through the shell: 12.9 M characters, mainly `sed -n` with a line range, `grep` and `cat`. Since 17.12.2026 the read guard turns ranges over 150 lines away once, like a full read.

Not checked: PowerShell and Grep in a real session, collapsing passed tests on a real test run, whether shortening leaves the model missing something it needs. In all test sessions another plugin was also active.

## 1.4 Log reader

A subagent built the module following section 4.5 of the plan (`plugin/lib/codeparsec/engine/logs/`, about 1,800 lines, 61 tests). I integrated it and checked it in real sessions.

**What exists**

- `codeparsec logs <files> …` reads logs as entries, groups repetitions with order markers and filters by level, keyword, time and position. Several files in one call, token budget with continuation, `--overview` for the most frequent groups.
- Formats as descriptions: Unity, PHP, Apache and nginx (access and error), logcat, Python, JSON lines and a generic reader. Custom formats as TOML files under `~/.codeparsec/logformats/` or `<project>/.codeparsec/logformats/`.
- The level "unknown": Unity entries only get a level when the stack trace proves it. A level filter says how many entries without a level it leaves out.
- Long sequences of single lines without a level are collapsed (build, import and shader blocks in editor logs).
- `--unity editor|editor-prev|player` finds the usual Unity logs.
- Input from a pipe: `adb logcat -d | codeparsec logs -`.
- The read guard now also covers large logs, once for all logs of a session.
- The `logs` skill.

**Measurement on the real Unity logs** (characters)

| File | Raw | Default | `--level warning` | `--overview` | Entries | Groups | without level | Runtime |
|---|---|---|---|---|---|---|---|---|
| Editor.log | 3.25 M | 24,200 (cut at budget) | 2,200 | 3,300 | 20,501 | 5,075 | 100 % | 0.8 s |
| Editor-prev.log | 1.99 M | 24,400 (cut at budget) | 19,400 | 3,100 | 4,874 | 1,770 | 96.5 % | 0.3 s |
| Player, largest | 20.5 M | 6,600 | 2,200 | 3,400 | 88,732 | 40 | 100 % | 0.6 s |
| Player, newest | 173,000 | 7,600 | 340 | 6,400 | 997 | 248 | 100 % | 0.07 s |

Without a budget, `Editor.log` comes to 404,000 characters, `Editor-prev.log` to 181,000. In the Phase 0 prototype it was 1.55 M and 421,000; collapsing therefore brings roughly a factor of 2 to 4.

**Checked in real sessions**

A generated Python log with 3,000 entries (214,000 characters), containing three errors with tracebacks. Question: why, how often and when did orders fail.

| Model | Approach | Tool results (characters) | Answer |
|---|---|---|---|
| Sonnet | skill loaded, `logs --overview`, `logs --level error` | 1,102 | correct |
| Haiku | `head`, `logs --overview`, then `grep` | 6,624 | correct |

Both models reached for the log reader on their own; neither tried to read the file raw, so the read guard never came into play.

**Deviations from the plan**

- Collapsing goes further than in the plan: it also covers markers and single-line groups with fewer than ten occurrences. Collapsing only never-repeated lines left `Editor.log` at 781,000 characters.
- Similar groups show no value range ("31–48 ms"); they are only marked as "similar".
- Mixed files are not detected section by section; a file has one format.
- `--head` and `--tail` count matching entries, not file positions.
- Compression of Bash output does not use the log reader yet.

**Known weaknesses**

- Only Unity ran on real data. All other formats are tested only on made-up examples.
- Splitting entries in Unity logs remains a heuristic and can attach an unrelated line to a message.
- In Unity logs the level almost always stays unknown. `--level` helps little there, `--match` and `--overview` more.
- Apache and nginx access logs look the same; only the path decides.
- logcat: "FATAL EXCEPTION" and the following lines remain separate entries.
- No time-zone conversion; time-of-day filters ignore midnight.

Not checked: the read guard for logs in a real session, custom TOML formats in a real session, logs over 20 MB.

## 1.5 Wrap-up

**Storage** (built by a subagent, integrated by me)

The schema with sync fields, project nodes and `codeparsec project remove` were first built on the Ladybug graph database (single write 1.4 ms, three-hop neighbours 24 ms). Ladybug forced workarounds such as reading before every edge write and reopening read-only connections, and was replaced by SQLite on 17.12.2026 (plan, section 10).

**Switches and metrics**

- Claude Code's settings dialog has four switches: code outline, read guard, shorten output, log reader. Order of sources: default, plugin settings, global file, project file.
- `codeparsec config show` shows all switches and settings with their origin, `codeparsec config set <name> <value> [--project]` changes them.
- `codeparsec stats [--days N]` summarises the engine's metrics.

**Test tasks** (built and run once by a subagent; `bench/`)

Eight tasks on a generated test project (C#, Python, a log, a noisy build script), each with a check that needs no model. One run each with Haiku and Sonnet, with and without the plugin, so 32 sessions. Other plugins were switched off in both variants; this was verified per session in the debug log.

All 32 runs passed their check.

| Total over eight tasks | Haiku without | Haiku with plugin | Sonnet without | Sonnet with plugin |
|---|---|---|---|---|
| API calls | 23 | 29 (+26 %) | 24 | 25 (+4 %) |
| Cache reads (tokens) | 657,000 | 880,000 (+34 %) | 721,000 | 705,000 (−2 %) |
| Cache writes (tokens) | 226,000 | 156,000 (−31 %) | 199,000 | 141,000 (−29 %) |
| Tool results (characters) | 296,000 | 70,000 (−77 %) | not recorded separately | −74 % |
| Cost (USD) | 0.061 | 0.050 (−18 %) | 0.979 | 0.739 (−24 %) |

Per task, cost in USD:

| Task | Haiku without | Haiku with | Sonnet without | Sonnet with |
|---|---|---|---|---|
| understand several large files | 0.020 | 0.014 | 0.354 | 0.184 |
| public API of a class | 0.008 | 0.005 | 0.140 | 0.077 |
| root cause from the log | 0.007 | 0.009 | 0.102 | 0.087 |
| build output over 30,000 characters | 0.006 | 0.005 | 0.101 | 0.113 |
| build output around 10,000 characters | 0.005 | 0.005 | 0.093 | 0.081 |
| small edit in a large file | 0.008 | 0.005 | 0.069 | 0.071 |
| question a Grep answers | 0.003 | 0.004 | 0.059 | 0.062 |
| small file (control) | 0.004 | 0.004 | 0.061 | 0.064 |

- **Cost and cache reads diverge.** Without the plugin the model reads four large files in one step: few calls, but a lot is newly written to the cache, and writing costs more than reading. With the plugin there are more calls with a small context. The better yardstick is therefore cost, not cache reads alone.
- **Where the plugin helps:** understanding several large files (Sonnet −48 % cost, Haiku −29 %) and looking things up in large files. The largest context there was about 45 % smaller.
- **Where it brings nothing or costs a little:** tasks that are small anyway. The fixed overhead is about 420 tokens per call (skill descriptions), which is 2 to 5 % on the small tasks.
- **Haiku and the log:** Haiku called `codeparsec logs` three times and then double-checked with two `grep`s, 7 calls instead of 4, 19 % more expensive. Sonnet managed with one `logs` call and was 14 % cheaper.
- **The edit in the large file worked** in all four runs. The guard did not get in the way; the models read only a range on their own.
- These are single runs. Per-task differences of 10 to 20 % are within noise; for decisions the guide in `bench/README.md` recommends three runs.

**Findings from the comparison run**

- **Failed commands are not shortened.** When a command ends with an error code, Claude Code calls `PostToolUseFailure` instead of `PostToolUse`, and there the output cannot be replaced, only text appended. But failed builds and tests are the main case for shortening. In the test, shortening only happened where the model itself appended `; echo "EXIT=$?"`. This is a Claude Code limit. Later solved with `codeparsec run` and the automatic rewrite of build and test commands (plan, section 4.1).
- **Fixed:** `codeparsec project assign --help` created a project named "--help". Options are now never read as a name, and `codeparsec <command> --help` shows the help.
- **Fixed:** the read guard did not see PowerShell. It now also covers a plain `Get-Content <file>`.
- Switching off other plugins: setting their entries in `settings.json` to `false` is not enough. The copy synced via claude.ai (`<name>@synced`) loads otherwise. `bench/run.py` switches off both.

Not checked: several runs per task, long sessions, Opus, PHP.

## 1c More readers

Subagents built both modules; I integrated them and checked them from the command line.

**Data reader** (`plugin/lib/codeparsec/engine/data/`, about 3,100 lines, 68 tests)

- `codeparsec data <files>` shows the structure of JSON, YAML, XML and CSV: keys, types, nesting, lists of similar entries as a pattern with a count, long values shortened.
- `--path` shows a subtree in full, `--find` searches keys and values. For CSV there are per-column statistics, `--where` and `--columns`.
- Profiles: Unity (scenes, prefabs, assets, without an index), Docker Compose, `.csproj` and `.slnx`.
- If the budget is not enough, the reader first lowers the depth and says so; only then does it truncate.
- The read guard now also covers large data files, once per file type.
- Long JSON or XML output from commands is replaced by the structure view.

Measured on a real Unity project (read-only, numbers only, without an index):

| | Files | Errors | Raw | Output | Ratio | Runtime |
|---|---|---|---|---|---|---|
| Scenes | 125 | 0 | 102.4 M characters | 219,000 | 468 times smaller | 5.7 s |
| Prefabs | 1,599 | 0 | 133.3 M | 825,000 | 162 times | 8.5 s |
| `.asset` | 2,010 | 62 binary, reported as such | 354 M | 4.64 M | 76 times | 7.4 s |
| generated `.csproj` | 237 | 0 | 21.2 M | 531,000 | 40 times | 1.2 s |

79 % of the scripts got a class name from the file itself. The largest scene (11.2 MB) produced 1,668 characters.

Deviations and weaknesses: XML becomes a tree of keys; the order of differently named siblings is lost. Docker Compose, SDK-style `.csproj`, `.slnx`, generic YAML and XML and the CSV encodings are tested only on made-up examples. Unity layers appear as numbers.

**Diff reader** (`plugin/lib/codeparsec/engine/diff/`, about 1,050 lines, 53 tests)

- `codeparsec diff`, `codeparsec diff <rev> [<rev>]`, `codeparsec diff show <commit> …` and `codeparsec diff -` for diff text from a pipe. Git is called with validated arguments and never through a shell.
- First an overview per file, then the source changes with one line of context. Lockfiles, `.meta`, Unity assets, LFS pointers, generated and binary files are counted instead of shown; "generated" is detected from name and path.
- Deleted files, whitespace-only changes and renames take one line each; lines over 400 characters are shortened. `--file` fetches one file in full, `--stat` only the overview.
- If the model prints `git diff` or `git show` in Bash, the output is replaced by the summary when that saves at least 20 %.
- Spot check: the last commit of this repo produced 24,800 instead of 434,000 characters.

Weaknesses: `bin/`, `build/` and `dist/` also hide real scripts. Only the subject line of the commit is shown.

**Comparison run** (78 sessions, other plugins switched off; `bench/results/results-20261209-145820.md`)

Six new tasks, one run each with and without the plugin. Cost in USD:

| Task | Haiku without | Haiku with | Sonnet without | Sonnet with |
|---|---|---|---|---|
| Unity scene: objects with a script, field value, prefab override | 0.0087 | 0.0110 | 0.2246 | 0.1538 |
| Notable entries in a large JSON | 0.0051 | 0.0065 | 0.0764 | 0.0771 |
| Analysing a CSV | 0.0048 | 0.0046 | 0.0651 | 0.0717 |
| Compose and `.csproj` (small, control) | 0.0039 | 0.0039 | 0.0668 | 0.0691 |
| Reviewing the last commit | 0.0057 | 0.0060 | 0.0799 (failed) | 0.0891 |
| Comparing two revisions | 0.0052 | 0.0044 | 0.0685 | 0.0716 |
| Total | 0.0333 | 0.0364 (+9 %) | 0.581 | 0.532 (−8 %) |

- **The models almost never used the new readers on their own.** `codeparsec data` appeared in 1 of 12 runs, `codeparsec diff` in none, no skill was loaded.
- For the scene, both models reached for Grep and `sed`. The guard therefore saw no raw read of the scene and never came into play.
- Both models analysed JSON and CSV with a small Python or PowerShell script. That is a good approach for such questions; the reader has nothing to do there.
- For the diffs, the models narrowed `git show` to the source files themselves. The output was then small; twice it was summarised without the task missing anything.
- Net, the new readers brought nothing measurable in these tasks. The gain on the scene with Sonnet came from a different approach, not from the reader.

Limitation: the tasks ask targeted questions that can be answered by searching. What the data reader brings for an overview of an unfamiliar scene is not measured by this run.

**Addendum: sharpening reader usage** (56 sessions, two runs each; `bench/results/results-g1.json`)

Why the models ignored the readers: for scenes they grep for the names from the prompt and read YAML excerpts, so the read guard sees no raw read. They analyse JSON and CSV with a short script, which is the better approach for counting questions. They narrow diffs themselves.

Changed: a hint at prompt time, once per session and reader, when the prompt names a `.unity` or `.prefab` file (data reader) or asks for a commit review or comparison (diff reader). The skill descriptions name the occasion and command first. For JSON and CSV there is deliberately no hint. New task: overview of an unfamiliar scene.

| Task (cost in USD, mean of two runs) | Haiku without | Haiku with | Sonnet without | Sonnet with | Reader used |
|---|---|---|---|---|---|
| Scene: targeted questions | 0.0113 | 0.0074 | 0.2542 | 0.1013 | `data` 4 of 4 |
| Scene: overview (new) | 0.0163 | 0.0076 | 0.1414 | 0.0959 | `data` 4 of 4 |
| Reviewing the last commit | 0.0056 | 0.0052 | 0.0824 | 0.0850 | `diff` 4 of 4 |
| Comparing two revisions | 0.0042 | 0.0048 | 0.0701 | 0.0734 | 0 of 4 |
| JSON | 0.0049 | 0.0052 | 0.0746 | 0.0829 | 0 of 4 |
| CSV | 0.0056 | 0.0048 | 0.0671 | 0.0755 | 0 of 4 |
| small files (control) | 0.0040 | 0.0041 | 0.0662 | 0.0720 | 0 of 4 |
| Total of the six old tasks | 0.0355 | 0.0314 (−12 %) | 0.615 | 0.490 (−20 %) | |
| Total including the new one | 0.0518 | 0.0390 (−25 %) | 0.756 | 0.586 (−22 %) | |

- All 28 runs with the plugin passed; without the plugin one Sonnet run failed the commit review.
- The gain comes almost entirely from the two scene tasks. The other five cost the same or slightly more with the plugin; that is the fixed overhead.
- The diff reader is now used for reviews but saves nothing there. Its effect is mainly through the automatic handling of unnarrowed diff output.
- Whether the hint or the skill description does the work is not measured separately. Runs without the plugin vary by about 6 % between rounds.

## 1b Delta reads

Built as `plugin/lib/codeparsec/engine/delta.py`, switch `delta_reads`; off by default at first, on by default since 17.12.2026.

- If the model reads the same file in full again within a session, it gets one line instead of the file when the content is unchanged, and only the diff for small changes (if it is under 40 % of the file).
- When in doubt the whole file comes: for files under 4,000 characters, after 30 minutes, after two diffs in a row, after a compaction, for ranges and in subagents.

**Test in real sessions**

Three scenarios, one session each: edit, re-read, two more edits at exactly quoted places (A); an external change between two reads (B); an edit after longer work on other large files (C). Three runs per model each in the variants without plugin, with plugin, and with plugin plus delta reads; the check compares the file exactly at the end.

| | without | plugin | plugin plus delta reads |
|---|---|---|---|
| passed, Haiku (A, B, C) | 3/3, 3/3, 3/3 | 3/3, 3/3, 3/3 | 3/3, 3/3, 3/3 |
| passed, Sonnet (A, B, C) | 3/3, 3/3, 3/3 | 3/3, 3/3, 3/3 | 3/3, 3/3, 3/3 |
| failed edits | 0 | 0 | 0 |

- Delta reads broke no edit in 54 runs.
- In the 18 runs with delta reads, 13 reads were replaced (11 diffs, 2 times "unchanged").
- **Haiku did not accept the replacement:** in 6 of 7 cases it read the file in full afterwards anyway, via the workaround mentioned. That cost the file twice and one extra call: cost +29 % compared with the plugin without delta reads.
- **Sonnet accepted it** (1 workaround in 6 cases): cost −11 %, in scenario A −21 % and in B −24 %.
- No session was long enough for the old content to fall out of the context. Exactly this case is the real risk, and it is not checked.

Verdict at the time: stays experimental and off. Released on 17.12.2026 anyway: every diff and every "unchanged" line now ends with how to get the whole file, so a model that lacks the old content can fetch it at once.

## Bugs from the comparison run

- **Fixed, read guard:** the rule "all calls of the same step" had a 5-second window and therefore also turned away reads of the next step, about five times instead of once per run. The window is now 1.5 seconds and closes immediately when the model repeats a turned-away call.
- The metrics of the plugin variants still contain this bug: one call too many per unnecessary turn-away.
