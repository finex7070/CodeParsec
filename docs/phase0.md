# Phase 0: Spike results

As of 09.12.2026, first run on Windows 10. The tests live in `spike/` and can be repeated.

Environment: Claude Code 2.1.332, Python 3.14.4, uv 0.11.18, Ladybug 0.23.1, tree-sitter 0.27.0. The hook tests ran as headless sessions (`claude -p --plugin-dir …`) with the Haiku model. One other installed plugin was active at the same time.

## Results at a glance

| Checkpoint | Result |
|---|---|
| `updatedToolOutput` for Bash, Read, Grep | works, also via `http` hooks |
| `http` hook to the daemon | works on a fixed port, 4–10 ms per call |
| Variable in the hook URL | does not work, the hook is discarded as invalid |
| Secret via `CLAUDE_ENV_FILE` in the header | does not work, the header arrives empty |
| Daemon unreachable | error after 6 ms, original output passes through |
| `Stop` hook via `http` | works, `stop_hook_active` prevents the loop |
| Rejecting auto-memory via `PreToolUse` | works |
| Disabling auto-memory via variable | model falls back to `CLAUDE.md` |
| Ladybug graph database (dropped later) | runs, but needs OpenSSL 3 DLLs that the package does not ship; queries under 15 ms |
| Tree-sitter for C#, PHP, Python | prebuilt packages for Windows, parse without errors |
| Local transcripts | readable, structure known, 1,288 files read in 7.7 s |
| Search index (prototype with SQLite FTS5) | build 7.3 s, 19.5 MB, search 1–17 ms |
| Search on every prompt, full path | 25–33 ms via a real `UserPromptSubmit` hook (target: under 150 ms) |
| SCIP indexers (for the code graph, dropped later) | C# correct, Python only with workarounds, PHP incomplete |
| Code outline | about 11 % of raw size across 916 C# files |
| Data reader for Unity | overview 200 to 600 times smaller than scene or prefab |
| Log reader | finds all errors including stack trace; editor logs only shrink with a filter, levels often guessed |
| Diff reader | as planned only 35 % savings, with two additions 64 % |
| Baseline | 498 sessions analysed: 52 % of context growth is tool results, of which 39 % Read and 43 % shell |
| Read guard | the hint after reading is ignored; rejecting once works, but costs more calls in short sessions |
| Bootstrap on Windows | setup 1.2 s with `uv`, 12 s with `pip` |
| Daemon start | reliable with `pythonw.exe`, ready after about 0.4 s |
| Relevance rule | for the hint line 78 % precision instead of 61 %; for the content tier only 56 % |
| Question about project assignment | asked in 8 of 8 runs, not always at the start |
| Memory skill | with "remember" 8 of 8, with a casual "from now on" 0 of 4 |

## 1. `updatedToolOutput`

A `PostToolUse` hook can replace the output of all three tools. In every case the model saw only the short version. The replacement output must have the same shape as the original:

| Tool | Shape of `tool_response` | Text field |
|---|---|---|
| Bash | `stdout`, `stderr`, `interrupted`, `isImage`, `noOutputExpected` | `stdout` |
| Read | `type`, `file` with `filePath`, `content`, `numLines`, `startLine`, `totalLines` | `file.content` |
| Grep | `mode`, `numFiles`, `filenames`, `content`, `numLines`, `totalLines` | `content` |

The hook input also contains `session_id`, `transcript_path`, `cwd`, `tool_use_id` and `duration_ms`.

Notable: in the Grep test the model noticed that the replaced output did not match the search pattern. A short version must therefore be recognisably marked as a short version, otherwise the model takes it for a contradiction.

## 2. Connecting the hooks to the daemon

- **Variable in the URL:** `http://127.0.0.1:${CP_PORT}/…` is rejected on load (`Invalid http hook (url: Invalid URL); entry ignored`). A random port is not possible with `http` hooks.
- **Header:** A variable from the environment of the Claude process arrives. A variable set via `CLAUDE_ENV_FILE` in the `SessionStart` hook does not arrive, nor do `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA`.
- **Latency `http`:** 4–10 ms from sending to response, under 1 ms inside the daemon itself.
- **Latency `command` with Python:** 99 ms per call, the first call 1115 ms. Python start-up alone costs about 70 ms.
- **Outage:** If the daemon is not running, the hook reports `ECONNREFUSED` after 6 ms, and the session continues with the unchanged output.

