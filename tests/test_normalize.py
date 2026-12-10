"""Whatever the client sent becomes document.pdf, or fails without leaving half a file."""
import io
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

import rasters
from ai_print_knowledge_server import normalize, raster

FIX = Path(__file__).parent / "fixtures" / "raster"


def page_sizes(pdf: Path) -> list[tuple[float, float]]:
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return [doc[i].get_size() for i in range(len(doc))]
    finally:
        doc.close()


def darkness(pdf: Path, index: int = 0) -> float:
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return float((doc[index].render(scale=0.5, grayscale=True).to_numpy() < 128).mean())
    finally:
        doc.close()


def jpeg_bytes(width: int, height: int, **save) -> bytes:
    image = Image.new("RGB", (width, height), (200, 120, 40))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", **save)
    return buffer.getvalue()


def test_sniff_beats_declared_type(tmp_path, testpage_pdf):
    out = tmp_path / "document.pdf"
    result = normalize.normalize(testpage_pdf, "application/octet-stream", out)
    assert (result.page_count, result.raster_origin) == (1, False)
    assert out.read_bytes() == testpage_pdf.read_bytes()


def test_raster_labelled_as_pdf_is_still_decoded(tmp_path):
    out = tmp_path / "document.pdf"
    result = normalize.normalize(FIX / "testpage-letter-300-srgb.pwg", "application/pdf", out)
    assert (result.page_count, result.raster_origin) == (1, True)
    assert out.read_bytes().startswith(b"%PDF-")


@pytest.mark.parametrize("fixture", sorted(FIX.glob("testpage-letter-300-*")), ids=lambda p: p.name)
def test_raster_page_keeps_its_paper_size(tmp_path, fixture):
    out = tmp_path / "document.pdf"
    result = normalize.normalize(fixture, "application/octet-stream", out)
    assert (result.page_count, result.raster_origin) == (1, True)
    ((width, height),) = page_sizes(out)
    assert width == pytest.approx(612, rel=0.01) and height == pytest.approx(792, rel=0.01)
    assert 0.005 < darkness(out) < 0.2, "the page should show the printed text on white"


def test_600dpi_a4_page_size(tmp_path):
    out = tmp_path / "document.pdf"
    normalize.normalize(FIX / "testpage-a4-600-gray.pwg", "image/pwg-raster", out)
    ((width, height),) = page_sizes(out)
    assert width == pytest.approx(595, rel=0.01) and height == pytest.approx(842, rel=0.01)


def test_every_raster_page_is_kept_in_order(tmp_path):
    def page(width, height, dpi, shade):
        array = np.full((height, width), shade, dtype=np.uint8)
        return rasters.pwg_page(width, height, dpi, 8, rasters.CSPACE_SGRAY,
                                rasters.lines_from_rows([r.tobytes() for r in array]))

    source = tmp_path / "three.pwg"
    source.write_bytes(rasters.pwg_file(page(300, 400, 100, 255), page(400, 300, 100, 0), page(300, 400, 100, 255)))
    out = tmp_path / "document.pdf"
    result = normalize.normalize(source, "image/pwg-raster", out)
    assert result.page_count == 3
    assert [(round(w), round(h)) for w, h in page_sizes(out)] == [(216, 288), (288, 216), (216, 288)]
    assert darkness(out, 0) < 0.01 and darkness(out, 1) > 0.99 and darkness(out, 2) < 0.01


@pytest.mark.parametrize("fixture", ["testpage-letter-300-srgb.pwg", "testpage-letter-300-gray.urf"])
def test_truncated_file_raises_and_leaves_no_pdf(tmp_path, fixture):
    data = (FIX / fixture).read_bytes()
    source = tmp_path / "in" / fixture
    source.parent.mkdir()
    source.write_bytes(data[: int(len(data) * 0.6)])
    out_dir = tmp_path / "job"
    out_dir.mkdir()
    with pytest.raises(raster.RasterError):
        normalize.normalize(source, "image/pwg-raster", out_dir / "document.pdf")
    assert list(out_dir.iterdir()) == [], "no document.pdf and no temporary files"


