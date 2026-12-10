"""REST: jobs, search, status."""
from __future__ import annotations

import os
import secrets
import sqlite3

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse

from .. import edits, inbox, layout, library
from ..config import Settings
from .deps import get_conn, get_embed, get_settings, require_admin, require_same_site

router = APIRouter()


def _job_or_404(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
    row = library.job_row(conn, job_id)
    if row is None:
        raise HTTPException(404, "No such print job.")
    return row


@router.get("/jobs")
def list_jobs(q: str | None = None, user: str | None = None, status: str | None = None,
              date_from: str | None = None, date_to: str | None = None,
              limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0),
              conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> dict:
    return library.list_prints(conn, s, limit=limit, offset=offset, name_contains=q, user=user,
                               date_from=date_from, date_to=date_to, status=status)


@router.post("/jobs", status_code=202, dependencies=[Depends(require_same_site)])
def upload_job(file: UploadFile = File(...), user: str = Form(""), name: str | None = Form(None),
               s: Settings = Depends(get_settings)) -> dict:
    """Add a file as if it had been printed (for testing without a printer)."""
    inbox_dir = layout.inbox_dir(s)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    tmp = inbox_dir / f".upload-{secrets.token_hex(8)}"
    try:
        size = 0
        with open(tmp, "wb") as out:
            while block := file.file.read(1 << 20):
                size += len(block)
                if size > s.max_job_bytes:
                    raise HTTPException(413, f"The file is larger than the limit of {s.max_job_bytes} bytes.")
                out.write(block)
        # The client's file name is kept only as the job's display name.
        shown = name or (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1]
        job_id = inbox.submit(s, tmp, job_name=shown, user_name=user)
    finally:
        if tmp.exists():
            os.unlink(tmp)
    return {"job_id": job_id, "status": "received"}


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)) -> dict:
    detail = library.get_job(conn, s, job_id)
    if detail is None:
        raise HTTPException(404, "No such print job.")
    return detail


@router.get("/jobs/{job_id}/markdown")
def job_markdown(job_id: str, resolve: bool = False, conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)) -> PlainTextResponse:
    _job_or_404(conn, job_id)
    text = edits.document_markdown(conn, s, job_id)
    if text is not None and resolve:
        text = library.resolve_asset_links(text, s.portal_base_url)
    if text is None:
        raise HTTPException(404, "This job has no text yet.")
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.get("/jobs/{job_id}/chunks")
def job_chunks(job_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    _job_or_404(conn, job_id)
    return {"chunks": library.list_chunks(conn, job_id)}


@router.get("/jobs/{job_id}/assets")
def job_assets(job_id: str, kind: str | None = None, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)) -> dict:
    _job_or_404(conn, job_id)
    return {"assets": library.list_assets(conn, s, job_id, kind)}


@router.post("/jobs/{job_id}/reprocess", status_code=202, dependencies=[Depends(require_admin)])
def reprocess(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)) -> dict:
    try:
        found = library.reprocess_job(conn, s, job_id)
    except library.Busy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "No such print job.")
    return {"job_id": job_id, "status": "received"}


@router.post("/jobs/{job_id}/recaption", status_code=202, dependencies=[Depends(require_admin)])
def recaption(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)) -> dict:
    """Queue the pictures that were left out or given up on to be described again."""
    queued = library.recaption_job(conn, s, job_id)
    if queued is None:
        raise HTTPException(404, "No such print job.")
    return {"job_id": job_id, "queued": queued}


@router.delete("/jobs/{job_id}", dependencies=[Depends(require_admin)])
def delete(job_id: str, conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> dict:
    try:
        found = library.delete_job(conn, s, job_id)
    except library.Busy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "No such print job.")
    return {"deleted": job_id}


@router.get("/search")
def search(q: str = "", limit: int = 8, kinds: str | None = None, date_from: str | None = None,
           date_to: str | None = None, user: str | None = None, job_ids: str | None = None,
           include_duplicates: bool = False, conn: sqlite3.Connection = Depends(get_conn),
           s: Settings = Depends(get_settings), embed_client=Depends(get_embed)) -> dict:
    return library.search(
        conn, s, q, client=embed_client, limit=max(1, min(limit, 25)),
        kinds=[k for k in kinds.split(",") if k] if kinds else None,
        job_ids=[j for j in job_ids.split(",") if j] if job_ids else None,
        date_from=date_from, date_to=date_to, user=user, include_duplicates=include_duplicates,
    )


@router.get("/status")
def status(conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> JSONResponse:
    return JSONResponse(library.status(conn, s))
