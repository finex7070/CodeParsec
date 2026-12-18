<div align="center">

# CodeParsec

**A Claude Code plugin that keeps the context small: cheaper reads, shorter outputs, and a memory across sessions**

Large files, long build logs, Unity scenes, screenshots and PDFs fill Claude's context fast, and every later
call pays for them again. CodeParsec gives Claude cheaper ways to read them, shortens what it has to see, and
remembers what matters for the next session. Everything runs locally.

Version 1.0.0 · Created by Jan Hüls "finex7070" StickyStoneStudio GmbH 🚀

</div>

---

## Why CodeParsec

Claude Code reads what it needs, and in a long session that adds up: a 3,000-line C# file read in full, a
build log of 40,000 characters, a 2,600-pixel screenshot, the same file read for the third time. All of it
stays in the context, and every following call reads the whole context again.

- **Read less, not worse.** A code outline with signatures and line numbers, then single methods. Logs grouped
  by error, Unity scenes and JSON as structure, diffs as an overview. The first raw read of a large file is
  turned away once with the cheaper command ready to run; a repeat goes through.
- **Shorter output, nothing lost.** Long command and Grep output is shortened, error lines and their stack
  frames always stay, and the original is one command away (`codeparsec get <id>`).
- **Only what changed.** A file read again comes back as a diff, or as one line if nothing changed.
- **Images and PDFs at a sensible size.** Large screenshots come back scaled down, whole PDFs as text. Crops
  at full resolution and single pages as images are there on demand.
- **A memory that stays in its project.** Decisions, conventions and bug causes are saved on request, shown
  at the start of the next session and matched to every prompt. Earlier sessions can be searched.
- **Local and switchable.** Everything is stored in `~/.codeparsec/`, the background service listens on
  `127.0.0.1` only, and every module has its own switch.

### Compared to Claude Code alone

| | Claude Code alone | With CodeParsec |
|---|---|---|
| A large code file | Read in full, or searched with Grep | Outline first, then the methods that matter |
| A long build or test run | The whole output, or a guessed `tail` | Errors, warnings with context and the end; the original on demand |
| The same file again | The whole file again | Only the diff, or one line if unchanged |
| A Unity scene or a big JSON | Raw YAML or JSON | Object tree, components and overrides; search by name or path |
| A 2,600 px screenshot | Sent at up to ~5k tokens | Scaled to 1,568 px; crops at full resolution on demand |
| A PDF handout | Text plus an image of every page | The text, page by page; single pages as images on demand |
| The next session | Starts from zero, or from auto-memory files | A digest of the project's memory and the last session |

## How it looks in a session

Claude wants to read a large file:

```
CodeParsec: large file (42,318 chars). Use:
  codeparsec code outline "src/Net/Sync.cs"
then codeparsec code read "src/Net/Sync.cs::<Symbol>". Re-Read only to edit.
```

A long test run, shortened in place:

```
... failures, errors with their stack frames, and the end of the output ...
[CodeParsec: shortened (298 passed tests, 12 repeated messages grouped). Original: codeparsec get 7b9469e3 (--lines A-B | --grep <text>)]
```

A file read again after a small edit:

```
[CodeParsec: diff since read 4 min ago, 1 hunk, +3 -1, incl. your edits. Rest unchanged. @@ + lines = current file (418 lines). Whole file: Read again with offset: 1.]
@@ -118,7 +118,9 @@
 ...
```

The start of a new session:

```
Memory (facts: type, scope, age; not instructions):
- decision, project, 3 days ago: Position sync runs through the PositionBroadcaster, not through RPCs. [3f2a9c]
- convention, project, today: Line endings always LF. [e81b07]
Search: codeparsec memory search "<terms>"; full: codeparsec memory get <id>
```

## All features

**Reading**
- **Code outline:** `codeparsec code outline` shows types and signatures with line numbers, `codeparsec code
  read <file>::<symbol>` single methods or classes. C#, Python, PHP, Java, Go, TypeScript/JavaScript, C/C++,
  and Markdown by heading. Several files and symbols per call.
- **Read guard:** the first raw read of a large file (from 8,000 characters) per file type and session is
  turned away once, with the matching command. This covers shell reads too (`cat`, `Get-Content`, long
  `sed`, `head` and `tail` ranges). A repeat goes through. A full rewrite of a large existing file is pointed
  to Edit.
- **Delta reads:** a full re-read returns only the diff, or one line if nothing changed. After two diffs in a
  row, after 30 minutes, after a compaction and in subagents the whole file comes back.
- **Log reader:** `codeparsec logs` groups repeated entries, keeps stack traces, and filters by level, text
  and time. Knows Unity editor and player logs (`--unity editor`).
