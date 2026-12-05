"""PDF → structured Markdown, blocks and tables.

Docling does the layout-aware work (reading order, headings, tables, OCR);
pypdfium2 is the plain-text fallback when Docling fails or runs out of time.
"""
from __future__ import annotations

import csv
import functools
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image

from .config import Settings

log = logging.getLogger(__name__)

WINDOW_PAGES = 20
MIN_TEXT_CHARS = 40          # under this a page counts as having no usable text
BLANK_INK = 0.005            # under this share of dark pixels a page is blank
_INK_LEVEL = 200             # a pixel darker than this (0 black, 255 white) counts as ink
_NOISE_CHARS = 3             # fewer letters and digits than this on a blank picture page is scanner noise
_WINDOW_TIMEOUT = 120 + 30 * WINDOW_PAGES
FIGURE_MAX_SIDE = 2000       # px; a larger embedded picture is stored smaller
_FIGURE_MIN_PX = 32          # a picture smaller than this either way is decoration, not a figure
_FIGURE_MIN_AREA = 0.002     # ... and so is one under this share of the page
_FIGURE_DPI = 200            # resolution of a figure cut out of the page picture
_BACKGROUND = 0.85           # an embedded picture covering this share of the page is the page itself (a scan)
_MAX_FIGURES = 9999          # asset ids have four digits
_MAX_EMBEDDED = 40           # embedded pictures looked at per page
_MAX_OBJECT_PX = 40_000_000  # an embedded picture with more pixels is cut from the page picture instead


class ParseError(Exception):
    """The document cannot be parsed at all. The message is shown to the user."""


@dataclass
class Block:
    kind: Literal["heading", "text", "table", "figure", "page"]   # page: a whole page read by the vision model
    level: int               # heading depth, 1 = document title; 0 for other kinds
    text: str
    page_no: int
    ref_seq: int | None      # table, figure or page number this block stands for


@dataclass
class PageInfo:
    page_no: int
    text_chars: int          # characters recovered for the page (text layer or OCR)
    ocr_used: bool
    picture_coverage: float  # share of the page covered by pictures, 0..1
    ink: float               # share of the page that is not white, 0..1


@dataclass
class Figure:
    seq: int
    page_no: int
    bbox: tuple[float, float, float, float]   # left, top, right, bottom as page fractions
    path: Path
    width: int
    height: int
    text: str = ""           # words read inside the picture, until a caption replaces them


@dataclass
class Table:
    seq: int
    page_no: int
    bbox: tuple[float, float, float, float]
    csv_path: Path
    markdown: str


@dataclass
class ParsedDoc:
    markdown: str
    blocks: list[Block]
    pages: list[PageInfo]
    figures: list[Figure]
    tables: list[Table]
    engine: Literal["docling", "pdfium-fallback"]
    title: str
    note: str = ""           # why the fallback was used, when it was
    layer_chars: dict[int, int] = field(default_factory=dict)   # text-layer characters per page, before OCR
    text_only_from: int | None = None   # first page over MAX_PAGES: from here on, plain text only


def parse_pdf(pdf: Path, out_dir: Path, *, job_name: str, force_ocr: bool, s: Settings,
              progress: Callable[[int, int], None] | None = None) -> ParsedDoc:
    """Parse `pdf`, writing docling.json and tables/tNNNN.csv into `out_dir`."""
    pdf, out_dir = Path(pdf), Path(out_dir)
    scan = _scan_pages(pdf)
    try:
        return _parse_with_docling(pdf, out_dir, scan, job_name=job_name, force_ocr=force_ocr, s=s,
                                   progress=progress)
    except Exception as exc:  # any Docling failure or overrun: degrade, never lose the job
        log.warning("docling failed for %s, using plain text: %s", pdf.name, exc)
        doc = parse_pdf_fallback(pdf, out_dir, job_name=job_name)
        doc.note = f"{type(exc).__name__}: {exc}"[:500]
        if progress:
            progress(len(scan), len(scan))
        return doc


def parse_pdf_fallback(pdf: Path, out_dir: Path, *, job_name: str) -> ParsedDoc:
    """Plain text per page with pypdfium2: no layout, no tables, no OCR."""
    scan = _scan_pages(Path(pdf), keep_text=True)
    blocks = [Block("text", 0, p.text, p.page_no, None) for p in scan if p.text]
    pages = [PageInfo(p.page_no, len(p.text), False, 0.0, p.ink) for p in scan]
    markdown = blocks_to_markdown(blocks)
    return ParsedDoc(markdown, blocks, pages, [], [], "pdfium-fallback", derive_title(job_name, markdown),
                     layer_chars={p.page_no: p.layer_chars for p in scan})


