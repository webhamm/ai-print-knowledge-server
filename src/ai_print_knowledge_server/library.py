"""What the portal, the REST API and the MCP tools all show: the same
questions answered once, as plain dictionaries."""
from __future__ import annotations

import dataclasses
import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import captions, edits, index, inbox, jobs, layout, localtime, ops
from .config import Settings
from .parse import derive_title

UNFINISHED = jobs.WORKABLE
STATUS_LABELS = {
    "received": "Waiting",
    "normalizing": "Converting",
    "parsing": "Reading",
    "indexing": "Indexing",
    "ready": "Ready",
    "ready_degraded": "Ready (text only)",
    "failed": "Failed",
}
_ORIGINAL_RE = re.compile(r"^original\.[a-z0-9]{1,8}$")
# What reprocessing keeps besides the original: the manifest and the owner's edits.
_KEEP_ON_REPROCESS = ("job.json", "edits.json", "edited.md", "history", "drafts")
# What job.json says about a print's reading; forgotten when it is read again.
_DERIVED_KEYS = ("progress", "error", "title", "parse_engine", "ocr_used", "page_count", "raster_origin",
                 "pages_text_only_from")
_ASSET_LINK_RE = re.compile(r"asset://(\d{8}T\d{6}Z-[0-9a-f]{8}-[a-z]\d{4})")
_MIME = {"pdf": "application/pdf", "urf": "image/urf", "pwg": "image/pwg-raster", "jpg": "image/jpeg"}


def job_row(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row | None:
    """The job's row, or None for anything that is not the id of a stored job."""
    if not layout.is_job_id(job_id):
        return None
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def job_summary(s: Settings, row: sqlite3.Row) -> dict:
    """A print as lists show it: the owner's title, sender and tags where they gave any."""
    edited = bool(row["title_edited"] or row["user_edited"] or row["notes"] or row["fields"] or row["tags"]
                  or (layout.job_dir(s, row["id"]) / edits.TEXT_FILE).is_file())
    return {
        "job_id": row["id"],
        "job_name": row["job_name"] or "",
        "title": row["title_edited"] or row["title"] or "",
        "user": row["user_edited"] or row["user_name"] or "",
        "original_title": row["title"] or "",
        "original_user": row["user_name"] or "",
        "tags": json.loads(row["tags"]) if row["tags"] else [],
        "edited": edited,
        "client_host": row["client_host"] or "",
        "client_ip": row["client_ip"] or "",
        "printed_at": row["received_at"] or "",
        "pages": row["page_count"] or 0,
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "caption_status": row["caption_status"],
        "error": row["error"] or "",
        "duplicate_of": row["duplicate_of"],
        "portal_url": f"{s.portal_base_url}/jobs/{row['id']}",
    }


def list_prints(conn: sqlite3.Connection, s: Settings, *, limit: int = 20, offset: int = 0,
                name_contains: str | None = None, user: str | None = None, date_from: str | None = None,
                date_to: str | None = None, status: str | None = None, tags: list[str] | None = None) -> dict:
    """Jobs, newest first. `tags` keeps the prints that have every one of them;
    `user` and `name_contains` match the owner's edits and what was printed."""
    where, args = [], []
    if name_contains:
        like = "%" + name_contains.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(title LIKE ? ESCAPE '\\' OR title_edited LIKE ? ESCAPE '\\' OR job_name LIKE ? ESCAPE '\\')")
        args += [like, like, like]
    if user:
        where.append("lower(?) IN (lower(user_name), lower(coalesce(user_edited, '')))")
        args.append(user)
    if tags:
        wanted = sorted({str(t).strip().lower() for t in tags})
        where.append(f"id IN (SELECT job_id FROM job_tags WHERE tag IN ({','.join('?' * len(wanted))})"
                     " GROUP BY job_id HAVING count(DISTINCT tag) = ?)")
        args += [*wanted, len(wanted)]
    if date_from:
        where.append("received_at >= ?")
        args.append(localtime.day_start(date_from))
    if date_to:
        where.append("received_at < ?")
        args.append(localtime.day_start(date_to, after=1))
    if status:
        where.append("status = ?")
        args.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) FROM jobs{clause}", args).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM jobs{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*args, max(1, min(int(limit), 200)), max(0, int(offset))),
    ).fetchall()
    return {"total": total, "jobs": [job_summary(s, r) for r in rows]}