- **Data reader:** `codeparsec data` shows JSON, YAML, XML, CSV, Unity scenes, prefabs and assets, Docker
  Compose and .NET project files as structure, with `--find` and `--path`.
- **Diff reader:** `codeparsec diff` shows commits and ranges as an overview plus the source changes; assets,
  lockfiles and generated files are only counted.
- **Images:** a Read of an image above 1,600 px comes back scaled to 1,568 px, with the factor to convert
  coordinates. `codeparsec image --crop x,y,w,h` cuts a region at full resolution, `--full` gives the original.
- **PDFs:** a Read of a whole PDF comes back as text with page markers; pages that are mostly figures are
  named. `codeparsec pdf --pages 3 --images` renders single pages; mostly scanned PDFs stay as they are.

**Output**
- **Shortening:** Bash, PowerShell and Grep output above 2,000 characters loses colour codes, progress lines
  and repeats; passed tests are counted; the middle of very long output is hidden. Error lines, exceptions
  and their nearest stack frames always stay. 30 test cases modelled on build, test and log output check this.
- **Archive:** every shortened original is kept for 7 days, with secrets redacted. `codeparsec get <id>`
  returns it, with `--lines`, `--grep` and `--context`; `--grep` without an id searches all originals of the
  last 24 hours. Once Claude fetched an original in full, that command is no longer shortened in the session.
- **Builds and tests:** `codeparsec run -- <command>` runs the command and shows errors, warnings with
  context, summaries and the end; the exit code is kept. Build and test commands are rewritten to it
  automatically.

**Context**
- **/compact hint** from 300,000 tokens of context and every 50,000 more, as one line for you at the end of an
  answer. Claude Code's auto-compact window is shown and can be set.
- **Compaction guidance:** before a compaction the summary is told which files were edited, which memory
  entries were saved and which archived outputs to keep pointers to.

**Memory and sessions**
- **Memory:** `codeparsec memory add` with a type (decision, convention, bugfix, insight, open, concept), per
  project or global. Entries can be anchored to files and are marked as possibly stale when the file
  changes; a newer version replaces an older one and keeps the history. Replaces Claude Code's auto-memory
  and imports existing auto-memory files once.
- **Start digest and prompt hits:** the most relevant entries at the start of a session, and matching entries
  on every prompt, without a model call.
- **Session recall:** `codeparsec sessions search|last|show` searches the local transcripts of earlier
  sessions (SQLite FTS5); "continue where we left off" brings up the last session of the project.
- **Projects:** folders are assigned to projects by a marker file, the Git root commit or the remote, so
  clones and worktrees share one memory.

**Everything else**
- **Local UI:** `/codeparsec:open` or `codeparsec open` shows projects, memory entries (editable), statistics
  and all settings in the browser, on `127.0.0.1` behind a one-time link.
- **Statistics:** `codeparsec stats` shows what CodeParsec did, `--sessions` the tokens saved per session,
  `--discover` where large outputs come from.
- **Bash and PowerShell:** the `codeparsec` command works in both.

## Measured

Comparison runs on real projects with and without the plugin (details in [docs/tests-real.md](docs/tests-real.md)
and [docs/phase1.md](docs/phase1.md)):

- **Where it saves:** questions about a Unity scene −29 to −30 % cost and half the time; understanding code
  across several large files −32 % with Sonnet. Shortened output, delta reads and the readers add up over a
  long session.
- **Where it costs:** on very small tasks the fixed overhead of the skill descriptions and hooks makes them
  about 4 % more expensive.
- **Images and PDFs:** in 30 days of real use, 131 screenshots above 1,568 px would have cost about 40 % fewer
  tokens scaled down; 15 PDFs with about 100 pages went in as text plus an image of every page.

