"""Exports: Markdown, tables or data in; one downloadable file out.

A fixed set of formats is made here (see `SUPPORTED_FORMATS`). Anything else
can be produced by the caller and handed over with `publish_file`. Every
export gets its own folder under `exports/` and a row in the index, and is
downloaded from `/files/exports/<export_id>/<filename>`.

Pictures are written as `![caption](asset://<asset_id>)`. Only pictures from
the library are ever put into a file: a link to anything else (a web address,
a path on this machine) is turned into text, and HTML inside the Markdown is
shown as text, so that making an export never fetches or reads something the
writer of the content pointed at.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from PIL import Image

from . import assets, edits, layout, library
from .ops import EXPORT_NOTE as NOTE_NAME
from .config import Settings

SUPPORTED_FORMATS = ("md", "html", "pdf", "docx", "txt", "csv", "xlsx", "json", "zip",
                     "odt", "epub", "rtf", "rst", "latex", "pptx")
MAX_PUBLISH_BYTES = 100 * 2**20
MAX_CONTENT_CHARS = 5_000_000
PANDOC_TIMEOUT_S = 120

_EXT = {"latex": "tex"}                                  # file ending, where it is not the format's name
_PANDOC = {"docx": [], "odt": [], "epub": [], "pptx": [], "txt": ["--wrap=none"], "rtf": ["--standalone"],
           "rst": [], "latex": ["--standalone"]}         # writer options
_WRITER = {"txt": "plain"}
_LOOSE = ("md", "rst", "latex")                          # text formats whose pictures are files beside them
_NEEDS_CONTENT = ("md", "html", "pdf", "docx", "txt", "zip", "odt", "epub", "rtf", "rst", "latex", "pptx")
_READER = "gfm"                                          # GitHub Markdown
# What pandoc is never allowed to do with the content, enforced on the parsed
# document, so that no way of writing it in Markdown gets around it:
# - HTML (or TeX) written into the Markdown is shown as text, never passed into
#   the file as markup. pandoc's GitHub reader cannot be told to do that itself.
# - A picture is only ever one of the files this module placed in `images/`.
#   Any other picture would make pandoc read a file of this machine, or fetch an
#   address, and put it into the export: a web address stays as a link, anything
#   else becomes its text.
_SAFE_FILTER = """
function RawBlock(el) return pandoc.Para({pandoc.Str(el.text)}) end
function RawInline(el) return pandoc.Str(el.text) end
function Image(el)
  local src = el.src
  if src:match("^images/[%w%-]+%.png$") or src:match("^images/[%w%-]+%.jpg$") then return el end
  if src:match("^https?://") then
    if #el.caption == 0 then return pandoc.Link({pandoc.Str(src)}, src) end
    return pandoc.Link(el.caption, src)
  end
  return el.caption
