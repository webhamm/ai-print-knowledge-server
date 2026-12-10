"""Exports: one request in, one downloadable file out, in the format asked for."""
import csv
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass

import openpyxl
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
import pytest

from ai_print_knowledge_server import db, export, inbox, pipeline
from ai_print_knowledge_server.clientmap import ClientMap
from ai_print_knowledge_server.config import Settings
from ai_print_knowledge_server.export import ExportRequest, Sheet

TITLE = "Rainfall report"


@dataclass
class Lib:
    s: Settings
    conn: object
    job_id: str
    original: bytes

    @property
    def figure(self):
        return f"{self.job_id}-f0001"

    @property
    def page(self):
        return f"{self.job_id}-p0001"

    def content(self, asset=None):
        return (f"# {TITLE}\n\nThe chart shows rain for four months.\n\n![Rainfall by month](asset://{asset or self.figure})\n\n"
                "| Month | mm |\n|---|---|\n| Jan | 12 |\n| Feb | 30.5 |\n")

    def make(self, format, **fields):
        fields.setdefault("content", self.content())
        fields.setdefault("source_job_ids", [self.job_id])
        result = export.create_export(self.conn, self.s, ExportRequest(format=format, title=TITLE, **fields))
        return result, self.read(result)

    def read(self, result):
        return export.file_path(self.s, export.get(self.conn, self.s, result.export_id)).read_bytes()


@pytest.fixture(scope="module")
def lib(tmp_path_factory, testpage_pdf):
    """A library with the test page (one chart, one table) processed."""
    root = tmp_path_factory.mktemp("exports")
    s = Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                 portal_base_url="http://printhost.local:8630")
    conn = db.connect(s.db_path)
    db.migrate(conn)
    clients = ClientMap(s.data_dir / "logs" / "ippeveprinter.log", s.data_dir / "logs" / "clientmap.json")
    job_id = inbox.submit(s, testpage_pdf, job_name="orders.pdf", user_name="sam")
    (item,) = inbox.scan(s)
    inbox.intake(conn, s, item, clients)
    pipeline.process_job(conn, s, job_id)
    yield Lib(s, conn, job_id, testpage_pdf.read_bytes())
    conn.close()


def names(data):
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


def member(data, name):
    return zipfile.ZipFile(io.BytesIO(data)).read(name)


# --- documents ------------------------------------------------------------------

def test_docx_embeds_images(lib):
    result, data = lib.make("docx")
    assert result.filename == "rainfall-report.docx" and result.format == "docx" and result.size_bytes == len(data)
    media = [n for n in names(data) if n.startswith("word/media/")]
    assert len(media) == 1 and media[0].endswith(".png")
    body = member(data, "word/document.xml").decode()
    assert TITLE in body and "Jan" in body and "asset://" not in body


def test_page_pictures_are_embedded_in_a_format_word_can_show(lib):
    _, data = lib.make("docx", content=lib.content(lib.page))
    (media,) = [n for n in names(data) if n.startswith("word/media/")]
    assert media.endswith((".jpg", ".jpeg", ".png")), "page pictures are stored as WebP, which Word cannot show"


def test_pdf_has_text_and_image(lib):
    result, data = lib.make("pdf")
    assert data.startswith(b"%PDF") and result.filename.endswith(".pdf")
    pdf = pdfium.PdfDocument(data)
    try:
        page = pdf[0]
        text = page.get_textpage().get_text_range()
        assert TITLE in text and "Feb" in text
        assert len(list(page.get_objects(filter=(pdfium_raw.FPDF_PAGEOBJ_IMAGE,), max_depth=4))) >= 1
    finally:
        pdf.close()


def test_html_is_self_contained(lib):
    _, data = lib.make("html")
    html = data.decode()
    assert "data:image/png;base64," in html and "asset://" not in html
    assert f"<title>{TITLE}</title>" in html and "<table" in html and html.count("<h1") == 1