def derive_title(job_name: str, markdown: str) -> str:
    """The document's first heading, else the job name without app prefix and file extension."""
    for line in markdown.splitlines():
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            return _tidy(heading.group(1))
    name = _tidy(job_name)
    prefixed = re.match(r"^(.{1,40}?) - (.+)$", name)
    if prefixed and (prefixed.group(1).startswith("Microsoft ") or re.search(r"\.[A-Za-z0-9]{1,5}$", prefixed.group(2))):
        name = prefixed.group(2)
    name = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name).strip()
    return name or "Untitled"


def blocks_to_markdown(blocks: list[Block]) -> str:
    parts = []
    for b in blocks:
        if b.kind == "heading":
            parts.append("#" * max(1, min(b.level, 6)) + " " + b.text)
        elif b.kind == "figure":
            parts.append(f"<!-- figure {b.ref_seq} -->")
        else:
            parts.append(b.text)
    return "\n\n".join(parts) + ("\n" if parts else "")


def ink_coverage(image: Image.Image) -> float:
    """Share of the picture that is ink rather than paper, 0..1. Off-white paper is not ink."""
    import numpy as np

    return float((np.asarray(image.convert("L")) < _INK_LEVEL).mean())


# --- page scan (pypdfium2) -------------------------------------------------

@dataclass
class _PageScan:
    page_no: int
    width: float
    height: float
    layer_chars: int
    ink: float
    text: str = ""


def _open(pdf: Path) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(str(pdf))
    except Exception as exc:
        if "password" in str(exc).lower():
            raise ParseError("This PDF is encrypted (it needs a password), so it could not be read.") from exc
        raise ParseError("This file is unreadable: it is not a valid PDF.") from exc


def page_count(pdf: Path) -> int:
    """Number of pages. Raises ParseError for an encrypted or unreadable file."""
    doc = _open(Path(pdf))
    try:
        count = len(doc)
    finally:
        doc.close()
    if count == 0:
        raise ParseError("This file is unreadable: the PDF has no pages.")
    return count


def _scan_pages(pdf: Path, keep_text: bool = False) -> list[_PageScan]:
    """Size, text-layer length and ink share of every page. Raises ParseError if the file will not open."""
    doc = _open(pdf)
    try:
        count = len(doc)
        if count == 0:
            raise ParseError("This file is unreadable: the PDF has no pages.")
        pages = []
        for index in range(count):
            page = doc[index]
            try:
                width, height = page.get_size()
                text = _page_text(page)
                bitmap = page.render(scale=200.0 / max(width, 1.0), grayscale=True)
                try:
                    ink = float((bitmap.to_numpy() < _INK_LEVEL).mean())
                finally:
                    bitmap.close()
            finally:
                page.close()
            pages.append(_PageScan(index + 1, width, height, len(text), ink, text if keep_text else ""))
        return pages
    finally:
        doc.close()


def _page_text(page) -> str:
    textpage = page.get_textpage()
    try:
        return textpage.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n").strip()
    finally:
        textpage.close()


def _plain_text(pdf: Path, first: int, last: int) -> dict[int, str]:
    """The text layer of pages first..last (1-based, inclusive), as it is."""
    doc = _open(pdf)
    try:
        texts = {}
        for page_no in range(first, last + 1):
            page = doc[page_no - 1]
            try:
                texts[page_no] = _page_text(page)
            finally:
                page.close()
        return texts
    finally:
        doc.close()


# --- Docling ---------------------------------------------------------------

class _Overrun(Exception):
    pass


def _time_allowance(pages: int) -> float:
    return 120.0 + 30.0 * pages


@functools.lru_cache(maxsize=4)
def _converter(langs: tuple[str, ...], force_ocr: bool):
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import OcrMode, PdfPipelineOptions, TesseractCliOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions()
    opts.do_ocr = True
    opts.ocr_options = TesseractCliOcrOptions(
        lang=list(langs), mode=OcrMode.FULL_PAGE if force_ocr else OcrMode.DEFAULT)
    opts.do_table_structure = True
    opts.document_timeout = float(_WINDOW_TIMEOUT)
    opts.accelerator_options = AcceleratorOptions(num_threads=4, device=AcceleratorDevice.CPU)
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