end
"""
_PRINT_CSS = Path(__file__).parent / "api" / "static" / "print.css"

_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"\n]*\")?\s*\)")
_ASSET_LINK_RE = re.compile(r"(?<!!)\[([^\]\n]*)\]\(asset://([^)\s]+)\)")
_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d+)?")
_RULE_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}


class ExportError(Exception):
    """The export could not be made; the message says why in plain words."""


class UnsupportedFormat(ExportError):
    def __init__(self, format: str):
        super().__init__(
            f"'{format}' is not a format AI Print Knowledge Server can make. Supported: {', '.join(SUPPORTED_FORMATS)}. "
            "For any other kind of file, produce it yourself and hand it over with publish_file.")


@dataclass
class Sheet:
    name: str
    columns: list[str]
    rows: list[list]


@dataclass
class ExportRequest:
    format: str
    title: str
    content: str | None = None
    sheets: list[Sheet] | None = None
    data: Any = None
    source_job_ids: list[str] = field(default_factory=list)
    include_assets: Literal["none", "referenced", "all"] = "referenced"
    include_originals: bool = False
    filename: str | None = None
    request: str | None = None
    created_by: Literal["assistant", "portal", "hermes"] = "assistant"


@dataclass
class ExportResult:
    export_id: str
    filename: str
    format: str
    size_bytes: int
    download_url: str
    portal_url: str


# --- making exports -----------------------------------------------------------

def create_export(conn: sqlite3.Connection, s: Settings, req: ExportRequest) -> ExportResult:
    fmt = _format(req.format)
    title = " ".join((req.title or "").split()) or "Export"
    if req.content is not None and len(req.content) > MAX_CONTENT_CHARS:
        raise ExportError(f"The content is too long for one export ({len(req.content):,} characters; "
                          f"the limit is {MAX_CONTENT_CHARS:,}). Split it into several exports.")
    if fmt in _NEEDS_CONTENT and not (req.content or "").strip():
        raise ExportError(f"content is needed for format '{fmt}': pass the text of the document as Markdown.")
    sources = _known_jobs(conn, req.source_job_ids)
    with tempfile.TemporaryDirectory(prefix="ai-print-knowledge-server-export-") as tmp:
        made, ext, made_format = _build(conn, s, Path(tmp), fmt, title, req, sources)
        stem = re.sub(r"\.[A-Za-z0-9]{1,10}$", "", req.filename) if req.filename else title
        return _store(conn, s, made, safe_filename(stem, ext), title, made_format, sources, req.request,
                      "portal" if req.created_by == "portal" else req.created_by)


def export_print(conn: sqlite3.Connection, s: Settings, job_id: str, format: str,
                 include_assets: Literal["none", "referenced", "all"] = "referenced",
                 include_originals: bool = False, created_by: Literal["assistant", "portal", "hermes"] = "assistant") -> ExportResult:
    """One whole printed document in another format."""
    fmt = _format(format)
    row = library.job_row(conn, job_id) if layout.is_job_id(job_id or "") else None
    if row is None:
        raise ExportError(f"No such print job: {job_id}")
    content = edits.document_markdown(conn, s, job_id)
    if content is None:
        raise ExportError("This print has no text yet; it can be exported once it has been read.")
    sheets = _job_tables(conn, s, job_id, numbers=fmt == "xlsx") if fmt in ("csv", "xlsx") else None
    return create_export(conn, s, ExportRequest(
        format=fmt, title=row["title_edited"] or row["title"] or row["job_name"] or "Untitled", content=content,
        sheets=sheets or None,
        source_job_ids=[job_id], include_assets=include_assets, include_originals=include_originals,
        request=f"The whole document as {fmt}", created_by=created_by))


def publish_file(conn: sqlite3.Connection, s: Settings, filename: str, data: bytes, title: str,
                 source_job_ids: list[str] = []) -> ExportResult:
    """Put a ready-made file on the Exports page, whatever its format."""
    if not data:
        raise ExportError("The file is empty; there is nothing to publish.")
    if len(data) > MAX_PUBLISH_BYTES:
        raise ExportError(f"The file is too large to publish ({len(data):,} bytes; "
                          f"the limit is {MAX_PUBLISH_BYTES // 2**20} MB).")
    ending = re.search(r"\.([A-Za-z0-9]{1,10})$", filename or "")
    ext = ending.group(1).lower() if ending else "bin"
    stem = (filename or "")[: ending.start()] if ending else (filename or "")
    with tempfile.TemporaryDirectory(prefix="ai-print-knowledge-server-export-") as tmp:
        made = Path(tmp) / "file"
        made.write_bytes(data)
        return _store(conn, s, made, safe_filename(stem, ext), " ".join((title or "").split()) or "File", ext,
                      _known_jobs(conn, source_job_ids), None, "assistant")


def safe_filename(title: str, ext: str) -> str:
    """A download name from a title: lowercase letters, digits and hyphens, at
    most 80 characters with its ending, never empty and never a path."""
    ext = re.sub(r"[^a-z0-9]", "", (ext or "").lower().replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[-1])[:10]
    ext = ext or "bin"
    plain = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    stem = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[: 80 - len(ext) - 1].strip("-") or "export"
    if stem in _RESERVED:
        stem += "-file"
    return f"{stem}.{ext}"


# --- reading the record -------------------------------------------------------

def get(conn: sqlite3.Connection, s: Settings, export_id: str) -> dict | None:
    if not layout.is_job_id(export_id or ""):        # export ids have the shape of job ids
        return None
    row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
    return _as_dict(s, row) if row is not None else None


def list_exports(conn: sqlite3.Connection, s: Settings, *, limit: int = 50, offset: int = 0) -> dict:
    """Newest first."""
    rows = conn.execute("SELECT * FROM exports ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                        (max(1, min(int(limit), 200)), max(0, int(offset)))).fetchall()
    return {"total": conn.execute("SELECT count(*) FROM exports").fetchone()[0],
            "exports": [_as_dict(s, r) for r in rows]}


def for_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> list[dict]:
    """Exports made from this print, newest first."""
    if not layout.is_job_id(job_id or ""):
        return []
    rows = conn.execute("SELECT * FROM exports WHERE source_job_ids LIKE ? ORDER BY created_at DESC, rowid DESC",
                        (f'%"{job_id}"%',)).fetchall()
    return [_as_dict(s, r) for r in rows]


def file_path(s: Settings, record: dict) -> Path:
    """Where the export's file is. Built from its id and its recorded name."""
    name = record["filename"]
    if not layout.is_job_id(record["export_id"]) or Path(name).name != name or name in ("", ".", ".."):
        raise ValueError("not an export record")
    return layout.exports_dir(s) / record["export_id"] / name


