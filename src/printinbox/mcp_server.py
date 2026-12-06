"""The MCP server: how Hermes searches what was printed and makes files from it.

Nine tools over streamable HTTP at `/mcp`. They are thin: searching, reading
and exporting are done by `library` and `export`, the same code the portal
uses. A failure the caller can do something about comes back as a short
message (`No print with id …`); anything else is logged here and reaches the
caller only as "Error executing tool <name>".

The endpoint has no password. It answers only when it is addressed as this
machine (`127.0.0.1` or `localhost`), and the container publishes its port on
the loopback address alone.
"""
from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any, Iterator, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from PIL import Image as PILImage
from pydantic import BaseModel, Field

from . import assets, db, export, layout, library, localtime
from .config import Settings
from .embed import EmbedClient
from .markdown import apply_caption, link_assets

PORT = 8632
SEARCH_MAX = 25                 # hits one search may return
LIST_MAX = 100
PAGE_MIN_CHARS, PAGE_MAX_CHARS = 200, 100_000     # how much of a document one get_print call may return
PAGE_PICTURES_MAX = 20          # a longer document's page pictures are not listed one by one
TABLE_MAX_ROWS = 500
IMAGE_MAX_SIDE = 1568           # px; what a vision model is given
# One request to the endpoint. A file handed to publish_file travels inside it as base64,
# so files up to about 35 MB fit; a larger one has to be made by create_export instead.
MAX_BODY_BYTES = 48 * 2**20

INSTRUCTIONS = (
    "Print Inbox holds every document sent to the household's virtual printer: its text, tables, pictures "
    "(each with a description) and the original file. Search before answering a question about something "
    "that was printed, and say where each fact comes from (document name, date, page). To put a picture into "
    "an export, write ![caption](asset://<asset_id>) in the Markdown. Give download_url to the user exactly "
    "as a tool returns it. Times are on the household's own clock and name their time zone; date_from and "
    "date_to are days on that clock."
)

_JOB_KEYS = ("job_id", "job_name", "title", "user", "client_host", "printed_at", "pages", "status",
             "caption_status", "portal_url")
_METADATA_KEYS = (*_JOB_KEYS, "client_ip", "error", "duplicate_of", "source_format", "size_bytes", "parse_engine",
                  "ocr_used", "counts", "original_url", "pdf_url")
_ASSET_KEYS = ("asset_id", "job_id", "kind", "page", "caption", "description", "visible_text", "url")
_EXPORT_KEYS = ("export_id", "title", "format", "filename", "created_at", "size_bytes", "download_url")
_STATUS_KEYS = ("queue_depth", "processing", "failed", "last_job_at", "vision_ok", "embeddings_ok", "disk_free_gb")
_READABLE = ("figure", "table", "page", "thumb")
_TIME_KEYS = ("printed_at", "created_at", "last_job_at")

Kind = Literal["text", "table", "image", "page"]
Assets = Literal["none", "referenced", "all"]


class SheetArg(BaseModel):
    """One table for a csv or xlsx export."""
    name: str = ""
    columns: list[Any]
    rows: list[list[Any]] = Field(default_factory=list)


