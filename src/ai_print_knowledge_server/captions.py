"""Describing pictures, once a job's text is already searchable.

The `assets` rows are the queue: a figure or a page picture whose
`caption_status` is `pending` waits its turn, and `run_once` handles one.
What the model said is kept on the row and copied into `job.json`, so the
index can be rebuilt without asking again.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import assets, index, jobs, layout
from .config import RemoteInferenceBlocked, Settings
from .markdown import apply_caption
from .parse import PageInfo, ParsedDoc
from .vlm import Caption, PictureUnreadable, VisionClient, VisionUnavailable

log = logging.getLogger(__name__)

BACKOFF_S = [60, 300, 1800]     # waits after the first three failures
LATER_S = 7200                  # every wait after those
GIVE_UP_S = 86400               # no try is planned later than this after the first one

MIN_SIDE_PX = 96                # a figure smaller than this on either side is not described
MIN_PAGE_SHARE = 0.015          # nor one covering less of its page than this
PAGE_PICTURE_SHARE = 0.35       # pictures cover this much of a page: describe the page as a whole too
MAX_PER_JOB = 60                # different pictures described per job, and as many whole pages
UNREAD_INK = 0.02               # a page with more ink than this
UNREAD_CHARS = 40               # and fewer characters than this was not read by text recognition

_PICTURES = ("figure", "page")
_PAGE_SEQ = 10_000              # caption chunks: figures from index.CAPTION_SEQ, pages from there plus this
_NEAR_CHARS = 600
_ERROR_CHARS = 500


def needs_reading(page: PageInfo) -> bool:
    """Whether text recognition left this page unread: there is ink on it but almost no characters."""
    return page.ink > UNREAD_INK and page.text_chars < UNREAD_CHARS


def select_targets(conn: sqlite3.Connection, job_id: str, doc: ParsedDoc) -> None:
    """Decide which of the job's pictures are worth describing. Only pictures
    nobody has decided about yet are touched, so calling it again is safe."""
    rows = conn.execute(
        "SELECT id, kind, page_no, sha256, width, height, bbox, caption_status FROM assets"
        " WHERE job_id = ? AND kind IN ('figure', 'page') ORDER BY kind, seq", (job_id,)).fetchall()
    pages = {p.page_no: p for p in doc.pages}
    for kind in _PICTURES:
        mine = [r for r in rows if r["kind"] == kind]
        counted = {r["sha256"] for r in mine if r["caption_status"] in ("pending", "done", "failed")}
        wanted = [(size, r) for r in mine if r["caption_status"] == "none"
                  for size in [_worth(r, pages.get(r["page_no"]))] if size is not None]
        wanted.sort(key=lambda pair: -pair[0])          # largest first; equal sizes stay in document order
        for _, r in wanted:
            if r["sha256"] in counted or len(counted) < MAX_PER_JOB:
                counted.add(r["sha256"])
                status = "pending"
            else:
                status = "skipped"
            conn.execute("UPDATE assets SET caption_status = ? WHERE id = ?", (status, r["id"]))
    _set_job_status(conn, job_id)
    conn.commit()


def run_once(conn: sqlite3.Connection, s: Settings, client: VisionClient, *,
             now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> int:
    """Describe one picture whose turn has come. Returns 1 when one was tried
    (whatever came of it) and 0 when nothing is due."""
    moment = now()
    row = conn.execute(
        "SELECT a.* FROM assets a JOIN jobs j ON j.id = a.job_id"
        " WHERE a.caption_status = 'pending' AND a.kind IN ('figure', 'page')"
        "   AND j.status IN ('ready', 'ready_degraded')"
        "   AND (a.caption_next_at IS NULL OR a.caption_next_at <= ?)"
        " ORDER BY a.caption_next_at IS NOT NULL, a.caption_next_at, j.received_at, a.job_id, a.kind, a.seq"
        " LIMIT 1", (_iso(moment),)).fetchone()
    if row is None:
        return 0
    try:
        earlier = _described_before(conn, row)
        if earlier:
            found, model = earlier
        else:
            found, model = client.caption(assets.path(s, row), context=_context(conn, row)), s.vlm_model
            _note_vision(conn, True)
    except PictureUnreadable as exc:
        _give_up(conn, row, str(exc))
    except (VisionUnavailable, RemoteInferenceBlocked) as exc:
        _note_vision(conn, False)
        _put_off(conn, row, str(exc), moment)
    except sqlite3.Error:
        raise
    except Exception as exc:        # anything else must not stop the queue: try this picture again later
        log.exception("describing %s failed", row["id"])
        _put_off(conn, row, f"{type(exc).__name__}: {exc}", moment)
    else:
        _store(conn, row, found, model)
    conn.commit()
    if conn.execute("SELECT caption_status FROM assets WHERE id = ?", (row["id"],)).fetchone()[0] != "pending":
        sync_job(conn, s, row["job_id"])
    return 1


def sync_job(conn: sqlite3.Connection, s: Settings, job_id: str, manifest: dict | None = None) -> None:
    """Bring everything that follows from the job's captions in line with its
    asset rows: the picture texts in document.md, the caption chunks, the
    job's caption status and the copy in job.json.

    With `manifest` given, that dictionary is updated and the caller writes it.
    """
    job_dir = layout.job_dir(s, job_id)
    rows = conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind IN ('figure', 'page') ORDER BY rowid",
                        (job_id,)).fetchall()
    described = [r for r in rows if (r["caption_status"] == "done" or _edited(r)) and _chunk_text(r)]

    document = job_dir / "document.md"
    if document.is_file():
        before = text = document.read_text()
        for r in described:
            if r["kind"] == "figure" and r["caption_status"] == "done":     # document.md is the machine's reading
                description = r["description"] or ""
                text = apply_caption(text, r["id"], r["caption"] or description.split("\n")[0], description)
        if text != before:
            _write_atomic(document, text)

    keep = set()
    for r in described:
        content = _chunk_text(r)
        old = conn.execute("SELECT id, content FROM chunks WHERE job_id = ? AND asset_id = ? AND seq >= ?",
                           (job_id, r["id"], index.CAPTION_SEQ)).fetchone()
        if old is None:
            heading, _ = _place(conn, r)
            seq = index.CAPTION_SEQ + r["seq"] + (_PAGE_SEQ if r["kind"] == "page" else 0)
            old_id = conn.execute(
                "INSERT INTO chunks(job_id, seq, kind, page_start, page_end, heading_path, content, asset_id,"
                " embed_status) VALUES (?,?,?,?,?,?,?,?, 'pending')",
                (job_id, seq, "image" if r["kind"] == "figure" else "page", r["page_no"], r["page_no"], heading,
                 content, r["id"])).lastrowid
        else:
            old_id = old["id"]
            if old["content"] != content:
                conn.execute("UPDATE chunks SET content = ?, embed_status = 'pending' WHERE id = ?", (content, old_id))
                conn.execute("DELETE FROM chunks_vec WHERE chunk_id = ?", (old_id,))
        keep.add(old_id)
    if conn.execute("SELECT 1 FROM chunks WHERE job_id = ? AND embed_status = 'pending' LIMIT 1", (job_id,)).fetchone():
        conn.execute("UPDATE jobs SET embed_status = 'pending' WHERE id = ? AND embed_status != 'pending'", (job_id,))
    for (chunk_id,) in conn.execute("SELECT id FROM chunks WHERE job_id = ? AND seq >= ?",
                                    (job_id, index.CAPTION_SEQ)).fetchall():
        if chunk_id not in keep:        # its picture is no longer described (asked to be described again)
            conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
    _set_job_status(conn, job_id)
    conn.commit()

    listed = json.loads(json.dumps(assets.to_manifest(assets.records_of(conn, job_id))))
    if manifest is not None:
        if listed or "assets" in manifest:
            manifest["assets"] = listed
        return
    try:
        stored = jobs.read_manifest(job_dir)
    except (OSError, ValueError):
        return
    if listed and stored.get("assets") != listed:
        stored["assets"] = listed
        jobs.write_manifest(job_dir, stored)


def job_status(conn: sqlite3.Connection, job_id: str) -> str:
    """none: nothing to describe. pending: some still wait. done / failed: all
    ended that way. partial: finished, but some failed."""
    found = {r[0] for r in conn.execute(
        "SELECT DISTINCT caption_status FROM assets WHERE job_id = ? AND kind IN ('figure', 'page')", (job_id,))}
    found -= {"none", "skipped"}
    if not found:
        return "none"
    if "pending" in found:
        return "pending"
    return found.pop() if len(found) == 1 else "partial"


def _worth(row, page: PageInfo | None) -> float | None:
    """How much this picture matters (larger first), or None when it is not worth describing."""
    if row["kind"] == "page":
        wanted = page is not None and (page.picture_coverage >= PAGE_PICTURE_SHARE or needs_reading(page))
        return 1.0 if wanted else None
    if (row["width"] or 0) < MIN_SIDE_PX or (row["height"] or 0) < MIN_SIDE_PX:
        return None
    if not row["bbox"]:
        return 1.0
    left, top, right, bottom = json.loads(row["bbox"])
    share = max(0.0, right - left) * max(0.0, bottom - top)
    return share if share >= MIN_PAGE_SHARE else None


def _wait_after(failures: int) -> int | None:
    """Seconds to wait after this many failures in a row, or None when it is time to stop.

    Counted from the planned times, not the clock: tries at 0, 1 min, 6 min,
    36 min, then every 2 h while the next one still falls within a day.
    """
    waits = [BACKOFF_S[n] if n < len(BACKOFF_S) else LATER_S for n in range(failures)]
    return None if sum(waits) > GIVE_UP_S else waits[-1]


def _described_before(conn, row) -> tuple[Caption, str] | None:
    """What was said about the very same picture (same bytes) earlier, in this job or another."""
    old = conn.execute(
        "SELECT caption, description, visible_text, image_kind, caption_model FROM assets"
        " WHERE sha256 = ? AND kind = ? AND caption_status = 'done' AND id != ? LIMIT 1",
        (row["sha256"], row["kind"], row["id"])).fetchone()
    if old is None:
        return None
    return (Caption(old["caption"] or "", old["description"] or "", old["visible_text"] or "",
                    old["image_kind"] or "other"), old["caption_model"] or "")


def _store(conn, row, found: Caption, model: str) -> None:
    """The description goes to this picture and to every copy of it in the job that still waits."""
    conn.execute(
        "UPDATE assets SET caption = ?, description = ?, visible_text = ?, image_kind = ?, caption_status = 'done',"
        " caption_model = ?, caption_next_at = NULL, caption_error = NULL"
        " WHERE id = ? OR (job_id = ? AND kind = ? AND sha256 = ? AND caption_status IN ('pending', 'skipped'))",
        (found.caption, found.description, found.visible_text, found.kind, model,
         row["id"], row["job_id"], row["kind"], row["sha256"]))


def _put_off(conn, row, error: str, moment: datetime) -> None:
    """Note the failure and plan the next try, for this picture and its waiting copies; or stop after a day."""
    failures = (row["caption_attempts"] or 0) + 1
    wait = _wait_after(failures)
    status, due = ("failed", None) if wait is None else ("pending", _iso(moment + timedelta(seconds=wait)))
    conn.execute(
        "UPDATE assets SET caption_status = ?, caption_attempts = ?, caption_next_at = ?, caption_error = ?"
        " WHERE id = ? OR (job_id = ? AND kind = ? AND sha256 = ? AND caption_status = 'pending')",
        (status, failures, due, error[:_ERROR_CHARS], row["id"], row["job_id"], row["kind"], row["sha256"]))


def _give_up(conn, row, error: str) -> None:
    conn.execute(
        "UPDATE assets SET caption_status = 'failed', caption_attempts = caption_attempts + 1, caption_next_at = NULL,"
        " caption_error = ? WHERE id = ?", (error[:_ERROR_CHARS], row["id"]))


def _note_vision(conn, ok: bool) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('vision_ok', ?)", ("1" if ok else "0",))


def _set_job_status(conn, job_id: str) -> None:
    status = job_status(conn, job_id)
    conn.execute("UPDATE jobs SET caption_status = ? WHERE id = ? AND caption_status != ?", (status, job_id, status))


def _place(conn, row) -> tuple[str, str]:
    """Heading path and text of the part of the document the picture sits in."""
    found = None
    if row["kind"] == "figure":
        found = conn.execute(
            "SELECT c.heading_path, c.content FROM chunk_assets ca JOIN chunks c ON c.id = ca.chunk_id"
            " WHERE ca.asset_id = ? AND c.seq < ? ORDER BY c.seq LIMIT 1", (row["id"], index.CAPTION_SEQ)).fetchone()
    if found is None:
        found = conn.execute(
            "SELECT heading_path, content FROM chunks WHERE job_id = ? AND seq < ? AND page_start <= ?"
            " ORDER BY page_start DESC, seq LIMIT 1", (row["job_id"], index.CAPTION_SEQ, row["page_no"])).fetchone()
    return (found["heading_path"] or "", found["content"] or "") if found else ("", "")


def _context(conn, row) -> str:
    """What the model is told about where the picture comes from."""
    job = conn.execute("SELECT title, job_name FROM jobs WHERE id = ?", (row["job_id"],)).fetchone()
    title = " ".join(((job["title"] or job["job_name"] or "") if job else "").split())
    named = f" “{title}”" if title else ""
    if row["kind"] == "page":
        return f"This picture shows the whole page {row['page_no']} of the printed document{named}."
    heading, near = _place(conn, row)
    lines = [f"This picture is on page {row['page_no']} of the printed document{named}."]
    if heading:
        lines.append(f"Section: {heading}.")
    near = " ".join(near.split())
    if near:
        lines.append(f"Text near it: {near[:_NEAR_CHARS]}")
    return "\n".join(lines)


def _chunk_text(row) -> str:
    """What a picture is searched by: the owner's words where they gave any, else the model's."""
    caption = row["caption_edited"] or row["caption"]
    description = row["description_edited"] or row["description"]
    return "\n".join(part for part in (caption, description, row["visible_text"]) if part)


def _edited(row) -> bool:
    return bool(row["caption_edited"] or row["description_edited"])


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
