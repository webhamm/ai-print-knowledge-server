"""Server-rendered pages."""
from __future__ import annotations

import csv
import io
import itertools
import sqlite3
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup

from .. import drafts, edits, export, layout, library
from ..config import Settings
from .deps import get_conn, get_embed, get_settings, require_admin, require_same_site

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# html=False: anything that looks like HTML in a printed document is shown as text.
_markdown = MarkdownIt("commonmark", {"html": False}).enable("table")
# An export's preview shows no pictures: a file handed over with publish_file could point at any address.
_preview_markdown = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
PREVIEW_BYTES = 200_000
PREVIEW_ROWS = 200
_PREVIEW_AS_TEXT = ("md", "txt", "json", "csv", "rst", "tex")


def _when(iso: str) -> str:
    return iso[:16].replace("T", " ") + " UTC" if iso else ""


def _filesize(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


templates.env.filters["when"] = _when
templates.env.filters["filesize"] = _filesize
templates.env.filters["ago"] = library.ago_text


def _export_item(conn: sqlite3.Connection, record: dict) -> dict:
    """An export's record plus what the pages link to: its file and the prints it was made from."""
    sources = []
    for job_id in record["source_job_ids"]:
        row = library.job_row(conn, job_id)
        if row is not None:                      # a print deleted since then gets no link
            sources.append({"job_id": job_id, "title": row["title"] or row["job_name"] or "Untitled"})
    return {**record, "sources": sources,
            "path": f"/files/exports/{record['export_id']}/{quote(record['filename'])}"}


def _preview(s: Settings, record: dict) -> dict:
    """What the export's page shows of the file. Text is shown as text; HTML and
    PDF are shown by the browser from the download route, HTML sandboxed."""
    try:
        path = export.file_path(s, record)
    except ValueError:
        return {"kind": "missing"}
    if not path.is_file() or path.is_symlink():
        return {"kind": "missing"}
    ext = record["filename"].rsplit(".", 1)[-1]
    if ext in ("html", "pdf"):
        return {"kind": ext}
    if ext not in _PREVIEW_AS_TEXT:
        return {"kind": "none"}
    with open(path, "rb") as fh:
        raw = fh.read(PREVIEW_BYTES + 1)
    cut = len(raw) > PREVIEW_BYTES
    text = raw[:PREVIEW_BYTES].decode("utf-8-sig", "replace")
    if ext == "md":
        return {"kind": "markdown", "html": Markup(_preview_markdown.render(text)), "cut": cut}
    if ext == "csv":
        try:
            rows = list(itertools.islice(csv.reader(io.StringIO(text)), PREVIEW_ROWS + 1))
        except csv.Error:
            return {"kind": "text", "text": text, "cut": cut}
        return {"kind": "table", "rows": rows[:PREVIEW_ROWS], "cut": cut or len(rows) > PREVIEW_ROWS}
    return {"kind": "text", "text": text, "cut": cut}


def _card(s: Settings, job: dict) -> dict:
    """A job summary plus what the card shows while the job is still being worked on."""
    unfinished = job["status"] in library.UNFINISHED
    return {**job, "unfinished": unfinished, "thumb_url": library.thumb_url(s, job["job_id"]),
            "progress": library.progress_text(s, job["job_id"]) if unfinished else ""}


def _printer(s: Settings) -> dict:
    host = urlsplit(s.portal_base_url).hostname or "localhost"
    return {"name": s.printer_name, "host": host, "port": s.ipp_port,
            "ipp_url": f"ipp://{host}:{s.ipp_port}/ipp/print", "http_url": f"http://{host}:{s.ipp_port}/ipp/print"}


@router.get("/", response_class=HTMLResponse)
def index_page(request: Request, user: str = "", status: str = "", date_from: str = "", date_to: str = "",
               tag: list[str] = Query([]), page: int = 1, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)) -> HTMLResponse:
    per_page = 30
    page = max(1, page)
    tags = [t.strip().lower() for t in tag if t.strip()]
    listing = library.list_prints(conn, s, limit=per_page, offset=(page - 1) * per_page, user=user or None,
                                  status=status or None, date_from=date_from or None, date_to=date_to or None,
                                  tags=tags or None)
    filtered = bool(user or status or date_from or date_to or tags)
    return templates.TemplateResponse(request, "index.html", {
        "jobs": [_card(s, j) for j in listing["jobs"]], "total": listing["total"], "page": page,
        "pages": max(1, -(-listing["total"] // per_page)), "filtered": filtered,
        "filters": {"user": user, "status": status, "date_from": date_from, "date_to": date_to,
                    "tag": ", ".join(tags)},
        "tag_query": "".join(f"&tag={quote(t)}" for t in tags),
        "statuses": library.STATUS_LABELS, "all_tags": [t["tag"] for t in edits.all_tags(conn)],
    })


@router.get("/ui/jobs/{job_id}/card", response_class=HTMLResponse)
def job_card(request: Request, job_id: str, conn: sqlite3.Connection = Depends(get_conn),
             s: Settings = Depends(get_settings)) -> HTMLResponse:
    row = library.job_row(conn, job_id)
    if row is None:
        raise HTTPException(404, "No such print job.")
    return templates.TemplateResponse(request, "_job_card.html", {"job": _card(s, library.job_summary(s, row))})


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: str, conn: sqlite3.Connection = Depends(get_conn),
             s: Settings = Depends(get_settings)) -> HTMLResponse:
    return job_page_response(request, conn, s, job_id)


def change_what(labels: list[str]) -> str:
    """A change's details in words: "title, tags, text of pages 2–3"."""
    names = {"title": "title", "user": "who printed it", "tags": "tags", "notes": "notes", "fields": "fields"}
    words = [names[label] for label in labels if label in names]
    pages = sorted(int(label.split(":", 1)[1]) for label in labels if label.startswith("text:"))
    if pages:
        runs, start = [], pages[0]
        for prev, cur in zip(pages, pages[1:] + [None]):
            if cur != prev + 1:
                runs.append(f"{start}" if start == prev else f"{start}–{prev}")
                start = cur
        words.append(f"text of page{'s' if len(pages) > 1 else ''} {', '.join(runs)}")
    pictures = sum(label.startswith("picture:") for label in labels)
    if pictures:
        words.append("a picture's description" if pictures == 1 else f"{pictures} pictures' descriptions")
    return ", ".join(words)


def job_page_response(request: Request, conn: sqlite3.Connection, s: Settings, job_id: str, *,
                      error: str | None = None, status_code: int = 200) -> HTMLResponse:
    """The print's page, with `error` shown at the top when an action on it was refused."""
    job = library.get_job(conn, s, job_id)
    if job is None:
        raise HTTPException(404, "No such print job.")
    mine = edits.details(conn, s, job_id)
    changes = [{**c, "what": change_what(c["changed"])} for c in reversed(edits.history(s, job_id))]
    markdown = edits.document_markdown(conn, s, job_id)
    rendered = Markup(_markdown.render(library.resolve_asset_links(markdown))) if markdown else None
    pages = [{**page, "thumb_id": layout.asset_id(job_id, "thumb", page["page"])}
             for page in library.list_assets(conn, s, job_id, "page")]
    return templates.TemplateResponse(request, "job.html", {
        "job": _card(s, job), "text_html": rendered, "has_pdf": library.document_pdf(s, job_id) is not None,
        "pages": pages, "figures": library.list_assets(conn, s, job_id, "figure"),
        "has_original": library.original_file(s, job_id) is not None, "admin": bool(s.portal_admin_password),
        "exports": [_export_item(conn, record) for record in export.for_job(conn, s, job_id)],
        "quick_exports": QUICK_EXPORTS, "undescribed": library.recaption_count(conn, job_id),
        "d": mine, "base": mine["updated_at"] or "", "changes": changes, "job_id": job_id, "error": error,
        "notes_html": Markup(_markdown.render(mine["notes"])) if mine["notes"] else None,
        "drafts": [d for d in drafts.for_job(conn, s, job_id) if d["status"] != "kept"],
        "can_edit_text": job["status"] in edits.READY and markdown is not None,
    }, status_code=status_code)


QUICK_EXPORTS = [("md", "Markdown"), ("pdf", "PDF"), ("docx", "Word"), ("zip", "Zip with pictures and original")]


@router.post("/jobs/{job_id}/export", dependencies=[Depends(require_same_site)])
def quick_export(job_id: str, format: str = Form(...), conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)) -> RedirectResponse:
    """The whole print in another format, from a button on its page. The zip
    carries everything: the text, every picture and the file that was sent."""
    if library.job_row(conn, job_id) is None:
        raise HTTPException(404, "No such print job.")
    everything = format.strip().lower() == "zip"
    try:
        made = export.export_print(conn, s, job_id, format, include_assets="all" if everything else "referenced",
                                   include_originals=everything, created_by="portal")
    except export.ExportError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/exports/{made.export_id}", status_code=303)


