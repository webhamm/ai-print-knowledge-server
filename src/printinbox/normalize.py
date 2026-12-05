"""Whatever the client sent → `document.pdf`."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import parse

PDF = "application/pdf"
PWG = "image/pwg-raster"
URF = "image/urf"
JPEG = "image/jpeg"


class UnsupportedFormat(Exception):
    """The payload is in a format this program cannot turn into a PDF."""


@dataclass
class NormalizeResult:
    page_count: int
    raster_origin: bool      # True when the pages are pictures (no text layer): OCR every page


def sniff(path: Path) -> str | None:
    """The format according to the file's first bytes, or None if not recognised.

    Clients are not reliable about labels (a PDF sent as application/octet-stream
    is common), so the bytes win over the declared type.
    """
    with open(path, "rb") as fh:
        head = fh.read(1024)
    if head.startswith(b"RaS2"):
        return PWG
    if head.startswith(b"UNIRAST\x00"):
        return URF
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if b"%PDF-" in head:
        return PDF
    return None


def normalize(original: Path, content_type: str, out_pdf: Path) -> NormalizeResult:
    original, out_pdf = Path(original), Path(out_pdf)
    kind = sniff(original) or content_type
    if kind == PDF:
        count = parse.page_count(original)
        _link_or_copy(original, out_pdf)
        return NormalizeResult(count, False)
    raise UnsupportedFormat(f"Documents of type {kind} cannot be read by Print Inbox.")


def _link_or_copy(src: Path, dst: Path) -> None:
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