def test_txt_is_plain(lib):
    _, data = lib.make("txt")
    text = data.decode()
    assert TITLE in text and "Jan" in text and "#" not in text and "asset://" not in text


@pytest.mark.parametrize("format, check", [
    ("odt", lambda data: member(data, "mimetype") == b"application/vnd.oasis.opendocument.text"
        and any(n.startswith("Pictures/") for n in names(data))),
    ("epub", lambda data: member(data, "mimetype") == b"application/epub+zip"),
    ("pptx", lambda data: "ppt/presentation.xml" in names(data)),
    ("rtf", lambda data: data.startswith(b"{\\rtf")),
])
def test_pandoc_longtail_format(lib, format, check):
    result, data = lib.make(format)
    assert result.filename == f"rainfall-report.{format}" and check(data)


@pytest.mark.parametrize("format, ext", [("rst", "rst"), ("latex", "tex")])
def test_text_formats_with_pictures_come_as_a_bundle(lib, format, ext):
    result, data = lib.make(format)
    assert result.filename == "rainfall-report.zip"
    (image,) = [n for n in names(data) if n.startswith("images/")]
    assert image in member(data, f"export.{ext}").decode()
    alone, data = lib.make(format, include_assets="none")
    assert alone.filename == f"rainfall-report.{ext}" and TITLE.encode() in data


# --- Markdown and bundles ----------------------------------------------------------

def test_md_with_assets_is_zip(lib):
    result, data = lib.make("md")
    assert result.filename.endswith(".zip") and result.format == "zip"
    (image,) = [n for n in names(data) if n.startswith("images/")]
    assert f"![Rainfall by month]({image})" in member(data, "export.md").decode()


def test_md_without_pictures_is_written_as_is(lib):
    content = "# Notes\n\nNothing but text, kept *exactly*.\n"
    result, data = lib.make("md", content=content)
    assert result.filename == "rainfall-report.md" and data.decode() == content


def test_md_can_leave_the_pictures_out(lib):
    result, data = lib.make("md", include_assets="none")
    text = data.decode()
    assert result.filename.endswith(".md") and "asset://" not in text and "![" not in text
    assert "Rainfall by month" in text, "what the picture showed is still said in words"


def test_zip_bundle(lib):
    result, data = lib.make("zip", request="a bundle of the rainfall report")
    listed = names(data)
    (image,) = [n for n in listed if n.startswith("images/")]
    assert {"export.md", "manifest.json", image} == set(listed), "no originals unless asked for"
    assert f"]({image})" in member(data, "export.md").decode()
    assert member(data, image) == (lib.s.data_dir / "jobs" / lib.job_id[:4] / lib.job_id[4:6] / lib.job_id
                                   / "figures" / "f0001.png").read_bytes()
    manifest = json.loads(member(data, "manifest.json"))
    assert manifest["title"] == TITLE and manifest["request"] == "a bundle of the rainfall report"
    assert manifest["source_job_ids"] == [lib.job_id]
    assert manifest["images"] == [{"asset_id": lib.figure, "file": image, "job_id": lib.job_id, "page": 1, "caption": ""}]
    assert manifest["sources"][0]["job_id"] == lib.job_id and manifest["sources"][0]["title"] == "Apks Server Check"


def test_zip_with_originals(lib):
    _, data = lib.make("zip", include_originals=True)
    (original,) = [n for n in names(data) if n.startswith("originals/")]
    assert original.endswith(".pdf") and member(data, original) == lib.original
    assert json.loads(member(data, "manifest.json"))["originals"] == [{"job_id": lib.job_id, "file": original}]


def test_zip_with_every_picture(lib):
    _, data = lib.make("zip", include_assets="all")
    images = [n for n in names(data) if n.startswith("images/")]
    assert len(images) == 2, "the chart and the picture of the page"
    assert len(json.loads(member(data, "manifest.json"))["images"]) == 2


# --- tables and data ---------------------------------------------------------------

def rows_of(data):
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