Option 1 from the plan therefore only half works: fixed port yes, secret in the header no. Proposal for the plan:

- Fixed port in `hooks.json`.
- Instead of a secret in the header, the `SessionStart` hook (type `command`, has access to a secret file) registers the `session_id` with the daemon. The daemon only accepts `http` calls for registered sessions and rejects requests with an `Origin` header (protection against web pages in the browser).
- The `codeparsec` CLI reads port and secret from the file and is not affected.

Not tested: the `mcp_tool` option. It would be the way out if the fixed port is a problem.

## 3. `Stop` hook

An `http` hook on `Stop` with `decision: "block"` and `reason` holds the end of the turn, and the model carries out the instruction. On the second call the input contains `stop_hook_active: true`; if the daemon then answers empty, the turn ends. No loop.

## 4. Auto-memory

- The model writes auto-memory with the normal Write tool to `~/.claude/projects/<projekt>/memory/`. `PreToolUse` sees each of these calls with the full path.
- **Rejecting** via `permissionDecision: "deny"` works. The model received the hint text and followed it; nothing was written.
- **Disabling** via `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` (set in the parent process): the model wrote the note into a new `CLAUDE.md` in the project instead. Without a memory skill, disabling is therefore no substitute, and even with the skill this fallback remains possible.

Consequence for the plan: rejecting via `PreToolUse` becomes the main route for "replace", the variable only an addition. The path comparison must cover both slash directions.

Not tested: whether a plugin can set the variable itself, `FileChanged` on the directory, and whether the model picks the skill on "remember …" (the skill has to exist first for that).

## 5. Ladybug

Ladybug was the embedded graph database first planned for memory and the code graph. On a synthetic graph (5 projects, 100,000 symbols, 300,000 edges, 10,000 memory entries) every query took under 15 ms, but on Windows the package needs OpenSSL DLLs it does not ship. It was replaced by SQLite on 17.12.2026; the reasons are in the plan, section 10.

## 6. Tree-sitter

`tree-sitter`, `tree-sitter-c-sharp`, `tree-sitter-php` and `tree-sitter-python` are available as prebuilt Windows packages, also for Python 3.14. Classes and methods were found with name and line in all three languages. A Python file of 818 KB parses in 126 ms.

## 7. Local transcripts and search on every prompt

Test set: the transcripts on this machine under `~/.claude/projects/` (1,288 session files, 1,375 MB, 316,000 lines). The scripts output only structure and numbers.

**Structure of the transcripts**

- One file `<session-id>.jsonl` per session directly in the project folder, one JSON line per event. All 316,000 lines were readable.
- Subfolders per session contain further `.jsonl` files (239 of them, mostly subagents) as well as images and tool results.
- There are more than 15 line types. For retrieval, `user` and `assistant` matter; the rest is bookkeeping (`attachment`, `queue-operation`, `api-request`, `mode`, `custom-title` and others). The reader must skip unknown types.
- The first line is almost never a prompt (usually `queue-operation`). The request has to come from the first real `user` line, without `isMeta` and without `isSidechain`.
- `user` and `assistant` lines carry `cwd`, `sessionId`, `timestamp` and `gitBranch`. The content is in `message.content`, as a string or as a list of blocks (`text`, `thinking`, `tool_use`, `tool_result`, `image`).
- **Working directory:** 1,198 files have exactly one `cwd`, 90 have several (up to 28). Assignment to a project must therefore happen per line or via the first `cwd`, not via the folder name alone.
- **Volumes:** Only 36 MB are text from prompts and answers, 284 MB are tool calls and results. 788 of the 1,288 files contain no conversation text at all.
- **Retention:** On this machine `cleanupPeriodDays` is set to 99999, the oldest transcript is 191 days old. The default retention period could therefore not be observed here.

**Search index (prototype)**

