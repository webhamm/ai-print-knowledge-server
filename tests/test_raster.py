"""PWG Raster and Apple Raster decoding.

The fixtures in fixtures/raster/ were written by Apple's CUPS filters from
testpage.pdf (see make-fixtures.sh there); they stand in for client captures
until the device matrix adds real ones.
"""
import tracemalloc
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

import rasters
from ai_print_knowledge_server import raster

FIX = Path(__file__).parent / "fixtures" / "raster"
LETTER_300 = sorted(FIX.glob("testpage-letter-300-*"))


def captured(pattern: str) -> list[Path]:
    return sorted(FIX.glob(pattern))


def render_testpage(width: int, height: int) -> np.ndarray:
    doc = pdfium.PdfDocument(str(FIX / "testpage.pdf"))
    try:
        page = doc[0]
        bitmap = page.render(scale=width / page.get_size()[0], grayscale=True)
        image = bitmap.to_pil().convert("L").resize((width, height))
    finally:
        doc.close()
    return np.asarray(image, dtype=np.int16)


def shrink(array: np.ndarray, factor: int = 6) -> np.ndarray:
    """Box average, so a one-pixel shift or dithering does not count as a difference."""
    h, w = (array.shape[0] // factor) * factor, (array.shape[1] // factor) * factor
    return array[:h, :w].reshape(h // factor, factor, w // factor, factor).mean(axis=(1, 3))


def test_fixtures_are_present():
    assert len(captured("*.pwg")) >= 3 and len(captured("*.urf")) >= 2
    assert len(LETTER_300) == 4


@pytest.mark.parametrize("fixture", LETTER_300, ids=lambda p: p.name)
def test_decodes_captured_page(fixture):
    pages = list(raster.iter_pages(fixture))
    assert len(pages) == 1
    page = pages[0]
    assert page.dpi == 300
    assert page.image.size == (page.width, page.height)
    assert page.image.mode == page.mode
    assert abs(page.width - 2550) <= 25 and abs(page.height - 3300) <= 33      # Letter within 1 %

    got = shrink(np.asarray(page.image.convert("L"), dtype=np.int16))
    want = shrink(render_testpage(page.width, page.height))
    assert got.mean() > 200, "the page should be mostly white (wrong polarity?)"
    assert np.abs(got - want).mean() < 12
    inked = want < 235
    assert inked.mean() > 0.01, "the reference render has no ink; the test is broken"
    assert np.abs(got - want)[inked].mean() < 40, "the printed marks are not where the PDF has them"


@pytest.mark.parametrize("fixture, mode", [
    ("testpage-letter-300-srgb.pwg", "RGB"), ("testpage-letter-300-srgb.urf", "RGB"),
    ("testpage-letter-300-gray.urf", "L"), ("testpage-letter-300-mono.pwg", "1"),
])
def test_captured_modes(fixture, mode):
    (page,) = raster.iter_pages(FIX / fixture)
    assert page.mode == mode


def test_600dpi_reduced_to_300():
    (page,) = raster.iter_pages(FIX / "testpage-a4-600-gray.pwg")
    assert (page.dpi, page.width, page.height) == (300, 2479, 3508)
    assert page.image.size == (2479, 3508) and page.mode == "L"
    pixels = np.asarray(page.image)
    assert pixels.mean() > 200 and (pixels < 100).mean() > 0.005      # white paper, black text


def test_max_dpi_can_keep_full_resolution():
    (page,) = raster.iter_pages(FIX / "testpage-a4-600-gray.pwg", max_dpi=600)
    assert (page.dpi, page.width, page.height) == (600, 4958, 7016)


def test_reduction_averages_whole_blocks(tmp_path):
    array = np.zeros((40, 60), dtype=np.uint8)
    array[:, 30:] = 200
    array[0:2, 0:2] = [[0, 100], [100, 200]]
    path = tmp_path / "p.pwg"
    path.write_bytes(rasters.pwg_from_array(array, dpi=600))
    (page,) = raster.iter_pages(path)
    out = np.asarray(page.image)
    assert out.shape == (20, 30) and page.dpi == 300
    assert out[0, 0] == 100 and out[5, 20] == 200 and out[5, 5] == 0


@pytest.mark.parametrize("make, suffix", [(rasters.pwg_from_array, "pwg"), (rasters.urf_from_array, "urf")])
def test_gray_and_colour_round_trip_exactly(tmp_path, make, suffix):
    for name, array, mode in (("gray", rasters.sample_gray(), "L"), ("rgb", rasters.sample_rgb(), "RGB")):
        path = tmp_path / f"{name}.{suffix}"
        path.write_bytes(make(array))
        (page,) = raster.iter_pages(path)
        assert page.mode == mode and page.dpi == 300
        assert np.array_equal(np.asarray(page.image), array), f"{name} {suffix}"


def test_gray_and_bilevel_modes(tmp_path):
    gray = tmp_path / "gray.pwg"
    gray.write_bytes(rasters.pwg_from_array(rasters.sample_gray()))
    (page,) = raster.iter_pages(gray)
    assert page.mode == "L"

    black = rasters.sample_bilevel()
    bilevel = tmp_path / "bilevel.pwg"
    bilevel.write_bytes(rasters.pwg_from_array(black))
    (page,) = raster.iter_pages(bilevel)
    assert page.mode == "1" and page.image.size == (301, 120)
    # In a "1" image white is True; in the file a set bit is black.
    assert np.array_equal(np.asarray(page.image), ~black)


def test_several_pages_of_different_sizes(tmp_path):
    a, b = rasters.sample_gray(300, 200), rasters.sample_rgb(120, 200)
    path = tmp_path / "two.pwg"
    path.write_bytes(rasters.pwg_file(
        rasters.pwg_page(300, 200, 300, 8, rasters.CSPACE_SGRAY, rasters.lines_from_rows([r.tobytes() for r in a])),
        rasters.pwg_page(120, 200, 150, 24, rasters.CSPACE_SRGB, rasters.lines_from_rows([r.tobytes() for r in b])),
    ))
    pages = list(raster.iter_pages(path))
    assert [(p.width, p.height, p.dpi, p.mode) for p in pages] == [(300, 200, 300, "L"), (120, 200, 150, "RGB")]
    assert np.array_equal(np.asarray(pages[1].image), b)


def test_urf_fill_to_end_of_line_is_white(tmp_path):
    # 0x80 means "the rest of this line is white": one black pixel, then the fill.
    body = bytes([1, 0, 0, 0x80])       # line shown twice: run of one black pixel, then fill
    page = bytes([8, rasters.URF_SGRAY, 1, 4]) + bytes(8) + (5).to_bytes(4, "big") + (2).to_bytes(4, "big") \
        + (300).to_bytes(4, "big") + bytes(8) + body
    path = tmp_path / "fill.urf"
    path.write_bytes(rasters.urf_file(page))
    (decoded,) = raster.iter_pages(path)
    assert np.asarray(decoded.image).tolist() == [[0, 255, 255, 255, 255]] * 2


@pytest.mark.parametrize("fixture", ["testpage-letter-300-srgb.pwg", "testpage-letter-300-srgb.urf"])
def test_truncated_file_raises(tmp_path, fixture):
    data = (FIX / fixture).read_bytes()
    cut = tmp_path / fixture
    cut.write_bytes(data[: int(len(data) * 0.6)])
    with pytest.raises(raster.RasterError, match="ended early"):
        list(raster.iter_pages(cut))


def test_urf_announcing_more_pages_than_it_holds_raises(tmp_path):
    data = bytearray(rasters.urf_from_array(rasters.sample_gray()))
    data[8:12] = (3).to_bytes(4, "big")
    path = tmp_path / "short.urf"
    path.write_bytes(bytes(data))
    with pytest.raises(raster.RasterError):
        list(raster.iter_pages(path))


@pytest.mark.parametrize("width, height", [(0, 100), (100, 0), (200_000, 100), (100, 200_000)])
def test_absurd_page_size_is_refused(tmp_path, width, height):
    path = tmp_path / "odd.pwg"
    path.write_bytes(b"RaS2" + rasters.pwg_header(width, height, 300, 8, rasters.CSPACE_SGRAY))
    with pytest.raises(raster.RasterError, match="page size"):
        list(raster.iter_pages(path))


def test_unsupported_depth_is_refused_with_a_plain_message(tmp_path):
    path = tmp_path / "deep.pwg"
    path.write_bytes(b"RaS2" + rasters.pwg_header(100, 100, 300, 48, rasters.CSPACE_SRGB))
    with pytest.raises(raster.RasterError, match="48 bits"):
        list(raster.iter_pages(path))


def test_not_a_raster_file_is_refused(tmp_path):
    path = tmp_path / "x.pwg"
    path.write_bytes(b"hello, this is not a raster file")
    with pytest.raises(raster.RasterError):
        list(raster.iter_pages(path))


def test_decode_memory_bounded(tmp_path):
    # Letter at 600 dpi in colour: 5100 x 6600 px, 101 MB if expanded in one piece.
    width, height = 5100, 6600
    row_a = (bytes([255, 255, 255]) * width)
    row_b = bytes([30, 60, 90]) * 1000 + bytes([255, 255, 255]) * (width - 1000)
    lines = []
    left = height
    while left:
        times = min(256, left)
        lines.append((times, row_b if len(lines) % 2 else row_a))
        left -= times
    path = tmp_path / "big.pwg"
    path.write_bytes(rasters.pwg_file(rasters.pwg_page(width, height, 600, 24, rasters.CSPACE_SRGB, lines)))

    tracemalloc.start()
    try:
        (page,) = raster.iter_pages(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert (page.width, page.height, page.dpi) == (2550, 3300, 300)
    assert peak < 200 * 2**20, f"peak {peak / 2**20:.0f} MB"
    assert peak < 60 * 2**20, f"decoding should work a band at a time; peak {peak / 2**20:.0f} MB"


@pytest.mark.parametrize("head, kind", [
    (b"%PDF-1.7\n", "pdf"), (b"\n\n%PDF-1.4\n", "pdf"), (b"RaS2PwgRaster", "pwg"),
    (b"UNIRAST\x00\x00\x00\x00\x01", "urf"), (b"\xff\xd8\xff\xe0\x00\x10JFIF", "jpeg"),
    (b"PK\x03\x04", "unknown"), (b"", "unknown"),
])
def test_sniff(tmp_path, head, kind):
    path = tmp_path / "payload.bin"
    path.write_bytes(head)
    assert raster.sniff(path) == kind
