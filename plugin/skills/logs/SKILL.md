---
name: logs
description: Find errors in large logs: `codeparsec logs <files> [--level error] [--match <text>]` groups repeats with stack traces. Use instead of cat, tail or grep.
---

# Logs

```bash
codeparsec logs server.log worker.log
codeparsec logs --unity editor --level warning
adb logcat -d | codeparsec logs - --level error
```

Entry = message + stack trace; repeats shown once.
- `[E1] … (×412, lines 140–2890)`: group, first occurrence, count. `↻ E1 ×57 (lines …)`: later repeats.
- Levels: F E W I D, U = unknown. Line numbers = file lines (raw: Read `offset`).

Filters:
- `--level warning`: this level and up; drops entries without level (Unity: use `--match`).
- `--match <text>`, `--exclude <text>`, `--regex`, `--context 2`
- `--since 10:00 --until 10:15`, `--head N`, `--tail N`
- `--overview`: top groups only; fastest first look.

Workflow: `--overview` or `--level warning`, then `--match`. Several logs per call. Cut output gives the continue command.