def test_csv_from_sheets(lib):
    sheet = Sheet("Orders", ["Item", "Qty", "Price"], [["Widget", 4, 19.5], ["Gasket, large", 12, 2.25]])
    result, data = lib.make("csv", content=None, sheets=[sheet, Sheet("Ignored", ["x"], [[1]])])
    assert data.startswith(b"\xef\xbb\xbf") and result.filename == "rainfall-report.csv"
    assert rows_of(data) == [["Item", "Qty", "Price"], ["Widget", "4", "19.5"], ["Gasket, large", "12", "2.25"]]


def test_csv_from_content_table(lib):
    _, data = lib.make("csv")
    assert rows_of(data) == [["Month", "mm"], ["Jan", "12"], ["Feb", "30.5"]]


def test_csv_without_a_table_is_refused(lib):
    with pytest.raises(export.ExportError, match="table"):
        lib.make("csv", content="Just a sentence.")


def test_xlsx_two_sheets(lib):
    sheets = [Sheet("Orders", ["Item", "Qty"], [["Widget", 4], ["Gasket", 12]]),
              Sheet("Totals: 2026/Q4", ["What", "Sum"], [["All", 16]])]
    _, data = lib.make("xlsx", content=None, sheets=sheets)
    book = openpyxl.load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["Orders", "Totals 2026 Q4"]
    assert [[c.value for c in row] for row in book["Orders"].iter_rows()] == [["Item", "Qty"], ["Widget", 4], ["Gasket", 12]]
    assert book["Totals 2026 Q4"]["B2"].value == 16


def test_xlsx_from_content_tables(lib):
    content = lib.content() + "\nSecond table:\n\n| City | Days |\n|:--|--:|\n| Oslo | 007 |\n| Rome | 3 |\n"
    _, data = lib.make("xlsx", content=content)
    book = openpyxl.load_workbook(io.BytesIO(data))
    assert len(book.sheetnames) == 2
    first, second = (book[name] for name in book.sheetnames)
    assert first["B2"].value == 12 and first["B3"].value == 30.5, "numbers are numbers, so they can be summed"
    assert second["A2"].value == "Oslo" and second["B2"].value == "007" and second["B3"].value == 3


def test_formula_cells_are_text(lib):
    sheet = Sheet("Risky", ["Name", "Note"], [["=HYPERLINK(\"http://x\")", "@cmd"], ["-5", "+plus"]])
    _, data = lib.make("xlsx", content=None, sheets=[sheet])
    cell = openpyxl.load_workbook(io.BytesIO(data))["Risky"]["A2"]
    assert cell.data_type == "s" and cell.value.startswith("=HYPERLINK")
    _, data = lib.make("csv", content=None, sheets=[sheet])
    assert rows_of(data)[1:] == [["'=HYPERLINK(\"http://x\")", "'@cmd"], ["-5", "'+plus"]]


def test_json_roundtrip(lib):
    payload = {"months": [{"name": "Jan", "mm": 12}], "note": "Größe ✓"}
    result, data = lib.make("json", data=payload)
    assert json.loads(data) == payload and "Größe ✓" in data.decode() and result.filename.endswith(".json")
    _, data = lib.make("json")
    assert json.loads(data) == {"title": TITLE, "content": lib.content(), "sources": [lib.job_id]}


def test_data_that_is_not_json_is_refused(lib):
    with pytest.raises(export.ExportError):
        lib.make("json", data={"when": object()})


# --- what can go wrong -------------------------------------------------------------

def test_unknown_format_lists_supported(lib):
    with pytest.raises(export.UnsupportedFormat) as caught:
        lib.make("xyz")
    message = str(caught.value)
    assert "xyz" in message and "docx" in message and "publish_file" in message
    assert all(name in message for name in export.SUPPORTED_FORMATS)
    assert isinstance(caught.value, export.ExportError)


def test_format_is_not_case_or_dot_sensitive(lib):
    result, _ = lib.make(".DOCX")
    assert result.format == "docx"


