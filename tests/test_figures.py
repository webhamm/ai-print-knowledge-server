"""Which pictures become figures, and where they land in the reading order.

These tests hand the figure step the blocks a layout pass would have produced,
so each case is exact and needs no model.
"""
import img2pdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

import pdfs
from ai_print_knowledge_server import parse
from ai_print_knowledge_server.chunk import chunk_blocks
from ai_print_knowledge_server.parse import Block

# Where the chart sits on the generated test page, as fractions of the page.
CHART = (0.102, 0.198, 0.658, 0.466)


def figures_for(pdf, out, blocks, boxes):
    written = []
    figures = parse._extract_figures(pdf, out, blocks, boxes, written)
    return figures, written


def page_text_blocks():
    """The test page as a layout pass that saw no picture would report it."""
    blocks = [Block("heading", 1, "Apks Server Check", 1, None), Block("text", 0, "APKS SERVER TEST PAGE 7391.", 1, None),
              Block("heading", 2, "Order summary", 1, None), Block("table", 0, "| Item |", 1, 1)]
    boxes = [(0.10, 0.09, 0.49, 0.13), (0.10, 0.15, 0.86, 0.18), (0.10, 0.485, 0.36, 0.51), (0.10, 0.53, 0.38, 0.65)]
    return blocks, boxes


def test_stored_picture_the_layout_pass_missed_is_added_in_place(tmp_path, testpage_pdf):
    blocks, boxes = page_text_blocks()
    figures, written = figures_for(testpage_pdf, tmp_path, blocks, boxes)
    assert [b.kind for b in blocks] == ["heading", "text", "figure", "heading", "table"]
    (figure,) = figures
    assert (figure.seq, figure.width, figure.height, figure.text) == (1, 640, 400, "")
    assert figure.bbox == pytest.approx(CHART, abs=0.005)
    assert blocks[2].ref_seq == 1 and (tmp_path / "figures" / "f0001.png") in written


def test_region_without_a_stored_picture_is_cut_from_the_page(tmp_path):
    pdf = pdfs.headings(tmp_path / "headings.pdf")          # text only: nothing stored to take
    blocks = [Block("text", 0, "This report covers the third quarter.", 1, None), Block("figure", 0, "", 1, None)]
    figures, _ = figures_for(pdf, tmp_path, blocks, [(0.1, 0.05, 0.9, 0.09), (0.1, 0.1, 0.6, 0.3)])
    (figure,) = figures
    assert (figure.width, figure.height) == (850, 440)       # the region at 200 dpi
    with Image.open(figure.path) as image:
        assert image.format == "PNG" and image.size == (850, 440) and image.mode == "RGB"
        assert image.convert("L").getextrema()[0] < 100, "the cut-out shows the printed text"
    assert blocks[1].ref_seq == 1 and blocks[0].text.startswith("This report"), "nothing is taken out of the text"


def test_two_regions_in_one_stored_picture_make_one_figure(tmp_path, testpage_pdf):
    blocks = [Block("figure", 0, "", 1, None), Block("figure", 0, "", 1, None)]
    figures, _ = figures_for(testpage_pdf, tmp_path, blocks, [(0.12, 0.22, 0.60, 0.45), (0.15, 0.25, 0.50, 0.40)])
    assert len(figures) == 1 and (figures[0].width, figures[0].height) == (640, 400)
    assert [b.ref_seq for b in blocks] == [1]


def test_words_read_off_a_picture_move_into_it(tmp_path, testpage_pdf):
    blocks = [Block("text", 0, "APKS SERVER TEST PAGE 7391.", 1, None), Block("heading", 2, "Rainfall by month", 1, None),
              Block("figure", 0, "", 1, None), Block("text", 0, "Jan", 1, None)]
    boxes = [(0.10, 0.15, 0.86, 0.18), (0.12, 0.21, 0.29, 0.22), (0.14, 0.26, 0.64, 0.46), (0.21, 0.43, 0.24, 0.45)]
    (figure,), _ = figures_for(testpage_pdf, tmp_path, blocks, boxes)
    assert [(b.kind, b.text) for b in blocks] == [("text", "APKS SERVER TEST PAGE 7391."),
                                                  ("figure", "Rainfall by month Jan")]
    assert figure.text == "Rainfall by month Jan"


def test_words_printed_over_a_picture_stay_in_the_text(tmp_path):
    html = ('<html><body style="margin:0"><div style="position:relative">'
            f'<img src="{pdfs.data_uri(pdfs.chart_png())}" style="display:block;width:12cm">'
            '<p style="position:absolute;top:1cm;left:1cm;font-size:18pt">Quarterly notes for all staff</p>'
            "</div></body></html>")
    pdf = pdfs.html_to_pdf(html, tmp_path / "overlay.pdf")
    doc = pdfium.PdfDocument(str(pdf))
    try:
        ((spot, _obj),) = parse._embedded_pictures(doc[0])
    finally:
        doc.close()
    inside = (spot[0] + 0.02, spot[1] + 0.02, spot[0] + 0.2, spot[1] + 0.05)
    blocks = [Block("figure", 0, "", 1, None), Block("heading", 2, "Quarterly notes for all staff", 1, None)]
    (figure,), _ = figures_for(pdf, tmp_path, blocks, [spot, inside])
    assert [b.kind for b in blocks] == ["figure", "heading"] and figure.text == ""


