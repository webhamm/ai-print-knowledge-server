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
from PIL import Image

from .config import Settings

log = logging.getLogger(__name__)

WINDOW_PAGES = 20
MIN_TEXT_CHARS = 40          # under this a page counts as having no usable text
BLANK_INK = 0.005            # under this share of dark pixels a page is blank
_INK_LEVEL = 200             # a pixel darker than this (0 black, 255 white) counts as ink
_NOISE_CHARS = 3             # fewer letters and digits than this on a blank picture page is scanner noise
_WINDOW_TIMEOUT = 120 + 30 * WINDOW_PAGES


class ParseError(Exception):
    """The document cannot be parsed at all. The message is shown to the user."""


@dataclass
class Block:
    kind: Literal["heading", "text", "table", "figure"]
    level: int               # heading depth, 1 = document title; 0 for other kinds
    text: str
    page_no: int
    ref_seq: int | None      # table or figure number this block stands for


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
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n").strip()
                finally:
                    textpage.close()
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
    langs = tuple(x for x in re.split(r"[+,\s]+", s.ocr_langs) if x) or ("eng",)
    sizes = {p.page_no: (p.width, p.height) for p in scan}
    blocks: list[Block] = []
    tables: list[Table] = []
    coverage: dict[int, float] = {}
    written: list[Path] = []
    tmp_json = out_dir / ".docling.json.tmp"
    started = time.monotonic()
    # A page is read with full-page text recognition when the whole job is
    # pictures, or when it has almost no text layer and is not blank.
    needs_ocr = [force_ocr or (p.layer_chars < MIN_TEXT_CHARS and p.ink > BLANK_INK) for p in scan]
    try:
        with open(tmp_json, "w") as fh:
            fh.write('{"schema": "printinbox/docling-windows/1", "windows": [')
            for n, (first, last, ocr) in enumerate(_windows(needs_ocr)):
                if time.monotonic() - started > _time_allowance(total):
                    raise _Overrun(f"parsing passed its time allowance of {_time_allowance(total):.0f} s")
                window = _convert_window(pdf, first, last, langs=langs, force_ocr=ocr)
                _collect(window, sizes, out_dir, blocks, tables, coverage, written)
                fh.write("," if n else "")
                json.dump({"pages": [first, last], "document": window.export_to_dict()}, fh)
                del window
                if progress:
                    progress(last, total)
            fh.write("]}")
        os.replace(tmp_json, out_dir / "docling.json")
    except BaseException:
        for path in [tmp_json, *written]:
            path.unlink(missing_ok=True)
        raise

    blocks = _drop_noise(blocks, scan)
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
    return ParsedDoc(markdown, blocks, pages, [], tables, "docling", derive_title(job_name, markdown),
                     layer_chars={p.page_no: p.layer_chars for p in scan})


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


def _drop_noise(blocks: list[Block], scan: list[_PageScan]) -> list[Block]:
    """A blank picture page yields nothing: a few stray marks that recognition
    turned into characters are dropped. Text from a text layer is never dropped,
    and neither is a short real note."""
    blank = {p.page_no for p in scan if p.layer_chars == 0 and p.ink <= BLANK_INK}
    noisy = set()
    for page_no in blank:
        found = sum(ch.isalnum() for b in blocks if b.page_no == page_no for ch in b.text)
        if found < _NOISE_CHARS:
            noisy.add(page_no)
    return [b for b in blocks if b.page_no not in noisy]


def _collect(window, sizes: dict[int, tuple[float, float]], out_dir: Path, blocks: list[Block],
             tables: list[Table], coverage: dict[int, float], written: list[Path]) -> None:
    """Append one Docling window's items to the running lists, in reading order."""
    last_page = min(window.pages) if window.pages else 1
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
            blocks.append(Block("table", 0, markdown, page_no, seq))
        elif label in ("picture", "chart"):
            left, top, right, bottom = _fractions(prov, sizes.get(page_no))
            coverage[page_no] = coverage.get(page_no, 0.0) + max(0.0, right - left) * max(0.0, bottom - top)
        else:
            text = _tidy_block(getattr(item, "text", "") or "")
            if not text:
                continue
            if label == "title":
                blocks.append(Block("heading", 1, _tidy(text), page_no, None))
            elif label == "section_header":
                blocks.append(Block("heading", int(getattr(item, "level", 1) or 1) + 1, _tidy(text), page_no, None))
            elif label == "list_item":
                blocks.append(Block("text", 0, "- " + text, page_no, None))
            elif label == "code":
                blocks.append(Block("text", 0, "```\n" + text + "\n```", page_no, None))
            else:
                blocks.append(Block("text", 0, text, page_no, None))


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
