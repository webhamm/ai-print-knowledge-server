"""When text recognition runs: every page of a raster job, and any PDF page
that is a picture of text. Blank pages produce nothing."""
import io
from pathlib import Path

import img2pdf
import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

import rasters
from ai_print_knowledge_server import index, inbox, layout, parse

FIX = Path(__file__).parent / "fixtures" / "raster"


def page_png(pdf: Path, dpi: int = 200) -> bytes:
    doc = pdfium.PdfDocument(str(pdf))
    try:
        image = doc[0].render(scale=dpi / 72).to_pil().convert("L")
    finally:
        doc.close()
    buffer = io.BytesIO()
    image.save(buffer, "PNG", dpi=(dpi, dpi))
    return buffer.getvalue()


def white_png(dpi: int = 200) -> bytes:
    buffer = io.BytesIO()
    Image.new("L", (1700, 2200), 255).save(buffer, "PNG", dpi=(dpi, dpi))
    return buffer.getvalue()


@pytest.fixture(scope="module")
def image_only_pdf(tmp_path_factory, testpage_pdf):
    """Two pages with no text layer: a picture of the test page, then a white page."""
    path = tmp_path_factory.mktemp("scan") / "scan.pdf"
    path.write_bytes(img2pdf.convert([page_png(testpage_pdf), white_png()]))
    return path


def job_row(conn, job_id):
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def chunk_count(conn, job_id) -> int:
    return conn.execute("SELECT count(*) FROM chunks WHERE job_id = ?", (job_id,)).fetchone()[0]


def test_ink_coverage():
    assert parse.ink_coverage(Image.new("L", (100, 100), 255)) == 0.0
    half = Image.new("RGB", (100, 100), (255, 255, 255))
    half.paste((0, 0, 0), (0, 0, 50, 100))
    assert parse.ink_coverage(half) == pytest.approx(0.5)
    bilevel = Image.new("1", (100, 100), 1)
    bilevel.paste(0, (0, 0, 100, 10))
    assert parse.ink_coverage(bilevel) == pytest.approx(0.1)
    assert parse.ink_coverage(Image.new("L", (100, 100), 235)) == 0.0, "off-white paper is not ink"


def test_text_pdf_not_ocrd(s, tmp_path, testpage_pdf):
    doc = parse.parse_pdf(testpage_pdf, tmp_path, job_name="Untitled", force_ocr=False, s=s)
    assert doc.engine == "docling"
    assert [p.ocr_used for p in doc.pages] == [False]
    assert "APKS SERVER TEST PAGE 7391" in doc.markdown


def test_image_only_pdf_page_is_ocrd(s, tmp_path, image_only_pdf):
    doc = parse.parse_pdf(image_only_pdf, tmp_path, job_name="Scan", force_ocr=False, s=s)
    assert doc.engine == "docling"
    assert doc.layer_chars[1] == 0, "the page has no text layer; anything found came from recognition"
    assert "7391" in doc.markdown
    assert doc.pages[0].ocr_used is True
    assert doc.pages[0].text_chars > 100


def test_blank_page_has_no_blocks(s, tmp_path, image_only_pdf):
    doc = parse.parse_pdf(image_only_pdf, tmp_path, job_name="Scan", force_ocr=True, s=s)
    assert len(doc.pages) == 2
    blank = doc.pages[1]
    assert blank.ink < parse.BLANK_INK and blank.text_chars == 0
    assert blank.ocr_used is False, "nothing was recognised on a blank page, so it is not counted as OCR"
    assert [b for b in doc.blocks if b.page_no == 2] == []
    assert doc.pages[0].ocr_used is True


def test_windows_pwg_is_searchable(s, conn, run_worker):
    """Review Focus 1. Windows prints through the Microsoft IPP class driver as
    PWG raster: no text layer at all. The fixture is libcups output of the same
    format (sRGB, 8 bits, 300 dpi) until a capture from a Windows PC replaces it."""
    job_id = inbox.submit(s, FIX / "testpage-letter-300-srgb.pwg", job_name="Microsoft Word - orders.docx",
                          user_name="sam")
    run_worker()
    row = job_row(conn, job_id)
    assert (row["status"], row["error"]) == ("ready", None)
    assert row["ocr_used"] == 1 and row["page_count"] == 1
    assert row["source_format"] == "image/pwg-raster"
    hits = index.search(conn, s, "7391").hits
    assert [h.job_id for h in hits][:1] == [job_id]
    job_dir = layout.job_dir(s, job_id)
    assert (job_dir / "original.pwg").is_file() and (job_dir / "document.pdf").read_bytes().startswith(b"%PDF-")
    assert "Gasket" in (job_dir / "document.md").read_text()


def test_urf_job_is_searchable(s, conn, run_worker):
    job_id = inbox.submit(s, FIX / "testpage-letter-300-gray.urf", job_name="Document", user_name="kim")
    run_worker()
    row = job_row(conn, job_id)
    assert (row["status"], row["ocr_used"], row["source_format"]) == ("ready", 1, "image/urf")
    assert [h.job_id for h in index.search(conn, s, "7391").hits] == [job_id]


def test_blank_raster_job_is_ready_with_no_chunks(s, conn, run_worker, tmp_path):
    source = tmp_path / "blank.pwg"
    source.write_bytes(rasters.pwg_from_array(np.full((1100, 850), 255, dtype=np.uint8), dpi=100))
    job_id = inbox.submit(s, source, job_name="Blank", user_name="kim")
    run_worker()
    row = job_row(conn, job_id)
    assert (row["status"], row["page_count"], row["ocr_used"]) == ("ready", 1, 0)
    assert chunk_count(conn, job_id) == 0


def test_truncated_raster_job_fails_with_a_plain_message(s, conn, run_worker, tmp_path):
    data = (FIX / "testpage-letter-300-srgb.pwg").read_bytes()
    source = tmp_path / "cut.pwg"
    source.write_bytes(data[: len(data) // 2])
    job_id = inbox.submit(s, source, job_name="Cut off", user_name="kim")
    run_worker()
    row = job_row(conn, job_id)
    assert row["status"] == "failed"
    assert "ended early" in row["error"] and "Traceback" not in row["error"]
    job_dir = layout.job_dir(s, job_id)
    assert (job_dir / "original.pwg").read_bytes() == source.read_bytes(), "the original is kept for download"
    assert not (job_dir / "document.pdf").exists()
