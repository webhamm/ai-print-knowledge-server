"""File downloads. Routes take ids only; the id is checked against the
database and the path is built from the id, so nothing in a URL reaches the
filesystem as a path."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from .. import library
from ..config import Settings
from .deps import get_conn, get_settings

router = APIRouter()


@router.get("/jobs/{job_id}/original")
def original(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
             s: Settings = Depends(get_settings)) -> FileResponse:
    row = library.job_row(conn, job_id)
    found = library.original_file(s, job_id) if row is not None else None
    if found is None:
        raise HTTPException(404, "No such file.")
    path, media_type, ext = found
    return FileResponse(path, media_type=media_type, filename=library.download_name(row, ext))


@router.get("/jobs/{job_id}/document.pdf")
def document_pdf(job_id: str, conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)) -> FileResponse:
    row = library.job_row(conn, job_id)
    path = library.document_pdf(s, job_id) if row is not None else None
    if path is None:
        raise HTTPException(404, "No such file.")
    return FileResponse(path, media_type="application/pdf", filename=library.download_name(row, "pdf"),
                        content_disposition_type="inline")