def test_missing_asset_is_noted(lib):
    gone = "20200101T000000Z-00000000-f0001"
    content = f"# Report\n\n![a chart](asset://nope)\n\n![another](asset://{gone})\n\nThe end.\n"
    _, data = lib.make("txt", content=content)
    text = data.decode()
    assert "[missing image: nope]" in text and f"[missing image: {gone}]" in text and "The end." in text
    _, data = lib.make("docx", content=content)
    assert "missing image: nope" in member(data, "word/document.xml").decode()
    result, data = lib.make("md", content=content)
    assert result.filename.endswith(".md") and "[missing image: nope]" in data.decode()


def test_only_library_pictures_are_put_into_a_document(lib, tmp_path):
    secret = tmp_path / "secret.png"
    secret.write_bytes((lib.s.data_dir / "jobs" / lib.job_id[:4] / lib.job_id[4:6] / lib.job_id
                        / "figures" / "f0001.png").read_bytes())
    content = (f"# Report\n\n![far away](http://192.0.2.1/a.png)\n\n![local]({secret})\n\n![up](../../../etc/hostname)\n\n"
               '<img src="http://192.0.2.1/b.png">\n\n<script>alert(1)</script>\n\nThe end.\n')
    _, data = lib.make("html", content=content)
    html = data.decode()
    assert "<img" not in html and "data:image" not in html and "<script>alert" not in html
    assert 'href="http://192.0.2.1/a.png"' in html and "The end." in html
    _, data = lib.make("docx", content=content)
    assert not [n for n in names(data) if n.startswith("word/media/")]
    _, data = lib.make("pdf", content=content)
    assert data.startswith(b"%PDF")


def test_content_is_needed_for_a_document(lib):
    with pytest.raises(export.ExportError, match="content"):
        lib.make("docx", content=None)
    with pytest.raises(export.ExportError, match="content"):
        lib.make("pdf", content="   ")


def test_very_long_content_is_refused(lib, monkeypatch):
    monkeypatch.setattr(export, "MAX_CONTENT_CHARS", 100)
    with pytest.raises(export.ExportError, match="too long"):
        lib.make("txt", content="word " * 100)


def test_filename_is_safe():
    name = export.safe_filename("../../Q3: Résumé 📄", "docx")
    assert name == "q3-resume.docx" and "/" not in name and ".." not in name
    assert export.safe_filename("", "pdf") == "export.pdf" and export.safe_filename("///", "pdf") == "export.pdf"
    assert export.safe_filename("  Hello,   World!  ", "md") == "hello-world.md"
    long = export.safe_filename("word " * 100, "xlsx")
    assert len(long) <= 80 and long.endswith(".xlsx") and not long[:-5].endswith("-")
    assert export.safe_filename("report", "../../sh") == "report.sh" and export.safe_filename("report", "") == "report.bin"
    assert export.safe_filename("CON", "txt") != "con.txt"


def test_requested_filename_is_cleaned(lib):
    result, _ = lib.make("txt", filename="../../Etc/Passwd.TXT")
    assert result.filename == "etc-passwd.txt"
    result, _ = lib.make("docx", filename="summary.pdf")
    assert result.filename == "summary.docx", "the ending always says what the file is"


def test_unknown_source_jobs_are_left_out(lib):
    result, _ = lib.make("txt", source_job_ids=[lib.job_id, "20200101T000000Z-00000000", "../etc", lib.job_id])
    assert export.get(lib.conn, lib.s, result.export_id)["source_job_ids"] == [lib.job_id]


# --- the record ---------------------------------------------------------------------

