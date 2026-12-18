---
name: data
description: Unity scene, prefab or large JSON/YAML/XML/CSV as structure: `codeparsec data <file> [--find <text>] [--path <path>]`. Use instead of Grep and excerpts on such files.
---

# Data

```bash
codeparsec data config.json docker-compose.yml
codeparsec data Assets/Scenes/Main.unity
codeparsec data export.csv --where "status=open" --columns id,name
```

- Default: structure (keys, types, nesting, list lengths, examples; similar entries as pattern with count).
- `--path services.web.environment` | `--path items[3].name`: subtree in full. `[*]` = all entries.
- `--find <text>`: paths of matching keys/values. `--keys-only`, `--values-only`.
- CSV/TSV: columns, types, stats, sample rows. `--where <col>=<val>` (also `!=`, `~`, `<`, `>`), `--columns a,b`.
- Unity (`.unity`, `.prefab`, `.asset`): GameObject tree with components. `--path Parent/Child` one object, `--find <component|script>` all objects with it. This file only; nested prefabs not searched.
- Docker Compose: services; `--path services.<name>`.
- .NET (`.csproj`, `.slnx`): framework, package and project refs.

Workflow: structure of all relevant files in one call, then `--path`/`--find`. Read raw file only to edit or if small. Cut output gives the continue command.
