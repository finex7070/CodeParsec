# Phase 0 spike

Repeatable checks behind `docs/phase0.md`. Installed tools, logs and the early hook prototypes were removed after the runs (they stay in the Git history); the commands below set them up again. Everything stays in this folder.

## Setup

```bash
# Python environment for the Tree-sitter checks
uv venv .venv --python 3.14
uv pip install --python .venv/Scripts/python.exe tree-sitter tree-sitter-c-sharp tree-sitter-php tree-sitter-python
```

## Contents

| File or folder | Purpose |
|---|---|
| `session_index.py` | search index prototype with SQLite FTS5 (`build`, then without arguments for the measurement) |
| `baseline.py` | token usage baseline from the local transcripts (section 10 of `docs/phase0.md`) |
| `replay_compress.py` | output shortening rules replayed on the local transcripts (`docs/phase1.md`, section 1.3) |

Note: `session_index.py build` creates an index under `index_tmp/` with texts from your own transcripts. It does not belong in a repository.

## Reader prototypes

`readers/` holds the prototypes from section 9 of `docs/phase0.md`: `logs/logreader.py`, `unity/unity_reader.py`, `code/outline.py` and `code/diffreader.py`, each with its measurement scripts. `outline.py` needs `tree-sitter` and `tree-sitter-c-sharp`. Measurement output was removed because it contained content from logs and the test project.

## Read guard

`plugin5/` contains the `code` skill, the `bin/codeparsec` command and two guard variants (`guard.py` appends a hint, `pre_guard.py` turns the read away once). `guard_test.py run 2` starts the test runs; it expects test files under `work/src/` and the Python environment with `tree-sitter`. The copied test files and logs were removed.

## Further checks

- `bootstrap/`: setting up the Python environment (`b_bootstrap`) and starting the daemon from the hook (`c_daemon`). Environments and caches were removed.
- `relevance/`: evaluation of the relevance rules for the automatic search. Index and rated data were removed because they contained prompt texts; the scripts rebuild both.
- `plugin6/` and `behave_test.py`: project assignment question and memory skill versus auto-memory.

The skill texts in `plugin5/` and `plugin6/` stay in German, the wording the Phase 0 runs used.
