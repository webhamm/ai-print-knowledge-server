"""Looking after the library: free space, backups of the index, and
rebuilding the index from the files.

The files are the truth. Every job folder has a `job.json` that says what was
printed, how far reading got and what the vision model said about each
picture; every export folder has a small `.export.json`. `reindex` reads those
and builds the whole index again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from . import assets, captions, db, drafts, edits, index, jobs, layout, pipeline
from .config import Settings

log = logging.getLogger(__name__)

LOW_DISK_BYTES = 2 * 2**30      # with less free space than this the worker waits
KEEP_BACKUPS = 14
BACKUP_AT = time(3, 30)         # local time; the first check after it makes the day's backup
WORKER_FRESH_S = 60             # a worker seen this recently counts as running
EXPORT_NOTE = ".export.json"    # beside every export file; a download name never starts with a dot

_BACKUP_RE = re.compile(r"^index-\d{8}\.sqlite$")
_STAGES = ("normalize", "parse", "render", "index")


class WorkerRunning(Exception):
    """The index cannot be rebuilt while the worker is writing to it."""


# --- free space ---------------------------------------------------------------

def free_bytes(s: Settings) -> int:
    """Free space on the disk that holds the library; 0 when it cannot be read."""
    try:
        return shutil.disk_usage(s.data_dir if s.data_dir.exists() else s.data_dir.parent).free
    except OSError:
        return 0


def disk_low(s: Settings) -> bool:
    return free_bytes(s) < LOW_DISK_BYTES


# --- backups --------------------------------------------------------------------

def backup(s: Settings, *, today: date | None = None) -> Path:
    """Copy the index to backups/index-YYYYMMDD.sqlite while it stays in use,
    and keep the newest KEEP_BACKUPS. A second backup on one day replaces the first."""
    if not s.db_path.is_file():
        raise FileNotFoundError(f"there is no index to back up at {s.db_path}")
    folder = layout.backups_dir(s)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"index-{today or datetime.now().date():%Y%m%d}.sqlite"
    # SQLite writes the copy beside the index, where file locking can be relied
    # on; the backups folder may be shared from another system and only ever
    # receives a finished file, by copy and rename.
    mark = secrets.token_hex(4)
    work = s.db_path.with_name(f".backup-{mark}.sqlite")
    tmp = folder / f".{target.name}.{mark}.tmp"
    try:
        source = db.connect(s.db_path)
        try:
            copy = sqlite3.connect(work)
            try:
                source.backup(copy)
                copy.execute("PRAGMA journal_mode = DELETE")    # one plain file, readable by any SQLite
            finally:
                copy.close()
        finally:
            source.close()
        shutil.copyfile(work, tmp)
        os.replace(tmp, target)
    finally:
        for leftover in (*work.parent.glob(f"{work.name}*"), tmp):
            leftover.unlink(missing_ok=True)
    kept = sorted(p for p in folder.iterdir() if _BACKUP_RE.match(p.name))
    for old in kept[:-KEEP_BACKUPS]:
        old.unlink()
    return target


def backup_if_due(s: Settings, now: datetime | None = None) -> Path | None:
    """Make today's backup if it is past BACKUP_AT and there is none yet.
    A machine that was off at that time catches up when it is next on."""
    now = now or datetime.now()
    if now.time() < BACKUP_AT or not s.db_path.is_file():
        return None
    if (layout.backups_dir(s) / f"index-{now:%Y%m%d}.sqlite").exists():
        return None
    return backup(s, today=now.date())


# --- rebuilding the index ---------------------------------------------------------

def reindex(s: Settings, *, force: bool = False) -> dict:
    """Build every table again from the job folders and the export folders.

    Finished prints become searchable again without being read again, with
    the picture descriptions kept in their `job.json`; search by meaning comes
    back as the worker embeds the text again. Prints that were not finished are
    queued; prints that failed stay failed. Run it with the worker stopped.
    """
    conn = db.connect(s.db_path)
    try:
        db.migrate(conn, embed_dim=s.embed_dim)
        if not force and _worker_running(conn):
            raise WorkerRunning("The worker is running and writes to the index. Stop it first "
                                "(podman compose stop worker), or use --force.")
        conn.execute("DELETE FROM jobs")        # takes chunks, assets, vectors and history with it
        conn.execute("DELETE FROM exports")
        conn.commit()
        skipped = 0
        for manifest_path in sorted((s.data_dir / "jobs").glob("*/*/*/job.json")):
            job_dir = manifest_path.parent
            try:
                _restore_job(conn, s, job_dir)
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
                log.warning("left out %s: %s: %s", job_dir.name, type(exc).__name__, exc)
                conn.rollback()
                conn.execute("DELETE FROM jobs WHERE id = ?", (job_dir.name,))
                conn.commit()
                skipped += 1
        exports = layout.exports_dir(s)
        for folder in sorted(exports.iterdir()) if exports.is_dir() else []:
            try:
                _restore_export(conn, folder)
            except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
                log.warning("left out export %s: %s: %s", folder.name, type(exc).__name__, exc)
                conn.rollback()
        conn.commit()

        def count(table: str) -> int:
            return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

        return {"jobs": count("jobs"), "chunks": count("chunks"), "assets": count("assets"),
                "exports": count("exports"), "skipped": skipped}
    finally:
        conn.close()


def _worker_running(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key = 'worker_seen_at'").fetchone()
    if not row:
        return False
    recent = datetime.now(timezone.utc) - timedelta(seconds=WORKER_FRESH_S)
    return row[0] >= recent.strftime("%Y-%m-%dT%H:%M:%SZ")


def _restore_job(conn: sqlite3.Connection, s: Settings, job_dir: Path) -> None:
    job_id = job_dir.name
    if not layout.is_job_id(job_id) or layout.job_dir(s, job_id) != job_dir:
        raise ValueError("the folder is not where a job with this id belongs")
    m = jobs.read_manifest(job_dir)
    if not isinstance(m, dict) or m.get("id") != job_id:
        raise ValueError("job.json does not belong to this folder")
    stages = m.get("stages") or {}
    finished = (all(stages.get(name, {}).get("status") == "done" for name in _STAGES)
                and all((job_dir / name).is_file() for name in ("document.md", "parsed.json")))
    note = layout.failed_dir(s) / job_id / "error.txt"
    error = None
    if m.get("error"):
        status, error = "failed", str(m["error"])
    elif note.is_file():        # every attempt stopped without saying why
        status = "failed"
        error = "\n".join(note.read_text().splitlines()[2:]).strip() or "processing stopped unexpectedly"
    elif finished:
        status = "ready" if m.get("parse_engine") == "docling" else "ready_degraded"
    else:
        status = "received"     # the worker carries on from the stages that are done

    received = str(m.get("received_at") or "")
    ipp_id = m.get("ipp_job_id")
    conn.execute(
        """INSERT INTO jobs(id, ipp_job_id, ipp_job_uuid, job_name, title, user_name, client_host, client_ip,
                            received_at, source_format, source_sha256, size_bytes, page_count, status,
                            parse_engine, ocr_used, duplicate_of, error, dir, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job_id, ipp_id if isinstance(ipp_id, int) and not isinstance(ipp_id, bool) else None,
         str(m.get("ipp_job_uuid") or ""), str(m.get("job_name") or ""), m.get("title"),
         str(m.get("user_name") or ""), m.get("client_host"), m.get("client_ip"), received,
         str(m.get("source_format") or "application/octet-stream"), m.get("source_sha256"), m.get("size_bytes"),
         m.get("page_count"), status, m.get("parse_engine"), int(bool(m.get("ocr_used"))), m.get("duplicate_of"),
         error, layout.job_rel_dir(job_id), received, jobs.now_iso()),
    )
    records = [r for r in assets.from_manifest(m.get("assets") or []) if (job_dir / r.path).is_file()]
    if records:
        assets.register(conn, job_id, records)
    if finished:
        index.write_chunks(conn, job_id, edits.chunks_for(s, job_id, pipeline.load_parsed(job_dir)))
    # The owner's edits come back from edits.json and edited.md; for a finished
    # print this also makes the picture descriptions searchable again.
    edits.sync_index(conn, s, job_id, chunks=finished)
    drafts.restore(conn, s, job_id)
    jobs.add_event(conn, job_id, "reindex", "info", "the index was rebuilt from this print's files")


