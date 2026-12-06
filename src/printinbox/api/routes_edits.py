"""REST: the owner's edits to a print, its history of changes, tags, and rewrites by the model."""
from __future__ import annotations

import sqlite3
from typing import Callable

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import drafts, edits
from ..config import Settings
from .deps import get_conn, get_settings, require_same_site

router = APIRouter()
_same_site = [Depends(require_same_site)]
_DETAILS = ("title", "user", "tags", "add_tags", "remove_tags", "notes", "fields", "pictures", "text")
_PAGES = ("page_from", "page_to")


def _answer(work: Callable[[], object], status: int = 200):
    """Run an edit. A refused one is 400, with the current values and 409 for a
    conflict; an unknown print or draft is 404."""
    try:
        result = work()
    except edits.Conflict as exc:
        return JSONResponse({"detail": str(exc), "current": exc.current}, status_code=409)
    except edits.NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except edits.EditError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(result, status_code=status) if status != 200 else result


def _page(body: dict, key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(400, f"{key} must be a page number.")
    return value


def _known(conn: sqlite3.Connection, s: Settings, job_id: str) -> None:
    edits.details(conn, s, job_id)          # raises NotFound for anything that is not a stored print


@router.patch("/jobs/{job_id}", dependencies=_same_site)
def edit_job(job_id: str, body: dict = Body(...), conn: sqlite3.Connection = Depends(get_conn),
             s: Settings = Depends(get_settings)):
    """Change any of `title`, `user`, `tags`, `add_tags`, `remove_tags`, `notes`, `fields`, `pictures`
    and `text` (with `page_from`/`page_to`). A key given as null puts the machine's value back;
    `base` is the `updated_at` the change starts from."""
    unknown = sorted(set(body) - {*_DETAILS, *_PAGES, "base"})
    if unknown:
        raise HTTPException(400, f"Unknown field: {unknown[0]}")
    if body.get("text") is not None and not isinstance(body["text"], str):
        raise HTTPException(400, "text must be Markdown text.")
    for key in ("tags", "add_tags", "remove_tags"):
        if body.get(key) is not None and not isinstance(body[key], list):
            raise HTTPException(400, f"{key} must be a list of tags.")
    changes = {key: body[key] for key in _DETAILS if key in body}
    for key in ("add_tags", "remove_tags"):
        changes[key] = changes.get(key) or ()
    base = body.get("base")
    page_from, page_to = _page(body, "page_from"), _page(body, "page_to")
    return _answer(lambda: edits.update(conn, s, job_id, by="portal", base=base, page_from=page_from,
                                        page_to=page_to, **changes))


@router.get("/jobs/{job_id}/history")
def job_history(job_id: str, conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)):
    def work():
        _known(conn, s, job_id)
        return edits.history(s, job_id)
    return _answer(work)


@router.post("/jobs/{job_id}/undo", dependencies=_same_site)
def undo_change(job_id: str, body: dict = Body(...), conn: sqlite3.Connection = Depends(get_conn),
                s: Settings = Depends(get_settings)):
    n = body.get("n")
    if isinstance(n, bool) or not isinstance(n, int):
        raise HTTPException(400, "n must be the number of a change.")
    return _answer(lambda: edits.undo(conn, s, job_id, n, by="portal", base=body.get("base")))


@router.get("/tags")
def list_tags(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict]:
    return edits.all_tags(conn)


@router.post("/jobs/{job_id}/drafts", dependencies=_same_site)
def ask_for_rewrite(job_id: str, body: dict = Body(...), conn: sqlite3.Connection = Depends(get_conn),
                    s: Settings = Depends(get_settings)):
    instruction = body.get("instruction")
    if not isinstance(instruction, str):
        raise HTTPException(400, "Say how the text should be rewritten.")
    page_from, page_to = _page(body, "page_from"), _page(body, "page_to")
    return _answer(lambda: drafts.create(conn, s, job_id, instruction, page_from=page_from, page_to=page_to),
                   status=202)


@router.get("/jobs/{job_id}/drafts")
def job_drafts(job_id: str, conn: sqlite3.Connection = Depends(get_conn), s: Settings = Depends(get_settings)):
    def work():
        _known(conn, s, job_id)
        return drafts.for_job(conn, s, job_id)
    return _answer(work)


@router.get("/jobs/{job_id}/drafts/{draft_id}")
def job_draft(job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
              s: Settings = Depends(get_settings)):
    def work():
        _known(conn, s, job_id)
        return drafts.get(conn, s, job_id, draft_id)
    return _answer(work)


@router.post("/jobs/{job_id}/drafts/{draft_id}/keep", dependencies=_same_site)
def keep_draft(job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
               s: Settings = Depends(get_settings)):
    def work():
        _known(conn, s, job_id)
        return drafts.keep(conn, s, job_id, draft_id)
    return _answer(work)


@router.post("/jobs/{job_id}/drafts/{draft_id}/discard", dependencies=_same_site)
def discard_draft(job_id: str, draft_id: str, conn: sqlite3.Connection = Depends(get_conn),
                  s: Settings = Depends(get_settings)):
    def work():
        _known(conn, s, job_id)
        drafts.discard(conn, s, job_id, draft_id)
        return {"ok": True}
    return _answer(work)