@router.get("/exports", response_class=HTMLResponse)
def exports_page(request: Request, page: int = 1, conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)) -> HTMLResponse:
    per_page = 50
    page = max(1, page)
    listing = export.list_exports(conn, s, limit=per_page, offset=(page - 1) * per_page)
    return templates.TemplateResponse(request, "exports.html", {
        "exports": [_export_item(conn, record) for record in listing["exports"]], "total": listing["total"],
        "page": page, "pages": max(1, -(-listing["total"] // per_page)),
    })


@router.get("/exports/{export_id}", response_class=HTMLResponse)
def export_page(request: Request, export_id: str, conn: sqlite3.Connection = Depends(get_conn),
                s: Settings = Depends(get_settings)) -> HTMLResponse:
    record = export.get(conn, s, export_id)
    if record is None:
        raise HTTPException(404, "No such export.")
    return templates.TemplateResponse(request, "export.html", {
        "item": _export_item(conn, record), "preview": _preview(s, record),
    })


@router.post("/jobs/{job_id}/reprocess", dependencies=[Depends(require_admin)])
def reprocess(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)) -> RedirectResponse:
    try:
        found = library.reprocess_job(conn, s, job_id)
    except library.Busy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "No such print job.")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@router.post("/jobs/{job_id}/recaption", dependencies=[Depends(require_admin)])