def test_export_is_recorded(lib):
    result, data = lib.make("txt", request="the rainfall numbers as plain text", created_by="portal")
    row = export.get(lib.conn, lib.s, result.export_id)
    assert (row["title"], row["format"], row["filename"], row["created_by"]) == (TITLE, "txt", "rainfall-report.txt", "portal")
    assert row["request"] == "the rainfall numbers as plain text" and row["size_bytes"] == len(data)
    assert row["sha256"] == hashlib.sha256(data).hexdigest() and row["created_at"].endswith("Z")
    assert result.download_url == f"http://printhost.local:8630/files/exports/{result.export_id}/rainfall-report.txt"
    assert result.portal_url == f"http://printhost.local:8630/exports/{result.export_id}"
    assert row["download_url"] == result.download_url
    listing = export.list_exports(lib.conn, lib.s, limit=1)
    assert listing["total"] >= 1 and listing["exports"][0]["export_id"] == result.export_id, "newest first"


def test_two_exports_with_one_title_do_not_collide(lib):
    first, _ = lib.make("txt")
    second, _ = lib.make("txt", content="Different words.")
    assert first.export_id != second.export_id and first.filename == second.filename
    assert lib.read(first) != lib.read(second)


def test_delete_removes_file_and_record(lib):
    result, _ = lib.make("txt")
    path = export.file_path(lib.s, export.get(lib.conn, lib.s, result.export_id))
    assert export.delete(lib.conn, lib.s, result.export_id) is True
    assert not path.exists() and not path.parent.exists()
    assert export.get(lib.conn, lib.s, result.export_id) is None
    assert export.delete(lib.conn, lib.s, result.export_id) is False
    assert export.get(lib.conn, lib.s, "../../etc") is None


def test_a_failed_export_leaves_nothing_behind(lib):
    before = set((lib.s.data_dir / "exports").iterdir())
    total = export.list_exports(lib.conn, lib.s)["total"]
    with pytest.raises(export.ExportError):
        lib.make("csv", content="No table here.")
    assert set((lib.s.data_dir / "exports").iterdir()) == before
    assert export.list_exports(lib.conn, lib.s)["total"] == total


def test_an_export_that_cannot_be_recorded_leaves_no_file(lib, monkeypatch):
    before = set((lib.s.data_dir / "exports").iterdir())
    total = export.list_exports(lib.conn, lib.s)["total"]

    def broken_clock():
        raise RuntimeError("clock broke")

    monkeypatch.setattr(export, "_now", broken_clock)        # read while the row is being written
    with pytest.raises(RuntimeError):
        lib.make("txt")
    monkeypatch.undo()
    assert set((lib.s.data_dir / "exports").iterdir()) == before
    assert export.list_exports(lib.conn, lib.s)["total"] == total


# --- whole documents and ready-made files ---------------------------------------------

def test_export_print_whole_document(lib):
    result = export.export_print(lib.conn, lib.s, lib.job_id, "docx", created_by="portal")
    data = lib.read(result)
    body = member(data, "word/document.xml").decode()
    assert "Apks Server Check" in body and "7391" in body and result.filename == "apks-server-check.docx"
    assert [n for n in names(data) if n.startswith("word/media/")], "the document's chart comes along"
    row = export.get(lib.conn, lib.s, result.export_id)
    assert row["source_job_ids"] == [lib.job_id] and row["created_by"] == "portal" and row["title"] == "Apks Server Check"


def test_export_print_tables_as_a_spreadsheet(lib):
    data = lib.read(export.export_print(lib.conn, lib.s, lib.job_id, "csv"))
    assert rows_of(data) == [["Item", "Qty", "Price"], ["Widget", "4", "19.50"], ["Gasket", "12", "2.25"], ["Bracket", "7", "8.00"]]
    book = openpyxl.load_workbook(io.BytesIO(lib.read(export.export_print(lib.conn, lib.s, lib.job_id, "xlsx"))))
    assert book[book.sheetnames[0]]["A2"].value == "Widget" and book[book.sheetnames[0]]["B2"].value == 4


def test_export_print_bundle_with_the_original(lib):
    data = lib.read(export.export_print(lib.conn, lib.s, lib.job_id, "zip", include_assets="all", include_originals=True))
    listed = names(data)
    assert "export.md" in listed and len([n for n in listed if n.startswith("images/")]) == 2
    assert [member(data, n) for n in listed if n.startswith("originals/")] == [lib.original]