- Content: one card per session (ID, `cwd`, time span, first prompt, files edited via Write/Edit) and one entry per prompt or answer text with file and byte position. Tool outputs are not in the index.
- Technology in the prototype: SQLite FTS5 from the Python standard library, ranking via BM25.
- First build: 7.3 s for all files, 500 sessions with 20,525 entries, 19.5 MB. A second run without changes: 0.2 s.
- Search: 1–17 ms median depending on the prompt, with and without project filter.

**Full path via the hook**

- `UserPromptSubmit` as an `http` hook to the daemon, search there, response with `additionalContext`: 25–33 ms from sending to response, of which 22–29 ms in the daemon.
- The injected text reached the model (896 characters, two session cards).
- The hook input contains `prompt`, `session_id`, `cwd` and `transcript_path`.

**What this means for the plan**

- The 150 ms time target is reachable by a wide margin, at least for searching the transcripts. The memory search comes on top.
- The relevance threshold is the real task: the trivial prompt "Just say the word hello. No tools." got two hits with a BM25 score barely worse than for a real topic. A fixed threshold on the raw score is not enough; rules such as "at least two rare terms must match" are needed.
- Decided on 09.12.2026: the search index uses SQLite FTS5 as a separate file next to the memory database.

Not tested: updating the index during a running session, detecting the intent to continue, redaction of the excerpts.

## 8. SCIP indexers

The SCIP indexers were tested for exact call edges in the code graph. `scip-dotnet` resolved all C# test cases and indexed the own assembly of a real Unity project in 29 to 73 s, `scip-python` ran on Windows only with two workarounds, and `scip-php` left out calls on local variables and parameters. The code graph and these tests were removed on 17.12.2026 (plan, section 10).

## 9. Readers on real data

Three prototypes, each built and measured by a subagent (`spike/readers/`), then re-checked by me on one file each. Test data: a real Unity project and the Unity logs of this machine. Tokens are estimated as characters divided by 4.