def delete(conn: sqlite3.Connection, s: Settings, export_id: str) -> bool:
    if get(conn, s, export_id) is None:
        return False
    conn.execute("DELETE FROM exports WHERE id = ?", (export_id,))
    conn.commit()
    shutil.rmtree(layout.exports_dir(s) / export_id, ignore_errors=True)
    return True


def _as_dict(s: Settings, row) -> dict:
    try:
        sources = [j for j in json.loads(row["source_job_ids"] or "[]") if isinstance(j, str)]
    except ValueError:
        sources = []
    return {
        "export_id": row["id"], "title": row["title"] or "", "format": row["format"] or "",
        "filename": row["filename"], "size_bytes": row["size_bytes"] or 0, "sha256": row["sha256"] or "",
        "created_at": row["created_at"] or "", "source_job_ids": sources, "request": row["request"] or "",
        "created_by": row["created_by"] or "",
        "download_url": f"{s.portal_base_url}/files/exports/{row['id']}/{quote(row['filename'])}",
        "portal_url": f"{s.portal_base_url}/exports/{row['id']}",
    }


# --- the engines --------------------------------------------------------------

def _format(value: str) -> str:
    fmt = (value or "").strip().lower().lstrip(".")
    if fmt not in SUPPORTED_FORMATS:
        raise UnsupportedFormat(value)
    return fmt


def _build(conn, s: Settings, work: Path, fmt: str, title: str, req: ExportRequest,
           sources: list[str]) -> tuple[Path, str, str]:
    """Make the file in `work`. Returns its path, its file ending and the format it really has."""
    out = work / "out"
    if fmt == "json":
        payload = req.data if req.data is not None else {"title": title, "content": req.content, "sources": sources}
        try:
            out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except (TypeError, ValueError) as exc:
            raise ExportError(f"The data cannot be written as JSON: {exc}") from exc
        return out, "json", "json"
    if fmt == "csv":
        sheets = req.sheets or _content_tables(req.content, numbers=False)
        if not sheets:
            raise ExportError("There is no table to export: pass sheets, or content that contains a table.")
        out.write_bytes(_csv(sheets[0]))
        return out, "csv", "csv"
    if fmt == "xlsx":
        sheets = req.sheets or _content_tables(req.content, numbers=True)
        if not sheets:
            raise ExportError("There is no table to export: pass sheets, or content that contains a table.")
        _xlsx(sheets, out)
        return out, "xlsx", "xlsx"

    markdown, images = _place_pictures(conn, s, work, req.content or "", req.include_assets)
    if fmt in ("zip", *_LOOSE):
        if req.include_assets == "all":
            images += _every_picture(conn, s, work, sources, {i["asset_id"] for i in images})
        originals = _originals(conn, s, sources) if req.include_originals else []
        ext = _EXT.get(fmt, fmt)
        if fmt == "md":
            text = markdown
        elif fmt == "zip":
            text, ext = markdown, "md"
        else:
            text = _pandoc(markdown, fmt, work).read_text(encoding="utf-8")
        if fmt != "zip" and not images and not originals:
            # Nothing to bundle. Markdown that needed no changes is kept byte for byte.
            out.write_text(req.content if fmt == "md" and markdown == req.content else text, encoding="utf-8")
            return out, ext, fmt
        _bundle(out, work, f"export.{ext}", text, images, originals, title, fmt, req, sources, conn)
        return out, "zip", "zip"
    if fmt == "html":
        out.write_text(_html_page(markdown, title, work, embed=True), encoding="utf-8")
        return out, "html", "html"
    if fmt == "pdf":
        _pdf(_html_page(markdown, title, work, embed=False), work, out)
        return out, "pdf", "pdf"
    options = ["--metadata", f"title={title}"] if fmt == "epub" else []
    return _pandoc(markdown, fmt, work, options), _EXT.get(fmt, fmt), fmt


