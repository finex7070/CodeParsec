---
name: code
description: Read large code files cheaply: `codeparsec code outline <files>` (signatures with lines), `codeparsec code read <file>::<symbol>` (single methods). Several targets per call.
---

# Code

Bash, works on the file, no project needed.

```bash
codeparsec code outline A.cs B.cs
codeparsec code read A.cs::Run A.cs::Save B.cs::Init
```

`outline`: types and member signatures with line numbers, no bodies (~1/10 size).
- `--public`, `--types`, `--match <text>` (= `--grep`), `--from <line>` (continue after cut)

`read`: symbol verbatim with line range. `<symbol>` = `Name` | `Type.Name` | `Name(int,string)` | `Name:LINE`. Ambiguous: lists candidates.
- `--grep <text>`: matching lines inside the symbol. `codeparsec code read A.cs --grep <text>`: whole file, hits per symbol.
- Markdown: outline = headings; `codeparsec code read TDD.md::"Save / state model"` = one section.

Workflow: outline all relevant files in one call, then read needed symbols in one call. Read whole file only to edit or if small.
