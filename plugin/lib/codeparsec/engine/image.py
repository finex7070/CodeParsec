"""Images: a Read of a large image comes back scaled down; `codeparsec image` writes scaled copies and crops.

Claude Code sends an image with a long edge above about 1568 px at a higher resolution, at about
w*h/750 tokens, and the image stays in the context for every later call. The PostToolUse hook swaps the
image in the Read result for a scaled one in the same shape; a Read with `offset` or `limit` passes as it is.
Pillow is optional: without it the hook does nothing and the command says why.
"""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import io
import os
import shutil
import struct
import time
from pathlib import Path
from typing import Any

from ..core import paths

TOKEN_PIXELS = 750          # Claude counts about one token per 750 pixels
KEEP_DAYS = 7               # scaled copies older than this are deleted
_HEADER_BYTES = 1 << 20     # enough for the size of any common image, even behind a large EXIF block
_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
_JPEG_QUALITY = 85

USAGE = """codeparsec image <file> ... [--max <px>] [--crop x,y,w,h] [--full]
    Scaled copy of each image (long edge at most --max, default 1568) in the cache; prints the path
    with the old and the new size. Read the printed path.
    --full          copy of the original, not scaled: Read it for the full image.
    --crop x,y,w,h  cut this region from the original at full resolution first (still capped at --max),
                    for small text. Coordinates in pixels of the original."""


def tokens(width: int, height: int) -> int:
    return (width * height) // TOKEN_PIXELS


def header_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from the first bytes of a PNG, JPEG, GIF or WebP file, without decoding it."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        return None
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 <= len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            if marker == 0xFF:                              # fill byte
                i += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + length
    return None


def file_size(path: Path) -> tuple[int, int] | None:
    """Width and height of an image file from its header; None when it is not a known image."""
    try:
        with path.open("rb") as fh:
            return header_size(fh.read(_HEADER_BYTES))
    except OSError:
        return None


def pillow() -> tuple[Any, str]:
    """The `PIL.Image` module, or None and the reason."""
    try:
        from PIL import Image
    except Exception as exc:                # ImportError, or a broken install
        return None, str(exc)
    return Image, ""


def fit(width: int, height: int, longest: int) -> tuple[int, int]:
    """Size with the long edge at most `longest`, aspect kept."""
    edge = max(width, height)
    if edge <= longest or longest <= 0:
        return width, height
    scale = longest / edge
    return max(1, round(width * scale)), max(1, round(height * scale))