def build_server(s: Settings, embed_client: EmbedClient | None = None) -> MCPServer:
    conn = db.connect(s.db_path)
    try:
        db.migrate(conn, embed_dim=s.embed_dim)
    finally:
        conn.close()
    embedder = embed_client or EmbedClient(s)
    server = MCPServer("printinbox", instructions=INSTRUCTIONS)

    @server.tool(description="Find passages, tables and pictures in everything that was printed; use it first for "
                             "any question about a printed document.")
    def search_prints(query: str, limit: int = 8, kinds: list[Kind] | None = None, date_from: str | None = None,
                      date_to: str | None = None, user: str | None = None, job_ids: list[str] | None = None,
                      include_duplicates: bool = False) -> dict:
        with _db(s) as conn:
            return _local(library.search(
                conn, s, query, client=embedder, limit=max(1, min(int(limit), SEARCH_MAX)), kinds=kinds,
                date_from=date_from, date_to=date_to, user=user, job_ids=job_ids,
                include_duplicates=include_duplicates))

    @server.tool(description="List print jobs, newest first, when the user asks what was printed, by whom or when.")
    def list_prints(limit: int = 20, offset: int = 0, name_contains: str | None = None, user: str | None = None,
                    date_from: str | None = None, date_to: str | None = None, status: str | None = None) -> dict:
        with _db(s) as conn:
            listing = library.list_prints(conn, s, limit=max(1, min(int(limit), LIST_MAX)), offset=max(0, int(offset)),
                                          name_contains=name_contains, user=user, date_from=date_from,
                                          date_to=date_to, status=status)
        return _local({"total": listing["total"], "jobs": [_only(job, _JOB_KEYS) for job in listing["jobs"]]})

    @server.tool(description="Read one printed document as Markdown, whole or a range of pages; when next_cursor "
                             "is not null, call again with it for the rest.")
    def get_print(job_id: str, page_from: int | None = None, page_to: int | None = None, max_chars: int = 20000,
                  cursor: str | None = None) -> dict:
        with _db(s) as conn:
            detail = library.get_job(conn, s, job_id)
            if detail is None:
                raise ToolError(f"No print with id {job_id}")
            ranged = page_from is not None or page_to is not None
            first, last = max(1, page_from or 1), page_to if page_to is not None else 10**9
            text = _pages_markdown(conn, s, job_id, first, last) if ranged else library.read_markdown(s, job_id)
            if text is None:
                if detail["status"] == "failed":
                    raise ToolError(f"This print could not be read: {detail['error'] or 'no reason was recorded'}")
                raise ToolError(f"This print has not been read yet (status: {detail['status_label']}). "
                                "Try again in a minute; inbox_status shows what is waiting.")
            rows = conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind IN ('figure', 'table', 'page')"
                                " ORDER BY kind, seq", (job_id,)).fetchall()
        if ranged:
            rows = [r for r in rows if first <= (r["page_no"] or 0) <= last]
        if sum(r["kind"] == "page" for r in rows) > PAGE_PICTURES_MAX:
            rows = [r for r in rows if r["kind"] != "page"]
        start, end = _window(text, cursor, max_chars)
        return {
            "metadata": _local(_only(detail, _METADATA_KEYS)),
            "markdown": text[start:end],
            "assets": [_only(library.asset_dict(s, r), ("asset_id", "kind", "page", "caption", "url")) for r in rows],
            "next_cursor": str(end) if end < len(text) else None,
        }

    @server.tool(description="Look at one picture, table or page of a print: its description and, for a table, its "
                             "rows; with_image also attaches the picture itself (a page's id is <job_id>-p<page as "
                             "4 digits>).")
    def get_asset(asset_id: str, with_image: bool = False):
        with _db(s) as conn:
            row = assets.get(conn, asset_id)
            if row is None or row["kind"] not in _READABLE:
                raise ToolError(f"No asset with id {asset_id}")
            info = _only(library.asset_dict(s, row), _ASSET_KEYS)
            if row["kind"] == "table":
                info.update(_table(s, row))
            # A table is a file of numbers; its picture is the page it is on.
            shown = row if row["kind"] != "table" else assets.get(
                conn, layout.asset_id(row["job_id"], "page", row["page_no"] or 1))
        picture = _picture(s, shown) if with_image and shown is not None else None
        if picture is None:
            return info
        return [json.dumps(info, ensure_ascii=False, indent=2), picture]

    @server.tool(description="Make a downloadable file (md, html, pdf, docx, txt, csv, xlsx, json, zip, odt, epub, "
                             "rtf, rst, latex, pptx) from Markdown, tables or data you wrote, and get its link.")
    def create_export(format: str, title: str, content: str | None = None, sheets: list[SheetArg] | None = None,
                      data: Any = None, source_job_ids: list[str] = [], include_assets: Assets = "referenced",
                      include_originals: bool = False, filename: str | None = None,
                      request: str | None = None) -> dict:
        tables = [export.Sheet(sheet.name, [str(c) for c in sheet.columns], sheet.rows) for sheet in sheets or []]
        with _db(s) as conn, _reported():
            return asdict(export.create_export(conn, s, export.ExportRequest(
                format=format, title=title, content=content, sheets=tables or None, data=data,
                source_job_ids=list(source_job_ids), include_assets=include_assets,
                include_originals=include_originals, filename=filename, request=request, created_by="hermes")))

    @server.tool(description="Convert one whole printed document to another format without retyping it, and get "
                             "the file's link.")
    def export_print(job_id: str, format: str, include_assets: Assets = "referenced",
                     include_originals: bool = False) -> dict:
        with _db(s) as conn, _reported():
            if library.job_row(conn, job_id) is None:
                raise ToolError(f"No print with id {job_id}")
            return asdict(export.export_print(conn, s, job_id, format, include_assets=include_assets,
                                              include_originals=include_originals, created_by="hermes"))

    @server.tool(description="Put a file you produced by your own means on the Exports page, in any format, and "
                             "get its link; pass its content as text or as content_base64.")
    def publish_file(filename: str, title: str, text: str | None = None, content_base64: str | None = None,
                     source_job_ids: list[str] = []) -> dict:
        if (text is None) == (content_base64 is None):
            raise ToolError("Pass the file's content as text or content_base64, one of the two.")
        if text is not None:
            data = text.encode("utf-8")
        else:
            try:
                data = base64.b64decode("".join(content_base64.split()), validate=True)
            except (binascii.Error, ValueError):
                raise ToolError("content_base64 is not valid base64.") from None
        with _db(s) as conn, _reported():
            return asdict(export.publish_file(conn, s, filename, data, title, list(source_job_ids)))

    @server.tool(description="List the files made so far, newest first, when the user asks for an earlier export "
                             "or its link.")
    def list_exports(limit: int = 20) -> dict:
        with _db(s) as conn:
            listing = export.list_exports(conn, s, limit=max(1, min(int(limit), LIST_MAX)))
        return _local({"exports": [_only(item, _EXPORT_KEYS) for item in listing["exports"]]})

    @server.tool(description="Check whether prints are still being read, whether any failed, and whether picture "
                             "descriptions and search by meaning are working.")
    def inbox_status() -> dict:
        with _db(s) as conn:
            return _local(_only(library.status(conn, s), _STATUS_KEYS))

    return server


