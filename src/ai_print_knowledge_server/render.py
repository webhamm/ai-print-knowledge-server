"""Every page of document.pdf as a picture: a full render for reading on the
portal and a small one for lists."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import pypdfium2 as pdfium
from PIL import Image

from .assets import AssetRecord, record_for_file, rel_path

MAX_SIDE = 4096          # px; a poster-sized page is rendered smaller rather than at full dpi
THUMB_WIDTH = 320
_QUALITY = 80


def render_pages(pdf: Path, job_dir: Path, *, dpi: int = 150,
                 progress: Callable[[int, int], None] | None = None) -> list[AssetRecord]:
    """Write pages/pNNNN.webp and thumbs/pNNNN.webp for every page, one page in memory at a time."""
    job_dir = Path(job_dir)
    (job_dir / "pages").mkdir(parents=True, exist_ok=True)
    (job_dir / "thumbs").mkdir(parents=True, exist_ok=True)
    records: list[AssetRecord] = []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        total = len(doc)
        for number in range(1, total + 1):
            page = doc[number - 1]
            try:
                width, height = page.get_size()
                # pdfium rounds the pixel size up; the small margins keep a whole
                # number of pixels (Letter at 150 dpi is 1275, not 1276) and the limit.
                scale = min(dpi / 72.0, (MAX_SIDE - 0.5) / max(width, height, 1.0)) - 1e-9
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()
            # Rounding can leave the longest side a pixel over the limit.
            if max(image.size) > MAX_SIDE:
                image = image.crop((0, 0, min(image.width, MAX_SIDE), min(image.height, MAX_SIDE)))
            _save(image, job_dir / rel_path("page", number))
            records.append(record_for_file(job_dir, "page", number, number, width=image.width, height=image.height))
            thumb = _thumb(image)
            _save(thumb, job_dir / rel_path("thumb", number))
            records.append(record_for_file(job_dir, "thumb", number, number, width=thumb.width, height=thumb.height))
            image.close()
            if progress:
                progress(number, total)
    finally:
        doc.close()
    return records


def _thumb(image: Image.Image) -> Image.Image:
    """At most 320 px wide; a very long page (a till receipt) is narrower so it is not taller than a page render."""
    width = min(THUMB_WIDTH, image.width)
    height = max(1, round(image.height * width / image.width))
    if height > MAX_SIDE:
        width, height = max(1, round(width * MAX_SIDE / height)), MAX_SIDE
    return image.resize((width, height), Image.LANCZOS)


def _save(image: Image.Image, path: Path) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        image.save(tmp, "WEBP", quality=_QUALITY, method=4)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