@pytest.fixture
def scan_pdf(tmp_path, testpage_pdf):
    """The test page as a scanner would deliver it: one picture covering the whole page."""
    doc = pdfium.PdfDocument(str(testpage_pdf))
    try:
        doc[0].render(scale=150 / 72).to_pil().convert("RGB").save(tmp_path / "scan.png", dpi=(150, 150))
    finally:
        doc.close()
    path = tmp_path / "scan.pdf"
    path.write_bytes(img2pdf.convert(str(tmp_path / "scan.png")))
    return path


def test_a_scanned_page_is_not_its_own_figure(tmp_path, scan_pdf):
    blocks = [Block("text", 0, "APKS SERVER TEST PAGE 7391.", 1, None)]
    figures, written = figures_for(scan_pdf, tmp_path, blocks, [(0.10, 0.15, 0.86, 0.18)])
    assert figures == [] and written == [] and [b.kind for b in blocks] == ["text"]


def test_picture_region_on_a_scan_is_cut_out_and_keeps_the_text(tmp_path, scan_pdf):
    blocks = [Block("text", 0, "APKS SERVER TEST PAGE 7391.", 1, None), Block("figure", 0, "", 1, None),
              Block("text", 0, "Rainfall by month", 1, None)]
    boxes = [(0.10, 0.15, 0.86, 0.18), CHART, (0.12, 0.21, 0.29, 0.22)]
    (figure,), _ = figures_for(scan_pdf, tmp_path, blocks, boxes)
    assert (figure.width, figure.height) == pytest.approx((945, 590), abs=3)
    assert [b.kind for b in blocks] == ["text", "figure", "text"], "recognised text on a scan is the document's text"
    with Image.open(figure.path) as image:
        r, g, b = image.convert("RGB").getpixel((image.width // 5, int(image.height * 0.75)))
        assert b > 150 and r < 90, "the first blue bar of the chart"


def test_speck_sized_region_is_dropped(tmp_path):
    pdf = pdfs.headings(tmp_path / "headings.pdf")
    blocks = [Block("text", 0, "Words.", 1, None), Block("figure", 0, "", 1, None)]
    figures, written = figures_for(pdf, tmp_path, blocks, [(0.1, 0.05, 0.9, 0.09), (0.10, 0.10, 0.11, 0.11)])
    assert figures == [] and written == [] and [b.kind for b in blocks] == ["text"]


def test_figures_are_numbered_in_reading_order_across_pages(tmp_path):
    pdf = pdfs.logos(tmp_path / "logos.pdf", count=2)
    blocks = [Block("text", 0, "Notice 1", 1, None), Block("text", 0, "Notice 2", 2, None)]
    figures, _ = figures_for(pdf, tmp_path, blocks, [(0.1, 0.19, 0.3, 0.22), (0.1, 0.19, 0.3, 0.22)])
    assert [(b.kind, b.page_no, b.ref_seq) for b in blocks] == [
        ("figure", 1, 1), ("text", 1, None), ("figure", 2, 2), ("text", 2, None)]
    assert [f.page_no for f in figures] == [1, 2]
    assert figures[0].path.read_bytes() == figures[1].path.read_bytes(), "the same stored picture gives the same file"


def test_failed_parse_leaves_no_figures_behind(tmp_path, testpage_pdf, monkeypatch):
    from ai_print_knowledge_server.config import Settings

    real = parse._extract_figures

    def then_fail(*args):
        real(*args)
        raise RuntimeError("after the pictures were saved")

    monkeypatch.setattr(parse, "_extract_figures", then_fail)
    doc = parse.parse_pdf(testpage_pdf, tmp_path, job_name="Untitled", force_ocr=False, s=Settings())
    assert doc.engine == "pdfium-fallback" and doc.figures == []
    assert not list((tmp_path / "figures").glob("*")) and not (tmp_path / "docling.json").exists()


def test_chunk_carries_the_picture_and_the_words_in_it():
    blocks = [Block("heading", 1, "Weather", 1, None), Block("text", 0, "It rained a lot this spring.", 1, None),
              Block("figure", 0, "Rainfall by month", 1, 1), Block("figure", 0, "", 1, None),
              Block("heading", 2, "Outlook", 1, None), Block("text", 0, "Drier.", 1, None)]
    first, second = chunk_blocks(blocks)
    assert first.content == "It rained a lot this spring.\n\nRainfall by month" and first.linked == [("figure", 1)]
    assert second.content == "Drier." and second.linked == []
