---
name: pdf
description: PDF document, handout, slides or a page with figures: `codeparsec pdf <files> [--pages 1,3-5] [--images]` prints page text or renders pages as images to Read.
---

# PDF

A Read of a whole PDF comes back as its text with `--- page N ---` markers; a note names visual pages (figures, scans).

```bash
codeparsec pdf handout.pdf --pages 2-4             # text of these pages
codeparsec pdf handout.pdf --pages 3,7 --images    # pages as PNG, prints paths
codeparsec pdf handout.pdf --full                  # copy of the original document
```

- Then Read the printed path.
- `--images`: long edge `--max` (default 1568). Use for figures, tables, scans and layout.
- `--full`: Read the copy for the PDF as Claude Code sends it (text plus page images).
- A mostly scanned PDF and a Read with `pages` come unchanged.