def _convert_window(pdf: Path, first: int, last: int, *, langs: tuple[str, ...], force_ocr: bool):
    """Run Docling on pages first..last (1-based, inclusive) and return its document."""
    from docling.datamodel.base_models import ConversionStatus

    result = _converter(langs, force_ocr).convert(pdf, page_range=(first, last), raises_on_error=True)
    if result.status != ConversionStatus.SUCCESS:
        details = "; ".join(str(getattr(e, "error_message", e)) for e in result.errors) or "no details"
        raise RuntimeError(f"docling {result.status.value} on pages {first}-{last}: {details}")
    return result.document


def _parse_with_docling(pdf: Path, out_dir: Path, scan: list[_PageScan], *, job_name: str, force_ocr: bool,
                        s: Settings, progress: Callable[[int, int], None] | None) -> ParsedDoc:
    total = len(scan)
    limit = min(total, max(0, s.max_pages))     # layout reading stops here; later pages get their plain text
    langs = tuple(x for x in re.split(r"[+,\s]+", s.ocr_langs) if x) or ("eng",)
    sizes = {p.page_no: (p.width, p.height) for p in scan}
    blocks: list[Block] = []
    boxes: list[tuple] = []          # where each block sits on its page, as fractions
    tables: list[Table] = []
    written: list[Path] = []
    tmp_json = out_dir / ".docling.json.tmp"
    started = time.monotonic()
    # A page is read with full-page text recognition when the whole job is
    # pictures, or when it has almost no text layer and is not blank.
    needs_ocr = [force_ocr or (p.layer_chars < MIN_TEXT_CHARS and p.ink > BLANK_INK) for p in scan[:limit]]
    try:
        with open(tmp_json, "w") as fh:
            fh.write('{"schema": "printinbox/docling-windows/1", "windows": [')
            for n, (first, last, ocr) in enumerate(_windows(needs_ocr)):
                if time.monotonic() - started > _time_allowance(total):
                    raise _Overrun(f"parsing passed its time allowance of {_time_allowance(total):.0f} s")
                window = _convert_window(pdf, first, last, langs=langs, force_ocr=ocr)
                _collect(window, sizes, out_dir, blocks, boxes, tables, written)
                fh.write("," if n else "")
                json.dump({"pages": [first, last], "document": window.export_to_dict()}, fh)
                del window
                if progress:
                    progress(last, total)
            fh.write("]}")
        blocks, boxes = _drop_noise(blocks, boxes, scan)
        figures = _extract_figures(pdf, out_dir, blocks, boxes, written)
        os.replace(tmp_json, out_dir / "docling.json")
    except BaseException:
        for path in [tmp_json, *written]:
            path.unlink(missing_ok=True)
        raise

    if total > limit:
        blocks += [Block("text", 0, text, page_no, None)
                   for page_no, text in _plain_text(pdf, limit + 1, total).items() if text]
        if progress:
            progress(total, total)
    coverage: dict[int, float] = {}
    for f in figures:
        coverage[f.page_no] = coverage.get(f.page_no, 0.0) + _area(f.bbox)
    _promote_first_heading(blocks)
    chars: dict[int, int] = {}
    for b in blocks:
        chars[b.page_no] = chars.get(b.page_no, 0) + len(b.text)
    pages = [
        # "OCR used" means text on this page came from recognition, not that it was tried.
        PageInfo(p.page_no, chars.get(p.page_no, 0),
                 (force_ocr or p.layer_chars < MIN_TEXT_CHARS) and chars.get(p.page_no, 0) > p.layer_chars,
                 min(1.0, coverage.get(p.page_no, 0.0)), p.ink)
        for p in scan
    ]
    markdown = blocks_to_markdown(blocks)
    return ParsedDoc(markdown, blocks, pages, figures, tables, "docling", derive_title(job_name, markdown),
                     layer_chars={p.page_no: p.layer_chars for p in scan},
                     text_only_from=limit + 1 if total > limit else None)


