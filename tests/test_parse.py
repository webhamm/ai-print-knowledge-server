"""PDF → structured Markdown, blocks, tables. Uses the real Docling models."""
import csv
import json

import pytest

import pdfs
from ai_print_knowledge_server import parse
from ai_print_knowledge_server.config import Settings


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("parse")


@pytest.fixture(scope="module")
def testpage(work):
    out = work / "testpage-out"
    out.mkdir()
    doc = parse.parse_pdf(pdfs.testpage(work / "testpage.pdf"), out,
                          job_name="Untitled", force_ocr=False, s=Settings())
    return doc, out


def test_testpage_markdown(testpage):
    doc, _ = testpage
    assert "APKS SERVER TEST PAGE 7391" in doc.markdown
    row = next(line for line in doc.markdown.splitlines() if "Item" in line and "|" in line)
    assert [c.strip() for c in row.strip("|").split("|")] == ["Item", "Qty", "Price"]
    assert doc.engine == "docling"


def test_testpage_blocks_and_pages(testpage):
    doc, _ = testpage
    kinds = [b.kind for b in doc.blocks]
    assert kinds == ["heading", "text", "figure", "heading", "table"]
    assert [b.level for b in doc.blocks if b.kind == "heading"] == [1, 2]
    assert all(b.page_no == 1 for b in doc.blocks)
    assert doc.markdown.startswith("# Apks Server Check")
    assert doc.title == "Apks Server Check"
    (page,) = doc.pages
    assert page.page_no == 1 and page.text_chars > 100 and page.ocr_used is False
    assert 0.005 < page.ink < 0.5 and 0.1 < page.picture_coverage < 0.25


def test_testpage_figure(testpage):
    doc, out = testpage
    (figure,) = doc.figures
    assert (figure.seq, figure.page_no, figure.path) == (1, 1, out / "figures" / "f0001.png")
    assert (figure.width, figure.height, figure.text) == (640, 400, "Rainfall by month")
    block = next(b for b in doc.blocks if b.kind == "figure")
    assert (block.ref_seq, block.text) == (1, "Rainfall by month")
    assert "<!-- figure 1 -->" in doc.markdown and "Rainfall" not in doc.markdown
    assert sorted(p.name for p in (out / "figures").iterdir()) == ["f0001.png"]


def test_table_csv_written(testpage):
    doc, out = testpage
    (table,) = doc.tables
    assert table.seq == 1 and table.page_no == 1 and table.csv_path == out / "tables" / "t0001.csv"
    with open(table.csv_path, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["Item", "Qty", "Price"]
    assert ["Gasket", "12", "2.25"] in rows
    left, top, right, bottom = table.bbox
    assert 0 <= left < right <= 1 and 0 <= top < bottom <= 1
    table_block = next(b for b in doc.blocks if b.kind == "table")
    assert table_block.ref_seq == 1 and table_block.text == table.markdown


def test_docling_json_written(testpage):
    _, out = testpage
    saved = json.loads((out / "docling.json").read_text())
    assert saved["windows"][0]["pages"] == [1, 1]
    assert "texts" in saved["windows"][0]["document"]


def test_windows_file_starts_with_the_format_tag(testpage):
    # The stored windows file is tagged with the format version; the tag is
    # part of the on-disk contract and must survive the rename.
    _, out = testpage
    first = (out / "docling.json").read_text()
    assert first.startswith('{"schema": "printinbox/docling-windows/1"')


def test_title_from_heading():
    assert parse.derive_title("Microsoft Word - report.docx", "# Q3 Report\n\nBody") == "Q3 Report"
    assert parse.derive_title("x", "intro line\n\n## Later heading\n") == "Later heading"


def test_title_from_job_name():
    assert parse.derive_title("Microsoft Word - report.docx", "plain") == "report"
    assert parse.derive_title("Document", "plain") == "Document"
    assert parse.derive_title("Trip plan - draft", "plain") == "Trip plan - draft"
    assert parse.derive_title("holiday.final.pdf", "") == "holiday.final"
    assert parse.derive_title("", "") == "Untitled"
    assert parse.derive_title("  \n ", "#hashtag only") == "Untitled"


def test_encrypted_pdf_raises(work):
    source = pdfs.testpage(work / "plain.pdf")
    locked = pdfs.encrypted(work / "locked.pdf", source)
    out = work / "locked-out"
    out.mkdir()
    with pytest.raises(parse.ParseError) as err:
        parse.parse_pdf(locked, out, job_name="x", force_ocr=False, s=Settings())
    assert "encrypted" in str(err.value)


def test_garbage_file_raises(work):
    junk = work / "junk.pdf"
    junk.write_bytes(b"this is not a pdf at all\n" * 40)
    out = work / "junk-out"
    out.mkdir()
    with pytest.raises(parse.ParseError) as err:
        parse.parse_pdf(junk, out, job_name="x", force_ocr=False, s=Settings())
    assert "unreadable" in str(err.value)


def test_docling_failure_falls_back(work, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("layout model exploded")

    monkeypatch.setattr(parse, "_convert_window", boom)
    out = work / "fallback-out"
    out.mkdir()
    doc = parse.parse_pdf(pdfs.testpage(work / "fb.pdf"), out, job_name="Microsoft Word - orders.docx",
                          force_ocr=False, s=Settings())
    assert doc.engine == "pdfium-fallback"
    assert "APKS SERVER TEST PAGE 7391" in doc.markdown
    assert [b.kind for b in doc.blocks] == ["text"] and doc.blocks[0].page_no == 1
    assert doc.pages[0].text_chars > 100
    assert doc.title == "orders"
    assert doc.tables == [] and doc.figures == []


def test_docling_overrun_falls_back(work, monkeypatch):
    # The time allowance is 120 s plus 30 s per page; past it, plain text is used.
    monkeypatch.setattr(parse, "_time_allowance", lambda pages: -1.0)
    out = work / "slow-out"
    out.mkdir()
    doc = parse.parse_pdf(pdfs.many_pages(work / "slow.pdf", 25), out, job_name="x",
                          force_ocr=False, s=Settings())
    assert doc.engine == "pdfium-fallback" and len(doc.pages) == 25
    assert "LONGDOC0025" in doc.markdown


def test_progress_called_per_window(work):
    calls = []
    out = work / "long-out"
    out.mkdir()
    doc = parse.parse_pdf(pdfs.many_pages(work / "long.pdf", 45), out, job_name="x", force_ocr=False,
                          s=Settings(), progress=lambda done, total: calls.append((done, total)))
    assert calls == [(20, 45), (40, 45), (45, 45)]
    assert doc.engine == "docling" and len(doc.pages) == 45
    # Page numbers stay absolute across windows.
    by_marker = {b.text.split("Marker ")[1][:11]: b.page_no for b in doc.blocks if "Marker LONGDOC" in b.text}
    assert by_marker["LONGDOC0001"] == 1 and by_marker["LONGDOC0021"] == 21 and by_marker["LONGDOC0045"] == 45
    assert json.loads((out / "docling.json").read_text())["windows"][2]["pages"] == [41, 45]
