# Plan: Plugin "CodeParsec"

As of: 17.12.2026

A Claude Code plugin in two parts:

- **Part 1, local engine:** saves tokens, feeds in information from earlier sessions on demand (from Claude Code's local transcripts), and keeps knowledge locally as memory.
- **Part 2, team server:** runs as a Docker container next to a MySQL/MariaDB container, receives shared memory live from the engines, and offers a Flask web app for viewing and managing it.

Part 1 is fully usable without Part 2.

---

## 1. Decisions made

| Topic | Decision |
|---|---|
| Language | Python for engine and server, shared package `core` |
| Database | Locally SQLite from the Python standard library, two files: the memory database (memory, projects, anchor targets) and the recoverable search index of the local transcripts (FTS5). The team server stores its data in MySQL/MariaDB. No separate change log |
| Scopes | The memory database holds global, cross-project memory and the memory of every project. Separated by kind via a table name and by project via a column. Same sync path |
| Project assignment | The marker file `.codeparsec/project` determines which project a folder and its subfolders belong to. If it is missing, the project is detected via the root commit, then the Git remote, and the file is created. Without a match the user is asked once |
| Validity | Entries carry a commit marker from which they apply (if the project is a Git repo) |
| Sync | State directly on nodes and edges, conflict resolution per entry |
| Sharing | Ask immediately if the user requested remembering; otherwise bundled at the end of the prompt |
| Login | Local accounts per user, later OIDC connection to Zitadel |
| Memory | Name for deliberate remembering. Known to the model through a skill; on "remember …" it asks directly whether locally or team-wide |
| Claude Code's auto-memory | A hook redirects remembering from the built-in memory to CodeParsec's memory (mode "replace" as default, "mirror" as alternative) |
| Automatic search | On every prompt a short search in memory and in the session history. With sufficient relevance only a hint line is added; the model loads content from earlier sessions itself when needed. Exception: "Pick up where we left off" loads the matching session directly |
| Earlier sessions | Retrieval only locally from the transcripts in the Claude folder. Whole sessions never end up in memory and are never synced |
| Switches | Token saving, the individual readers, read guard, memory, session retrieval and team sync can each be switched on and off |
| Background work | Pure Python, without an additional model and without token use |
| Name | CodeParsec. Command `codeparsec`, marker file `.codeparsec/project`. Free as a package name on PyPI, npm and crates.io (as of 09.12.2026); trademark and domains not checked |
| Target platform | Claude Code |
| Server scope | The team server comes last and starts with memory only; it has no repo access |
| Team write permissions | Write permission per project via roles, every contribution shows its author, admins can lock entries. No approval queue |
| Log reader | Its own skill: groups repetitions with count and order markers, optionally filters by level and keyword. Starts with Unity, PHP, Apache, nginx, Android logcat, Python and JSON lines plus a generic reader; further formats only after measurement and when needed. Custom formats can be added |
| Further readers | Code outline (in the `code` skill, already in Phase 1), data reader for YAML, JSON, XML and CSV with the profiles Unity, Docker Compose and .NET project files (`.csproj`, `.slnx`), diff reader |
| Read guard | Hook that, per file type and session, turns away the first raw read of a large file once and names the more economical command. After that raw reads of that file type go through; after 5 hours in the same session it turns one away again. Applies to Read and to shell reads (`cat`/`type`/`Get-Content` of one or several files, also after `cd <dir> &&`, and `sed -n`/`head`/`tail` over more than 150 lines); shorter excerpts and Read with `offset` always go through |
| Batch calls | All skill commands accept several targets in one call, so no single calls are needed |
| Token saving, initial scope | First whatever fills the most context according to the baseline: code outline with targeted reading of single symbols, read guard and compression of Bash, Grep and test output above about 2,000 characters. Delta reads came later and are on by default since 17.12.2026 |
| Operating system | Mainly Windows; testing happens there first |

Approaches that were tried and dropped are listed in section 10.

---

## 2. Structure

```
CodeParsec/
  plugin/                       the Claude plugin, self-contained
    .claude-plugin/plugin.json  Manifest
    hooks/hooks.json            Hooks
    bin/                        CLI `codeparsec` and the entry point for `command` hooks
    skills/                     the skills
    requirements.txt            third-party packages of the engine
    lib/codeparsec/
      core/                     shared by engine and server: paths, switches, redaction, project assignment, later schema and sync rules
      engine/                   Part 1: daemon, starter, hooks, commands, readers
  server/                       Part 2 (planned): Flask app, sync API, web UI, Dockerfile, docker compose file with the database (uses `core` from the plugin)
  tests/                        tests, run with `python -m unittest discover -s tests`
  docs/                         plan and results
  bench/                        fixed test tasks with and without the plugin
  spike/                        checks from Phase 0
```

The Python code lives in the plugin folder because an installed plugin only brings its own folder. The server copies `core` when building its image.

- **Daemon:** A local background service holds the memory database and the queue. A `SessionStart` hook starts it; the other hooks should not start a process per tool call. It is the only process that writes to the memory database, even with several concurrent sessions.
- **One daemon per machine:** All sessions of all projects use the same daemon; the separation by project happens in the daemon via the session's working directory. The fixed port is also the lock against a second daemon. If two users work on the same machine at the same time, only the first gets a daemon; that is not supported.
- **Securing the daemon:** It listens on localhost only. It evaluates hook calls only for registered sessions (unknown ones get an empty answer without effect), the CLI identifies itself with a secret from a file, and it rejects requests with an `Origin` header (web pages in the browser). That way no other local program can read memory or feed anything in.
- **Connecting the hooks to the daemon (checked in Phase 0, see `phase0.md`):** `http` hooks on a fixed port that is written in `hooks.json`. Measured 4–10 ms per call; a `command` hook with Python takes around 100 ms instead.
  - A random port does not work: a variable in the hook URL is discarded as invalid.
  - A secret in the header does not work: variables set via `CLAUDE_ENV_FILE` arrive there empty.
  - Instead the `SessionStart` hook (type `command`, reads the secret from the file) registers the session ID with the daemon. Every later hook call carries the session ID in its input; the daemon turns away unknown sessions.
  - If the fixed port is taken, the daemon does not start and the session runs without plugin features. Way out, if that becomes a problem in practice: hooks of type `mcp_tool` via a thin MCP server of the plugin (not checked).
- **Timeouts:** The default timeout for hooks is 600 s. Every hook gets its own short limit. An unreachable daemon is a non-blocking error (measured after 6 ms); the session then continues without plugin features.
- **Storage:** everything lives in one data folder that survives an uninstall. Recoverable data used to go to `${CLAUDE_PLUGIN_DATA}`, but only a hook-started daemon sees that variable; a daemon started from a shell then wrote to another place. Since 17.12.2026 it is `cache/`, and the daemon merges former plugin data folders into it once:

  ```
  ~/.codeparsec/           own data folder, survives an uninstall
    memory.sqlite3         the memory database (SQLite): global and project memory
    projects.toml          known projects with ID, name, root commits and remotes
    cache/                 recoverable
      archive/             raw output, restrictive file permissions
      sessions/            search index of the local transcripts (SQLite FTS5), references only
      savings.json         cache of the savings per session
  ```
- **Access for Claude:** CLI `codeparsec` in `bin/` (automatically on the Bash `PATH`) plus six short skills: `memory`, `sessions`, `code`, `logs`, `data` and `diff`. Only their descriptions sit permanently in the context.
- **One `--grep` everywhere:** Every reader takes `--grep <text>` (text or regular expression, case-insensitive): `get`, `diff`, `code read` (within the symbol or the whole file, matches assigned to the enclosing symbol), `run` (additional lines shown). Where the search already has its own name, `--grep` stands in for it: `logs` (`--match`), `data` (`--find`), `code outline` (`--match`). Reason: the model reaches for grep on its own; the same name everywhere saves looking it up.
- **Batch calls:** Every skill command accepts several targets in one call: several files, symbols, search terms, IDs or paths. The output is clearly separated per target, the token budget applies to the whole call and is split across the targets, and an error on one target does not abort the others. Reason: every single call rereads the whole context from the cache; in the test, targeted reading without batching took up to 16 calls instead of 5. The skills instruct the model to bundle related queries. Examples: `codeparsec code outline A.cs B.cs C.cs`, `codeparsec code read A.cs::Run B.cs::Save`, `codeparsec memory get <id> <id>`, `codeparsec logs a.log b.log`.
- **Requirement:** Python ≥ 3.11 on the developer machine; ready-made Windows packages for 3.11 to 3.14 exist for all dependencies. The main platform is Windows.
- **Bootstrap:** On first start the plugin sets up its own Python environment: with `uv` if available (1.2 s in the test), otherwise with `venv` and `pip` (12 s, runs in the background; meanwhile the session starts without plugin features). On later starts a look at a marker file built from the requirements and the Python version is enough. If the bootstrap does not work on a machine, the fallback is shipping a ready-made executable.
- **Storage engine:** Both local databases are SQLite from the Python standard library, in WAL mode so that readers do not wait for the daemon's writes. No native database package has to be installed.
- **Starting the daemon:** The `SessionStart` hook starts the daemon with `pythonw.exe` from the environment and with closed input and output streams, so it survives the end of the hook and shows no window. The daemon binds the port exclusively before opening the databases and reports via `/health` when it is ready (around 0.4 s after start in the test). If several sessions start at the same time, exactly one daemon wins. The starter checks whether the port is free by binding instead of trying to connect (which takes 2 s on Windows). Without requests the daemon exits after a configurable idle time.
- **Sessions and daemon lifetime:** The daemon records registered sessions in a file, so hooks of running sessions are accepted even after a daemon restart. A `SessionEnd` hook unregisters the session. Without a registered session the daemon exits after the idle time (default 30 minutes); with registered sessions only after 12 hours without a request. If the daemon dies in the middle of a session, the next `codeparsec` call or the next session start restarts it; in between the hooks go nowhere and the session continues without plugin features.
- **Own budget:** Fixed context footprint below about 500 tokens, hard limit per injection (Claude Code cuts at 10,000 characters). Every compression logs bytes before/after.

---

## 3. Memory, projects and data model

### 3.1 Global and project memory

All memory lives in one SQLite database (`~/.codeparsec/memory.sqlite3`) and is separated by kind and by project:

- **Relational layout:** Two tables hold every row. `node` holds entries, projects and the code files and symbols memory is anchored at, keyed by table name (`Memory`, `Project`, `CodeFile`, `CodeSymbol`) and ID. `edge` holds the links between them (anchors, replaces, contradicts and so on), keyed by kind and both ends. The columns used for filtering (project ID, sync state, deletion marker) are real columns; the other fields are a JSON column. A third table `meta` keeps schema version, logical clock and markers. The team server uses the same layout, so local and server schema stay close.
- **By project via a column:** Every row carries the project ID. For global memory it is empty.
- **No tables per project:** The schema stays fixed, no matter how many projects there are.
- **Search:** Memory is small (hundreds to a few thousand entries). The search loads all entries of the project and global memory and ranks them in Python (section 4.2); there is no full-text index on memory. Only the session index uses FTS5.
- **Takeover from Ladybug:** Memory used to live in a Ladybug graph database (section 10). On the first start with SQLite the daemon copies it over once, leaves behind code nodes no memory entry points to, and renames the old folder to `graph.migrated`.

Queries, switches and sync filter by table and project ID.

| Scope | Count | Content |
|---|---|---|
| Global memory | one | Knowledge that applies across projects: preferences, general conventions, tool experience, transferable insights. Plus one node per project and dependencies between projects |
| Project memory | one per project | Decisions, conventions, bugs, insights and open items of this project; no session transcripts |

- **Where an entry goes:** By default the model stores into the project, and with `codeparsec memory add --global` into global memory. Entries can later be promoted from the project to global memory and demoted back into a project (`memory demote`). A `--global` text that names the current project is stored in the project. Without a project, Claude Code's auto memory is neither turned away nor imported (except `user` topics), since every entry there would be global and show up in all other projects; the one-time import of a folder's auto memory waits until the folder has a project.
- **Retrieval:** Start digest and on-demand retrieval search project memory and global memory. Project matches take precedence; the token budget is split.
- **Links across scopes:** Because everything is in one database, links are real edges, for example from a memory entry to a code location or from a project entry to a global one. During sync such an edge is only transferred if both ends are synced.
- **Removing a project:** A dedicated command deletes all nodes and edges of a project from the database.
- **Session without a project:** Token saving, session retrieval for this path and global memory are available, but no project memory.

### 3.2 Project assignment

Every project has its own project ID and a name. The only thing that counts is the marker file `.codeparsec/project`: it determines which project a folder and everything below it belongs to.

**Flow at session start**

1. **Look for the marker file:** The engine walks up from the working directory and takes the nearest file. A subfolder with its own file is therefore its own project, for example in a monorepo.
2. **No file, but a Git repo:** The engine first compares the root commit, then the Git remote, with the known projects (locally and, if connected, on the team server). On a match it creates the marker file in the repo's root directory.
3. **No match or no Git:** The user is asked once for this path. The choices are: create a new project, assign to an existing project, or use no project. The first two answers are saved as a marker file.

**Details**

- **File content:** Project ID and project name, nothing else. It contains no personal data and is meant to be committed to the repo, so everyone on the team lands in the same project without detection. The engine never commits by itself. Anyone who wants to keep the file local can have it hidden via `.git/info/exclude` through a setting.
- **Root commit:** With several roots, the oldest one reachable from the default branch counts. Shallow clones lack it; then the remote applies directly.
- **Remote:** The URL is normalized (SSH and HTTPS form, `.git`, host case); `origin` takes precedence.
- **Known identifiers:** Every project records its root commits and remotes, locally and on the server. If a repo moves, it is still recognized via the root commit.
- **Forks:** A fork has the same root commit and is therefore automatically assigned to the same project. If it should be a project of its own, the user reassigns it (`codeparsec project assign`), which overwrites the marker file.
- **Unknown ID in the file:** If a marker file arrives via clone or pull whose project does not exist locally yet, it is fetched from the server or, without a server, created locally with this ID. No question is needed.
- **The question:** The `SessionStart` hook tells the model that the path is not assigned to any project, together with the names of the existing projects. The model asks the question in its first answer and calls `codeparsec project assign` only after the user's answer. In the test that happened in 8 of 8 runs; with a work task the question sometimes came only after the task instead of at the start. Until the answer, the session runs without a project.
- **No project:** If the user picks this answer, sessions in this folder and everything below run without a project, i.e. without project memory. The choice is recorded locally in the data folder (`~/.codeparsec/`) and not written to the repo, because it is a personal decision. There is no further question; `codeparsec project assign` lifts it at any time. A marker file in a subfolder takes precedence.
- **Non-interactive:** Without a way to ask, the session runs without a project, and the question comes at the next interactive start.
- **Duplicates:** If two people independently create a project for the same repo, the engine merges them as soon as one of the two marker files arrives via pull; on the server an admin can do it in the web app.
- **Folder not writable:** The assignment then applies only to the running session.
- Commit validity exists only for projects with Git.

### 3.3 Data model

Global and project memory use the same schema.

| | Types |
|---|---|
| Code nodes | File and symbol as anchor targets of memory |
| Memory nodes | Decision, convention, bug/fix, insight, open item, concept |
| Edges | touches, justifies, replaces, contradicts, fixes, anchored at, depends on (between projects) |

**Fields on every node and every edge**

| Field | Purpose |
|---|---|
| ID | Code: from project, path and qualified symbol name. Memory: random and unique |
| Project ID | Which project the entry belongs to; empty for global memory. Whether memory or code follows from the table |
| Confidence level | `EXTRACTED`, `INFERRED` or `AMBIGUOUS` |
| Origin | Author, timestamp and ID of the originating session (as a reference only) |
| Originating project | For global entries, optionally the project they were created in. Whether an entry is global or project-specific follows from its project ID |
| Visibility | `private` or `team` |
| `valid_from_commit` | Commit from which the entry applies; empty without Git |
| `version`, `unsent`, `server_pos`, `deleted_at` | Sync state, see section 5 |

**Commit validity**

- "Valid from commit X" means valid in X and all its descendants. The engine checks ancestry locally via Git.
- Memory: entries record the HEAD commit at creation and the content hash of their anchors. If the hash changes, the entry is marked as "possibly outdated".

**Linking memory and code:** Anchor edges lead from the memory entry to the file node. `--anchor File::Symbol` anchors to the file and keeps the symbol name as a tag on the entry. Anchors to symbol nodes written while the code graph existed are still read and shown.

---

## 4. Part 1: Local engine

### 4.1 Token saving

- `PostToolUse` replaces long Bash, Grep and test output with a short version via `updatedToolOutput`. Error lines are always kept.
- Compression only kicks in above about 2,000 characters. According to the baseline, 73.5 % of the characters of all tool results lie above that, but only a small share of the calls.
- **Where the context comes from (baseline, 498 sessions):** 52 % of the growth is tool results. Of that, 39 % is Read, more than half of it C# files, and 43 % is Bash and PowerShell, there mostly reading files with `sed`, `grep` and `cat`. The result of a Read is not replaced, because the model needs the exact content for editing. The lever there is that the model reads more selectively: first the outline, then the single symbol (section 4.6).
- The short version is labelled as such and has the same form as the tool's original output (forms per tool in `phase0.md`). Without the label the model takes it for a contradiction to the call.
- The original goes into the archive redacted; the short version contains an ID for reloading (`codeparsec get <id>`, targeted with `--lines` and `--grep`, `--context N` for lines before and after, several IDs in one call; `--grep` without an ID searches the originals of the last 24 hours). Originals are deleted after 7 days.
- **Lost bets:** If the model fetches an original back in full without a filter, shortening that call was a miss. The engine records the call (command with normalized whitespace) for the session and no longer shortens it there.
- **Rules:** Remove colour codes and overwritten progress lines, truncate overlong lines, count passed tests instead of showing them, collapse runs of similar lines, and hide the middle of very long output. Lines that look like an error or warning always stay, with line number. So does the nearest stack frame before and after each of them; in the hidden middle, lines of a new kind come before repeats. A suite of 30 synthetic outputs (`tests/fixtures/shortening/`) states per case what must survive.
- **Never shortened** is what the model asked for verbatim: commands that print files or diffs (`cat`, `sed`, `head`, `tail`, `git diff`, `git show`), as well as JSON and XML, which the data reader handles. Also not when shortening saves less than 20 %.
- **Large output:** From about 30,000 characters Claude Code stores the output in a file itself and shows the model only the first 2 KB. In that case the hook reads the complete file and returns its short version with the beginning, the end and the error lines from the middle.
- **`stats --discover`:** Reads the local transcripts of the last N days (default 14) and shows, per tool, command family and file type, how many large results (from 2,000 characters) there were, how many characters, what share was shortened and what share deliberately stayed verbatim. Numbers only. First run (14 days, 149 sessions, 2 s): whole C# files via Read 23 % of the volume, `sed` 10 % (verbatim), Markdown via Read 9 %, `grep` in the shell 7 %, the Grep tool 3 % and never shortened until then.
- **Measured on our own transcripts:** The rules save 1.9 % for Bash, 11.5 % for PowerShell and nothing for Grep. 89 % of the volume in large Bash results is verbatim file and diff output. Shortening output is therefore a small lever; the big one remains reading.
- **Limit: failed commands.** If a command ends with an error code, Claude Code calls `PostToolUseFailure`, and there the output cannot be replaced. Failed builds and tests are therefore not shortened. A way out would be rewriting commands via `PreToolUse` so that they print their error code as text and succeed themselves; but that changes what the model learns about the outcome, and is not built. What is built instead is `codeparsec run -- <command>`: the command runs on the client side in the caller's environment, the engine shows only errors and warnings with two lines of context each, summary lines and the last twelve lines, the exit code is passed through unchanged, the original is in the archive. Because `codeparsec` shortens the output itself, this also works for failed builds. A one-time hint per session points to `run` as soon as a build or test output was shortened; it is not in the skill descriptions, so as not to increase the fixed overhead.
- **PowerShell:** `plugin/bin/codeparsec` is a Bash script, which PowerShell cannot run. `codeparsec.ps1` next to it starts the same command line; PowerShell prefers it on its own. It restores what PowerShell changes on the way into a script (the first `--`, `a,b`, `-p:X=Y`) and sets UTF-8 for input and output.
- **Build and tests automatically via `run`:** The `PreToolUse` hook rewrites plain build and test commands (`dotnet build|test|publish`, `msbuild`, `npm test`, `pytest`, `python -m unittest`, `go test`, `cargo test|build`, `mvn`, `gradle`, `make`, `tsc`, `jest`, `vitest`, `phpunit` and others, also after `cd <folder> &&`) to `codeparsec run -- <command>`. Commands with pipes, redirections, several commands or command substitution stay unchanged. Claude Code checks permission rules against the rewritten command; so that a deny or ask rule for the original command is not bypassed, rewriting is skipped as long as such a rule in the user or project settings names the program (or applies to Bash/PowerShell as a whole). The hook makes no permission decision of its own. Switch: `token_saving.rewrite_builds` (on). **Route via a command hook:** In auto mode Claude Code rejects a call that an HTTP hook has modified; command hooks are exempt from this. Rewriting therefore runs through a separate `PreToolUse` command hook for Bash and PowerShell, which passes the hook data to the daemon via `curl` (`/hook/PreToolUseRewrite`). Without a change the daemon answers with empty output. Cost: around 70 ms per shell call; if no daemon is running, `curl` ends silently. The notices "A hook gave no usable answer" in the desktop app did not come from this hook but from orphaned hooks of an uninstalled plugin in the user settings. In the test runs rewriting rarely kicked in, because the models mostly redirect test output into a file; an appended `2>&1 | tail -n N` is rewritten along with it.
- **Group similar messages:** Compiler, linter and build messages (MSBuild/Unity/tsc, gcc/clang, ruff/flake8/eslint) of the same severity and code are merged into one line with count, number of files and the first three locations, even when they are scattered. Exact repetitions (MSBuild prints every warning twice) count once. Errors stay verbatim up to five per code. Applies when shortening and in `run`.
- **Group search matches by file:** Grep results and the output of `grep`, `rg`, `git grep` and `findstr` in the shell get the path once as a header line instead of before every match line. No match is dropped; applied only when almost all lines are matches and it saves at least 15 %.
- Structured data (JSON, YAML, XML) in tool output above a threshold is shown more compactly with the logic of the data reader (section 4.6).
- **Delta reads:** When a file is read again, only the diff comes back, and one line if the content is unchanged. When in doubt the whole file comes back: for small files, after 30 minutes, after two diffs in a row, after a compaction, for excerpts and in subagents. Every diff and every "unchanged" line ends with how to get the whole file (`Read` with `offset: 1`), so a model that lacks the old content can fetch it at once. In the test (54 sessions, three scenarios) no edit broke; Sonnet saved 11 %, Haiku read the file in full afterwards anyway and paid 29 % more. Long sessions are unchecked. Off with `codeparsec config set delta_reads off`.
- Secret redaction runs before every write.

### 4.2 Memory

Memory is the deliberate remembering and retrieving of knowledge, stored in the memory database (section 3.1). It is a feature of its own with its own skill, its own commands (`codeparsec memory …`) and its own switch, separate from session retrieval. No additional model runs in the background, and nothing is written to memory automatically from sessions.

**The memory skill**

The skill tells the model that and how it can remember things. Only its short description sits permanently in the context; the rest is loaded when needed.

- **When the user asks for it:** Phrases like "remember …", "from now on always …" or "don't forget …" trigger the skill. "Forget …" marks an entry as deleted.
- **Casual phrasing:** In Phase 0, "Please remember permanently: …" triggered the skill in 8 of 8 runs, a casual "from now on: …" in 0 of 4. The `UserPromptSubmit` hook therefore detects such phrasings and appends a line: that the prompt sets something for the future and that without an entry it will be forgotten in the next session. With this wording Haiku stored the rule; a weaker wording ("can be recorded") had no effect.
- **On its own initiative, when it makes sense:** For a decision that was made, a new convention, a non-obvious insight or the cause of a recurring error. Not for intermediate states of the current task and not for things that follow directly from the code.
- **Flow:** The model picks type and target (project or global), anchors the entry at the affected files or symbols and calls `codeparsec memory add`. The call costs only a few output tokens.
- **Asking local or team:** See section 5.
- **Retrieval:** `codeparsec memory search`, then `neighbors`, then `get`.

**Hook for Claude's built-in auto-memory**

Claude Code has its own auto-memory: on its own or on "remember …" the model stores notes under `~/.claude/projects/<project>/memory/` (`MEMORY.md` as index, plus topic files with a type `user`, `feedback`, `project` or `reference`). A hook picks up these writes so that they also land in CodeParsec's memory.

- **Triggers:** For turning away, `PreToolUse` on Write and Edit with a path check, because only this hook can prevent a write. For mirroring, `PostToolUse` on the same writes, plus `FileChanged` on the directory as a safeguard (runs only after the change and cannot turn anything away).
- **Mode "replace" (default):** Write attempts into the auto-memory are turned away via `PreToolUse` with a pointer to `codeparsec memory add`. The official switch-off (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`) is no substitute: in the test the model then wrote the note into a new `CLAUDE.md`. There is only one store. Existing auto-memory entries are imported into memory once on first start. Setting: `memory.auto_memory` with the values `ersetzen`, `spiegeln` and `aus`.
- **Mode "mirror":** The auto-memory keeps working unchanged; every new or changed entry is additionally imported as an entry into memory. Duplicate entries are detected by content, and the start digest leaves out mirrored entries because Claude Code loads `MEMORY.md` itself anyway.
- **Mapping:** Type `user` goes into global memory and always stays private. The other types go into project memory. Files named in the text are set as inferred anchors.
- **Changes and deletions (only in mode "mirror"):** A changed topic file creates a new version of the node. A deleted file marks the node as outdated instead of removing it.

**Further points**

- **Further sources:** Entries from team sync and edits in the web app.
- **Origin:** Every entry records the ID of the session in which it was created, as a reference only.
- **Relevance without an LLM:** Term ranking over all entries in Python (no full-text index), proximity to the files currently being edited via anchors, and recency.
- **Ranking:** The engine counts how often an entry was retrieved. Together with age and type this determines the order; entries that are never used slide down.
- **Start digest:** `SessionStart` compactly injects the most important entries of the project and global memory according to this ranking. After a compaction the digest is fed in again; `PreCompact` names the memory entries saved in the session (section 4.6, context size).
- **Automatic search on every prompt:** See section 4.4.

### 4.3 Session retrieval from local transcripts

Session retrieval is a feature of its own with its own skill, its own commands (`codeparsec sessions …`) and its own switch. It writes nothing to memory.

Information from earlier sessions comes exclusively from the transcripts Claude Code stores locally (`~/.claude/projects/`). They are read there on demand, not copied into memory and never synced.

- **Mapping:** The engine maps a transcript to the project via its working directory, by the same rules as in section 3.2. The working directory is on every line of the transcript and can change within a session; therefore the individual line counts, not the folder name.
- **Search:** `codeparsec sessions search <term>` returns a compact list of matches (session, date, excerpt). `codeparsec sessions show <id>` loads a specific section, with token budget, compressed tool output and secret redaction.
- **Automatic hints:** The start digest contains a line about the last session in the project (time, request, last edited files). In addition the engine automatically searches the transcripts on every prompt, see section 4.4.
- **Search index:** So that the search is fast enough on every prompt, the engine keeps a local search index over the transcripts (session ID, project, time span, request, edited files, keywords, position in the file). It is updated in the background, is separate from memory and is never synced. The contents themselves remain only in the original files. If Claude Code deletes a transcript, its entries and the session card also disappear from the index.
- **Search index technology:** SQLite FTS5 from the Python standard library, as a separate file next to the memory database. This needs no additional dependency and keeps the references to transcripts out of the database that is synced. The index holds only prompts and answer texts with file and position, no tool output. Measured in Phase 0: initial build 7.3 s for 1,288 transcripts, search 1–17 ms.
- **Reach:** Claude Code deletes old transcripts after a configurable period (`cleanupPeriodDays`, to my knowledge 30 days by default). Retrieval only reaches back as far as transcripts exist. What should last longer belongs in memory via `memory add`.
- **This machine only:** Transcripts from other devices or team members are not reachable.
- **Jump to the source:** Via the session ID on a memory entry, the originating session can be opened locally as long as its transcript still exists.

### 4.4 Automatic search on every prompt

On every user prompt the engine briefly searches both sources and feeds in what fits, without the model having to ask. Memory and session retrieval remain separate features; this step just calls both one after the other.

- **Trigger:** The `UserPromptSubmit` hook sends the prompt to the daemon. There two searches run in parallel: one in memory (project and global) and one in the search index of the local session transcripts.
- **Relevance without an LLM:** A score of three parts: the sum of the rarity scores of the prompt terms that occur in the best section, a bonus for the same project and a penalty for age. For memory, proximity to the files currently being edited is added. The raw score of the full-text search is no good as a threshold. Identifier detection and word pairs brought nothing in the test.
- **Measured on 248 hand-rated matches:** For the hint line, 78 % of the injections were relevant with this rule (raw score: 61 %), for around 11 % of all prompts. For the content level no rule separates reliably: only 56 % of the injections were pertinent, 81 % at least marginally fitting.
- **Cleaning the index:** Boilerplate such as attachment notices and paths of pasted images is removed before indexing. Resumed or forked copies of the current conversation count as the current session and are not counted as matches.
- **Only a hint line:** Below the threshold nothing comes, which is the case for most prompts (around 89 % in the test). Above it comes one line per match with date, topic and ID ("possible earlier session from … on topic X, ID …, load if needed"), at most two matches. The plugin does not feed in content from earlier sessions on its own; the model loads it when needed with `codeparsec sessions show`. Prompts with fewer than four meaningful terms and slash commands are skipped; in the test none of these short prompts had a pertinent match.
- **Why no content level:** In the test only 56 % of the injections with content were really pertinent. An unfitting injection of 300 to 400 tokens is reread on every following call and can put the model on the wrong track; an unfitting hint line costs around 30 tokens. The content level is only added once the measurement in Phase 2 shows a more accurate rule.
- **Memory matches:** Up to three entries come from memory, short ones verbatim, longer ones as a line with ID. Memory entries are stored deliberately and are short; the hit-rate measurement only concerned the session search. Whether the same restraint is needed here is measured in Phase 2.
- **Session card:** The engine derives the request (first prompt) and edited files from the transcript during indexing and stores them in the search index. The card appears in `codeparsec sessions search` and `show` and with the resume intent, not in the hint line.
- **Resume intent:** If the engine recognizes phrases like "last session", "where we left off" or "pick up where we left off", it feeds in the matching session of the same project directly, even without a keyword match. If the prompt names a topic, the session matching it wins, otherwise the most recent one. What gets fed in is the session card and the end of the transcript (last state, open items), with its own somewhat larger budget.
- **Budget:** Hint lines and memory matches together at most about 150 tokens per prompt, configurable. The resume intent has its own larger budget.
- **No repetition:** Every match is fed in only once per session, until the next compaction. What was already in the start digest is left out. The current session does not search itself.
- **Time limit:** If the search takes longer than about 150 ms, nothing is fed in and the prompt continues unchanged.
- **Wording:** As facts ("In a session from … , … was …"), not as an instruction, so that Claude Code's prompt-injection protections do not kick in.
- **Switches:** Every part follows its module switch. In addition, automatic search can be switched off per source (`auto_search.memory`, `auto_search.sessions`) without switching off memory or session retrieval themselves. `auto_search.max_chars` limits the injection per prompt.
- **Measurement:** The engine counts how often a hint line came and how often the model loaded the session afterwards. From that the threshold is adjusted and it is decided whether a content level is worthwhile.

### 4.5 Log reader

A skill of its own (`logs`) with the command `codeparsec logs`. It reads log files so that only the essentials land in the context: repetitions are grouped, and it can filter by level and keyword. Everything runs locally in Python, without a model.

**Formats**

The long-term goal is to cover all logs that someone developing websites, web apps, mobile apps or games deals with. It starts small and is only extended when measurement shows the benefit and a format is actually missing.

- **Start (Phase 1):** Unity (Editor, Player), PHP (error log), Apache, nginx, Android logcat, Python (logging with tracebacks), JSON lines.
- **Generic reader, from the start:** For everything else. It recognizes timestamps, level words and continuation lines and uses them to group and filter unknown logs too.
- **Later as needed (Phase 1d):** Unreal Engine, Godot, Laravel and Symfony, .NET (ASP.NET Core, NLog, Serilog), IIS, iOS/Xcode, Flutter, build and CI logs, Linux syslog and journald, Docker, Kubernetes, database logs, Java, Node.js, Go.

- **Formats as descriptions, not code:** Every format is a small definition: detection pattern, start of an entry, timestamp, level mapping, rule for continuation lines. New formats are added that way without touching the engine.
- **Custom formats:** Users store their own definitions globally or in the project under `.codeparsec/`, for example for an application's in-house log.
- **Wrappers (with the later formats):** Docker Compose, Kubernetes and CI systems put their own prefixes in front of every line. The reader first strips the wrapper and then recognizes the actual format inside.
- **Detection:** Automatically from the first lines, can be overridden by an option. Mixed files are detected section by section.
- **Entries instead of lines:** A multi-line entry including its stack trace counts as one. At the start, stack traces of C#, PHP, Python and Java (logcat) are recognized.
- **Locations:** The usual paths of the Unity logs are built in (`codeparsec logs --unity editor`).
- **Input:** A file or a pipe, for example from `journalctl`, `docker logs` or `adb logcat`.

**Grouping repetitions**

- **Identical entries:** Entries occurring several times appear only once in the text, with count, first and last timestamp and line numbers.
- **Similar entries (default):** Varying parts like timestamps, numbers, IDs, GUIDs and IP addresses are masked during comparison. "Timeout after 31 ms" and "Timeout after 48 ms" yield one entry with a value range. With an option only exact equality counts.
- **Stack traces:** Identical traces are recognized by their top frames and merged.
- **Order markers:** Every grouped entry gets an identifier on its first occurrence. If it occurs again later, only a short marker with identifier and count stands at that spot. Directly consecutive repetitions are merged into one marker, so that not every single hit costs a line.
- **Sections in editor logs:** Unity editor logs consist almost entirely of single-line build, import and shader messages that differ in the file name and therefore cannot be grouped (in the test the full mode stayed at half the raw size). Such blocks are collapsed as a section into one line with a count. In addition, relative paths and quoted names can be masked during comparison.
- **Implementation status (Phase 1.4):** Collapsing also covers markers and single-line groups with fewer than ten occurrences; otherwise an editor log stayed at a quarter of the raw size. Not yet implemented are the value range for similar entries, section-by-section detection of mixed files and use of the log reader in automatic compression. Details in `phase1.md`.
- **Shortening stack traces:** On the first occurrence at most 12 frames are shown, the rest as a line range to read up on.

```
[E1] 10:02:11 ERROR NullReferenceException in DoorController.Update (line 120)
       at DoorController.Update () DoorController.cs:88
[W1] 10:02:11 WARN  Shader 'Foo' missing, using fallback (line 131)
↻ E1 ×412 (lines 140–2890, until 10:07:55)
[E2] 10:07:56 ERROR Connection to <IP> lost (line 2891)
↻ W1 ×3, ↻ E1 ×57 (lines 2900–3400)
Total: E1 ×470, W1 ×4, E2 ×1
```

**Filters (all optional)**

- **By level:** Debug, Info, Warning, Error and Fatal, individually or "from level". The formats' levels are mapped onto these: for Unity Log, Warning, Error, Exception and Assert, for PHP Notice, Warning, Fatal error and Parse error, for logcat the letters V, D, I, W, E, F, for access logs the status codes (4xx as Warning, 5xx as Error). For logcat you can additionally filter by tag.
- **Level unknown:** Unity writes no level into the line; it can only be derived from the stack trace, and in the test that worked for 0 to 46 % of the entries depending on the log. Such entries get the level "unknown" instead of a guessed one. For logs with many unknown entries the "from level" filter shows a note about them instead of silently leaving them out.
- **By keyword:** Include and exclude, also as a regular expression, optionally with a few context entries before and after.
- **By time and position:** Time span, beginning or end of the file.

**Output**

- Token budget with continuation ("continue from entry N").
- Line numbers are kept, so the model can read the raw spot in a targeted way when needed.
- Optionally only the overview: entries sorted by frequency, without chronological order.
- Secret redaction runs here too.
- Large files are read as a stream and never loaded completely into memory. Only the groups and markers are buffered, so that the count can already be shown at the first occurrence.
- The overview shows only the most frequent entries; the rest can be retrieved.

**Link to token saving**

- Planned, not built: the automatic compression from section 4.1 uses the same log logic when a Bash output looks like a log (`journalctl`, `docker logs`).
- If the model wants to read a large log file directly, the read guard (section 4.6) turns the call away once and names the log reader.

### 4.6 Further readers and read guard

Three further readers following the pattern of the log reader: Python prepares something large locally, only the essentials land in the context. All run without a model, with token budget and secret redaction.

**Code outline** (part of the `code` skill)

- `codeparsec code outline <file>` shows only namespaces, classes and method signatures with line numbers, without bodies.
- `codeparsec code read <file>::<symbol>` then reads a single method or class in a targeted way. `<symbol>` is `Name`, `Type.Name`, `Name(Types)` or `Name:LINE`.
- Both commands accept several files and several symbols in one call (batch calls, section 2).
- Uses Tree-sitter directly on the file, without a project index. Languages: C#, Python, PHP, Java, Go, TypeScript/JavaScript and C/C++; Markdown by heading.
- For very large files there are filters (public members only, types only, name patterns) and pages; in the test the outline of a file with 711,000 characters still had 67,000 characters.
- Measured on 916 C# files: the outline is around 11 % of the raw size. Below around 500 characters it does not pay off.

**Data reader** (skill `data`)

A generic reader for structured files in YAML, JSON, XML and CSV, with profiles for particular kinds of files. The structure is the same as for the log formats: a generic part that always works, and profiles as small descriptions that add domain knowledge.

- **Generic, for YAML, JSON and XML:** `codeparsec data <file>` shows the structure instead of the content: keys or elements, types, nesting, number of list entries and a few examples. Long lists of similar entries are collapsed into a pattern with a count.
- **Targeted access:** A subtree by path (`--path dienste.web.umgebung`), search by key or value. In YAML several documents can be addressed individually; in XML attributes and namespaces are taken into account.
- **CSV and TSV:** Instead of the rows you get column names, detected types, row count, a few example rows and per-column statistics (empty values, number of distinct values, smallest and largest value). Delimiter and character encoding are detected. Rows can be filtered by column value and columns selected.
- **Long values:** Embedded blocks like Base64 data or very long strings are shortened to length and beginning.
- **Automatically during token saving:** The same logic applies when a Bash output is large JSON, YAML or XML, for example an API response.
- **Unity profile (at start):** Recognized by the file's header lines and applies to scenes (`.unity`), prefabs (`.prefab`) and ScriptableObjects (`.asset`).
  - Output as a tree of GameObjects and components instead of a list of documents full of IDs.
  - The reader works only on the file being read and builds no index. References between objects in the same file are resolved to their names. Scripts are named by the class name that Unity 6 writes into the file (`m_EditorClassIdentifier`); in the test that covered 65 % of the scripts in scenes and 94 % in prefabs. Remaining scripts and references to other files (materials, meshes, nested prefabs) stay as shortened GUIDs.
  - Resolving GUIDs to file and script names is a separate, later feature (Unity asset index, Phase 8). If it exists, the reader uses it; without it the reader stays fully usable.
  - For components only the fields that are set, for prefab instances only the deviations from the prefab.
  - Queries: one object by path in detail, or all objects with a particular component. The search covers the file being read; scripts can be given by GUID. Nested prefabs appear as an instance with GUID and are not searched, which the output points out. The search has its own token budget.
  - Many similar sibling objects are collapsed into a pattern with a count; if individual instances deviate, that is noted.
  - Measured without an index: the overview is around 670 times smaller than the raw file for scenes and around 190 times for prefabs; small ScriptableObjects shrink only by a factor of 2.
  - Unity's YAML deviates from the standard and is therefore read with its own tolerant parser.
- **Docker Compose profile (at start):** Recognized by file name and structure. Output as an overview of the services with image or build path, ports, volumes, networks, dependencies between the services and the names of the environment variables. Values of environment variables go through secret redaction. A single service can be retrieved in detail.
- **.NET project file profile (at start):** For `.csproj` and `.slnx`.
  - `.csproj`: target framework, package references with versions, project references and the important properties. For old-style project files that list every source file individually, the file lists are collapsed into a count.
  - `.slnx`: list of projects with paths and folders. The format is XML and goes through the generic XML part. The classic `.sln` format is not XML and would need its own reader; it is not included for now.
- **Without a profile** the generic part stays fully usable. Custom profiles can be stored like the log formats.

Candidates for later, not planned:

| Kind | Candidates |
|---|---|
| Further basic formats | TOML, INI, `.env` and `.properties`, HTML (page structure without scripts and styles) |
| Dependency profiles | Lockfiles (`composer.lock`, `package-lock.json`, Unity's `packages-lock.json`): only packages and versions |
| .NET profiles | classic `.sln`, `web.config`, `.resx` |
| Unity profiles | Animations and animator controllers, Shader Graph, project settings |
| Separate feature for Unity | Asset index: resolves GUIDs to file and script names (in the test 35,505 entries, initial build 141 s, then 4 s; scripts from DLLs only partly nameable) |
| Mobile app profiles | `AndroidManifest.xml`, Android layouts, iOS `Info.plist`, storyboards |
| Web and operations profiles | OpenAPI descriptions, HAR files (recorded network requests), Kubernetes manifests, CI files, Terraform state |
| Other | Translation files (`.po`, `.xliff`, i18n JSON), Jupyter notebooks without outputs, SVG without path data |

**Diff reader** (skill `diff`)

- Summarizes large diffs: first an overview per file with added and removed lines, then the changes to the source code.
- Lockfiles, `.meta` files, generated, minified and binary files, Unity assets and Git LFS pointers are only counted, not shown. "Generated" is recognized by file extension and path, not by long lines.
- Deleted files are collapsed into one line, lines over 400 characters truncated. Together, both brought more in the test than hiding non-source text.
- One context line per change by default, configurable.
- Merge commits with a combined diff are shortened like normal diffs.
- Expectation: measured on 40 real commits, 36 % of the raw diff remained, with a large spread per commit. The diff reader therefore saves considerably less than the other readers.
- Pure whitespace changes and renames are collapsed into one line.
- Individual files can be reloaded in full in a targeted way.
- **`--grep <text>`:** Overview plus only the matching changed lines, with context and line number (`+12:` new, `-30:` old line). In the commit review example 2,100 instead of 12,000 characters, with all the places asked about.
- **Budget 3,000 tokens by default** (previously 6,000). What does not fit appears with its key lines: new definitions, constants and command-line options with line number, up to eight per file. Tests get the budget last. Reason: when reviewing a commit with Opus, the full output (21,000 characters) cost more than the targeted `git show | grep` route without the plugin (5,000 characters).
- The same logic applies automatically during token saving when a Bash output is a diff (`git diff`, `git show`).

**Read guard** (hook, not a skill)

- **What it does:** If the model wants to read a large file raw for which there is a more economical route, the hook turns that call away and names the matching command with the file path, ready to run on a line of its own. The message is short and in English (three lines: reason, command, condition for retrying "only if you are going to edit this file"), because Opus ignored the longer German version and repeated the Read immediately. The note states explicitly that it applies to all files of this type. If the model does need the whole file, for example for editing, it repeats the call and that goes through. The guard does not change any output.
- **Once per file type:** Turning away happens only once per file type and session, for example on the first raw read of a large `.cs` file. After that the model knows the reader exists for this type, and further raw reads of the same type go through. If the session goes on, after 5 hours it turns one away again (period configurable; based on the 5-hour window of most usage subscriptions), because by then the note is usually no longer in the context.
- **Concurrent calls:** If the model sends several raw reads of the same file type in one step, all of them are turned away, not just the first. Otherwise the rest would go through before the model has seen the note. Whatever arrives within 1.5 seconds counts as the same step; if the model repeats a turned-away call, the window ends immediately. A 5-second window also turned away reads of the next step in the comparison run.
- **Evidence:** In Phase 0 turning away was tested per file, yet in all four runs the model attempted no further raw read after the first turn-away; the Phase 1.2 runs with the per-type rule showed the same.
- **Implementation:** `PreToolUse` on Read with `permissionDecision: "deny"` and the note as the reason. A Read with an excerpt (`offset`, `limit`) is never turned away.
- **Why turn away instead of hinting:** In Phase 0 a hint after reading reached the model but was ignored in all test runs. After a single turn-away the models switched to outline and symbol reading; tool results dropped to 29 to 46 %.
- **When:** For large code files, log files, large YAML, JSON, XML and CSV files including Unity assets, as well as minified, generated and lock files, each only above a configurable size threshold. For code files it lies at a few thousand characters according to the measurement; below that the outline saves too little.
- **Also when reading via the shell:** `cat [-n]`, `type` and `Get-Content` of one or several files count as a full read, also inside compound commands (`cd <dir> && cat -n a.cs b.cs`). `sed -n 'a,bp'`, `head` and `tail` count when they print more than 150 lines (RANGE_LINES); shorter ranges are targeted reads and go through, like a Read with `offset` and `limit`. Segments with pipes, redirects, substitutions or variables are left alone. A turned-away compound command does not run at all, which the message says. Measured on one week of transcripts (10.12.–17.12.2026): such reads were 62 calls with about 950k characters, against 3 caught by the earlier plain-`cat` rule.
- **Short sessions:** Targeted reading needs more calls, and each one rereads the context from the cache. With batch calls, the cache reads in the Phase 1.2 test were in the range of the runs without the plugin (244,000 to 328,000 versus 83,000 to 415,000 tokens), with a context one third smaller. In a short session the guard therefore saves nothing yet, but it no longer costs anything either; the benefit arises in everything that follows.
- **Measurement:** For every turn-away the engine counts whether the model then takes the more economical route or repeats the call, and how often it later reads the same file type raw again. The yardstick for the savings is the cache reads over the whole session, not the size of the individual tool results.
- **Markdown:** The outline also reads `.md` files, by heading with line ranges; `code read <file>::<heading>` prints one section with its subsections. Large Markdown files are therefore turned away like code files. In the first real sessions with the plugin, design documents read in full were the largest single block among tool results.
- **Full rewrites:** A `Write` over an existing file above the size threshold is turned away once per file and session, pointing to Edit (`read_guard.overwrite`). The full text costs output tokens, which weigh five times, and stays in the context. Repeating the Write goes through.

**Image reader** (PostToolUse hook and skill `image`)

- **Why:** In the transcripts of 30 days (to 17.12.2026) `Read` returned 375 images, almost all PNG screenshots. 131 had a long edge above 1568 px (up to 2576x1449), which Claude Code sends at high resolution: about 390k tokens (w*h/750, up to ~5k per image), against ~234k scaled to a 1568 px long edge. An image stays in the context for every later call. MCP screenshots are small and left alone.
- **Swap test:** A PostToolUse hook can replace the image of a `Read` result. `tool_response` is `{type: "image", file: {base64, type, originalSize, dimensions: {originalWidth, originalHeight, displayWidth, displayHeight}}}`; Claude Code had already reduced a 2600x1500 PNG to 2524x1456. With `updatedToolOutput` in the same shape the tool_result in the transcript held a 1568x905 PNG, and the model saw that size. `additionalContext` reaches the model as a note next to the result. So no extra round trip is needed and nothing is turned away. Claude Code's own note ("displayed at 2524x1456, multiply coordinates by 1.03") still names the size before the swap, even with `displayWidth/Height` changed; the model noticed the mismatch, so the CodeParsec note gives the factor itself.
- **What it does:** Above `image_reader.scale_above` (1600 px long edge) the image is scaled to `image_reader.target_edge` (1568) in its own format (PNG stays PNG, JPEG at quality 85), `displayWidth/Height` follow. Note: `[CodeParsec: image 2600x1500 scaled to 1568x905 (coordinates x1.66 for the original). Full: codeparsec image "<path>" --full; detail: --crop x,y,w,h]`. `codeparsec image --full` copies the original into the cache; a Read of that copy (and of every other copy the command wrote) is not scaled. A Read with `offset` or `limit` passes unchanged as well. Without Pillow nothing happens.
- **Live test:** a headless session read the 2600x1500 PNG, got 1568x905, followed the note with `codeparsec image ... --crop 0,0,400,300` and read the 400x300 crop at full resolution.
- **Command:** `codeparsec image <files> [--max <px>] [--crop x,y,w,h]` writes scaled copies or full-resolution crops (capped at `--max`) to `cache/images`, deleted after 7 days. Metric event `image_scaled` with sizes and estimated tokens saved, counted in `codeparsec stats --sessions` as "images".

**PDF reader** (PostToolUse hook and skill `pdf`)

- **Why:** In 30 days (to 18.12.2026) `Read` returned 15 PDFs with about 100 pages (concept papers, handouts, exam guides), none of them edited. Claude Code sends a PDF as a document block, each page as text plus a page image (~1.5-3k tokens): about 250k tokens. Plain text cuts that by an estimated 60-70 %.
- **Swap test:** `tool_response` of a PDF Read is `{type: "pdf", file: {filePath, base64, originalSize}}`; the tool_result in the transcript held a text block plus a `document` block. `updatedToolOutput` in the shape of a text Read (`{type: "text", file: {filePath, content, numLines, startLine, totalLines}}`) replaced it: the transcript held only the numbered text, no document. A Read with `pages` renders the pages through pdftoppm, which is missing on this machine (error "pdftoppm is not installed"), so the original is offered as a copy instead.
- **What it does:** A Read without `pages` gets the text of every page (pypdfium2), `--- page N ---` between pages, whitespace collapsed. A page with less than `pdf_reader.min_page_chars` (200) is visual; more than half visual (scans, slides of pictures), more than `pdf_reader.max_pages` (100) pages, a broken PDF or a Read with `pages` pass unchanged. Note: `[CodeParsec: PDF 4 pages as text. Page 3 visual. Page image: codeparsec pdf "<path>" --pages 3 --images | original: codeparsec pdf "<path>" --full]`. Estimate for the statistics (not in the note): text chars/4; per original page its text plus ~1.6k for the page image.
- **Live test:** a headless session read a 4-page PDF as text, answered from page 2, followed the note to render page 3 (only a drawing) and read the PNG. A Read of the `--full` copy came as text plus document.
- **Command:** `codeparsec pdf <files> [--pages 1,3-5] [--images] [--max <px>] [--full]` prints page text, renders pages as PNG (long edge 1568) or copies the PDF to `cache/pdf`, deleted after 7 days; a Read of these files is never changed. Metric event `pdf_text` with pages, visual pages and estimated tokens, counted in `codeparsec stats --sessions` as "PDFs".

**Context size** (Stop hook)

- **Why:** Every model call re-reads the whole context from the cache. In the first real sessions one session grew to 500,000 to 800,000 tokens without compaction, and cache reads made up 75 % of its cost. Capped at 250,000 tokens they would have been about half.
- **Hint:** At the end of a turn the engine reads the size of the last main-thread call from the transcript (hooks get no token counts). Above `context.hint_tokens` (300,000) it shows a system message, which only the terminal CLI displays; the desktop app does not. So the next prompt also gets one short line for the model, which then ends its reply with a /compact suggestion. Stops of subagents do not count; the hint repeats at every further `context.repeat_tokens` (50,000; 0 = only once) and starts over after the context fell below half the threshold, as after a compaction.
- **Automatic compaction:** Neither hooks nor the model can start `/compact`. Claude Code compacts on its own at its `autoCompactWindow`. Since Claude Code 2.1.334 the default is "auto", 400,000 tokens on models with a 1M context, compacting at about 367,000. `context.compact_tokens` is not kept in CodeParsec's config: the settings page and `codeparsec config show` read it from Claude Code's `settings.json` (a model's own value wins over the global one), and changing it writes it there for the global value and every model with its own one, with a backup; `auto` or reset removes them. For Unity work 400,000 can be tight, 600,000 is a reasonable value. The first session after the installation lowers larger values to 400,000 once and tells the user in one line; unset, smaller or "auto" windows stay.
- **Compaction guidance:** Claude Code uses the stdout of a `PreCompact` hook as instructions for the summary (manual and automatic). A command hook (curl, 3 s, empty on any error) passes up to ~800 characters of what the daemon knows about the session: files the main context edited or wrote (newest first, at most 8), memory entries saved in the session (short id and title), the archive ids of up to 5 shortened outputs for `codeparsec get`, and one line to keep open errors, decisions and the user's latest instructions verbatim. Empty sections are left out; without data it says nothing. Switch `token_saving`; metric event `compact_guidance`. Whether summaries get better from it is unmeasured.

### 4.7 Switches

| Switch | Default | Off means |
|---|---|---|
| Token saving | on | Tool output goes through unchanged, no archive |
| Log reader | on | Skill and command `logs` are not available, log output is not specially grouped |
| Code outline | on | No outline and no targeted reading of single symbols |
| Data reader | on | Skill and command `data` are not available, nor are the profiles |
| Diff reader | on | Skill and command `diff` are not available, diffs are not specially summarized |
| Read guard | on | Raw reading of large files is never turned away, there is no pointer to the readers |
| Delta reads | on | A repeated read of a file always returns the whole file |
| Image reader | on | Images from Read come as Claude Code sends them; no command `image` |
| PDF reader | on | PDFs from Read come as Claude Code sends them; no command `pdf` |
| Memory | on | No storing and retrieving in memory, no start digest, no sharing question, no auto-memory hook |
| Session retrieval | on | No search in local transcripts, no references to earlier sessions |
| Team sync | off | No network connection, no token needed, no sharing question |

- **Configuration:** Globally via the plugin's `userConfig` (appears in the `/config` dialog) or via `codeparsec config set <name> <value>`, overridable per project with `--project`. Order: default, plugin settings, global file, project file. `codeparsec config show` shows every value with its origin. The dialog only contains switches for modules that already exist.
- **Auto-memory hook:** Its own setting under memory with the values `replace` (default), `mirror` and `off`.
- **Switching off pauses:** Data stays in place and is no longer used. Deleting is a separate command per module.
- **No background consumption:** Hooks of a switched-off module return empty immediately; the associated evaluation does not run.

### 4.8 Local UI (Phase 3.5)

A web UI in the daemon, for this machine only. It anticipates the structure of the later team web app (server-side rendered, htmx, no frontend build), so that pages can be reused there.

- **Opening:** `/codeparsec:open` in the chat (plugin command) or `codeparsec open` in the shell. The CLI gets a one-time key from the daemon and opens the default browser with `http://127.0.0.1:<port>/ui/login?t=<key>`. The key is valid once and for two minutes; the daemon sets a session cookie for it (`HttpOnly`, `SameSite=Strict`, path `/ui`).
- **Security:** Same port as the hooks, `127.0.0.1` only. All pages require the cookie; changes only via POST with a matching `Origin` (own host and port). A foreign `Host` is rejected (protection against DNS rebinding). Strict content security policy without inline scripts, no external sources; the libraries ship with the plugin.
- **Pages:**
  - Overview: engine state, projects with folders and memory count.
  - Project: folders; rename, delete project including its memory (by typing the name).
  - Memory: global and per project, filter by type and text; edit (new version like `memory update`), change type, forget, promote to global memory.
  - Statistics: modules (`stats`), about how many tokens each of the last sessions saved, own costs taken off (`stats --sessions`), origin of large output (`stats --discover`).
  - Settings: all switches and values with origin, changeable globally and per project.
- **Implementation:** Management actions go through the same functions as the CLI, so checks and redaction stay the same. The engine records a project's folders as soon as a session runs there; project settings need a known folder.

---

## 5. Part 2a: Sync in the engine

The sync state lives directly on the rows of the memory database (locally SQLite, on the server MySQL/MariaDB).

| Field | Purpose |
|---|---|
| `version` | Logical clock of the last change, decides conflicts |
| `unsent` | Changed locally and not yet confirmed by the server |
| `server_pos` | Sequential number the server assigns to every accepted change |
| `deleted_at` | Deletion marker instead of real deletion |

- **Push:** The engine sends all entries marked `unsent` in bulk via HTTPS and resets the marker after confirmation. Nothing is lost offline, because the marker stays.
- **Pull:** "Everything with `server_pos` greater than my last position".
- **Live:** The server forwards accepted changes immediately via an event stream (server-sent events). After an interruption the pull fetches the rest.
- **Conflicts:** The higher `version` wins, per entry. Contradictions in content remain visible as a `contradicts` edge.
- **Deletions:** Marked entries are removed permanently after a period (e.g. 90 days). An engine that was offline for longer reloads its slice completely once.
- **History:** A change in content creates a new version with a `replaces` edge.
- **Self-repair:** Engine and server occasionally compare checksums per project and node type.

**What syncs**

- At the start only memory syncs: global memory and the memory of the projects, each with its own switch. Below that, rules by node type and tags apply.
- Anchors of a shared memory entry are passed along as path and symbol name.
- Never synced: session transcripts and their search index, raw output from the archive, content marked as private, and anything that did not pass redaction.

**Write permissions and trust**

- A shared entry is fed in automatically for everyone in the project. Therefore only those with the member or admin role in the project may write.
- Every injection of a team entry names the author.
- An admin can lock an entry. Locked entries are no longer fed in anywhere but remain visible in the web app.
- There is no approval queue.

**Question: local only or team-wide**

Every new memory entry is initially private with the status "sharing pending". The question is asked in two ways:

- **Immediately, if the user asked for remembering:** The memory skill asks directly whether the entry should stay local only or be shared with the team. If the user already said so ("remember for the team …"), the question is skipped.
- **Bundled at the end of the prompt, for everything else:** This concerns entries the model stored on its own and entries mirrored from the auto-memory.
  1. The `Stop` hook checks for entries with "sharing pending", holds the end of the turn once and passes the list to the model.
  2. The model asks one bundled question: share all, pick individually, share nothing. The list shows for every entry whether it is in project memory or global memory; it is shared into the corresponding scope of the team.
  3. Only the answer sets the visibility to `team`.

- If team sync is switched off, the question is never asked.
- Without an answer or in non-interactive runs everything stays private.
- Configurable per project: always ask (default), never share, always share.
- Entries of the auto-memory type `user` are never offered for sharing.
- Session transcripts are never affected; they always stay local.
- Sharing afterwards is possible at any time via `codeparsec memory share`.

---

## 6. Part 2b: Team server

| Area | Implementation |
|---|---|
| Runtime | Two containers via docker compose: the server image (Flask behind gunicorn) and a MySQL/MariaDB container whose data lives in a volume |
| Storage | One MySQL/MariaDB database with the relational layout used locally (`node`, `edge`, `meta`; section 3.1), holding the team's global memory and the memory of every project. The engines keep SQLite locally |
| Sync API | Batch push, pull from position, event stream |
| Engine auth | API token per user, stored locally in the keychain via `userConfig` |
| Web auth | Local accounts with password hash; user schema with fields for provider and external ID from the start, so Zitadel can be added via OIDC without migration |
| Roles | Admin, member, read-only, each per project. Member and admin may write, only admin may lock |
| Operations | TLS via an upstream reverse proxy, export as backup, audit entries in the database (who, when, which ID) |

**Web app** (server-side rendered with htmx, no frontend build; pages of the local UI in section 4.8 are reused)

- **Memory browser:** Search, switch between global memory and projects, filter by type, author and confidence level, follow linked entries by click.
- **Node detail:** Content, origin, anchored code locations (as path and symbol name), versions.
- **Management:** Edit, merge, delete, lock, mark as outdated, resolve contradictions.
- **Administration:** Projects, users, roles, tokens, sync status per engine.

Changes from the web app flow back to all engines over the same sync path.

---

## 7. Phases

| Phase | Content | Done when |
|---|---|---|
| 0 Spike | See checklist below, Windows first | Feasibility shown, baseline measured |
| 1 Engine foundation | Plugin skeleton, secured daemon, `core` with schema and sync fields, project assignment, code outline with targeted reading of single symbols, read guard (Read and shell, one-time turn-away), batch calls in all commands, compression of Bash, Grep and test output, log reader, archive, redaction, switches, metrics, fixed set of test tasks | Measured token savings in real sessions without loss of quality; the model uses the outline after the turn-away |
| 1.1 Skeleton (done) | Plugin skeleton, bootstrap, secured daemon with session registration, CLI, switches, redaction, project assignment with question | 24 tests green, checked in a real session |
| 1.2 Reading code (done) | Code outline and symbol reading with batch calls for C#, Python and PHP, skill `code`, read guard for Read and `cat` | 39 tests green; in four real runs the model no longer read any file in full after the turn-away, measurements in `phase1.md` |
| 1.3 Shortening output (done) | Compression of Bash, PowerShell and Grep output, collapsing passed tests, archive with `codeparsec get`, redaction before writing | 61 tests green; in a real session the short version arrived and the original could be reloaded; around 3 % savings for these tools on our own transcripts |
| 1.4 Log reader (done) | Skill `logs` with Unity, PHP, Apache, nginx, logcat, Python, JSON lines and generic reader, custom formats as TOML, pipe input, read guard for logs | 124 tests green; measured on real Unity logs, used correctly in two real sessions; the other formats only on made-up examples |
| 1.5 Wrap-up (done) | Storage with schema and sync fields (then in Ladybug, SQLite since 17.12.2026), `codeparsec stats`, switches via `userConfig` and `codeparsec config`, eight test tasks under `bench/` | 179 tests green; comparison run with 32 sessions: all checks passed, cost with plugin 18 % (Haiku) and 24 % (Sonnet) lower |
| 1b Delta reads (done) | Switch `delta_reads`, on by default since 17.12.2026; separate test with 54 sessions | No edit broke; Sonnet saved 11 %, Haiku paid 29 % more. Diffs say how to get the whole file |
| 1c Further readers (done) | Data reader (YAML, JSON, XML, CSV) with the profiles Unity, Docker Compose and .NET project files, diff reader, read guard for data, automatic summary of `git diff` and JSON output | 340 tests green; Unity scenes 468 times, prefabs 162 times smaller; in the comparison run, however, the models almost never used the new readers on their own |
| 1d Further log formats | Only when measurement shows the benefit and a format is actually missing; candidates in section 4.5 | Every new format passes its example logs |
| 2 Memory and sessions (done) | Global and project memory, memory skill, auto-memory hook, ranking, start digest; separately, session retrieval from local transcripts with its own skill and search index; automatic search on every prompt in both sources | 504 tests green; in real sessions: "remember" lands in memory, the next session knows the entry, "pick up where we left off" finds the last session. Measurements in `phase2.md` |
| 3 Code graph (dropped) | Built, then removed on 17.12.2026; see section 10 | – |
| 3b Further languages (done) | Code outline for Java, Go, TypeScript/JavaScript and C/C++ | Outline and symbol reading for these languages in tests |
| 3.5 Local UI (done) | Web server in the daemon (localhost only), pages for projects, memory, statistics and settings with management; `/codeparsec:open` and `codeparsec open` open the default browser | Everything the CLI can do for management also works in the browser; all pages checked in the browser |
| Intermediate step before Phase 4 | Install the plugin permanently (marketplace manifest in the repo, instructions in the README) and test it in daily use on real projects, without other plugins | Findings from real use are available |
| 4 Server core | Docker image and MySQL/MariaDB container via docker compose, local accounts, roles, tokens, push and pull for memory | Two engines reconcile their memory via the server |
| 5 Live and selective | Event stream, sync rules, sharing question, offline catch-up | A change appears at a colleague's in seconds |
| 6 Web app | Memory browser, search, node detail | Memory explorable in the browser |
| 7 Management | Edit, merge, lock, roles, audit | Team maintains memory without the CLI |
| 8 Expansion | Unity asset index (GUIDs to file and script names, for the data reader and search across nested prefabs), Zitadel OIDC, loop and verbosity nudges, quality score, locally computed embeddings for search (without token use) | as needed |

**Test tasks:** A fixed set of eighteen tasks on a generated test project (`bench/`) runs before every release with and without the plugin, without other plugins. Every task has a check without a model. Compared are the cost, the number of calls, the largest context and whether the check passes. The yardstick is cost: cache reads alone are misleading, because writing to the cache is more expensive than reading. Individual runs vary; for decisions, three runs per task.

**Checklist Phase 0**

Completed items are listed with their result in `phase0.md`. Still open:

- Bootstrap and daemon on macOS and Linux; daemon start from a real hook and behaviour when Claude Code exits; a Windows machine without Git.
- Question about project assignment in interactive sessions.
- Memory: tune the threshold of the automatic matches on a populated memory; mode "mirror" and import of existing entries in a real session.
- Session retrieval: the hint line in real sessions (hit rate and whether the model loads more). Belongs in the test with the installed plugin.
- Automatic search: resume intent (too rare in the sample to say anything) and hit rate of the memory matches.
- Claude Code's auto-memory: `FileChanged` on the memory directory for mode "mirror".
- Claude Code's local transcripts: default retention period (it is raised on the test machine), updating the search index during a running session.
- Memory database: commit filter; the takeover from the former Ladybug database on another machine.
- Server database: schema in MySQL/MariaDB and the docker compose setup.
- Log reader: PHP, Apache, nginx, logcat, Python and JSON lines with real example logs. The formats are built but tested only on made-up examples (Unity is checked on real logs).
- Data reader: Docker Compose, `.csproj`, `.slnx` and large JSON, XML and CSV files (Unity is checked).
- Read guard: one-time turn-away in long sessions, with batch calls and with Opus; turn-away when reading via the shell in real sessions; quality of the answers in comparison.
- Delta reads: watch long sessions and Opus now that they are on by default.

---

## 8. Risks

- **Two database systems:** Locally SQLite, on the server MySQL/MariaDB. Safeguard: the same relational layout on both sides, a narrow storage interface in `core` and regular export to a neutral format (JSON lines).
- **Lossy compression:** It can hide relevant things. Hence conservative rules, thresholds and always a reload path.
- **Read guard intervenes:** The one-time turn-away costs an additional call when the model really needs the whole file, and makes short sessions slightly more expensive. Hence only above the size threshold, only once per file type, and switchable. Conversely, after the one turn-away the model can read raw again; measurement shows whether once per file type is enough.
- **Conflicts per entry:** If two people change different fields of the same node at the same time, one change wins entirely. The losing version remains findable via the history.
- **Memory grows only deliberately:** Entries come from the memory skill and the auto-memory hook, not by themselves. If the main model uses both too rarely, memory stays thin. Phase 2 measures this and sharpens the skill.
- **Intervening in the auto-memory:** The default "replace" changes Claude's built-in behaviour. Turning away via hook works, but the model can dodge to other places like `CLAUDE.md`. The memory skill must therefore trigger reliably; otherwise "mirror" or "off" remains.
- **Daemon connection:** The port is fixed in `hooks.json`. If it is taken on a machine, the plugin fails there until the `mcp_tool` variant is built as a way out.
- **One database for everything:** A defect hits all projects. Safeguard: regular export, also individually per project.
- **Team memory as an entry point:** A shared entry lands in everyone's context. Hence write permissions via roles, author on every injection and locking by admins.
- **Local transcripts:** Their format is not officially documented and can change with Claude Code updates; the reader must be tolerant. Older sessions are gone after the retention period.
- **Injections:** Injected context must be phrased as facts, otherwise Claude Code's prompt-injection protections kick in.
- **Automatic search costs tokens itself:** Every injection takes up context and is reread on every following call. Hence only a hint line comes from earlier sessions, with a strict threshold (78 % relevant hints in the test) and measurement of how often the model loads more. Without an LLM, relevance remains term-based.
- **Claude Code only:** Plugins with `bin/` are not installed in claude.ai and Cowork.

---

## 9. Open points

The functional decisions are settled. Phase 0 (09.12.2026, Windows, results in `phase0.md`) confirmed the hook mechanics (`updatedToolOutput`, `http` hooks on a fixed port, failure behaviour, `Stop` hook, turning away auto-memory writes), the structure of the local transcripts, the automatic search on every prompt in 25–33 ms, code outline, Unity data reader, log reader and diff reader on real data, bootstrap and daemon start on Windows, the question about project assignment and the memory skill with an explicit "remember".

Still open, besides the checklist in section 7:

- **Read guard in short sessions:** whether the one-time turn-away together with the batch calls also saves there or should only kick in from a certain session length.
- **Memory skill with casual phrasing:** if the skill does not trigger there even with the hint line, memory stays thin; "mirror" would then be the safer default.
- **Robust comparison run:** several runs per task, once the team features are built.

---

## 10. Dropped approaches

- **Code graph** (Phase 3 and 3b, removed 17.12.2026): a Tree-sitter base graph per language plus exact edges from SCIP indexers, with callers, usages and impact queries and a graph page in the local UI. On six structure questions about a C# Unity project, two runs each, Grep alone used 79.0k and 73.9k tokens and the graph 80.7k and 81.5k, both answering 6 of 6. The graph missed a call site in a file changed after indexing, reported method start lines instead of call lines, and exact indexing took about 9 minutes.
- **Ladybug graph database for memory** (replaced by SQLite on 17.12.2026): without the code graph, memory needs only node and edge storage, which SQLite from the standard library covers. Ladybug was a native dependency that needed an OpenSSL DLL workaround on Windows, and its file was 81 MB for 22 entries.
- **Hint instead of turning away** (Phase 0, 09.12.2026): the read guard first appended a hint after a large file had been read. Both models saw it and still read the remaining files in full in all four runs; a single turn-away cut tool results to 29 to 46 %.
- **Content from earlier sessions on every prompt** (Phase 0, 09.12.2026): injecting session excerpts automatically instead of a hint line. No rule picked pertinent excerpts reliably (56 % of injections pertinent), and an unfitting 300 to 400 tokens costs on every later call, so only a hint line remains, plus the resume intent.
- **Switching off Claude Code's auto-memory by variable** (Phase 0, 09.12.2026): with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` the model wrote the note into a new `CLAUDE.md` instead. Writes are turned away by a `PreToolUse` hook with a pointer to the memory skill instead.
- **Rewriting build commands from an `http` hook** (10.12.2026): in auto mode Claude Code rejects a call an `http` hook has modified, and the command did not run. The rewrite now runs through a separate command hook that forwards to the daemon with `curl`.