def _windows(needs_ocr: list[bool]) -> list[tuple[int, int, bool]]:
    """Runs of neighbouring pages that are read the same way, at most WINDOW_PAGES long:
    (first page, last page, full-page text recognition)."""
    windows = []
    start = 1
    for page in range(2, len(needs_ocr) + 2):
        ended = page > len(needs_ocr) or needs_ocr[page - 1] != needs_ocr[start - 1]
        if ended or page - start >= WINDOW_PAGES:
            windows.append((start, page - 1, needs_ocr[start - 1]))
            start = page
    return windows


def _drop_noise(blocks: list[Block], boxes: list[tuple], scan: list[_PageScan]) -> tuple[list[Block], list[tuple]]:
    """A blank picture page yields nothing: a few stray marks that recognition
    turned into characters are dropped. Text from a text layer is never dropped,
    and neither is a short real note."""
    blank = {p.page_no for p in scan if p.layer_chars == 0 and p.ink <= BLANK_INK}
    noisy = set()
    for page_no in blank:
        found = sum(ch.isalnum() for b in blocks if b.page_no == page_no for ch in b.text)
        if found < _NOISE_CHARS:
            noisy.add(page_no)
    kept = [(b, box) for b, box in zip(blocks, boxes) if b.page_no not in noisy]
    return [b for b, _ in kept], [box for _, box in kept]


def _collect(window, sizes: dict[int, tuple[float, float]], out_dir: Path, blocks: list[Block],
             boxes: list[tuple], tables: list[Table], written: list[Path]) -> None:
    """Append one Docling window's items to the running lists, in reading order."""
    last_page = min(window.pages) if window.pages else 1

    def add(block: Block, prov) -> None:
        blocks.append(block)
        boxes.append(_fractions(prov, sizes.get(block.page_no)))

    for item, _depth in window.iterate_items():
        prov = item.prov[0] if getattr(item, "prov", None) else None
        page_no = prov.page_no if prov else last_page
        last_page = page_no
        label = str(getattr(getattr(item, "label", ""), "value", getattr(item, "label", "")))
        grid = getattr(getattr(item, "data", None), "grid", None)
        if grid is not None:
            rows = [[_cell(c.text) for c in row] for row in grid]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            seq = len(tables) + 1
            csv_path = out_dir / "tables" / f"t{seq:04d}.csv"
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            with open(csv_path, "w", newline="") as fh:
                csv.writer(fh).writerows(rows)
            written.append(csv_path)
            markdown = _table_markdown(rows)
            tables.append(Table(seq, page_no, _fractions(prov, sizes.get(page_no)), csv_path, markdown))
            add(Block("table", 0, markdown, page_no, seq), prov)
        elif label in ("picture", "chart"):
            add(Block("figure", 0, "", page_no, None), prov)      # numbered once its picture is saved
        else:
            text = _tidy_block(getattr(item, "text", "") or "")
            if not text:
                continue
            if label == "title":
                add(Block("heading", 1, _tidy(text), page_no, None), prov)
            elif label == "section_header":
                add(Block("heading", int(getattr(item, "level", 1) or 1) + 1, _tidy(text), page_no, None), prov)
            elif label == "list_item":
                add(Block("text", 0, "- " + text, page_no, None), prov)
            elif label == "code":
                add(Block("text", 0, "```\n" + text + "\n```", page_no, None), prov)
            else:
                add(Block("text", 0, text, page_no, None), prov)


# --- figures -----------------------------------------------------------------

def _extract_figures(pdf: Path, out_dir: Path, blocks: list[Block], boxes: list[tuple],
                     written: list[Path]) -> list[Figure]:
    """Save a PNG for every picture and number the figure blocks to match.

    A picture is either an image stored in the PDF (saved as it was stored, so
    the same logo on every page gives the same file) or a region the layout
    model marked as a picture (cut out of the page as it prints). `blocks` is
    rewritten in place: figure blocks that got no picture are removed, embedded
    pictures the layout model missed are added, and words that recognition read
    inside an embedded picture move from the text into that figure.
    """
    box_of = {id(b): box for b, box in zip(blocks, boxes)}
    by_page: dict[int, list[Block]] = {}
    for b in blocks:
        by_page.setdefault(b.page_no, []).append(b)
    figures: list[Figure] = []
    doc = _open(pdf)
    try:
        for page_no in range(1, len(doc) + 1):
            on_page = by_page.setdefault(page_no, [])
            page = doc[page_no - 1]
            try:
                by_page[page_no] = _page_figures(page, page_no, on_page, box_of, out_dir, figures, written)
            except Exception as exc:  # one odd page must not cost the whole document its layout
                log.warning("figures on page %s of %s were skipped: %s", page_no, pdf.name, exc)
                by_page[page_no] = [b for b in on_page if b.kind != "figure" or b.ref_seq is not None]
            finally:
                page.close()
    finally:
        doc.close()
    blocks[:] = [b for page_no in sorted(by_page) for b in by_page[page_no]]
    return figures


