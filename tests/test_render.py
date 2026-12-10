"""Every page becomes a picture for the portal, plus a small one for lists."""
import hashlib

import pikepdf
import pytest
from PIL import Image

import pdfs
from ai_print_knowledge_server import render


def test_pages_and_thumbs(tmp_path, testpage_pdf):
    records = render.render_pages(testpage_pdf, tmp_path)
    assert [(r.kind, r.page_no, r.seq, r.path, r.mime) for r in records] == [
        ("page", 1, 1, "pages/p0001.webp", "image/webp"),
        ("thumb", 1, 1, "thumbs/p0001.webp", "image/webp"),
    ]
    page_record, thumb_record = records
    with Image.open(tmp_path / "pages" / "p0001.webp") as page:
        assert page.format == "WEBP" and page.size == (1275, 1650)      # Letter at 150 dpi
        assert (page_record.width, page_record.height) == page.size
        gray = page.convert("L")
        assert gray.getextrema()[0] < 60 and gray.resize((1, 1)).getpixel((0, 0)) > 200   # dark text on white
    with Image.open(tmp_path / "thumbs" / "p0001.webp") as thumb:
        assert thumb.format == "WEBP" and thumb.size == (320, 414)
        assert (thumb_record.width, thumb_record.height) == thumb.size
    for record in records:
        assert record.sha256 == hashlib.sha256((tmp_path / record.path).read_bytes()).hexdigest()
        assert record.bbox is None and record.caption_status == "none"
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == ["p0001.webp", "p0001.webp"]


def test_every_page_in_order(tmp_path):
    pdf = pdfs.many_pages(tmp_path / "three.pdf", 3)
    out = tmp_path / "job"
    out.mkdir()
    seen = []
    records = render.render_pages(pdf, out, progress=lambda done, total: seen.append((done, total)))
    assert [(r.kind, r.page_no) for r in records] == [("page", 1), ("thumb", 1), ("page", 2), ("thumb", 2),
                                                      ("page", 3), ("thumb", 3)]
    assert sorted(p.name for p in (out / "pages").iterdir()) == ["p0001.webp", "p0002.webp", "p0003.webp"]
    assert len({r.sha256 for r in records if r.kind == "page"}) == 3
    assert seen == [(1, 3), (2, 3), (3, 3)]


def test_dpi_sets_the_size(tmp_path, testpage_pdf):
    (page, _thumb) = render.render_pages(testpage_pdf, tmp_path, dpi=72)
    assert (page.width, page.height) == (612, 792)


def test_poster_sized_page_is_capped(tmp_path):
    # A 100 x 50 inch sheet would be 15000 px wide at 150 dpi.
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(7200, 3600))
    pdf.save(tmp_path / "poster.pdf")
    (page, thumb) = render.render_pages(tmp_path / "poster.pdf", tmp_path)
    assert (page.width, page.height) == (render.MAX_SIDE, render.MAX_SIDE // 2)
    assert (thumb.width, thumb.height) == (320, 160)


def test_tall_narrow_page_keeps_a_usable_thumb(tmp_path):
    # A till receipt: 3 inches wide, 40 inches long.
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(216, 2880))
    pdf.save(tmp_path / "receipt.pdf")
    (page, thumb) = render.render_pages(tmp_path / "receipt.pdf", tmp_path)
    assert page.height == render.MAX_SIDE and page.width == pytest.approx(render.MAX_SIDE * 216 / 2880, abs=1)
    assert thumb.width <= 320 and thumb.height <= render.MAX_SIDE


def test_rerender_replaces_files_without_leftovers(tmp_path, testpage_pdf):
    render.render_pages(testpage_pdf, tmp_path)
    first = (tmp_path / "pages" / "p0001.webp").read_bytes()
    render.render_pages(testpage_pdf, tmp_path)
    assert (tmp_path / "pages" / "p0001.webp").read_bytes() == first
    assert [p.name for p in (tmp_path / "pages").iterdir()] == ["p0001.webp"]