def _place_pictures(conn, s: Settings, work: Path, markdown: str, mode: str) -> tuple[str, list[dict]]:
    """Copy the library pictures the text refers to into `work/images` and
    point the text at them. Returns the new text and what was placed."""
    placed: dict[str, dict] = {}

    def picture(match: re.Match) -> str:
        alt, target = match.group(1).strip(), match.group(2)
        if not target.startswith("asset://"):
            # Not from the library: never fetched or read. A web address stays as a link.
            if re.match(r"https?://", target):
                return f"[{alt or target}]({target})"
            return alt
        asset_id = target[len("asset://"):]
        if mode == "none":
            return f"*Picture: {alt}*" if alt else ""
        entry = placed.get(asset_id) or _place(conn, s, work, asset_id)
        if entry is None:
            return f"[missing image: {asset_id}]"
        placed[asset_id] = entry
        return f"![{alt}]({entry['file']})"

    def link(match: re.Match) -> str:
        row = assets.get(conn, match.group(2))
        if row is None:
            return match.group(1)
        return f"[{match.group(1)}]({s.portal_base_url}/files/assets/{row['id']})"

    text = _ASSET_LINK_RE.sub(link, _IMAGE_RE.sub(picture, markdown))
    return text, list(placed.values())


def _place(conn, s: Settings, work: Path, asset_id: str) -> dict | None:
    """Put one picture into `work/images`: figures as they are (PNG), page
    pictures as JPEG, because few programs can show WebP."""
    row = assets.get(conn, asset_id)
    if row is None or row["kind"] not in ("figure", "page", "thumb"):
        return None
    source = assets.path(s, row)
    if not source.is_file() or source.is_symlink():
        return None
    folder = work / "images"
    folder.mkdir(exist_ok=True)
    if source.suffix == ".png":
        name = f"images/{asset_id}.png"
        shutil.copyfile(source, work / name)
    else:
        name = f"images/{asset_id}.jpg"
        try:
            with Image.open(source) as image:
                image.convert("RGB").save(work / name, "JPEG", quality=88)
        except Exception:
            return None
    return {"asset_id": asset_id, "file": name, "job_id": row["job_id"], "page": row["page_no"],
            "caption": row["caption"] or ""}


def _every_picture(conn, s: Settings, work: Path, sources: list[str], have: set[str]) -> list[dict]:
    """Every figure and page picture of the source prints that is not placed yet."""
    more = []
    for job_id in sources:
        for row in conn.execute("SELECT id FROM assets WHERE job_id = ? AND kind IN ('figure', 'page')"
                                " ORDER BY kind, seq", (job_id,)).fetchall():
            if row["id"] not in have:
                entry = _place(conn, s, work, row["id"])
                if entry is not None:
                    more.append(entry)
    return more


def _originals(conn, s: Settings, sources: list[str]) -> list[dict]:
    found = []
    for job_id in sources:
        row, original = library.job_row(conn, job_id), library.original_file(s, job_id)
        if row is not None and original is not None:
            path, _, ext = original
            found.append({"job_id": job_id, "file": f"originals/{job_id}-{library.download_name(row, ext)}",
                          "path": path})
        mine = edits.saved(s, job_id) if row is not None else {}
        if mine:
            found.append({"job_id": job_id, "file": f"edits/{job_id}.json",
                          "data": json.dumps(mine, indent=2, ensure_ascii=False) + "\n"})
    return found


def _bundle(out: Path, work: Path, name: str, text: str, images: list[dict], originals: list[dict], title: str,
            fmt: str, req: ExportRequest, sources: list[str], conn) -> None:
    manifest = {
        "title": title, "format": fmt, "created_at": _now(), "request": req.request or "",
        "document": name, "source_job_ids": sources,
        "sources": [_source(conn, job_id) for job_id in sources],
        "images": images,
        "originals": [{"job_id": o["job_id"], "file": o["file"]} for o in originals if "path" in o],
        "edits": [{"job_id": o["job_id"], "file": o["file"]} for o in originals if "data" in o],
    }
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(name, text)
        for image in images:
            bundle.write(work / image["file"], image["file"])
        for original in originals:
            if "data" in original:           # the owner's edits, written out for the bundle
                bundle.writestr(original["file"], original["data"])
            else:
                bundle.write(original["path"], original["file"])
        bundle.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")