def _page_figures(page, page_no: int, on_page: list[Block], box_of: dict[int, tuple], out_dir: Path,
                  figures: list[Figure], written: list[Path]) -> list[Block]:
    embedded = _embedded_pictures(page)
    source: dict[int, object] = {}            # figure block -> the stored image it shows, or None for a cut-out
    taken: set[int] = set()
    dropped: set[int] = set()
    for block in [b for b in on_page if b.kind == "figure"]:
        match = _match(box_of[id(block)], embedded, taken)
        if match == "taken":
            dropped.add(id(block))            # a second region inside a picture that is already a figure
        elif match is None:
            source[id(block)] = None
        else:
            taken.add(match)
            box_of[id(block)], source[id(block)] = embedded[match]
    regions = [box_of[i] for i, obj in source.items() if obj is None]
    for k, (box, obj) in enumerate(embedded):
        # A stored image nobody claimed: add it, unless it is a strip of a region cut out whole.
        if k in taken or any(_overlap(box, region) >= 0.5 * _area(box) for region in regions):
            continue
        block = Block("figure", 0, "", page_no, None)
        box_of[id(block)], source[id(block)] = box, obj
        later = [i for i, b in enumerate(on_page) if _area(box_of[id(b)]) and box_of[id(b)][1] >= box[1]]
        on_page.insert(later[0] if later else len(on_page), block)

    rendered: list[Image.Image] = []          # the page picture, made once if a cut-out needs it
    try:
        for block in on_page:
            if block.kind != "figure" or id(block) in dropped or len(figures) >= _MAX_FIGURES:
                continue
            box, obj = box_of[id(block)], source[id(block)]
            image = _object_image(obj) if obj is not None else None
            if image is None:
                image = _cut_out(page, box, rendered)
            if image is None:
                continue
            seq = len(figures) + 1
            path = out_dir / "figures" / f"f{seq:04d}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp")
            written.extend([tmp, path])
            image.save(tmp, "PNG")
            os.replace(tmp, path)
            inside = _words_read_inside(page, box, on_page, box_of) if obj is not None else []
            dropped.update(id(b) for b in inside)
            block.ref_seq, block.text = seq, " ".join(_tidy(b.text) for b in inside)[:500]
            figures.append(Figure(seq, page_no, box, path, image.width, image.height, block.text))
            image.close()
    finally:
        for image in rendered:
            image.close()
    return [b for b in on_page if id(b) not in dropped and (b.kind != "figure" or b.ref_seq is not None)]


def _embedded_pictures(page) -> list[tuple[tuple, object]]:
    """(place on the page as fractions, image object) for stored images big enough to be figures."""
    if page.get_rotation():
        return []            # object positions are in the unturned page; such pages use cut-outs only
    left0, bottom0, right0, top0 = page.get_bbox()
    width, height = right0 - left0, top0 - bottom0
    if width <= 0 or height <= 0:
        return []
    clamp = lambda v: max(0.0, min(1.0, float(v)))  # noqa: E731
    found = []
    for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=1):
        try:
            left, bottom, right, top = obj.get_bounds()
            px_width, px_height = obj.get_px_size()
        except Exception:
            continue
        box = (clamp((left - left0) / width), clamp((top0 - top) / height),
               clamp((right - left0) / width), clamp((top0 - bottom) / height))
        if min(px_width, px_height) < _FIGURE_MIN_PX or not _FIGURE_MIN_AREA <= _area(box) < _BACKGROUND:
            continue
        found.append((box, obj))
        if len(found) >= _MAX_EMBEDDED:
            break
    return found


def _match(region: tuple, embedded: list[tuple[tuple, object]], taken: set[int]):
    """The stored image a picture region shows: its index, "taken" if another region has it, else None."""
    best, best_share = None, 0.0
    for k, (box, _obj) in enumerate(embedded):
        shared = _overlap(region, box)
        union = _area(region) + _area(box) - shared
        if not union:
            continue
        # The same rectangle give or take, or a region that sits inside the image
        # (the layout model often marks only part of a chart).
        if shared / union >= 0.5 or (shared >= 0.8 * _area(region) and _area(region) >= 0.25 * _area(box)):
            if shared / union > best_share:
                best, best_share = k, shared / union
    if best is None:
        return None
    return "taken" if best in taken else best