def get_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> dict | None:
    """Everything known about one job: metadata, stages, events, counts, links."""
    row = job_row(conn, job_id)
    if row is None:
        return None
    manifest = _manifest(s, job_id)
    base = s.portal_base_url
    detail = job_summary(s, row)
    detail.update(
        source_format=row["source_format"] or "",
        size_bytes=row["size_bytes"] or 0,
        parse_engine=row["parse_engine"] or "",
        ocr_used=bool(row["ocr_used"]),
        embed_status=row["embed_status"],
        attempts=row["attempts"],
        stages=manifest.get("stages", {}),
        progress=manifest.get("progress"),
        events=[dict(e) for e in conn.execute(
            "SELECT at, stage, level, message FROM events WHERE job_id = ? ORDER BY id", (job_id,))],
        counts={
            "chunks": conn.execute("SELECT count(*) FROM chunks WHERE job_id = ?", (job_id,)).fetchone()[0],
            **{f"{r['kind']}s": r["n"] for r in conn.execute(
                "SELECT kind, count(*) AS n FROM assets WHERE job_id = ? GROUP BY kind", (job_id,))},
        },
        original_url=f"{base}/files/jobs/{job_id}/original",
        pdf_url=f"{base}/files/jobs/{job_id}/document.pdf",
        markdown_url=f"{base}/api/v1/jobs/{job_id}/markdown",
    )
    mine = edits.details(conn, s, job_id)
    detail.update(notes=mine["notes"], fields=mine["fields"], updated_at=mine["updated_at"],
                  text_warning=mine["text_warning"], edited_keys=mine["edited_keys"])
    return detail


def progress_text(s: Settings, job_id: str) -> str:
    """"page 40 of 312" while a long document is being read, else ""."""
    progress = _manifest(s, job_id).get("progress") or {}
    if progress.get("total"):
        return f"page {progress.get('done', 0)} of {progress['total']}"
    return ""


def thumb_url(s: Settings, job_id: str) -> str:
    """Portal path of the first page's small picture, or "" before it has been made."""
    if (layout.job_dir(s, job_id) / "thumbs" / "p0001.webp").is_file():
        return f"/files/assets/{layout.asset_id(job_id, 'thumb', 1)}"
    return ""


def original_file(s: Settings, job_id: str) -> tuple[Path, str, str] | None:
    """(path, media type, download name) of what the client sent. The path comes
    from the validated id alone, never from the request or a stored string."""
    job_dir = layout.job_dir(s, job_id)
    name = str(_manifest(s, job_id).get("original", ""))
    if not _ORIGINAL_RE.match(name):
        found = sorted(p.name for p in job_dir.glob("original.*") if _ORIGINAL_RE.match(p.name))
        name = found[0] if found else ""
    path = job_dir / name
    if not name or not path.is_file() or path.is_symlink():
        return None
    ext = name.rsplit(".", 1)[1]
    return path, _MIME.get(ext, "application/octet-stream"), ext


def document_pdf(s: Settings, job_id: str) -> Path | None:
    path = layout.job_dir(s, job_id) / "document.pdf"
    return path if path.is_file() and not path.is_symlink() else None


def download_name(row: sqlite3.Row, ext: str) -> str:
    """A tidy file name from what the client called the job."""
    stem = derive_title(row["job_name"] or "", "") if row["job_name"] else (row["title"] or "")
    stem = re.sub(r"[^\w .()-]+", "_", stem).strip(" .") or row["id"]
    return f"{stem[:80]}.{ext}"


def read_markdown(s: Settings, job_id: str, *, resolve: bool = False) -> str | None:
    """document.md; with `resolve`, asset:// links become portal URLs."""
    path = layout.job_dir(s, job_id) / "document.md"
    if not path.is_file():
        return None
    text = path.read_text()
    return resolve_asset_links(text, s.portal_base_url) if resolve else text


def resolve_asset_links(markdown: str, base_url: str = "") -> str:
    return _ASSET_LINK_RE.sub(lambda m: f"{base_url}/files/assets/{m.group(1)}", markdown)


def list_chunks(conn: sqlite3.Connection, job_id: str) -> list[dict]:
    return [
        {"chunk_id": r["id"], "seq": r["seq"], "kind": r["kind"], "page_start": r["page_start"],
         "page_end": r["page_end"], "heading": r["heading_path"] or "", "content": r["content"],
         "asset_id": r["asset_id"]}
        for r in conn.execute("SELECT * FROM chunks WHERE job_id = ? ORDER BY kind != 'text', seq, id", (job_id,))
    ]


def asset_dict(s: Settings, row: sqlite3.Row) -> dict:
    return {
        "asset_id": row["id"], "job_id": row["job_id"], "kind": row["kind"], "page": row["page_no"],
        "caption": row["caption_edited"] or row["caption"] or "",
        "description": row["description_edited"] or row["description"] or "",
        "edited": bool(row["caption_edited"] or row["description_edited"]),
        "visible_text": row["visible_text"] or "", "image_kind": row["image_kind"] or "",
        "caption_status": row["caption_status"], "width": row["width"], "height": row["height"],
        "url": f"{s.portal_base_url}/files/assets/{row['id']}",
    }


