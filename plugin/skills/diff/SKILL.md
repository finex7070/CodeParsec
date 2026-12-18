---
name: diff
description: Review a commit or compare two states: `codeparsec diff show <commit>` or `codeparsec diff <A> <B>`, targeted with `--grep <text>`; assets, lockfiles and generated files only counted.
---

# Diff

```bash
codeparsec diff                       # like git diff
codeparsec diff --staged
codeparsec diff main..feature -- src/
codeparsec diff show a1b2c3d e4f5a6b  # several commits
git log -p -3 | codeparsec diff -
```

Output: per-file overview, source changes (1 context line), counted-only groups.

- `--stat`: overview only
- `--grep <text>`: only matching changed lines (text or regex `a|b`). Cheapest for specific spots.
- `--file <path>`: full diff of one file
- `--all`: include counted-only groups
- `--context <N>`: default 1

Over budget: rest listed; load with `--file <path>`.
