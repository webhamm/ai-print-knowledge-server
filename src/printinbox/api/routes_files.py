"""File downloads. Routes take ids only; the id is checked against the
database and the path is built from the id, so nothing in a URL reaches the
filesystem as a path."""
from __future__ import annotations

import io
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from PIL import Image

from .. import assets, library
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


@router.get("/assets/{asset_id}")
def asset(asset_id: str, w: int | None = Query(None, ge=64, le=2000),
          conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> Response:
    """A page picture, figure or table file. `?w=` gives a picture at that width (never larger than it is)."""
    row = assets.get(conn, asset_id)
    path = assets.path(s, row) if row is not None else None
    if path is None or not path.is_file() or path.is_symlink():
        raise HTTPException(404, "No such file.")
    name = f"{asset_id}{path.suffix}"
    if row["kind"] == "table":
        return FileResponse(path, media_type="text/csv", filename=name)
    media_type = "image/png" if path.suffix == ".png" else "image/webp"
    headers = {"Cache-Control": "private, max-age=300"}
    with Image.open(path) as image:
        if w is None or w >= image.width:
            return FileResponse(path, media_type=media_type, filename=name, content_disposition_type="inline",
                                headers=headers)
        small = image.resize((w, max(1, round(image.height * w / image.width))), Image.LANCZOS)
    out = io.BytesIO()
    if path.suffix == ".png":
        small.save(out, "PNG")
    else:
        small.save(out, "WEBP", quality=80)
    headers["Content-Disposition"] = f'inline; filename="{name}"'
    return Response(out.getvalue(), media_type=media_type, headers=headers)
