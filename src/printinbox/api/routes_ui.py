"""Server-rendered pages."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup

from .. import layout, library
from ..config import Settings
from .deps import get_conn, get_embed, get_settings, require_admin

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# html=False: anything that looks like HTML in a printed document is shown as text.
_markdown = MarkdownIt("commonmark", {"html": False}).enable("table")


def _when(iso: str) -> str:
    return iso[:16].replace("T", " ") + " UTC" if iso else ""


templates.env.filters["when"] = _when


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
               page: int = 1, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)) -> HTMLResponse:
    per_page = 30
    page = max(1, page)
    listing = library.list_prints(conn, s, limit=per_page, offset=(page - 1) * per_page, user=user or None,
                                  status=status or None, date_from=date_from or None, date_to=date_to or None)
    filtered = bool(user or status or date_from or date_to)
    return templates.TemplateResponse(request, "index.html", {
        "jobs": [_card(s, j) for j in listing["jobs"]], "total": listing["total"], "page": page,
        "pages": max(1, -(-listing["total"] // per_page)), "filtered": filtered,
        "filters": {"user": user, "status": status, "date_from": date_from, "date_to": date_to},
        "statuses": library.STATUS_LABELS,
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
    job = library.get_job(conn, s, job_id)
    if job is None:
        raise HTTPException(404, "No such print job.")
    markdown = library.read_markdown(s, job_id)
    rendered = Markup(_markdown.render(library.resolve_asset_links(markdown))) if markdown else None
    pages = [{**page, "thumb_id": layout.asset_id(job_id, "thumb", page["page"])}
             for page in library.list_assets(conn, s, job_id, "page")]
    return templates.TemplateResponse(request, "job.html", {
        "job": _card(s, job), "text_html": rendered, "has_pdf": library.document_pdf(s, job_id) is not None,
        "pages": pages, "figures": library.list_assets(conn, s, job_id, "figure"),
        "has_original": library.original_file(s, job_id) is not None, "admin": bool(s.portal_admin_password),
    })


@router.post("/jobs/{job_id}/reprocess", dependencies=[Depends(require_admin)])
def reprocess(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)) -> RedirectResponse:
    if not library.reprocess_job(conn, s, job_id):
        raise HTTPException(404, "No such print job.")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@router.post("/jobs/{job_id}/delete", dependencies=[Depends(require_admin)])
def delete(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
           s: Settings = Depends(get_settings)) -> RedirectResponse:
    if not library.delete_job(conn, s, job_id):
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
