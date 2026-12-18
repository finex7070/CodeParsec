"""Reading files as text: encoding detection and the check for binary content."""
from __future__ import annotations

import codecs
from pathlib import Path
from typing import TextIO

from .model import DataError

MAX_PARSE_BYTES = 256 * 1024 * 1024     # JSON, YAML, XML and Unity files are parsed in memory; larger ones are refused
HEAD_BYTES = 4096
SNIFF_BYTES = 1024 * 1024               # how much of a streamed file decides between UTF-8 and Latin-1

_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def read_head(path: Path, count: int = HEAD_BYTES) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(count)


def _utf16_without_bom(head: bytes) -> str | None:
    """ASCII-heavy UTF-16 without BOM shows as a zero in every second byte."""
    sample = head[:512]
    if len(sample) < 8 or len(sample) % 2:
        sample = sample[:len(sample) - len(sample) % 2]
    if len(sample) < 8:
        return None
    half = len(sample) // 2
    if sample[1::2].count(0) > half * 0.7 and sample[0::2].count(0) < half * 0.1:
        return "utf-16-le"
    if sample[0::2].count(0) > half * 0.7 and sample[1::2].count(0) < half * 0.1:
        return "utf-16-be"
    return None


def is_binary(head: bytes) -> bool:
    """Zero bytes mean binary, unless the text is UTF-16."""
    if head[:2] in _UTF16_BOMS or b"\x00" not in head:
        return False
    return _utf16_without_bom(head) is None


def sniff(head: bytes) -> tuple[str, str]:
    """Codec name and label for the encoding of a file, judged by its first bytes."""
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", "UTF-8 with BOM"
    if head[:2] in _UTF16_BOMS:
        return "utf-16", "UTF-16"
    guess = _utf16_without_bom(head)
    if guess:
        return guess, "UTF-16 without BOM"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return "latin-1", "Latin-1 (fallback, not valid UTF-8)"
    return "utf-8", "UTF-8"


def decode(data: bytes, declared: str | None = None) -> tuple[str, str]:
    """Whole content as text with the label of the encoding used. `declared` is an encoding the file names itself."""
    codec, label = sniff(data)
    if codec == "latin-1" and declared:
        try:
            return data.decode(declared), declared
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return data.decode(codec), label
    except UnicodeDecodeError:
        return data.decode("latin-1"), "Latin-1 (fallback, not valid UTF-8)"


def read_bytes(path: Path) -> bytes:
    size = path.stat().st_size
    if size > MAX_PARSE_BYTES:
        raise DataError(f"The file is too large for this reader at {size // (1024 * 1024)} MB "
                        f"(limit {MAX_PARSE_BYTES // (1024 * 1024)} MB; only CSV and TSV are read as a stream).")
    data = path.read_bytes()
    if is_binary(data[:HEAD_BYTES]):
        raise DataError(f"Binary file ({size} bytes), not text. Not read.")
    return data


def read_text(path: Path) -> tuple[str, str]:
    return decode(read_bytes(path))


def open_stream(path: Path) -> tuple[TextIO, str]:
    """Open a large text file for streaming. Undecodable bytes after the sniffed part are replaced."""
    head = read_head(path, SNIFF_BYTES)
    if is_binary(head[:HEAD_BYTES]):
        raise DataError(f"Binary file ({path.stat().st_size} bytes), not text. Not read.")
    codec, label = sniff(head)
    return open(path, "r", encoding=codec, errors="replace", newline=""), label
