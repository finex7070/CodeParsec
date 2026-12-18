---
name: memory
description: Remember and recall durably ("remember", "from now on", "forget", decisions, conventions, bug causes): `codeparsec memory add|search`. Replaces writing to auto-memory.
---

# Memory

Database, not files. Shown in later start digests and on matching prompts.

```bash
codeparsec memory add --type convention "Line endings always LF."
codeparsec memory add --type decision --anchor src/Net/Sync.cs "Position sync via PositionBroadcaster, not RPCs."
codeparsec memory add --global "Answer in German, code comments in English."
```

- `--type`: `decision` | `convention` | `bugfix` (cause + fix) | `insight` | `open` | `concept`
- `--anchor <file>[::<symbol>]`: marked possibly stale when the file changes.
- `--global`: only what holds in every project (personal preferences). Repo/server/tool rules stay in the project.
- Several texts = several entries. Entry: 1-3 self-contained sentences.

Save: decisions, conventions, recurring bug causes, non-obvious insights. Not: task progress, what the code says.

```bash
codeparsec memory search "position sync"
codeparsec memory get 3f2a9c e81b07
codeparsec memory anchors src/Net/Sync.cs
```

- `neighbors <ID>`: linked entries
- `update <ID> "<text>"` (history kept), `forget <ID>`
- `link <ID> contradicts|replaces|fixes|justifies <ID>`
- `promote <ID>` to global, `demote <ID> [--project <name>]`