def _object_image(obj) -> Image.Image | None:
    """The stored image at its own resolution, as it shows on the page (masks and turns applied)."""
    try:
        px_width, px_height = obj.get_px_size()
        if px_width * px_height > _MAX_OBJECT_PX:
            return None
        # The bitmap belongs to pdfium and is released with the object; the copy is ours.
        image = obj.get_bitmap(render=True, scale_to_original=True).to_pil().copy()
    except Exception as exc:
        log.info("a stored image could not be read directly, cutting it from the page instead: %s", exc)
        return None
    return _tidy_image(image)


def _cut_out(page, box: tuple, rendered: list[Image.Image]) -> Image.Image | None:
    if not rendered:
        width, height = page.get_size()
        bitmap = page.render(scale=min(_FIGURE_DPI / 72.0, 2 * FIGURE_MAX_SIDE / max(width, height, 1.0)))
        try:
            rendered.append(bitmap.to_pil().convert("RGB"))
        finally:
            bitmap.close()
    full = rendered[0]
    left, top = int(box[0] * full.width), int(box[1] * full.height)
    right, bottom = min(full.width, round(box[2] * full.width)), min(full.height, round(box[3] * full.height))
    if right - left < _FIGURE_MIN_PX or bottom - top < _FIGURE_MIN_PX:
        return None
    return _tidy_image(full.crop((left, top, right, bottom)))


def _tidy_image(image: Image.Image) -> Image.Image | None:
    if min(image.size) < _FIGURE_MIN_PX:
        return None
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    elif image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    if max(image.size) > FIGURE_MAX_SIDE:
        image.thumbnail((FIGURE_MAX_SIDE, FIGURE_MAX_SIDE), Image.LANCZOS)
    return image


def _words_read_inside(page, box: tuple, on_page: list[Block], box_of: dict[int, tuple]) -> list[Block]:
    """Text blocks that recognition read off the picture itself. When the PDF has
    real text placed over the picture, nothing is taken: that text is part of the document."""
    left0, bottom0, right0, top0 = page.get_bbox()
    width, height = right0 - left0, top0 - bottom0
    textpage = page.get_textpage()
    try:
        layer = textpage.get_text_bounded(left=left0 + box[0] * width, bottom=top0 - box[3] * height,
                                          right=left0 + box[2] * width, top=top0 - box[1] * height)
    finally:
        textpage.close()
    if sum(ch.isalnum() for ch in layer) >= _NOISE_CHARS:
        return []
    inside = []
    for b in on_page:
        spot = box_of[id(b)]
        if b.kind in ("heading", "text") and _area(spot):
            x, y = (spot[0] + spot[2]) / 2, (spot[1] + spot[3]) / 2
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                inside.append(b)
    return inside


def _area(box: tuple) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap(a: tuple, b: tuple) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _promote_first_heading(blocks: list[Block]) -> None:
    """Docling reports every heading at one depth. When the document opens with
    a heading and none is marked as the title, treat that first one as the title."""
    headings = [b for b in blocks if b.kind == "heading"]
    if headings and blocks[0] is headings[0] and all(b.level > 1 for b in headings):
        headings[0].level = 1


def _fractions(prov, size: tuple[float, float] | None) -> tuple[float, float, float, float]:
    if prov is None or not size or not size[0] or not size[1]:
        return (0.0, 0.0, 0.0, 0.0)
    width, height = size
    box = prov.bbox.to_top_left_origin(page_height=height)
    clamp = lambda v: max(0.0, min(1.0, float(v)))  # noqa: E731
    return (clamp(box.l / width), clamp(box.t / height), clamp(box.r / width), clamp(box.b / height))


def _table_markdown(rows: list[list[str]]) -> str:
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    esc = lambda cell: cell.replace("|", "\\|")  # noqa: E731
    lines = ["| " + " | ".join(esc(c) for c in rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _cell(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", "".join(ch for ch in text if ch.isprintable() or ch.isspace())).strip()[:200]


def _tidy_block(text: str) -> str:
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\t").strip()
