"""Test-side writers for PWG Raster and Apple Raster (URF).

Written from the format descriptions, independently of the decoder, so the
synthetic tests are not the decoder checking itself. The files in
fixtures/raster/ (made by Apple's CUPS filters) are the stronger check.
"""
from __future__ import annotations

import struct

import numpy as np

# cupsColorSpace values (PWG 5102.4)
CSPACE_SGRAY = 18
CSPACE_SRGB = 19
CSPACE_BLACK = 3

# Apple Raster colour space numbers
URF_SGRAY = 0
URF_SRGB = 1


def rle_row(row: bytes, unit: int) -> bytes:
    """One line in the PackBits variant both formats use: `unit` bytes per pixel."""
    pixels = [row[i:i + unit] for i in range(0, len(row), unit)]
    out = bytearray()
    i = 0
    while i < len(pixels):
        run = 1
        while i + run < len(pixels) and run < 128 and pixels[i + run] == pixels[i]:
            run += 1
        if run > 1:
            out.append(run - 1)
            out += pixels[i]
            i += run
            continue
        j = i + 1
        while j < len(pixels) and j - i < 128 and (j + 1 >= len(pixels) or pixels[j] != pixels[j + 1]):
            j += 1
        if j - i == 1:
            out.append(0)
            out += pixels[i]
        else:
            out.append(257 - (j - i))
            out += b"".join(pixels[i:j])
        i = j
    return bytes(out)


def lines_from_rows(rows: list[bytes]) -> list[tuple[int, bytes]]:
    """Group identical neighbouring rows: (times the row appears, row)."""
    lines: list[tuple[int, bytes]] = []
    for row in rows:
        if lines and lines[-1][1] == row and lines[-1][0] < 256:
            lines[-1] = (lines[-1][0] + 1, row)
        else:
            lines.append((1, row))
    return lines


def _body(lines: list[tuple[int, bytes]], unit: int) -> bytes:
    out = bytearray()
    for times, row in lines:
        out.append(times - 1)
        out += rle_row(row, unit)
    return bytes(out)


def pwg_header(width: int, height: int, dpi: int, bits_per_pixel: int, cspace: int) -> bytes:
    colors = 3 if bits_per_pixel in (24, 48) else 1
    header = bytearray(1796)
    header[0:9] = b"PwgRaster"

    def put(offset: int, value: int) -> None:
        header[offset:offset + 4] = struct.pack(">I", value)

    put(276, dpi)
    put(280, dpi)
    put(352, round(width * 72 / dpi))
    put(356, round(height * 72 / dpi))
    put(372, width)
    put(376, height)
    put(384, bits_per_pixel // colors)
    put(388, bits_per_pixel)
    put(392, (width * bits_per_pixel + 7) // 8)
    put(396, 0)
    put(400, cspace)
    put(420, colors)
    return bytes(header)


def pwg_page(width: int, height: int, dpi: int, bits_per_pixel: int, cspace: int,
             lines: list[tuple[int, bytes]]) -> bytes:
    assert sum(times for times, _ in lines) == height
    return pwg_header(width, height, dpi, bits_per_pixel, cspace) + _body(lines, max(1, bits_per_pixel // 8))


def pwg_file(*pages: bytes) -> bytes:
    return b"RaS2" + b"".join(pages)


def urf_page(width: int, height: int, dpi: int, bits_per_pixel: int, cspace: int,
             lines: list[tuple[int, bytes]]) -> bytes:
    assert sum(times for times, _ in lines) == height
    header = struct.pack(">BBBB8xIII8x", bits_per_pixel, cspace, 1, 4, width, height, dpi)
    assert len(header) == 32
    return header + _body(lines, bits_per_pixel // 8)


def urf_file(*pages: bytes) -> bytes:
    return b"UNIRAST\x00" + struct.pack(">I", len(pages)) + b"".join(pages)


def pwg_from_array(array: np.ndarray, dpi: int = 300) -> bytes:
    """uint8 array: (h, w) gray, (h, w, 3) RGB, or bool (h, w) where True is black."""
    if array.dtype == bool:
        height, width = array.shape
        rows = [np.packbits(r).tobytes() for r in array]
        return pwg_file(pwg_page(width, height, dpi, 1, CSPACE_BLACK, lines_from_rows(rows)))
    height, width = array.shape[:2]
    bits, cspace = (24, CSPACE_SRGB) if array.ndim == 3 else (8, CSPACE_SGRAY)
    rows = [r.tobytes() for r in array]
    return pwg_file(pwg_page(width, height, dpi, bits, cspace, lines_from_rows(rows)))


def urf_from_array(array: np.ndarray, dpi: int = 300) -> bytes:
    height, width = array.shape[:2]
    bits, cspace = (24, URF_SRGB) if array.ndim == 3 else (8, URF_SGRAY)
    rows = [r.tobytes() for r in array]
    return urf_file(urf_page(width, height, dpi, bits, cspace, lines_from_rows(rows)))


def sample_gray(width: int = 300, height: int = 200) -> np.ndarray:
    """A gradient with a black block and a few noisy rows: runs, literals and repeats."""
    array = np.tile(np.linspace(40, 255, width, dtype=np.uint8), (height, 1))
    array[20:60, 30:120] = 0
    rng = np.random.default_rng(7)
    array[100:110] = rng.integers(0, 256, (10, width), dtype=np.uint8)
    array[150:] = 255
    return array


def sample_rgb(width: int = 300, height: int = 200) -> np.ndarray:
    gray = sample_gray(width, height)
    array = np.stack([gray, np.flipud(gray), np.full_like(gray, 255)], axis=2)
    array[150:] = 255
    return np.ascontiguousarray(array)


def sample_bilevel(width: int = 301, height: int = 120) -> np.ndarray:
    """True is black. An odd width, so the last byte of each row is padded."""
    array = np.zeros((height, width), dtype=bool)
    array[10:40, 20:200] = True
    array[60:62, :] = True
    array[80:100, ::2] = True
    return array