def test_export_print_of_an_unknown_job(lib):
    for job_id in ("20200101T000000Z-00000000", "../../etc"):
        with pytest.raises(export.ExportError, match="No such print"):
            export.export_print(lib.conn, lib.s, job_id, "pdf")
    with pytest.raises(export.UnsupportedFormat):
        export.export_print(lib.conn, lib.s, lib.job_id, "xyz")


def test_publish_file_roundtrip_and_limit(lib, monkeypatch):
    data = b"\x00\x01binary\xff" * 10
    result = export.publish_file(lib.conn, lib.s, "../My Model (v2).STL", data, "A model", source_job_ids=[lib.job_id])
    assert result.filename == "my-model-v2.stl" and result.format == "stl" and lib.read(result) == data
    row = export.get(lib.conn, lib.s, result.export_id)
    assert row["title"] == "A model" and row["source_job_ids"] == [lib.job_id] and row["created_by"] == "assistant"
    assert export.publish_file(lib.conn, lib.s, "noextension", b"x", "Bare").filename == "noextension.bin"
    with pytest.raises(export.ExportError, match="empty"):
        export.publish_file(lib.conn, lib.s, "a.txt", b"", "Nothing")
    assert export.MAX_PUBLISH_BYTES == 100 * 2**20
    monkeypatch.setattr(export, "MAX_PUBLISH_BYTES", 16)
    with pytest.raises(export.ExportError, match="too large"):
        export.publish_file(lib.conn, lib.s, "big.bin", b"x" * 17, "Big")


MARK = b"TOPSECRET-7391-MARK"
SNEAKY = {
    "reference": "![x][a]\n\n[a]: {path}\n",
    "brackets in the text": "![a [b] c]({path})\n",
    "single-quoted title": "![a]({path} 'ttl')\n",
    "angle brackets": "![a](<{path}>)\n",
}


def everything_in(data: bytes) -> bytes:
    """The file's bytes and, for a zip-based format, every member unpacked."""
    import io
    import zipfile

    if not zipfile.is_zipfile(io.BytesIO(data)):
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        return b"".join(bundle.read(n) for n in bundle.namelist())


@pytest.mark.parametrize("fmt", ["docx", "odt", "epub", "pptx", "rtf", "html", "pdf"])
def test_no_way_of_writing_a_picture_reads_a_file_from_the_machine(lib, tmp_path, fmt):
    # Printed text becomes export content, and anyone on the network may ask for an
    # export: a picture reference must never pull a file of this machine into it.
    secret = tmp_path / "secret.png"
    secret.write_bytes(MARK)
    for name, form in SNEAKY.items():
        _, data = lib.make(fmt, content="# Report\n\nBefore.\n\n" + form.format(path=secret) + "\nThe end.\n")
        inside = everything_in(data)
        assert MARK not in inside, f"{name}: the file's content is inside the {fmt}"
        if fmt in ("html", "rtf"):
            assert str(secret).encode() not in inside, f"{name}: the {fmt} still points at the file"


def test_a_picture_on_the_web_is_never_fetched_however_it_is_written(lib):
    import time

    began = time.monotonic()
    result, data = lib.make("docx", content="# Report\n\n![far][w]\n\n[w]: http://192.0.2.1/a.png\n\nThe end.\n")
    assert time.monotonic() - began < 5, "the export waited for an address on the network"
    assert not [n for n in names(data) if n.startswith("word/media/")]
    assert "http://192.0.2.1/a.png" in everything_in(data).decode("utf-8", "replace"), "it stays as a link"


def test_library_pictures_still_go_in_after_the_filter(lib):
    chart = f"{lib.job_id}-f0001"
    _, data = lib.make("docx", content=f"# Report\n\n![The chart](asset://{chart})\n")
    assert [n for n in names(data) if n.startswith("word/media/")]
    _, data = lib.make("html", content=f"# Report\n\n![The chart](asset://{chart})\n")
    assert b"data:image/png;base64," in data