**Code outline** (916 C# files under `Assets/Scripts`, 19.8 M characters)

| Set | Outline relative to raw file |
|---|---|
| all 916 files | 10.7 % |
| the 10 largest | 8.8 % |
| 10 files around the median (about 9,700 characters) | 13.6 % |
| all files, with first sentence of doc comments | 16.6 % |

- Parsing takes 1.1 ms per file at the median, all 916 together 2.4 s.
- 5 of 916 files have parse errors (`required` as a variable name, `#if` in the middle of a construct). No members were lost.
- 15 of 15 control questions could be answered correctly from the outline.
- Below about 500 characters the outline is not worthwhile. From 3,000 characters it is under 20 % at the median.
- Very large files: the outline of the largest file (711,000 characters) still has 67,000 characters. That needs filters (public members only, types only, name patterns) or pages.

**Data reader, Unity profile** (125 scenes, 1,599 prefabs, 1,948 assets)

| File | Raw (estimated tokens) | Overview | Detail of one object |
|---|---|---|---|
| Scene, medium | 23,507 | 146 | 172 |
| Scene, largest (11.2 MB) | 2.79 M | 400 | 185 |
| Prefab, medium | 3,033 | 67 | 356 |
| Prefab, largest (13.3 MB) | 3.31 M | 2,013 | 327 |
| ScriptableObject, medium | 197 | 94 | 77 |

- All scenes and prefabs and 1,948 assets were read without errors; 62 binary assets were detected and skipped. The largest scene parses in 0.5 s.
- Across the whole project the overview is about 600 times smaller than the raw file for scenes and about 200 times smaller for prefabs. Small ScriptableObjects only shrink by a factor of 2.
- The prototype initially used a GUID index (35,505 entries, 4.9 MB; first build 141 s, then 4.3 s) to resolve GUIDs to script and file names. Decided on 09.12.2026: the data reader gets no index and works only on the file being read. A Unity asset index is a separate, later feature.
- Re-measurement without index across the whole project (`measure_noindex.py`):

  | | Raw | Overview without index | Overview with index | Scripts with names, without index |
  |---|---|---|---|---|
  | 125 scenes | 102.4 M characters | 153,000 (668 times smaller) | 168,000 (609 times) | 65 % of 4,955 |
  | 1,599 prefabs | 133.3 M | 693,000 (192 times) | 687,000 (194 times) | 94 % of 32,509 |
  | 1,948 assets | 354.2 M | 2.34 M (151 times) | 2.34 M (151 times) | 76 % of 2,329 |

  - The savings are the same without an index. The run time does not change either.
  - Most script names are in the file itself: Unity 6 writes the class name next to every script (`m_EditorClassIdentifier`). Scripts left without names are mainly those in files last saved by an older Unity version.
  - What remains as a GUID without an index are references to other files such as materials, meshes and source prefabs: 739 places in the overviews of all scenes, 918 in those of all prefabs.
- Of 19,076 script usages, 16,645 could be resolved to a `.cs` file. 1,173 point into DLLs, 1,253 have no GUID in the index (almost all from third-party demo packages).
- 10 control questions were answerable, 9 correct on the first try. The error: "Which objects have script X" missed a nested prefab. Without an index the reader searches only the file being read and says so.
- The detail of an object is only 1.8 to 6 times smaller than its raw YAML, because all fields are still shown.

**Log reader** (two editor logs, three player logs; figures in characters)

| File | Raw | `grep` + `tail` | Reader, everything | Reader, warning and up |
|---|---|---|---|---|
| Editor.log | 3.25 M | 46,700 | 1.55 M | 5,500 |
| Editor-prev.log | 1.99 M | 76,000 | 421,000 | 19,900 |
| Player, largest | 20.5 M | 13.4 M | 7,400 | 3,900 |
| Player, medium | 2.72 M | 257,000 | 392,000 | 135,000 |
| Player, newest | 173,000 | 175,000 | 40,800 | empty, no levels detected |

- Finding errors: of 26 distinct errors, `grep` plus `tail` missed 12, and only 2 of 25 stack traces were included. The reader missed none, and all 25 stack traces were there.
- Player logs with repetitions shrink enormously: in the largest, 88,720 entries became 40 groups.
- Editor logs barely shrink in full mode. They consist almost entirely of single-line build, import and shader messages that differ in the file name. There, `grep` plus `tail` is smaller than the reader without a filter.
- Levels are often guessed with Unity. The log carries no level in the line; it can only be derived from the stack trace. That worked for 7 of 20,500 entries in the editor log and for 46 % in the medium player log. Without stack traces the level filter is useless.
- Separating entries is unreliable for editor logs because there is no blank line before a message. The prototype uses a rule of thumb and in one case glued unrelated lines onto a warning.
- The five largest groups per file were all merged correctly.
- Run time: 3.2 s for 20.5 MB.

**Diff reader** (the last 40 commits, 2.88 M characters)

| Variant | Share of the raw diff |
|---|---|
| as planned (1 context line, non-source only counted) | 65.3 % |
| without context lines | 55.8 % |
| 1 context line, plus deleted files collapsed | 48.6 % |
| plus lines over 400 characters truncated | 36.2 % |

- That is clearly less saving than expected. In this repo 80 % of the diff volume is source code, Markdown and translation JSON. Unity YAML makes up only 3.6 %, because it lives in Git LFS and appears in the diff only as a three-line pointer.
- The spread is large: per commit between 2 % and 106 % of the raw value, median 69 %.
- Completeness: no changed source line was missing in any of the 40 commits.
- The rule "long lines mean generated" initially hid 517 changed lines from Markdown files.
- Renames and whitespace-only changes did not occur in the 40 commits and were only checked on an artificial diff.

Not tested: the read guard, PHP, Apache, nginx and logcat logs, Docker Compose, `.csproj` and `.slnx` in the data reader, large JSON, XML and CSV files.

## 10. Token usage baseline

Source: the 498 main sessions with usage data in the local transcripts of this machine (about six months, all projects). Analysed with `spike/baseline.py`, which outputs only numbers. Limitations: another plugin that modifies tool outputs was already active on the machine at times, so the baseline is not entirely "without plugin". The breakdown by origin is measured in characters, not tokens.

**Tokens per session**

| | Median | 90 % of sessions stay under | Total across all |
|---|---|---|---|
| API calls | 15 | 222 | 41,194 |
| Context at the first call | 40,399 | 75,276 | |
| Largest context | 85,470 | 463,576 | |
| Input read from cache | 899,302 | 58.3 M | 12.48 bn |
| Input written to cache | 72,462 | 1.03 M | 232.9 M |
| Input new | 140 | 8,361 | 2.2 M |
| Output | 10,063 | 222,739 | 36.3 M |

- Usage comes almost entirely from repeatedly reading the context from the cache: everything that is in the context once is read again on every further call of the session. Whatever the plugin keeps out of the context therefore saves on every subsequent call, and conversely every injection by the plugin costs on every subsequent call.
- Even the first call of a session has 40,399 tokens of context at the median (system prompt, tool descriptions, `CLAUDE.md`, memory). The plugin's budget of 500 tokens is small by comparison.

**What went into the context** (107.2 M characters)

| Origin | Share |
|---|---|
| Tool results | 52.0 % |
| Tool calls (model inputs, e.g. the content for Write and Edit) | 35.8 % |
| Answer text | 8.2 % |
| User prompts | 3.6 % |
| Thinking | 0.4 % |

The token saving in the plan only targets the tool results, i.e. a good half. It does not reach the 36 % from tool calls.

**Tool results by tool** (55.7 M characters)

| Tool | Calls | Share | Median per result | 90 % stay under |
|---|---|---|---|---|
| Read | 5,244 | 39.3 % | 1,952 | 9,541 |
| Bash | 14,622 | 34.8 % | 521 | 3,305 |
| PowerShell | 4,472 | 8.0 % | 348 | 2,243 |
| Grep | 2,986 | 7.8 % | 721 | 3,542 |
| MCP tools | 4,401 | 4.2 % | 188 | 1,507 |
| Edit | 9,042 | 2.3 % | 148 | 179 |

- 73.5 % of characters are in results over 2,000 characters, 29.7 % in results over 10,000 characters. Most results are small; the volume comes from the large ones.
- Read: 58.3 % of characters read are C# files (2,426 calls, 12.8 M characters), 17.7 % Markdown. That alone is 23 % of all tool result characters. Logs account for 0.8 %.
- Bash and PowerShell: the largest items are `sed` (17.8 %), `grep` (15.0 %) and `cat` (6.3 %), i.e. reading files via the shell. `git diff` and `git show` together 3.3 %.

**Consequences for the order**

- The largest single lever on this machine is reading code: Read on C# files and reading via `sed`, `grep` and `cat`. Code outline, targeted reading of individual symbols and the read guard handle this; they were moved to Phase 1 as a result.
- Diffs (about 1 % of tool results) and logs play a small role here in volume. The log reader remains valuable because it finds errors that `grep` misses, but the token savings come from elsewhere.
- Automatic compression is only worthwhile above about 2,000 characters; below that is the bulk of calls, but hardly any volume.
- For read files the output cannot simply be replaced, because the model needs the exact content for editing. The only help there is for the model to read more selectively from the start.

## 11. Read guard

Test with a plugin (`spike/plugin5/`) containing the `code` skill, the `codeparsec code outline|read` command and the guard. Five real C# files (25,000 to 44,000 characters, 168,000 together), headless sessions with Haiku and Sonnet, two runs per variant. Analysed with `spike/guard_test.py`.

Variants:

- **none:** no plugin.
- **skill:** skill and command present, guard off.
- **hint:** plus the guard as in the plan: after the first raw read of a large code file it appends a hint to the outline.
- **reject:** the guard rejects the first raw Read of a large code file once and names the commands; a repeated Read of the same file goes through.

**Task A: "List the public methods of four files, explain one method of the fifth"**

The task could be solved by searching and is therefore hardly a test of the guard. Sonnet used Grep in all variants and never read a whole file (2,700 to 10,000 characters of tool results). Haiku read all five files in full without the plugin (177,000 characters) and used the outline or the shell with the plugin (5,800 to 21,000 characters).

**Task B: "Get me up to speed on five files, explain responsibility and flow for each"**

| Variant | Model | Whole files read | Outline / symbol calls | Tool results (characters) | Largest context (tokens) | Read from cache (tokens) |
|---|---|---|---|---|---|---|
| none | Haiku | 5 | 0 | 177,000 | 119,000 | 138,000 to 411,000 |
| none | Sonnet | 5 | 0 | 177,000 | 118,000 to 123,000 | 83,000 to 415,000 |
| skill | both | 5 | 0 | 177,000 | 119,000 to 122,000 | 290,000 to 466,000 |
| hint | both | 5 | 0 | 177,000 | 119,000 to 123,000 | 416,000 to 469,000 |
| reject | Haiku | 1 | 5 to 10 outlines, plus symbols or excerpts | 51,000 to 56,000 | 75,000 to 77,000 | 800,000 to 846,000 |
| reject | Sonnet | 1 to 5 | 1 to 10 outlines, plus symbols or excerpts | 81,000 | 83,000 to 86,000 | 391,000 to 785,000 |

- **The hint does not work.** It reached the model after the first Read in all four runs (in one run the model quoted it verbatim). Even so, both models read the remaining four files in full. The skill alone also changed nothing for this task.
- **Rejecting works.** After the first rejection the models switched entirely to outline and individual symbols or excerpts in three of four runs. Tool results dropped to 29 to 46 % and the largest context by about a third. In the fourth run (Sonnet) the model first repeated all five Reads and then only read excerpts.
- **More calls cost tokens themselves.** With outline and symbol reading the model needs many more individual calls (up to 16 instead of 5), and each re-reads the context from the cache. In the short test session the total of cache reads therefore rose to up to 846,000 tokens, above the value without the plugin. The smaller context only pays off if the session continues afterwards: with about 40,000 fewer tokens of context per subsequent call, the extra cost is recovered after roughly 10 to 20 further calls. The median baseline session has 15 calls, one in ten more than 222.
- The spread is already large without the plugin (83,000 to 415,000), depending on whether the model reads the files in one step or one after another.

Not tested: the quality of the answers (all runs delivered a complete answer; I did not compare their content), Opus, longer sessions, reading via the shell and other wordings of the hint.

Consequences:

- The non-blocking hint from the plan does not deliver the expected savings. Either the guard rejects the first raw read once, or the savings on reading code do not materialise.
- Decided on 09.12.2026: the guard rejects the first raw read of a large file once per file type and session, and again after 5 hours in the same session. In the test, rejection was per file; the eight rejections were distributed as 1, 1, 5 (in one step) and 1 per run, after which no model attempted a raw read again. All skill commands accept several targets in one call.
- The commands must accept several files and several symbols in one call, so that targeted reading does not break into many single calls.
- Measurement must be based on cache reads over the whole session, not on the size of tool results.

## 12. Bootstrap and daemon start on Windows

Tested by a subagent (`spike/bootstrap/`).

**Setting up the Python environment**

| Route | First setup | Check on later starts |
|---|---|---|
| `python -m venv` and `pip` | 11.8 s | 1.3 s with `pip`, 0.2 ms with marker file |
| `uv venv` and `uv pip` | 1.2 s | 20 ms |

- Size of the environment: 29 to 44 MB.
- Prebuilt Windows packages exist for all dependencies for Python 3.11 to 3.14.
- `uv` is not guaranteed to be present on other machines.
- Fallback "prebuilt executable": PyInstaller supports Python 3.14. The grammars would have to be bundled by hand. Not built.

**Starting the daemon from the hook**

- Starting with `pythonw.exe` from the environment, with closed input and output streams, is reliable. The daemon then survives the end of the hook and the shell, without a window.
- With inherited streams the hook never returns. Without special start options the daemon dies with the console.
- Timings: the start hook takes 125 to 150 ms; the daemon responds about 350 to 450 ms after the start, including opening the database (then still Ladybug).
- Two or five simultaneous starts, ten rounds each: exactly one daemon always ran.
- Trap 1: with the default setting of Python's HTTP server (`allow_reuse_address`), two daemons could listen on the same port. Exclusive binding (`SO_EXCLUSIVEADDRUSE`) is required.
- Trap 2: a connection attempt to a closed localhost port takes 2 s on Windows. The starter therefore first checks by binding whether the port is free.
- A stale PID file does no harm. If another program occupies the port, the starter reports this after 30 ms to 1 s with the owner's PID.
- Self-shutdown when idle works.

Not tested: starting from a real Claude Code hook with a visible terminal, behaviour when Claude Code exits, Python 3.11 to 3.13, a machine without Git.

## 13. Relevance threshold of the automatic search

Investigated by a subagent on the real transcripts (`spike/relevance/`). 259 real prompts, for each the best hit from earlier sessions; the subagent rated 248 pairs by hand as "high", "medium" or "unrelated". The numbers are averaged over 300 random halvings (tuned on one half, measured on the other). I did not re-check the ratings.

- Distribution: 31 high, 36 medium, 181 unrelated. Hits in the same project are relevant much more often (50 of 105) than hits from other projects (17 of 143).
- **Score S** = sum of the rarity values (IDF) of the distinct prompt terms that occur in the best section, plus 6 for the same project, minus 4 times log10(1 + age in days). Prompts with fewer than four meaningful terms are skipped.

| Decision | Rule | Precision of injections | Relevant hits found | Fires on |
|---|---|---|---|---|
| Hint line | raw search score below threshold (previous) | 61 % | 55 % | 24 % of prompts |
| Hint line | S from 16 | 78 % | 50 % | 15 to 17 % |
| Hint line | S components high, same project, at least 3 matching sections in the session | 85 % | 40 % | 11 to 12 % |
| Content | raw search score below threshold (previous) | 33 % | 47 % | 15 to 21 % |
| Content | S from 18 | 56 % | 52 % | 11 to 12 % |

- For the hint line the rule is clearly better than the raw search score. For the content tier no rule reliably separates "high" from "medium": only a good half of the content injections would really have been pertinent, 81 % would have been at least "medium".
- Converted to the actual distribution of prompts, the hint rule fires on about 11 % of prompts, the content rule on 8 %.
- Short prompts (at most three terms) are 28 % of the sample and had not a single "high" hit. Skipping them costs almost nothing.
- What helped: sum of rarity values, number of matched terms, gap to the second-best session, recency, same project. What did not help: identifier detection, word pairs, hits on edited file names.
- Intent to continue occurred only twice in the sample and could not be evaluated. The most recent session of the same project was the right one for 7 of 31 "high" hits.
- Run time: 3.7 ms median in the running daemon.
- The index needs two clean-ups, otherwise boilerplate dominates the hits: remove attachment notices and paths from pasted images, and exclude copies of the current conversation (continued or forked sessions) from the hits.

Limitations: a single rater, a single user, mostly German, only 31 "high" cases.

Decided on 09.12.2026: the automatic search starts with the hint line only. The plugin does not inject content from earlier sessions on its own, except when an intent to continue is detected.

## 14. Question about project assignment and memory skill

Headless sessions with Haiku and Sonnet, two runs each (`spike/plugin6/`, `spike/behave_test.py`).

**Question about project assignment** (8 runs)

- In all 8 runs the model asked the question and named the three options together with the existing projects. No model called `codeparsec project assign` on its own. The actual task was still completed.
- Haiku asked at the start of the answer, Sonnet only afterwards when given a work task.

**Memory skill versus auto-memory**

- With "Please remember permanently: …" the model loaded the skill in 8 of 8 runs and called `codeparsec memory add` with a suitable type. It did not write to the built-in auto-memory, even without rejection.
- With a casual "from now on: …" it used the skill in 0 of 4 runs. Three times nothing was saved, once Sonnet wrote to the built-in auto-memory.

Not tested: interactive sessions (where the model could use a question tool), Opus, `FileChanged` for the "mirror" mode.

## 15. Still open from the checklist

- Default retention period of the transcripts
- Intent to continue in the automatic search
- macOS and Linux; daemon start from a real hook
- Memory skill with casual wordings
- The remaining log formats and the remaining data reader profiles
- Read guard in long sessions and with bundled commands