def _encode(img, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.save(buf, "JPEG", quality=_JPEG_QUALITY, optimize=True)
    elif fmt == "WEBP":
        img.save(buf, "WEBP", quality=_JPEG_QUALITY)
    else:
        img.save(buf, "PNG", compress_level=6)
    return buf.getvalue()


def _resize(img, size: tuple[int, int]):
    from PIL import Image
    if img.mode == "P":
        img = img.convert("RGBA")
    return img.resize(size, Image.Resampling.LANCZOS)


def scale_response(response: dict, scale_above: int, target: int) -> tuple[dict, tuple[int, ...]] | None:
    """For a Read result holding an image whose long edge is above `scale_above`: the result in its own
    shape with the image scaled to a long edge of `target`, and (sent w, sent h, new w, new h, file w,
    file h). None to leave it as it is, also without Pillow."""
    if not isinstance(response, dict) or response.get("type") != "image":
        return None
    file = response.get("file")
    if not isinstance(file, dict) or not isinstance(file.get("base64"), str):
        return None
    dims = file.get("dimensions") if isinstance(file.get("dimensions"), dict) else {}
    width, height = dims.get("displayWidth"), dims.get("displayHeight")
    if not (isinstance(width, int) and isinstance(height, int)):
        try:
            size = header_size(base64.b64decode(file["base64"][:65536]))
        except (binascii.Error, ValueError):
            return None
        if size is None:
            return None
        width, height = size
    if max(width, height) <= max(scale_above, target):
        return None
    media = str(file.get("type") or "image/png")
    Image, _ = pillow()
    if Image is None:
        return None
    try:
        img = Image.open(io.BytesIO(base64.b64decode(file["base64"])))
        img.load()
        width, height = img.size
        new_size = fit(width, height, target)
        if new_size == (width, height):
            return None
        fmt = _FORMATS.get(media, "PNG")
        data = _encode(_resize(img, new_size), fmt)
    except Exception:                           # a broken or unusual image: leave it to Claude Code
        return None
    updated = copy.deepcopy(response)
    updated["file"]["base64"] = base64.b64encode(data).decode("ascii")
    updated["file"]["type"] = media if media in _FORMATS else "image/png"
    if isinstance(updated["file"].get("dimensions"), dict):
        updated["file"]["dimensions"]["displayWidth"], updated["file"]["dimensions"]["displayHeight"] = new_size
    orig_w = dims.get("originalWidth") if isinstance(dims.get("originalWidth"), int) else width
    orig_h = dims.get("originalHeight") if isinstance(dims.get("originalHeight"), int) else height
    return updated, (width, height, *new_size, orig_w, orig_h)


def _dir() -> Path:
    return paths.ensure_dir(paths.cache_home() / "images")


def prune(max_age_days: float = KEEP_DAYS) -> int:
    """Delete scaled copies older than the given age. Returns how many were removed."""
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


def _parse_crop(text: str) -> tuple[int, int, int, int]:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        raise ValueError("--crop needs x,y,w,h in pixels, e.g. --crop 0,0,800,600")
    x, y, w, h = (int(p) for p in parts)
    if w <= 0 or h <= 0:
        raise ValueError("--crop needs a width and height above 0")
    return x, y, w, h


def is_own_copy(path: str) -> bool:
    """A file this command or `codeparsec pdf` wrote. Reading it is a deliberate choice, so the hooks leave it as it is."""
    try:
        return Path(path).resolve().parent in ((paths.cache_home() / "images").resolve(), (paths.cache_home() / "pdf").resolve())
    except (OSError, ValueError):
        return False


def _full(path: Path, st) -> str:
    """Copy of the original in the cache: a Read of it is not scaled."""
    key = hashlib.sha1(f"{os.path.normcase(str(path.resolve()))}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:8]
    target = _dir() / f"{path.stem[:40]}-{key}-full{path.suffix.lower()}"
    if not target.exists():
        tmp = target.with_suffix(target.suffix + ".tmp")
        shutil.copyfile(path, tmp)
        os.replace(tmp, target)
    else:
        os.utime(target)
    return target


def _one(Image, path: Path, longest: int, crop: tuple[int, int, int, int] | None, full: bool = False) -> str:
    from PIL import ImageOps
    try:
        st = path.stat()
    except OSError:
        return f"{path}: not found"
    try:
        with Image.open(path) as src:                           # closed again: never keep the user's file locked
            fmt = "JPEG" if src.format == "JPEG" else "PNG"     # screenshots stay PNG
            src.load()
            img = ImageOps.exif_transpose(src)
    except Exception:
        return f"{path}: not an image"
    width, height = img.size
    label = f"{path.name} {width}x{height}"
    if full:
        return f"{label} full: {_full(path, st)}"
    if crop is not None:
        x, y, w, h = crop
        box = (min(x, width), min(y, height), min(x + w, width), min(y + h, height))
        if box[2] <= box[0] or box[3] <= box[1]:
            return f"{label}: crop {x},{y},{w},{h} lies outside the image"
        img = img.crop(box)
        label += f" crop {box[0]},{box[1]},{box[2] - box[0]},{box[3] - box[1]}"
    elif max(width, height) <= longest:
        return f"{label}: already within {longest} px, Read it directly: {path}"
    new_size = fit(*img.size, longest)
    key = hashlib.sha1(f"{os.path.normcase(str(path.resolve()))}|{st.st_size}|{st.st_mtime_ns}|{longest}|{crop}"
                       .encode("utf-8")).hexdigest()[:8]
    target = _dir() / f"{path.stem[:40]}-{key}-{new_size[0]}x{new_size[1]}.{'jpg' if fmt == 'JPEG' else 'png'}"
    if not target.exists():
        out = _resize(img, new_size) if new_size != img.size else img
        data = _encode(out, fmt)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
    else:
        os.utime(target)                        # used again: keep it a while longer
    return f"{label} -> {new_size[0]}x{new_size[1]}: {target}"


def command(args: list[str], cwd: str, default_max: int) -> tuple[int, str]:
    files: list[str] = []
    longest, crop, full = default_max, None, False
    i = 0
    try:
        while i < len(args):
            arg = args[i]
            if arg in ("--max", "--crop"):
                if i + 1 >= len(args):
                    return 2, USAGE
                value = args[i + 1]
                if arg == "--max":
                    if not value.isdigit() or int(value) < 16:
                        return 2, "--max needs a number of pixels of 16 or more."
                    longest = int(value)
                else:
                    crop = _parse_crop(value)
                i += 2
                continue
            if arg == "--full":
                full = True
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
    Image, why = pillow()
    if Image is None:
        return 1, f"CodeParsec: image needs Pillow, which the engine cannot import ({why})."
    prune()
    lines = []
    for raw in files:
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd) / path
        try:
            lines.append(_one(Image, path, longest, crop, full))
        except Exception as exc:                 # one bad file must not cost the others
            lines.append(f"{path}: failed ({exc})")
    failed = all(line.endswith(("not found", "not an image")) or "failed (" in line for line in lines)
    return (1 if failed else 0), "\n".join(lines)
