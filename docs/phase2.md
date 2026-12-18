# Phase 2: Memory and session recall

As of 09.12.2026. The plan is in [plan.md](plan.md), Phase 1 in [phase1.md](phase1.md).

Subagents built both modules; I integrated them and checked them in real sessions. Tests: 504, of which 124 only run in the development environment.

## Memory

**What exists** (`plugin/lib/codeparsec/engine/memory/`, about 2,000 lines, 74 tests)

- `codeparsec memory add|search|get|neighbors|list|anchors|update|link|promote|forget` and the `memory` skill.
- Entries live in the project's memory or, with `--global`, in global memory. Every entry carries its author, the session it came from and the HEAD commit at the time it was created.
- Anchors: an entry is anchored to the file (with a content hash); the symbol is stored as a tag on the entry. If the file changes, the entry counts as possibly stale.
- Ranking without a model: rarity of the matched terms, plus project before global, recency, usage, and anchors on files currently being edited.
- Start digest: at session start the most important entries of the project and global memory go into the context, and again after a compaction.
- On every prompt: up to three matching entries, each only once per session, phrased as a fact with its source. Prompts with fewer than four meaningful terms are skipped.
- Built-in auto memory, setting `memory.auto_memory`:
  - `replace` (default): writes into the memory directory are turned away with a pointer to `codeparsec memory add`. Existing entries are imported once on the first start.
  - `mirror`: every written entry is additionally copied into memory.
  - `off`: no intervention.
- Casual rules ("from now on …"): the prompt hook recognises such phrasing and appends a line saying that without an entry they will be forgotten in the next session.

**Checked in real sessions** (without other plugins)

| Step | Result |
|---|---|
| Sonnet: "Please remember permanently: …" | skill loaded, `codeparsec memory add --type konvention` called |
| Haiku, new session: question about what was remembered | answered correctly, referring to the entry from the start digest |
| Haiku: casual "From now on we do: …" with the first, weak hint | nothing saved |
| the same with the clearer hint, Haiku | saved as a convention |
| three more sessions with the same sentence | recognised the existing entry and created no duplicate |

The search on every prompt took 1 to 2 ms in these sessions, 10 ms with a resume intent.

**Weaknesses**

- The threshold for automatic hits is set but not tuned on real entries. That only becomes possible with a filled memory.
- No stemming and no phrases in the search.
- An entry and its edges are written in separate steps.
- The first prompt after a daemon start needs about 110 ms for the memory search.
- "Possibly stale" can only be checked for the project of the running session.

## Session recall

**What exists** (`plugin/lib/codeparsec/engine/sessions/`, about 1,750 lines, 84 tests)

- A search index in SQLite FTS5 over Claude Code's local transcripts. Only prompts and answer texts are indexed, redacted, with file and position; the content itself stays in the original files. The daemon keeps the index up to date in the background.
- `codeparsec sessions search|show|last|status` and the `sessions` skill.
- Hint line on every prompt, following the rule measured in Phase 0: sum of the rarity values of the matched terms, plus 6 for the same project, minus a deduction for age; from a score of 16 a line with date, ID and topic is added. No content is injected.
- Resume intent ("continue from there", "last session"): the matching or most recent session of the same project is injected with its card and the end of the transcript.
- The start digest names the last session in the project in one line.
- Forked and resumed copies of a conversation are recognised as relatives and not counted as hits.

**Measured on the real transcripts** (numbers only)

| | Value |
|---|---|
| Transcripts / sessions with conversation text / chunks | 1,360 / 570 / 20,476 |
| Index size | 11.6 MB |
| Build | 10.6 s in one go; in the daemon, in small slices, about one and a half minutes |
| Run without changes | 66 ms |
| Hint per prompt | 4.0 ms median, 7.6 ms at 95 % |
| Search | 1.6 ms median |
| Share of prompts with a hint (400 real prompts, only earlier sessions counted) | 12.8 % |

**Checked in a real session:** asked "Please continue where we left off in the last session", Sonnet named the right session with ID, time and topic and said that it knew this from the injected context.

**Weaknesses**

- A session that continues in a new file after a compaction is not recognised as a relative.
- The threshold depends on the size of the index; with few transcripts a hint rarely appears.
- No stemming; "ß" and "ss" count as different.
- Detection of the resume intent has only been checked on made-up sentences and one real run.

## Not built

- The question "local only or team-wide" and the `Stop` hook for it: these belong to team sync (Phase 5).
- `PreCompact`: nothing is prescribed for the summary; after a compaction the start digest comes again.
- `FileChanged` as a safeguard for the `mirror` mode.
- Jumping from a memory entry to the session it came from: the session ID is on the entry and can be opened with `codeparsec sessions show`; there is no dedicated command for it.

## Not checked

- The hint line in a real session (only the resume intent came up in the test).
- The `mirror` mode and the import of existing auto-memory entries in a real session.
- Long-term use with many entries; Opus.