def list_assets(conn: sqlite3.Connection, s: Settings, job_id: str, kind: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM assets WHERE job_id = ?", [job_id]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    return [asset_dict(s, r) for r in conn.execute(sql + " ORDER BY kind, seq", args)]


def search(conn: sqlite3.Connection, s: Settings, query: str, *, client=None, **filters) -> dict:
    """`index.search_text` as the dictionary every caller returns. `client` is
    the embedding client; without one the search matches words only."""
    result = index.search_text(conn, s, client, query, **filters)
    return {"mode": result.mode, "results": [dataclasses.asdict(h) for h in result.hits]}


def status(conn: sqlite3.Connection, s: Settings) -> dict:
    marks = ",".join("?" * len(UNFINISHED))
    waiting = conn.execute(f"SELECT count(*) FROM jobs WHERE status IN ({marks})", UNFINISHED).fetchone()[0]
    processing = conn.execute(
        f"SELECT count(*) FROM jobs WHERE status IN ({marks}) AND locked_by IS NOT NULL", UNFINISHED).fetchone()[0]
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    free = ops.free_bytes(s)

    def flag(key: str) -> bool | None:
        return None if key not in meta else meta[key] == "1"

    return {
        "queue_depth": len(inbox.scan(s)) + waiting,
        "processing": processing,
        "failed": conn.execute("SELECT count(*) FROM jobs WHERE status = 'failed'").fetchone()[0],
        "total_jobs": conn.execute("SELECT count(*) FROM jobs").fetchone()[0],
        "last_job_at": conn.execute("SELECT max(received_at) FROM jobs").fetchone()[0],
        "vision_ok": flag("vision_ok"),
        "embeddings_ok": flag("embeddings_ok"),
        # False: no address to ask, which no amount of waiting fixes.
        "vision_set": bool(s.vlm_base_url),
        "embeddings_set": bool(s.effective_embed_base_url),
        "disk_free_gb": round(free / 2**30, 1),
        "disk_low": free < ops.LOW_DISK_BYTES,      # the worker waits until there is room again
        "worker_seen_at": meta.get("worker_seen_at"),
        "worker_age_s": _age_s(meta.get("worker_seen_at")),
    }


def _age_s(stamp: str | None) -> int | None:
    """Seconds since a stored UTC time, or None when there is none."""
    try:
        then = datetime.strptime(stamp or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0, int((datetime.now(timezone.utc) - then).total_seconds()))


def ago_text(seconds: int) -> str:
    """'5 seconds', '3 minutes', '2 hours', '4 days'."""
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {name}{'' if n == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


class Busy(Exception):
    """The worker is reading this print right now."""


def _not_being_read(row: sqlite3.Row) -> None:
    if jobs.is_locked(row):
        raise Busy("This print is being read right now. Try again when it has finished.")


def delete_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> bool:
    """Remove a job: its rows (chunks, assets, events, vectors) and its folder.
    Exports made from it are files of their own and stay. Raises Busy while the worker reads it."""
    row = job_row(conn, job_id)
    if row is None:
        return False
    _not_being_read(row)
    conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    shutil.rmtree(layout.job_dir(s, job_id), ignore_errors=True)
    shutil.rmtree(layout.failed_dir(s) / job_id, ignore_errors=True)
    return True


def reprocess_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> bool:
    """Forget everything that was made from the print and queue it again from
    its original file. Raises Busy while the worker reads it.

    Only the original, job.json and the owner's edits stay. The picture
    descriptions stay in job.json too: a picture that comes out the same is not
    described again.
    """
    row = job_row(conn, job_id)
    if row is None:
        return False
    _not_being_read(row)
    job_dir = layout.job_dir(s, job_id)
    manifest = _manifest(s, job_id)
    if job_dir.is_dir():
        for path in job_dir.iterdir():
            if path.name in _KEEP_ON_REPROCESS or _ORIGINAL_RE.match(path.name):
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    if manifest:
        manifest["stages"] = {}
        for key in _DERIVED_KEYS:
            manifest.pop(key, None)
        jobs.write_manifest(job_dir, manifest)
    conn.execute("DELETE FROM chunks WHERE job_id = ?", (job_id,))
    conn.execute("DELETE FROM assets WHERE job_id = ?", (job_id,))
    conn.execute("UPDATE jobs SET title = NULL, page_count = NULL, parse_engine = NULL, ocr_used = 0,"
                 " caption_status = 'none', embed_status = 'pending' WHERE id = ?", (job_id,))
    jobs.retry(conn, s, job_id)
    return True


def recaption_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> int | None:
    """Give the pictures that were left out (more than the limit per print) or
    given up on another turn with the vision model. Returns how many, or None
    for an unknown job."""
    if job_row(conn, job_id) is None:
        return None
    queued = conn.execute(
        "UPDATE assets SET caption_status = 'pending', caption_attempts = 0, caption_next_at = NULL,"
        " caption_error = NULL WHERE job_id = ? AND kind IN ('figure', 'page')"
        " AND caption_status IN ('skipped', 'failed')", (job_id,)).rowcount
    conn.commit()
    if queued:
        captions.sync_job(conn, s, job_id)
        jobs.add_event(conn, job_id, "caption", "info",
                       f"{queued} picture{'' if queued == 1 else 's'} queued to be described again")
    return queued


def recaption_count(conn: sqlite3.Connection, job_id: str) -> int:
    """How many of the job's pictures `recaption_job` would queue."""
    return conn.execute("SELECT count(*) FROM assets WHERE job_id = ? AND kind IN ('figure', 'page')"
                        " AND caption_status IN ('skipped', 'failed')", (job_id,)).fetchone()[0]


def _manifest(s: Settings, job_id: str) -> dict:
    try:
        data = jobs.read_manifest(layout.job_dir(s, job_id))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