def recaption(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)) -> RedirectResponse:
    if library.recaption_job(conn, s, job_id) is None:
        raise HTTPException(404, "No such print job.")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@router.post("/jobs/{job_id}/delete", dependencies=[Depends(require_admin)])
def delete(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
           s: Settings = Depends(get_settings)) -> RedirectResponse:
    try:
        found = library.delete_job(conn, s, job_id)
    except library.Busy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "No such print job.")
    return RedirectResponse("/", status_code=303)


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request, q: str = "", conn: sqlite3.Connection = Depends(get_conn),
                s: Settings = Depends(get_settings), embed_client=Depends(get_embed)) -> HTMLResponse:
    result = (library.search(conn, s, q, client=embed_client, limit=25) if q.strip()
              else {"mode": "keyword", "results": []})
    groups: dict[str, dict] = {}
    for hit in result["results"]:
        group = groups.setdefault(hit["job_id"], {"job_id": hit["job_id"], "title": hit["title"] or hit["job_name"],
                                                  "job_name": hit["job_name"], "user": hit["user"],
                                                  "printed_at": hit["printed_at"], "hits": []})
        group["hits"].append(hit)
    return templates.TemplateResponse(request, "search.html", {
        "q": q, "mode": result["mode"], "groups": list(groups.values()), "count": len(result["results"]),
    })


@router.get("/status", response_class=HTMLResponse)
def status_page(request: Request, conn: sqlite3.Connection = Depends(get_conn),
                s: Settings = Depends(get_settings)) -> HTMLResponse:
    return templates.TemplateResponse(request, "status.html", {
        "status": library.status(conn, s), "printer": _printer(s), "portal": s.portal_base_url,
    })