def _restore_export(conn: sqlite3.Connection, folder: Path) -> None:
    """One export back into the index: from the note beside it, or, for a
    folder without one, from the file itself."""
    if not folder.is_dir() or folder.is_symlink() or not layout.is_job_id(folder.name):
        return
    try:
        note = json.loads((folder / EXPORT_NOTE).read_text())
    except (OSError, ValueError):
        note = {}
    if not isinstance(note, dict):
        note = {}
    files = {p.name: p for p in folder.iterdir()
             if p.is_file() and not p.is_symlink() and not p.name.startswith(".")}
    made = files.get(str(note.get("filename"))) or (next(iter(files.values())) if len(files) == 1 else None)
    if made is None:
        return
    digest, size = hashlib.sha256(), 0
    with open(made, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            digest.update(piece)
            size += len(piece)
    i = folder.name
    created = f"{i[0:4]}-{i[4:6]}-{i[6:8]}T{i[9:11]}:{i[11:13]}:{i[13:15]}Z"
    sources = note.get("source_job_ids")
    sources = [j for j in sources if isinstance(j, str)] if isinstance(sources, list) else []
    request = note.get("request")
    conn.execute(
        "INSERT INTO exports(id, created_at, title, format, filename, path, size_bytes, sha256, source_job_ids,"
        " request, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (folder.name, str(note.get("created_at") or created), str(note.get("title") or made.stem),
         str(note.get("format") or made.suffix.lstrip(".").lower() or "bin"), made.name,
         f"exports/{folder.name}/{made.name}", size, digest.hexdigest(), json.dumps(sources),
         request if isinstance(request, str) else None, str(note.get("created_by") or "unknown")))
