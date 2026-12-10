"""File downloads. Routes take ids only; the id is checked against the
database and the path is built from the id, so nothing in a URL reaches the
filesystem as a path."""
from __future__ import annotations

import io
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from PIL import Image

from .. import assets, export, library
from ..config import Settings
from .deps import get_conn, get_settings

router = APIRouter()

_EXPORT_TYPES = {
    "txt": "text/plain", "md": "text/markdown", "html": "text/html", "csv": "text/csv", "rst": "text/x-rst",
    "tex": "text/x-tex", "pdf": "application/pdf", "json": "application/json", "zip": "application/zip",
    "rtf": "application/rtf", "epub": "application/epub+zip", "odt": "application/vnd.oasis.opendocument.text",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_SHOWN_IN_PAGE = ("html", "pdf")     # what `?inline=1` may show in the browser; everything else is a download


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


@router.get("/exports/{export_id}/{filename}")
def export_file(export_id: str, filename: str, inline: bool = False, conn: sqlite3.Connection = Depends(get_conn),
                s: Settings = Depends(get_settings)) -> FileResponse:
    """An export, under the one name it was recorded with. A download unless
    `?inline=1` asks for an HTML or PDF export to be shown; shown HTML is
    sandboxed, so nothing in it can run or reach the portal."""
    record = export.get(conn, s, export_id)
    if record is None or record["filename"] != filename:
        raise HTTPException(404, "No such file.")
    path = export.file_path(s, record)
    if not path.is_file() or path.is_symlink():
        raise HTTPException(404, "No such file.")
    ext = filename.rsplit(".", 1)[-1]
    shown = inline and ext in _SHOWN_IN_PAGE
    headers = {"X-Content-Type-Options": "nosniff"}
    if shown and ext == "html":
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(path, media_type=_EXPORT_TYPES.get(ext, "application/octet-stream"), filename=filename,
                        content_disposition_type="inline" if shown else "attachment", headers=headers)
