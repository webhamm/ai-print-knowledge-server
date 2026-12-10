"""Whatever the client sent → `document.pdf`.

A PDF is kept as it is. Raster print data (PWG, Apple raster) is decoded page
by page and a JPEG is wrapped, each into a PDF whose pages are pictures; the
parser then reads those with text recognition.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import img2pdf
from PIL import Image

from . import parse, raster
from .raster import RasterError

PDF = "application/pdf"
PWG = "image/pwg-raster"
URF = "image/urf"
JPEG = "image/jpeg"

_MIME = {"pdf": PDF, "pwg": PWG, "urf": URF, "jpeg": JPEG}
_KIND = {mime: kind for kind, mime in _MIME.items()}

# A picture with no paper size of its own is placed on a US Letter page, turned to suit its shape.
_LETTER = (612.0, 792.0)
# Up to this many distinct colours a page is text or line art: kept exactly (PNG).
# More means a photograph, which is stored as JPEG to keep the job a sane size.
_EXACT_COLOURS = 4096


class UnsupportedFormat(Exception):
    """The payload is in a format this program cannot turn into a PDF."""


@dataclass
class NormalizeResult:
    page_count: int
    raster_origin: bool      # True when the pages are pictures (no text layer): OCR every page


def sniff(path: Path) -> str | None:
    """The content type according to the file's first bytes, or None if not recognised."""
    return _MIME.get(raster.sniff(path))


def normalize(original: Path, content_type: str, out_pdf: Path) -> NormalizeResult:
    """Write `out_pdf` from `original`. On failure nothing is left behind and an
    earlier `out_pdf` is untouched."""
    original, out_pdf = Path(original), Path(out_pdf)
    kind = raster.sniff(original)
    if kind == "unknown":
        kind = _KIND.get(content_type, "unknown")
    if kind == "pdf":
        count = parse.page_count(original)
        _link_or_copy(original, out_pdf)
        return NormalizeResult(count, False)
    if kind in ("pwg", "urf"):
        return NormalizeResult(_raster_to_pdf(original, out_pdf), True)
    if kind == "jpeg":
        _jpeg_to_pdf(original, out_pdf)
        return NormalizeResult(1, True)
    raise UnsupportedFormat(f"Documents of type {content_type} cannot be read by AI Print Knowledge Server.")


def _tmp(out_pdf: Path, suffix: str) -> Path:
    return out_pdf.with_name(f".{out_pdf.name}.{os.getpid()}.{suffix}")


def _raster_to_pdf(original: Path, out_pdf: Path) -> int:
    pages_dir, tmp_pdf = _tmp(out_pdf, "pages"), _tmp(out_pdf, "tmp")
    shutil.rmtree(pages_dir, ignore_errors=True)
    try:
        pages_dir.mkdir()
        files: list[str] = []
        for number, page in enumerate(raster.iter_pages(original), 1):
            files.append(str(_save_page(page, pages_dir / f"{number:05d}")))
            page.image.close()
        with open(tmp_pdf, "wb") as fh:
            # The default layout sizes each page from its picture's pixels and dpi.
            img2pdf.convert(files, outputstream=fh)
        os.replace(tmp_pdf, out_pdf)
        return len(files)
    finally:
        shutil.rmtree(pages_dir, ignore_errors=True)
        tmp_pdf.unlink(missing_ok=True)


def _save_page(page: raster.RasterPage, stem: Path) -> Path:
    image, dpi = page.image, (page.dpi, page.dpi)
    if image.mode == "RGB" and image.getcolors(_EXACT_COLOURS) is None:
        path = stem.with_suffix(".jpg")
        image.save(path, "JPEG", quality=90, subsampling=0, dpi=dpi)
    else:
        path = stem.with_suffix(".png")
        image.save(path, "PNG", dpi=dpi)
    return path


def _jpeg_to_pdf(original: Path, out_pdf: Path) -> None:
    try:
        with Image.open(original) as image:
            width, height = image.size
            # Stored sideways with a note to show it turned a quarter. img2pdf honours
            # that note by turning the finished page, so the page is laid out here in
            # the stored direction and comes out the size worked out for the shown one.
            turned = image.getexif().get(0x0112) in (6, 8)
            image.load()
    except Exception as exc:
        raise RasterError("This picture could not be read: it is not a complete JPEG file.") from exc
    shown = (height, width) if turned else (width, height)
    box = _LETTER if shown[1] >= shown[0] else _LETTER[::-1]
    scale = min(box[0] / shown[0], box[1] / shown[1])
    layout = img2pdf.get_layout_fun(pagesize=(width * scale, height * scale))
    tmp_pdf = _tmp(out_pdf, "tmp")
    try:
        with open(tmp_pdf, "wb") as fh:
            # The JPEG bytes are embedded as they are; nothing is re-encoded. A mirrored
            # picture (rare) is shown as stored rather than refused.
            img2pdf.convert(str(original), layout_fun=layout, outputstream=fh,
                            rotation=img2pdf.Rotation.ifvalid)
        os.replace(tmp_pdf, out_pdf)
    except Exception as exc:
        raise RasterError("This picture could not be read: it is not a complete JPEG file.") from exc
    finally:
        tmp_pdf.unlink(missing_ok=True)


def _link_or_copy(src: Path, dst: Path) -> None:
    tmp = _tmp(dst, "tmp")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