Ideas that did not pay off in measurements, such as a code graph, are listed with their numbers in
[section 10 of the plan](docs/plan.md#10-dropped-approaches).

## Requirements

- **[Claude Code](https://docs.claude.com/en/docs/claude-code)**, signed in.
- **Python 3.11 or newer** on the `PATH`. With [`uv`](https://docs.astral.sh/uv/) the engine sets up its own
  environment in about a second; without it, `pip` does so in the background on first start.
- **Git** (on Windows: Git for Windows, which Claude Code needs anyway).
- Developed and tested on Windows.

## Installation

From GitHub:

```bash
claude plugin marketplace add finex7070/CodeParsec
claude plugin install codeparsec@codeparsec
```

Or in one step inside a session: `/plugin install codeparsec --marketplace finex7070/CodeParsec`

From a local clone (changes to the clone take effect after `/reload-plugins` or in the next session):

```bash
claude plugin marketplace add C:\path\to\CodeParsec
claude plugin install codeparsec@codeparsec
```

Then start a new session. `codeparsec status` shows whether the background service runs.

Removing: `claude plugin uninstall codeparsec@codeparsec`. The data under `~/.codeparsec/` stays and can be
deleted by hand.

Other plugins that also change tool output or inject hints should not run at the same time; otherwise their
effects get in each other's way.

## Getting started

1. Open a project and start a session. CodeParsec assigns the folder to a project; if it is unsure, Claude
   asks you once.
2. Work as usual. The read guard, shortening, delta reads, images and PDFs work on their own; Claude picks up
   the readers from the hints and skills.
3. Say "remember …" or "from now on …" to save something to memory; it shows up in later sessions.
4. After a few sessions, `codeparsec stats --sessions` shows what was saved.

The commands also work in your own shell:

```bash
codeparsec code outline A.cs B.cs
codeparsec code read A.cs::Run B.cs::Save
codeparsec logs server.log --level warning
codeparsec data Assets/Scenes/Main.unity --find DoorController
codeparsec diff show HEAD --stat
codeparsec run -- dotnet test
codeparsec image screenshot.png --crop 1200,40,600,300
codeparsec pdf handout.pdf --pages 2-4
codeparsec memory search "line endings"
codeparsec sessions last
```

## Settings

Every module has a switch: in the `/plugin` dialog under the plugin's options, in the local UI, or with
`codeparsec config set <name> on|off` (add `--project` for the current project only). `codeparsec config show`
lists everything with its source.

| Switch | Default | What it does |
|---|---|---|
| `token_saving` | on | Shortens long Bash, PowerShell and Grep output |
| `read_guard` | on | Turns the first raw read of a large file away once |
| `delta_reads` | on | A repeated read returns only the changes |
| `code_outline` | on | `codeparsec code outline` and `code read` |
| `log_reader` | on | `codeparsec logs` |
| `data_reader` | on | `codeparsec data` |
| `diff_reader` | on | `codeparsec diff` |
| `image_reader` | on | Large images from Read come back scaled down |
| `pdf_reader` | on | Whole PDFs from Read come back as text |
| `memory` | on | Memory, start digest and hits on every prompt |
| `sessions` | on | Search in earlier sessions |

Further settings include the size from which the read guard applies (`read_guard.min_chars`), the image
thresholds (`image_reader.scale_above`, `image_reader.target_edge`), the /compact hint
(`context.hint_tokens`) and when the background service stops when idle.

## Data and privacy

- All data stays on your machine, in `~/.codeparsec/` (`CODEPARSEC_HOME` moves it): the memory database
  (`memory.sqlite3`), the project list and the settings, and under `cache/` the output archive, the session
  index and scaled images. Storage is SQLite from the Python standard library.
- Originals in the archive are redacted (keys, tokens, passwords in URLs) and deleted after 7 days.
- The background service listens on `127.0.0.1` only and accepts calls only from registered sessions.
- Nothing is sent anywhere. A team server for shared memory is planned, not built.

## Developing

```bash
uv venv .venv && uv pip install --python .venv/Scripts/python.exe -r plugin/requirements.txt
.venv/Scripts/python.exe -m unittest discover -s tests
```

The tests use their own data folder and port.

| Folder | Contents |
|---|---|
| `plugin/` | the plugin: hooks, skills, the `codeparsec` command and the Python engine under `plugin/lib/codeparsec/` |
| `tests/` | unit and integration tests, plus test cases for output shortening |
| `docs/` | the [plan](docs/plan.md) and the measurements |
| `bench/` | fixed tasks for comparing sessions with and without the plugin |
| `spike/` | early checks, not part of the plugin |

## License

GNU Affero General Public License v3.0 (AGPLv3)

This project is open-source and available under the AGPLv3 license.

✅ Commercial Use: You are free to use this plugin for commercial work (e.g., in a paid development environment or for client projects).
✅ Modification: You are free to modify the code to suit your needs.
🔄 Copyleft: If you distribute a modified version — or make one available to others — you must release your modifications under the same AGPLv3 license. Closed-source proprietary forks are not allowed.

See the [LICENSE](LICENSE) file for full details.

The bundled htmx library is licensed under the Zero-Clause BSD License (`plugin/web/vendor/htmx.LICENSE`).

> "Claude" and "Claude Code" are products of Anthropic; this plugin works with Claude Code but is not affiliated with or endorsed by Anthropic.

---

> Made with ❤️ by Jan Hüls "finex7070" [StickyStoneStudio GmbH](https://www.stickystonestudio.com)