def http_app(s: Settings, embed_client: EmbedClient | None = None):
    """The server as a web application: `/mcp`, one request at a time, no sessions kept."""
    local = ("127.0.0.1", "localhost", "[::1]")
    return build_server(s, embed_client).streamable_http_app(
        streamable_http_path="/mcp", json_response=True, stateless_http=True, max_request_body_size=MAX_BODY_BYTES,
        # Asked for under any other name (another device, or a web page playing a DNS trick): refused.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"{host}:*" for host in local] + list(local),
            allowed_origins=[f"http://{host}:*" for host in local] + [f"http://{host}" for host in local]),
    )


# --- helpers ------------------------------------------------------------------

@contextmanager
def _db(s: Settings) -> Iterator[sqlite3.Connection]:
    conn = db.connect(s.db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def _reported() -> Iterator[None]:
    """An export that cannot be made is something the caller can fix: pass the reason on."""
    try:
        yield
    except export.ExportError as exc:
        raise ToolError(str(exc)) from exc


def _only(record: dict, keys: tuple[str, ...]) -> dict:
    return {key: record[key] for key in keys}


def _local(result):
    """The same result with its times on the household's clock. Hermes repeats
    a time as it is given, so a UTC time would be read out as the local one."""
    if isinstance(result, dict):
        return {key: localtime.to_local(value) if key in _TIME_KEYS else _local(value)
                for key, value in result.items()}
    if isinstance(result, list):
        return [_local(item) for item in result]
    return result


def _window(text: str, cursor: str | None, max_chars: int) -> tuple[int, int]:
    """Where this call's part of the text starts and ends. The cursor is the
    position the last part ended at; a part ends between paragraphs when it can."""
    if cursor is not None and not cursor.isdigit():
        raise ToolError("cursor is not valid: pass next_cursor exactly as the last call returned it.")
    size = max(PAGE_MIN_CHARS, min(int(max_chars), PAGE_MAX_CHARS))
    start = min(int(cursor or 0), len(text))
    end = min(len(text), start + size)
    if end < len(text):
        for gap in ("\n\n", "\n", " "):
            at = text.rfind(gap, start + size // 2, end)
            if at != -1:
                end = at + len(gap)
                break
    return start, end


def _pages_markdown(conn: sqlite3.Connection, s: Settings, job_id: str, first: int, last: int) -> str | None:
    """The document's Markdown for pages `first` to `last`, put together from
    what was read on each page, with picture links and their descriptions as
    in document.md. None while the document has not been read."""
    from .pipeline import load_parsed          # brings in the parser; only needed here

    job_dir = layout.job_dir(s, job_id)
    if not (job_dir / "parsed.json").is_file():
        return None
    parsed = load_parsed(job_dir)
    from .parse import blocks_to_markdown

    text = link_assets(blocks_to_markdown([b for b in parsed.blocks if first <= b.page_no <= last]),
                       parsed.figures, job_id)
    for row in conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind = 'figure' AND caption_status = 'done'",
                            (job_id,)):
        description = row["description"] or ""
        text = apply_caption(text, row["id"], row["caption"] or description.split("\n")[0], description)
    return text


def _table(s: Settings, row) -> dict:
    """A table asset's header and rows, from the file kept for it."""
    try:
        with open(assets.path(s, row), newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    except (OSError, UnicodeDecodeError, csv.Error):
        return {"columns": [], "rows": []}
    out = {"columns": rows[0] if rows else [], "rows": rows[1:TABLE_MAX_ROWS + 1]}
    if len(rows) - 1 > TABLE_MAX_ROWS:
        out["rows_total"] = len(rows) - 1      # the rest is in the file at `url`
    return out


def _picture(s: Settings, row) -> Image | None:
    """The asset's picture for a vision model: no side longer than IMAGE_MAX_SIDE,
    a figure as PNG, a page as JPEG."""
    if row["kind"] not in ("figure", "page", "thumb"):
        return None
    path = assets.path(s, row)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        with PILImage.open(path) as image:
            image.load()
            if max(image.size) > IMAGE_MAX_SIDE:
                image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), PILImage.LANCZOS)
            out = io.BytesIO()
            if path.suffix == ".png":
                image.save(out, "PNG")
                return Image(data=out.getvalue(), format="png")
            image.convert("RGB").save(out, "JPEG", quality=85)
            return Image(data=out.getvalue(), format="jpeg")
    except Exception:
        return None
