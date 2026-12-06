"""Portal pages for changing a print: its details, its text, its pictures'
descriptions, undoing changes, and rewrites by the model.

Every form posts back here and is checked to come from the portal itself. A
refused change shows the same form again with the reason; a change made
elsewhere in the meantime shows the form filled in as the print now stands.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import drafts, edits, library
from ..config import Settings
from .deps import get_conn, get_settings, require_same_site
from .routes_ui import job_page_response, templates

router = APIRouter()
_same_site = [Depends(require_same_site)]


def _job(conn: sqlite3.Connection, s: Settings, job_id: str) -> dict:
    job = library.get_job(conn, s, job_id)
    if job is None:
        raise HTTPException(404, "No such print job.")
    return job


def _back(job_id: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/jobs/{job_id}{anchor}", status_code=303)


def _blank_is_none(value: str | None) -> str | None:
    return value if value and value.strip() else None


# --- details -----------------------------------------------------------------------

def _details_page(request: Request, conn, s, job_id: str, values: dict, base: str, *,
                  error: str | None = None, status_code: int = 200) -> HTMLResponse:
    mine = edits.details(conn, s, job_id)
    return templates.TemplateResponse(request, "edit.html", {
        "job": _job(conn, s, job_id), "values": values, "base": base, "error": error,
        "original": {"title": mine["original_title"], "user": mine["original_user"]},
        "all_tags": [t["tag"] for t in edits.all_tags(conn)],
    }, status_code=status_code)


def _values(mine: dict) -> dict:
    return {"title": mine["title"] if "title" in mine["edited_keys"] else "",
            "user": mine["user"] if "user" in mine["edited_keys"] else "",
            "tags": ", ".join(mine["tags"]), "notes": mine["notes"], "fields": list(mine["fields"].items())}


@router.get("/jobs/{job_id}/edit", response_class=HTMLResponse)
def edit_details_page(request: Request, job_id: str, conn: sqlite3.Connection = Depends(get_conn),
                      s: Settings = Depends(get_settings)) -> HTMLResponse:
    _job(conn, s, job_id)
    mine = edits.details(conn, s, job_id)
    return _details_page(request, conn, s, job_id, _values(mine), mine["updated_at"] or "")


@router.post("/jobs/{job_id}/edit", dependencies=_same_site)
def edit_details(request: Request, job_id: str, title: str = Form(""), user: str = Form(""), tags: str = Form(""),
                 notes: str = Form(""), field_name: list[str] = Form([]), field_value: list[str] = Form([]),
                 base: str = Form(""), conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    pairs = [(n.strip(), v.strip()) for n, v in zip(field_name, field_value + [""] * len(field_name)) if n.strip()]
    tag_list = [t for t in (part.strip() for part in tags.split(",")) if t]
    try:
        edits.update(conn, s, job_id, by="portal", base=base, title=_blank_is_none(title), user=_blank_is_none(user),
                     tags=tag_list or None, notes=_blank_is_none(notes), fields=dict(pairs) or None)
    except edits.Conflict as exc:
        return _details_page(request, conn, s, job_id, _values(exc.current), exc.current["updated_at"] or "",
                             error=f"{exc} Here is how it stands now; make your change again.", status_code=409)
    except edits.EditError as exc:
        values = {"title": title, "user": user, "tags": tags, "notes": notes, "fields": pairs}
        return _details_page(request, conn, s, job_id, values, base, error=str(exc), status_code=400)
    return _back(job_id)


# --- text --------------------------------------------------------------------------

def _text_page(request: Request, conn, s, job_id: str, text: str, base: str, *, error: str | None = None,
               status_code: int = 200) -> HTMLResponse:
    job = _job(conn, s, job_id)
    return templates.TemplateResponse(request, "edit_text.html", {
        "job": job, "text": text, "base": base, "error": error, "pages": job["pages"],
    }, status_code=status_code)


@router.get("/jobs/{job_id}/text/edit", response_class=HTMLResponse)
def edit_text_page(request: Request, job_id: str, conn: sqlite3.Connection = Depends(get_conn),
                   s: Settings = Depends(get_settings)) -> HTMLResponse:
    _job(conn, s, job_id)
    try:
        edits.text_range(conn, s, job_id)
    except edits.EditError as exc:
        return job_page_response(request, conn, s, job_id, error=str(exc), status_code=400)
    return _text_page(request, conn, s, job_id, edits.editor_text(conn, s, job_id),
                      edits.details(conn, s, job_id)["updated_at"] or "")


@router.post("/jobs/{job_id}/text", dependencies=_same_site)
def edit_text(request: Request, job_id: str, text: str = Form(""), base: str = Form(""),
              conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    try:
        edits.update(conn, s, job_id, by="portal", base=base, text=text.replace("\r\n", "\n"))
    except edits.Conflict as exc:
        return _text_page(request, conn, s, job_id, edits.editor_text(conn, s, job_id),
                          exc.current["updated_at"] or "", status_code=409,
                          error=f"{exc} Here is the text as it is now; make your change again.")
    except edits.EditError as exc:
        return _text_page(request, conn, s, job_id, text, base, error=str(exc), status_code=400)
    return _back(job_id, "#text")


# --- pictures ------------------------------------------------------------------------

def _picture(conn, s, job_id: str, asset_id: str) -> dict:
    found = next((a for a in library.list_assets(conn, s, job_id, "figure") if a["asset_id"] == asset_id), None)
    if found is None:
        raise HTTPException(404, "This print has no such picture.")
    return found


def _picture_page(request: Request, conn, s, job_id: str, asset_id: str, values: dict, base: str, *,
                  error: str | None = None, status_code: int = 200) -> HTMLResponse:
    row = conn.execute("SELECT caption, description FROM assets WHERE id = ?", (asset_id,)).fetchone()
    return templates.TemplateResponse(request, "edit_picture.html", {
        "job": _job(conn, s, job_id), "picture": _picture(conn, s, job_id, asset_id), "values": values,
        "original": {"caption": row["caption"] if row else "", "description": row["description"] if row else ""},
        "base": base, "error": error,
    }, status_code=status_code)


@router.get("/jobs/{job_id}/pictures/{asset_id}/edit", response_class=HTMLResponse)
def edit_picture_page(request: Request, job_id: str, asset_id: str, conn: sqlite3.Connection = Depends(get_conn),
                      s: Settings = Depends(get_settings)) -> HTMLResponse:
    _job(conn, s, job_id)
    mine = edits.details(conn, s, job_id)
    words = mine["pictures"].get(asset_id, {})
    _picture(conn, s, job_id, asset_id)
    values = {"caption": words.get("caption", ""), "description": words.get("description", "")}
    return _picture_page(request, conn, s, job_id, asset_id, values, mine["updated_at"] or "")


@router.post("/jobs/{job_id}/pictures/{asset_id}", dependencies=_same_site)
def edit_picture(request: Request, job_id: str, asset_id: str, caption: str = Form(""), description: str = Form(""),
                 base: str = Form(""), conn: sqlite3.Connection = Depends(get_conn),
                 s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    _picture(conn, s, job_id, asset_id)
    try:
        edits.update(conn, s, job_id, by="portal", base=base,
                     pictures={asset_id: {"caption": caption, "description": description}})
    except edits.EditError as exc:
        values = {"caption": caption, "description": description}
        current = exc.current["updated_at"] if isinstance(exc, edits.Conflict) else base
        return _picture_page(request, conn, s, job_id, asset_id, values, current or "", error=str(exc),
                             status_code=409 if isinstance(exc, edits.Conflict) else 400)
    return _back(job_id, f"#asset-{asset_id}")


# --- revert and undo -------------------------------------------------------------------

_REVERTIBLE = ("title", "user", "tags", "notes", "fields", "text")


@router.post("/jobs/{job_id}/revert", dependencies=_same_site)
def revert(request: Request, job_id: str, what: str = Form(...), base: str = Form(""),
           conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    if what in _REVERTIBLE:
        change = {what: None}
    elif what.startswith("picture:"):
        change = {"pictures": {what.split(":", 1)[1]: None}}
    else:
        raise HTTPException(400, "Nothing by that name can be put back.")
    try:
        edits.update(conn, s, job_id, by="portal", base=base or None, **change)
    except edits.EditError as exc:
        return job_page_response(request, conn, s, job_id, error=str(exc),
                                 status_code=409 if isinstance(exc, edits.Conflict) else 400)
    return _back(job_id)


@router.post("/jobs/{job_id}/undo", dependencies=_same_site)
def undo(request: Request, job_id: str, n: int = Form(...), base: str = Form(""),
         conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    try:
        edits.undo(conn, s, job_id, n, by="portal", base=base or None)
    except edits.EditError as exc:
        return job_page_response(request, conn, s, job_id, error=str(exc),
                                 status_code=409 if isinstance(exc, edits.Conflict) else 400)
    return _back(job_id, "#history")


# --- rewrites ---------------------------------------------------------------------------

def _draft_page(request: Request, conn, s, job_id: str, draft_id: str, *, error: str | None = None,
                status_code: int = 200) -> HTMLResponse:
    try:
        draft = drafts.get(conn, s, job_id, draft_id)
    except edits.NotFound as exc:
        raise HTTPException(404, "No such rewrite.") from exc
    return templates.TemplateResponse(request, "draft.html", {
        "job": _job(conn, s, job_id), "draft": draft, "error": error,
        "base": edits.details(conn, s, job_id)["updated_at"] or "",
    }, status_code=status_code)


def _page_number(value: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    if not value.isdigit():
        raise edits.EditError(f"{value!r} is not a page number.")
    return int(value)


@router.post("/jobs/{job_id}/drafts", dependencies=_same_site)
def ask_for_rewrite(request: Request, job_id: str, instruction: str = Form(""), page_from: str = Form(""),
                    page_to: str = Form(""), conn: sqlite3.Connection = Depends(get_conn),
                    s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    try:
        draft = drafts.create(conn, s, job_id, instruction, page_from=_page_number(page_from),
                              page_to=_page_number(page_to))
    except edits.EditError as exc:
        return job_page_response(request, conn, s, job_id, error=str(exc), status_code=400)
    return RedirectResponse(f"/jobs/{job_id}/drafts/{draft['id']}", status_code=303)


@router.get("/jobs/{job_id}/drafts/{draft_id}", response_class=HTMLResponse)
def draft_page(request: Request, job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)) -> HTMLResponse:
    return _draft_page(request, conn, s, job_id, draft_id)


@router.post("/jobs/{job_id}/drafts/{draft_id}/keep", dependencies=_same_site)
def keep_draft(request: Request, job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    try:
        drafts.keep(conn, s, job_id, draft_id)
    except edits.NotFound as exc:
        raise HTTPException(404, "No such rewrite.") from exc
    except edits.EditError as exc:
        return _draft_page(request, conn, s, job_id, draft_id, error=str(exc), status_code=400)
    return _back(job_id, "#text")


@router.post("/jobs/{job_id}/drafts/{draft_id}/discard", dependencies=_same_site)
def discard_draft(job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
                  s: Settings = Depends(get_settings)):
    _job(conn, s, job_id)
    try:
        drafts.discard(conn, s, job_id, draft_id)
    except edits.NotFound as exc:
        raise HTTPException(404, "No such rewrite.") from exc
    return _back(job_id, "#text")
