---
name: image
description: Screenshot, image or picture (png, jpg) too large or text too small: `codeparsec image <files> [--crop x,y,w,h]` writes scaled copies or full-resolution crops to Read.
---

# Image

A Read of a large image comes back scaled to a 1568 px long edge; a note names the original size.

```bash
codeparsec image shot.png other.jpg            # scaled copies, prints paths
codeparsec image shot.png --crop 1200,40,600,300   # region of the original, full resolution
codeparsec image shot.png --full                   # unscaled copy
```

- Then Read the printed path.
- `--crop x,y,w,h`: pixels of the original; still capped at `--max` (default 1568). Use for small text.
- `--max <px>`: other long edge.
- `--full`: unscaled copy; Read it for the full image.
