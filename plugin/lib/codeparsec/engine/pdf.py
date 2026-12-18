"""PDFs: a Read of a PDF comes back as extracted text; `codeparsec pdf` prints text and renders page images.

Claude Code sends a whole PDF as a document block: every page costs its text plus a page image, and the block
stays in the context for every later call. The PostToolUse hook swaps the document for its text, page by page,
as a text Read result. A Read with `pages` passes as it is, and so does a PDF that is mostly scans or drawings.
pypdfium2 is optional: without it the hook does nothing and the command says why.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..core import paths

# Token estimate. Text: about 4 chars per token. A page sent as a document costs its text plus a page image;
# the image is taken at ~1.6k tokens (a letter or A4 page rendered for the model, w*h/750).
CHARS_PER_TOKEN = 4
PAGE_IMAGE_TOKENS = 1600
KEEP_DAYS = 7                   # rendered pages and copies older than this are deleted
DEFAULT_EDGE = 1568             # long edge of a rendered page

USAGE = """codeparsec pdf <file> ... [--pages 1,3-5] [--images] [--max <px>] [--full]
    Text of each page (all pages, or --pages).
    --images    render the pages as PNG (long edge --max, default 1568) into the cache and print the paths;
                Read them for figures, scans and layout.
    --full      copy of the PDF in the cache: Read it for the original document (pages and images)."""

_SPACES = re.compile(r"[ \t\f\v ]+")


def pdfium() -> tuple[Any, str]:
    """The `pypdfium2` module, or None and the reason."""
    try:
        import pypdfium2
    except Exception as exc:                # ImportError, or a broken install
        return None, str(exc)
    return pypdfium2, ""


def collapse(text: str) -> str:
    """Runs of spaces to one, lines trimmed, empty lines dropped."""
    lines = (_SPACES.sub(" ", line).strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


def _page_text(doc, number: int) -> str:
    page = doc[number - 1]
    textpage = page.get_textpage()
    try:
        return collapse(textpage.get_text_range())
    finally:
        textpage.close()
        page.close()


def page_texts(pdf, source) -> list[str]:
    """Collapsed text of every page; `source` is a path or the bytes of a PDF."""
    doc = pdf.PdfDocument(source)
    try:
        return [_page_text(doc, n) for n in range(1, len(doc) + 1)]
    finally:
        doc.close()


def tokens(chars: int) -> int:
    return chars // CHARS_PER_TOKEN


def page_tokens(texts: list[str]) -> int:
    """Estimated tokens of these pages sent as a document: text plus a page image each."""
    return sum(tokens(len(t)) + PAGE_IMAGE_TOKENS for t in texts)


def join_pages(texts: list[str], numbers: list[int] | None = None) -> str:
    numbers = numbers or list(range(1, len(texts) + 1))
    return "\n".join(f"--- page {n} ---\n{t}" if t else f"--- page {n} ---" for n, t in zip(numbers, texts))


def text_response(response: dict, min_chars: int, max_pages: int) -> tuple[dict, dict] | None:
    """For a Read result holding a whole PDF: a text Read result with the pages' text, and the numbers
    (pages, visual: page numbers with less than `min_chars`, tokens_before, tokens_after). None to leave it,
    also without pypdfium2, above `max_pages` or when more than half the pages are visual."""
    if not isinstance(response, dict) or response.get("type") != "pdf":
        return None
    file = response.get("file")
    if not isinstance(file, dict) or not isinstance(file.get("base64"), str):
        return None
    pdf, _ = pdfium()
    if pdf is None:
        return None
    try:
        texts = page_texts(pdf, base64.b64decode(file["base64"]))
    except Exception:                       # broken base64, broken or encrypted PDF: leave it to Claude Code
        return None
    if not texts or (max_pages > 0 and len(texts) > max_pages):
        return None
    visual = [i + 1 for i, t in enumerate(texts) if len(t) < min_chars]
    if len(visual) * 2 > len(texts):
        return None
    content = join_pages(texts)
    lines = content.count("\n") + 1
    updated = {"type": "text", "file": {"filePath": str(file.get("filePath") or ""), "content": content,
                                        "numLines": lines, "startLine": 1, "totalLines": lines}}
    return updated, {"pages": len(texts), "visual": visual, "tokens_before": page_tokens(texts),
                     "tokens_after": tokens(len(content))}


def _dir() -> Path:
    return paths.ensure_dir(paths.cache_home() / "pdf")


def prune(max_age_days: float = KEEP_DAYS) -> int:
    """Delete rendered pages and copies older than the given age. Returns how many were removed."""
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    for path in _dir().glob("*"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def parse_pages(text: str) -> list[int]:
    """"1,3-5" -> [1, 3, 4, 5]."""
    pages: list[int] = []
    for part in text.split(","):
        part = part.strip()
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError("--pages needs page numbers like 1,3-5")
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        if first < 1 or last < first:
            raise ValueError("--pages needs page numbers like 1,3-5")
        pages.extend(n for n in range(first, last + 1) if n not in pages)
    return pages


def _key(path: Path, st, *extra) -> str:
    return hashlib.sha1("|".join([os.path.normcase(str(path.resolve())), str(st.st_size), str(st.st_mtime_ns),
                                  *map(str, extra)]).encode("utf-8")).hexdigest()[:8]


def _write(target: Path, data: bytes) -> None:
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _full(path: Path, st) -> Path:
    target = _dir() / f"{path.stem[:40]}-{_key(path, st)}-full.pdf"
    if not target.exists():
        tmp = target.with_suffix(".tmp")
        shutil.copyfile(path, tmp)
        os.replace(tmp, target)
    else:
        os.utime(target)
    return target


def _render(doc, path: Path, st, number: int, longest: int) -> str:
    page = doc[number - 1]
    try:
        width, height = page.get_size()                     # points, 72 per inch
        scale = longest / max(width, height, 1)
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        target = _dir() / f"{path.stem[:40]}-{_key(path, st, longest)}-p{number}-{size[0]}x{size[1]}.png"
        if not target.exists():
            img = page.render(scale=scale).to_pil()
            if img.size != size:                            # pdfium rounds up: one pixel more
                img = img.resize(size)
            buf = io.BytesIO()
            img.save(buf, "PNG", compress_level=6)
            _write(target, buf.getvalue())
        else:
            os.utime(target)                                # used again: keep it a while longer
        return f"page {number} {size[0]}x{size[1]}: {target}"
    finally:
        page.close()


def _one(pdf, path: Path, pages: list[int] | None, images: bool, longest: int, full: bool) -> str:
    try:
        st = path.stat()
        data = path.read_bytes()                            # read once: never keep the user's file locked
    except OSError:
        return f"{path}: not found"
    if full:
        return f"{path.name} full: {_full(path, st)}"
    try:
        doc = pdf.PdfDocument(data)
    except Exception:
        return f"{path}: not a PDF"
    try:
        count = len(doc)
        chosen = pages or list(range(1, count + 1))
        missing = [n for n in chosen if n > count]
        chosen = [n for n in chosen if n <= count]
        head = f"{path.name}: {count} pages" + (f" (no page {', '.join(map(str, missing))})" if missing else "")
        if not chosen:
            return head
        if images:
            return "\n".join([head] + [_render(doc, path, st, n, longest) for n in chosen])
        return head + "\n" + join_pages([_page_text(doc, n) for n in chosen], chosen)
    finally:
        doc.close()


def command(args: list[str], cwd: str, default_max: int = DEFAULT_EDGE) -> tuple[int, str]:
    files: list[str] = []
    longest, pages, images, full = default_max, None, False, False
    i = 0
    try:
        while i < len(args):
            arg = args[i]
            if arg in ("--max", "--pages"):
                if i + 1 >= len(args):
                    return 2, USAGE
                value = args[i + 1]
                if arg == "--max":
                    if not value.isdigit() or int(value) < 16:
                        return 2, "--max needs a number of pixels of 16 or more."
                    longest = int(value)
                else:
                    pages = parse_pages(value)
                i += 2
                continue
            if arg in ("--images", "--full"):
                images = images or arg == "--images"
                full = full or arg == "--full"
                i += 1
                continue
            if arg.startswith("--"):
                return 2, USAGE
            files.append(arg)
            i += 1
    except ValueError as exc:
        return 2, str(exc)
    if not files:
        return 2, USAGE
    pdf, why = pdfium()
    if pdf is None:
        return 1, f"CodeParsec: pdf needs pypdfium2, which the engine cannot import ({why})."
    prune()
    out = []
    for raw in files:
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd) / path
        try:
            out.append(_one(pdf, path, pages, images, longest, full))
        except Exception as exc:                 # one bad file must not cost the others
            out.append(f"{path}: failed ({exc})")
    failed = all(text.endswith(("not found", "not a PDF")) or "failed (" in text for text in out)
    return (1 if failed else 0), "\n".join(out)