def test_failure_keeps_an_earlier_document(tmp_path):
    out = tmp_path / "document.pdf"
    out.write_bytes(b"%PDF-earlier")
    bad = tmp_path / "bad.pwg"
    bad.write_bytes((FIX / "testpage-letter-300-srgb.pwg").read_bytes()[:5000])
    with pytest.raises(raster.RasterError):
        normalize.normalize(bad, "image/pwg-raster", out)
    assert out.read_bytes() == b"%PDF-earlier"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_jpeg_becomes_one_page_pdf(tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_bytes(jpeg_bytes(1600, 1200))
    out = tmp_path / "document.pdf"
    result = normalize.normalize(source, "image/jpeg", out)
    assert (result.page_count, result.raster_origin) == (1, True)
    ((width, height),) = page_sizes(out)
    assert width / height == pytest.approx(1600 / 1200, rel=0.01)
    assert out.stat().st_size < source.stat().st_size + 4096, "the JPEG is embedded as it is, not re-encoded"


@pytest.mark.parametrize("width, height, save", [
    (4032, 3024, {}),                      # phone photo, no resolution recorded
    (3024, 4032, {"dpi": (72, 72)}),       # portrait, screen resolution
    (600, 400, {"dpi": (300, 300)}),       # small picture
])
def test_jpeg_page_fits_letter_paper(tmp_path, width, height, save):
    source = tmp_path / "photo.jpg"
    source.write_bytes(jpeg_bytes(width, height, **save))
    out = tmp_path / "document.pdf"
    normalize.normalize(source, "image/jpeg", out)
    ((w, h),) = page_sizes(out)
    assert max(w, h) <= 792.5 and min(w, h) <= 612.5
    assert max(w, h) == pytest.approx(792, abs=1) or min(w, h) == pytest.approx(612, abs=1)
    assert w / h == pytest.approx(width / height, rel=0.01)


def test_sideways_jpeg_is_turned_upright_and_fills_its_page(tmp_path):
    # Phones often store a portrait photo as landscape pixels plus a "turn me" note.
    image = Image.new("RGB", (400, 200), (255, 255, 255))
    image.paste((0, 0, 0), (0, 0, 100, 200))            # black band at the stored left edge
    exif = Image.Exif()
    exif[0x0112] = 6                                      # show turned 90 degrees clockwise
    source = tmp_path / "photo.jpg"
    image.save(source, "JPEG", exif=exif)
    out = tmp_path / "document.pdf"
    normalize.normalize(source, "image/jpeg", out)

    ((width, height),) = page_sizes(out)
    assert height == pytest.approx(792, abs=1) and width == pytest.approx(396, abs=1)
    doc = pdfium.PdfDocument(str(out))
    try:
        shown = doc[0].render(scale=0.25, grayscale=True).to_numpy()
    finally:
        doc.close()
    rows = shown.shape[0]
    assert (shown[: rows // 5] < 128).mean() > 0.9, "the band belongs at the top once the photo is upright"
    assert (shown[rows // 2:] > 200).mean() > 0.9
    assert (shown[rows // 2:, :3] > 200).all() and (shown[: rows // 5, :3] < 128).all(), "no white side margins"


def test_mirrored_jpeg_still_becomes_a_page(tmp_path):
    # A "mirrored and turned" note is rare; the picture must still come through.
    image = Image.new("RGB", (400, 200), (200, 120, 40))
    exif = Image.Exif()
    exif[0x0112] = 5
    source = tmp_path / "photo.jpg"
    image.save(source, "JPEG", exif=exif)
    out = tmp_path / "document.pdf"
    assert normalize.normalize(source, "image/jpeg", out).page_count == 1
    ((width, height),) = page_sizes(out)
    assert max(width, height) == pytest.approx(792, abs=1) and min(width, height) == pytest.approx(396, abs=1)


def test_broken_jpeg_fails_plainly_and_leaves_nothing(tmp_path):
    source = tmp_path / "in.jpg"
    source.write_bytes(b"\xff\xd8\xff\xe0" + b"not really a picture" * 20)
    out_dir = tmp_path / "job"
    out_dir.mkdir()
    with pytest.raises(raster.RasterError, match="picture"):
        normalize.normalize(source, "image/jpeg", out_dir / "document.pdf")
    assert list(out_dir.iterdir()) == []


def test_unknown_bytes_are_refused(tmp_path):
    source = tmp_path / "x.bin"
    source.write_bytes(b"PK\x03\x04 a zip file")
    with pytest.raises(normalize.UnsupportedFormat):
        normalize.normalize(source, "application/octet-stream", tmp_path / "document.pdf")
    assert not (tmp_path / "document.pdf").exists()


def test_sniff_still_reports_content_types(tmp_path, testpage_pdf):
    # inbox.submit relies on this.
    assert normalize.sniff(testpage_pdf) == "application/pdf"
    assert normalize.sniff(FIX / "testpage-letter-300-srgb.pwg") == "image/pwg-raster"
    assert normalize.sniff(FIX / "testpage-letter-300-gray.urf") == "image/urf"
    other = tmp_path / "x"
    other.write_bytes(b"plain")
    assert normalize.sniff(other) is None