def _source(conn, job_id: str) -> dict:
    row = library.job_row(conn, job_id)
    return {"job_id": job_id, "title": row["title_edited"] or row["title"] or "", "job_name": row["job_name"] or "",
            "printed_at": row["received_at"] or "", "user": row["user_edited"] or row["user_name"] or ""}


def _pandoc(markdown: str, fmt: str, work: Path, options: list[str] | None = None) -> Path:
    out = work / f"pandoc.{_EXT.get(fmt, fmt)}"
    (work / "safe.lua").write_text(_SAFE_FILTER, encoding="utf-8")
    # Two steps. pandoc collects a document's pictures (reading files, fetching
    # addresses) before any filter runs, so the content is first only parsed
    # and filtered, in pandoc's sandbox where it can read nothing. The second
    # step writes the file from that result, which holds no picture but ours.
    steps = [
        (["pandoc", "--sandbox", "--from", _READER, "--to", "json", "--output", "safe.json",
          "--lua-filter", "safe.lua"], markdown.encode("utf-8"), work / "safe.json"),
        (["pandoc", "--from", "json", "--to", _WRITER.get(fmt, fmt), "--output", out.name,
          *_PANDOC.get(fmt, []), *(options or []), "safe.json"], None, out),
    ]
    for command, text, made in steps:
        try:
            done = subprocess.run(command, input=text, cwd=work, capture_output=True, timeout=PANDOC_TIMEOUT_S)
        except FileNotFoundError as exc:
            raise ExportError("pandoc is not installed, so this format cannot be made here.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ExportError(
                f"Converting to {fmt} took longer than {PANDOC_TIMEOUT_S} seconds and was stopped.") from exc
        if done.returncode != 0 or not made.is_file():
            reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise ExportError(f"Converting to {fmt} failed: {reason[-1] if reason else 'pandoc gave no reason'}")
    return out


def _html_page(markdown: str, title: str, work: Path, *, embed: bool) -> str:
    """A complete HTML page. With `embed`, the pictures are inside the page."""
    body = _pandoc(markdown, "html", work).read_text(encoding="utf-8")
    if embed:
        def inline(match: re.Match) -> str:
            path = work / match.group(1)
            kind = "png" if path.suffix == ".png" else "jpeg"
            return f'src="data:image/{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"'

        body = re.sub(r'src="(images/[A-Za-z0-9._-]+)"', inline, body)
    return ("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{escape(title)}</title>\n<style>\n{_PRINT_CSS.read_text(encoding='utf-8')}</style>\n"
            f"</head>\n<body>\n{body}</body>\n</html>\n")


def _pdf(html: str, work: Path, out: Path) -> None:
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    root = work.resolve().as_uri() + "/"

    class OnlyOurs(URLFetcher):
        """Reads the pictures placed in the work folder and nothing else."""

        def fetch(self, url, headers=None):
            if url.startswith("data:") or url.startswith(root + "images/"):
                return super().fetch(url, headers)
            raise ValueError(f"not fetched: {url}")

    try:
        HTML(string=html, base_url=root, url_fetcher=OnlyOurs(allowed_protocols=("file", "data"))).write_pdf(out)
    except Exception as exc:
        raise ExportError(f"Making the PDF failed: {type(exc).__name__}: {exc}") from exc


def _csv(sheet: Sheet) -> bytes:
    """UTF-8 with a byte-order mark, so that Excel reads the letters right."""
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow([_csv_cell(c) for c in sheet.columns])
    writer.writerows([_csv_cell(c) for c in row] for row in sheet.rows)
    return text.getvalue().encode("utf-8-sig")


