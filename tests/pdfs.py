"""Test documents, generated on demand so no binary fixtures live in the repo.

WeasyPrint writes real text-layer PDFs; Pillow draws the pictures.
"""
from __future__ import annotations

import io
from pathlib import Path

TESTPAGE_HTML = """
<html><head><style>
  @page { size: Letter; margin: 2cm }
  body { font-family: 'DejaVu Sans', sans-serif; font-size: 12pt }
  table { border-collapse: collapse; margin-top: 1em }
  th, td { border: 1px solid #000; padding: 6px 14px; text-align: left }
  img { display: block; width: 12cm; margin: 1em 0 }
</style></head><body>
<h1>Apks Server Check</h1>
<p>APKS SERVER TEST PAGE 7391. This page is used to check that printed text
is captured exactly and can be found again by searching for its words.</p>
<img src="CHART_SRC" alt="">
<h2>Order summary</h2>
<table>
  <tr><th>Item</th><th>Qty</th><th>Price</th></tr>
  <tr><td>Widget</td><td>4</td><td>19.50</td></tr>
  <tr><td>Gasket</td><td>12</td><td>2.25</td></tr>
  <tr><td>Bracket</td><td>7</td><td>8.00</td></tr>
</table>
</body></html>
"""

HEADINGS_HTML = """
<html><head><style>
  @page { size: Letter; margin: 2cm }
  body { font-family: 'DejaVu Sans', sans-serif; font-size: 12pt }
</style></head><body>
<h1>Report</h1>
<p>This report covers the third quarter. Sales grew in every region and the
team shipped the two projects that were planned.</p>
<h2>Costs</h2>
<p>Costs were flat. Freight rose slightly while materials fell by a similar
amount, so the total did not move.</p>
<h2>Outlook</h2>
<p>The outlook for the next quarter is steady. No large orders are expected
before the spring catalogue is sent out.</p>
</body></html>
"""


def html_to_pdf(html: str, path: Path) -> Path:
    from weasyprint import HTML

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=html).write_pdf(str(path))
    return path


def data_uri(png: bytes) -> str:
    import base64

    return "data:image/png;base64," + base64.b64encode(png).decode()


def testpage(path: Path) -> Path:
    """One Letter page: a heading, the 7391 sentence, a bar chart, then a three-column table."""
    return html_to_pdf(TESTPAGE_HTML.replace("CHART_SRC", data_uri(chart_png())), path)


def logo_png(width: int = 300, height: int = 120) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.ellipse([12, 14, 104, 106], fill=(200, 40, 40))
    draw.rectangle([120, 30, width - 14, 90], fill=(30, 60, 120))
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
    draw.text((134, 38), "ACME", fill="white", font=font)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def logos(path: Path, count: int = 3) -> Path:
    """`count` pages that each start with the same company logo."""
    src = data_uri(logo_png())
    pages = "".join(
        f'<section style="page-break-after: always"><img src="{src}" style="width: 6cm" alt="">'
        f"<h2>Notice {n}</h2><p>This is notice number {n} from the company. Marker LOGODOC{n:04d}. "
        "Please keep it with your records until the end of the year.</p></section>"
        for n in range(1, count + 1)
    )
    html = (
        "<html><head><style>@page { size: Letter; margin: 2cm } "
        "body { font-family: 'DejaVu Sans', sans-serif; font-size: 12pt }</style></head>"
        f"<body>{pages}</body></html>"
    )
    return html_to_pdf(html, path)


def headings(path: Path) -> Path:
    return html_to_pdf(HEADINGS_HTML, path)


def many_pages(path: Path, count: int) -> Path:
    """`count` pages, each with its own heading and one findable sentence."""
    pages = "".join(
        f'<section style="page-break-after: always"><h2>Section {n}</h2>'
        f"<p>This is page {n} of the long document. Marker LONGDOC{n:04d}.</p></section>"
        for n in range(1, count + 1)
    )
    html = (
        "<html><head><style>@page { size: Letter; margin: 2cm } "
        "body { font-family: 'DejaVu Sans', sans-serif; font-size: 12pt }</style></head>"
        f"<body>{pages}</body></html>"
    )
    return html_to_pdf(html, path)


def encrypted(path: Path, source: Path) -> Path:
    """A copy of `source` that needs a password to open."""
    import pikepdf

    with pikepdf.open(source) as pdf:
        pdf.save(path, encryption=pikepdf.Encryption(user="secret", owner="owner-secret"))
    return Path(path)


def chart_png(width: int = 640, height: int = 400) -> bytes:
    """A simple bar chart drawn with Pillow, with a readable title."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    draw.text((20, 12), "Rainfall by month", fill="black", font=font)
    bars = [("Jan", 120), ("Feb", 180), ("Mar", 260), ("Apr", 90)]
    for i, (label, value) in enumerate(bars):
        x = 60 + i * 140
        draw.rectangle([x, height - 50 - value, x + 90, height - 50], fill=(40, 90, 200))
        draw.text((x + 20, height - 42), label, fill="black", font=font)
    draw.line([40, height - 50, width - 20, height - 50], fill="black", width=2)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()
