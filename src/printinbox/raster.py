"""PWG Raster and Apple Raster (URF) → page images.

Windows prints PWG Raster through its IPP class driver; Apple devices send
Apple Raster when they do not send PDF. Both are a page header followed by
run-length-encoded lines, and both use the same line encoding (PWG 5102.4
section 4.3, as read by libcups):

    line:   <repeat-1> then pixels until the line is full
    pixels: n in 0..127    the next pixel, n+1 times
            n in 129..255  257-n pixels, as they are
            n == 128       the rest of the line is white

A page is decoded a band of lines at a time and reduced while decoding when
its resolution is above `max_dpi`, so a 600 dpi page is never held in memory
at full size.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator, Literal

import numpy as np
from PIL import Image

PWG_SYNC = b"RaS2"
URF_SYNC = b"UNIRAST\x00"
_PWG_HEADER = 1796
_URF_HEADER = 32
_OTHER_RASTER = (b"RaSt", b"tSaR", b"2SaR", b"RaS3", b"3SaR")   # CUPS raster variants no client prints with

MAX_SIDE = 32768            # pixels; A0 at 600 dpi is 19866 x 28087
_BAND = 128                 # lines decoded before they are added to the page image

# cupsColorSpace numbers
_W, _RGB, _K, _CMYK, _SW, _SRGB, _ADOBERGB = 0, 1, 3, 6, 18, 19, 20
# Apple Raster colour space byte → cupsColorSpace (the table libcups uses)
_URF_SPACES = (_SW, _SRGB, None, _ADOBERGB, _W, _RGB, _CMYK)


class RasterError(Exception):
    """The print data cannot be turned into pages. The message is shown to the user."""


class _Early(Exception):
    pass


@dataclass
class RasterPage:
    width: int
    height: int
    dpi: int
    mode: Literal["1", "L", "RGB"]
    image: Image.Image


@dataclass
class _Header:
    width: int
    height: int
    dpi: int
    bits: int                # bits per pixel
    space: int               # cupsColorSpace


def sniff(path: Path) -> Literal["pdf", "pwg", "urf", "jpeg", "unknown"]:
    """What the file is, by its first bytes.

    Clients are not reliable about labels (a PDF sent as application/octet-stream
    is common), so callers trust this over the declared content type.
    """
    with open(path, "rb") as fh:
        head = fh.read(1024)
    if head.startswith(PWG_SYNC):
        return "pwg"
    if head.startswith(URF_SYNC):
        return "urf"
    if head.startswith(b"\xff\xd8"):
        return "jpeg"
    if b"%PDF-" in head:
        return "pdf"
    return "unknown"


def iter_pages(path: Path, *, max_dpi: int = 300) -> Iterator[RasterPage]:
    """The pages of a PWG or Apple raster file, one at a time.

    A page above `max_dpi` is reduced by a whole factor while it is decoded
    (600 dpi → 300 dpi). Raises RasterError for anything that cannot be read.
    """
    with open(path, "rb", buffering=1 << 20) as fh:
        sync = fh.read(4)
        if sync == PWG_SYNC:
            headers = _pwg_headers(fh)
        elif sync + fh.read(4) == URF_SYNC:
            headers = _urf_headers(fh)
        elif sync in _OTHER_RASTER:
            raise RasterError("This kind of print data is not supported (an older CUPS raster format).")
        else:
            raise RasterError("This file is not PWG or Apple raster print data.")

        number = 0
        while True:
            number += 1
            try:
                header = next(headers, None)
                if header is None:
                    break
                page = _decode(fh, header, max_dpi)
            except _Early:
                raise RasterError(
                    f"The print data ended early: page {number} was cut off, so this job could not be read. "
                    "Print it again.") from None
            yield page
        if number == 1:
            raise RasterError("The print data has no pages.")


# --- headers -----------------------------------------------------------------

def _pwg_headers(fh: BinaryIO) -> Iterator[_Header]:
    while True:
        raw = fh.read(_PWG_HEADER)
        if not raw:
            return
        if len(raw) < _PWG_HEADER:
            raise _Early
        xdpi, ydpi = struct.unpack_from(">II", raw, 276)
        width, height = struct.unpack_from(">II", raw, 372)
        bits, line_bytes = struct.unpack_from(">II", raw, 388)
        (space,) = struct.unpack_from(">I", raw, 400)
        header = _checked(width, height, xdpi, ydpi, bits, space)
        if line_bytes != (width * bits + 7) // 8:
            raise RasterError("The print data is damaged (its line length does not match its page width).")
        yield header


def _urf_headers(fh: BinaryIO) -> Iterator[_Header]:
    raw = fh.read(4)
    if len(raw) < 4:
        raise _Early
    (announced,) = struct.unpack(">I", raw)
    done = 0
    while announced == 0 or done < announced:      # 0: the sender did not know the count
        raw = fh.read(_URF_HEADER)
        if not raw and announced == 0:
            return
        if len(raw) < _URF_HEADER:
            raise _Early
        bits, space_byte = raw[0], raw[1]
        width, height, dpi = struct.unpack_from(">III", raw, 12)
        space = _URF_SPACES[space_byte] if space_byte < len(_URF_SPACES) else None
        if space is None:
            raise RasterError(f"This kind of print data is not supported (Apple raster colour space {space_byte}).")
        yield _checked(width, height, dpi, dpi, bits, space)
        done += 1


def _checked(width: int, height: int, xdpi: int, ydpi: int, bits: int, space: int) -> _Header:
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise RasterError(f"The print data describes an impossible page size ({width} x {height} pixels).")
    if xdpi != ydpi or not 0 < xdpi <= 4800:
        raise RasterError(f"This kind of print data is not supported (resolution {xdpi} x {ydpi} dpi).")
    supported = (
        (bits == 1 and space in (_K, _W, _SW))
        or (bits == 8 and space in (_K, _W, _SW))
        or (bits == 24 and space in (_RGB, _SRGB, _ADOBERGB))
        or (bits == 32 and space == _CMYK)
    )
    if not supported:
        raise RasterError(f"This kind of print data is not supported ({bits} bits per pixel, colour space {space}).")
    return _Header(width, height, xdpi, bits, space)


# --- pixels ------------------------------------------------------------------

def _decode(fh: BinaryIO, h: _Header, max_dpi: int) -> RasterPage:
    line_bytes = (h.width * h.bits + 7) // 8
    unit = max(1, h.bits // 8)
    # 128 fills with white: all ones for light-is-high spaces, zero where the value is ink.
    fill = 0x00 if h.space in (_K, _CMYK) else 0xFF
    factor = max(1, -(-h.dpi // max(1, max_dpi)))
    out_w, out_h = h.width // factor, h.height // factor
    if out_w == 0 or out_h == 0:
        raise RasterError(f"The print data describes an impossible page size ({h.width} x {h.height} pixels).")
    work_mode = "RGB" if h.bits in (24, 32) else "L"
    image = Image.new(work_mode, (out_w, out_h), 255)

    band_lines = max(factor, (_BAND // factor) * factor)
    band = np.empty((band_lines, line_bytes), dtype=np.uint8)
    line = bytearray(line_bytes)
    filled = y = y_out = 0
    read = fh.read

    while y < h.height:
        first = read(1)
        if not first:
            raise _Early
        times = min(first[0] + 1, h.height - y)
        _read_line(read, line, line_bytes, unit, fill)
        row = np.frombuffer(line, dtype=np.uint8)
        y += times
        while times:
            take = min(times, band_lines - filled)
            band[filled:filled + take] = row
            filled += take
            times -= take
            if filled == band_lines:
                y_out = _paste(image, band, h, factor, out_w, y_out)
                filled = 0
    if filled >= factor:
        _paste(image, band[: (filled // factor) * factor], h, factor, out_w, y_out)

    if h.bits == 1 and factor == 1:
        image = image.convert("1", dither=Image.Dither.NONE)
    return RasterPage(out_w, out_h, h.dpi // factor, image.mode, image)


def _read_line(read, out: bytearray, line_bytes: int, unit: int, fill: int) -> None:
    pos = 0
    while pos < line_bytes:
        code = read(1)
        if not code:
            raise _Early
        n = code[0]
        room = line_bytes - pos
        if n == 128:
            out[pos:line_bytes] = bytes((fill,)) * room
            return
        if n > 128:
            size = min((257 - n) * unit, room)
            chunk = read(size)
            if len(chunk) != size:
                raise _Early
            out[pos:pos + size] = chunk
        else:
            pixel = read(unit)
            if len(pixel) != unit:
                raise _Early
            size = min((n + 1) * unit, room)
            out[pos:pos + size] = (pixel * (n + 1))[:size]
        pos += size


def _paste(image: Image.Image, rows: np.ndarray, h: _Header, factor: int, out_w: int, y_out: int) -> int:
    """Turn decoded lines into pixels (white = 255), reduce them, add them to the page. Returns the next row."""
    count = rows.shape[0]
    if h.bits == 1:
        bits = np.unpackbits(rows, axis=1)[:, : h.width]
        pixels = (1 - bits if h.space == _K else bits) * np.uint8(255)
    elif h.bits == 8:
        pixels = 255 - rows if h.space == _K else rows
    elif h.bits == 24:
        pixels = rows.reshape(count, h.width, 3)
    else:   # CMYK, ink values: paper white is 0
        cmyk = rows.reshape(count, h.width, 4).astype(np.uint16)
        pixels = (255 - np.minimum(255, cmyk[:, :, :3] + cmyk[:, :, 3:4])).astype(np.uint8)

    if factor > 1:
        cropped = pixels[:, : out_w * factor]
        shape = (count // factor, factor, out_w, factor) + cropped.shape[2:]
        sums = cropped.reshape(shape).sum(axis=(1, 3), dtype=np.uint32)
        pixels = ((sums + factor * factor // 2) // (factor * factor)).astype(np.uint8)

    out_rows = pixels.shape[0]
    piece = Image.frombuffer(image.mode, (out_w, out_rows), np.ascontiguousarray(pixels).tobytes(),
                             "raw", image.mode, 0, 1)
    image.paste(piece, (0, y_out))
    return y_out + out_rows