def _csv_cell(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        return str(value)
    # A spreadsheet would run a cell that starts like a formula; the quote makes it text.
    if value[:1] in ("=", "@", "\t", "\r") or (value[:1] in ("+", "-") and not _NUMBER_RE.fullmatch(value.lstrip("+"))):
        return "'" + value
    return value


def _xlsx(sheets: list[Sheet], out: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    book.remove(book.active)
    used: set[str] = set()
    for number, sheet in enumerate(sheets, start=1):
        page = book.create_sheet(_sheet_name(sheet.name, number, used))
        for r, row in enumerate([sheet.columns, *sheet.rows], start=1):
            for c, value in enumerate(row, start=1):
                if value is not None and not isinstance(value, (str, int, float, bool)):
                    value = str(value)
                cell = page.cell(row=r, column=c, value=value)
                if isinstance(value, str) and value.startswith("="):
                    cell.data_type = "s"            # text that looks like a formula stays text
                if r == 1:
                    cell.font = Font(bold=True)
        page.freeze_panes = "A2"
    book.save(out)


def _sheet_name(name: str, number: int, used: set[str]) -> str:
    base = " ".join(re.sub(r"[\[\]:*?/\\']", " ", name or "").split())[:31].strip() or f"Sheet {number}"
    candidate, n = base, 1
    while candidate.lower() in used:
        n += 1
        candidate = f"{base[: 31 - len(str(n)) - 1]} {n}"
    used.add(candidate.lower())
    return candidate


def _content_tables(content: str | None, *, numbers: bool) -> list[Sheet]:
    """Every Markdown table in the text, as a sheet. With `numbers`, cells that
    are plainly numbers become numbers, so a spreadsheet can add them up."""
    lines = (content or "").splitlines()
    sheets, i = [], 0
    while i + 1 < len(lines):
        if "|" in lines[i] and _RULE_RE.match(lines[i + 1]) and "-" in lines[i + 1]:
            header = _cells(lines[i])
            rows, i = [], i + 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append([_number(c) if numbers else c for c in _cells(lines[i])])
                i += 1
            sheets.append(Sheet(f"Table {len(sheets) + 1}", header, rows))
        else:
            i += 1
    return sheets


def _cells(line: str) -> list[str]:
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def _number(text: str):
    if isinstance(text, str) and _NUMBER_RE.fullmatch(text):
        return float(text) if "." in text else int(text)
    return text


def _job_tables(conn, s: Settings, job_id: str, *, numbers: bool) -> list[Sheet]:
    """The tables found in a print, from the files kept for them."""
    sheets = []
    for row in conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind = 'table' ORDER BY seq", (job_id,)).fetchall():
        try:
            with open(assets.path(s, row), newline="", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        if rows:
            body = [[_number(c) if numbers else c for c in r] for r in rows[1:]]
            sheets.append(Sheet(f"Table {row['seq']} (page {row['page_no']})", rows[0], body))
    return sheets


# --- storing ------------------------------------------------------------------

def _known_jobs(conn, job_ids: list[str] | None) -> list[str]:
    """The ids that are prints in the library, in the order given, each once."""
    known = []
    for job_id in job_ids or []:
        if isinstance(job_id, str) and layout.is_job_id(job_id) and job_id not in known \
                and conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone():
            known.append(job_id)
    return known


def _store(conn, s: Settings, made: Path, filename: str, title: str, fmt: str, sources: list[str],
           request: str | None, created_by: str) -> ExportResult:
    digest, size = hashlib.sha256(), 0
    with open(made, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            digest.update(piece)
            size += len(piece)
    export_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
    folder = layout.exports_dir(s) / export_id
    folder.mkdir(parents=True)
    try:
        tmp = folder / f".{filename}.tmp"
        shutil.copyfile(made, tmp)
        os.replace(tmp, folder / filename)
        created = _now()
        # The files are the truth: this note is what `ai-print-knowledge-server reindex` reads to list the export again.
        (folder / NOTE_NAME).write_text(json.dumps({
            "id": export_id, "created_at": created, "title": title, "format": fmt, "filename": filename,
            "source_job_ids": sources, "request": request, "created_by": created_by}, indent=2) + "\n")
        conn.execute(
            "INSERT INTO exports(id, created_at, title, format, filename, path, size_bytes, sha256, source_job_ids,"
            " request, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (export_id, created, title, fmt, filename, f"exports/{export_id}/{filename}", size, digest.hexdigest(),
             json.dumps(sources), request, created_by))
        conn.commit()
    except BaseException:
        conn.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return ExportResult(export_id, filename, fmt, size,
                        f"{s.portal_base_url}/files/exports/{export_id}/{quote(filename)}",
                        f"{s.portal_base_url}/exports/{export_id}")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
