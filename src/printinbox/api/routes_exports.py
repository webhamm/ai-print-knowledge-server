"""Exports over REST: make one, list them, look one up, delete one."""
from __future__ import annotations

import sqlite3
from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import export
from ..config import Settings
from .deps import get_conn, get_settings, require_admin

router = APIRouter()


class SheetIn(BaseModel):
    name: str = ""
    columns: list[Any]
    rows: list[list[Any]] = Field(default_factory=list)


class ExportIn(BaseModel):
    format: str
    title: str = ""
    content: str | None = None
    sheets: list[SheetIn] | None = None
    data: Any = None
    source_job_ids: list[str] = Field(default_factory=list)
    include_assets: Literal["none", "referenced", "all"] = "referenced"
    include_originals: bool = False
    filename: str | None = None
    request: str | None = None


@router.post("/exports")
def create(body: ExportIn, conn: sqlite3.Connection = Depends(get_conn),
           s: Settings = Depends(get_settings)) -> dict:
    sheets = [export.Sheet(sheet.name, [str(c) for c in sheet.columns], sheet.rows) for sheet in body.sheets or []]
    try:
        made = export.create_export(conn, s, export.ExportRequest(
            format=body.format, title=body.title, content=body.content, sheets=sheets or None, data=body.data,
            source_job_ids=body.source_job_ids, include_assets=body.include_assets,
            include_originals=body.include_originals, filename=body.filename, request=body.request,
            created_by="portal"))
    except export.ExportError as exc:
        raise HTTPException(400, str(exc)) from exc
    return asdict(made)


@router.get("/exports")
def list_exports(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> dict:
    return export.list_exports(conn, s, limit=limit, offset=offset)


@router.get("/exports/{export_id}")
def get(export_id: str, conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> dict:
    record = export.get(conn, s, export_id)
    if record is None:
        raise HTTPException(404, "No such export.")
    return record


@router.delete("/exports/{export_id}", dependencies=[Depends(require_admin)])
def delete(export_id: str, conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)) -> dict:
    if not export.delete(conn, s, export_id):
        raise HTTPException(404, "No such export.")
    return {"deleted": export_id}
