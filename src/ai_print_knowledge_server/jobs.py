"""Job locking, retries, events, and the per-job manifest (`job.json`)."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from . import layout
from .config import Settings
from .db import JOB_STATUSES

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=15)
# Statuses a worker picks up: new jobs and ones a crashed worker left mid-stage.
WORKABLE = ("received", "normalizing", "parsing", "indexing")
_TIME = "%Y-%m-%dT%H:%M:%SZ"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime(_TIME)


def _stale_before() -> str:
    return (datetime.now(timezone.utc) - STALE_AFTER).strftime(_TIME)


def is_locked(row) -> bool:
    """Whether a worker holds this job right now. A lock nobody refreshed for
    STALE_AFTER belongs to a worker that is gone and no longer counts."""
    return bool(row["locked_by"]) and (row["locked_at"] or "") >= _stale_before()


def claim(conn: sqlite3.Connection, worker_id: str, statuses: tuple[str, ...],
          exclude: Iterable[str] = ()) -> str | None:
    """Lock the oldest free job in one of `statuses` for `worker_id`, or return None.

    One UPDATE does the check and the lock, so two workers cannot both win. A
    lock older than 15 minutes belongs to a dead worker and may be taken.
    `exclude` holds job ids to leave alone for now (waiting before a retry).
    """
    exclude = list(exclude)
    marks = ",".join("?" * len(statuses))
    skip = f"AND id NOT IN ({','.join('?' * len(exclude))})" if exclude else ""
    stale = _stale_before()
    now = now_iso()
    row = conn.execute(
        f"""
        UPDATE jobs SET locked_by = ?, locked_at = ?, attempts = attempts + 1, updated_at = ?
        WHERE id = (SELECT id FROM jobs
                    WHERE status IN ({marks}) AND attempts < ? {skip}
                      AND (locked_by IS NULL OR locked_at < ?)
                    ORDER BY id LIMIT 1)
          AND (locked_by IS NULL OR locked_at < ?)
        RETURNING id
        """,
        (worker_id, now, now, *statuses, MAX_ATTEMPTS, *exclude, stale, stale),
    ).fetchone()
    conn.commit()
    return row[0] if row else None


def heartbeat(conn: sqlite3.Connection, job_id: str, worker_id: str) -> None:
    conn.execute("UPDATE jobs SET locked_at = ? WHERE id = ? AND locked_by = ?", (now_iso(), job_id, worker_id))
    conn.commit()


def set_status(conn: sqlite3.Connection, job_id: str, status: str) -> None:
    """Move a job to another stage while keeping the lock."""
    _check_status(status)
    conn.execute("UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?", (status, now_iso(), job_id))
    conn.commit()


def release(conn: sqlite3.Connection, job_id: str, status: str, error: str | None = None) -> None:
    _check_status(status)
    conn.execute(
        "UPDATE jobs SET status = ?, error = ?, locked_by = NULL, locked_at = NULL, updated_at = ? WHERE id = ?",
        (status, error, now_iso(), job_id),
    )
    conn.commit()


def add_event(conn: sqlite3.Connection, job_id: str, stage: str, level: str, message: str) -> None:
    conn.execute(
        "INSERT INTO events(job_id, at, stage, level, message) VALUES (?,?,?,?,?)",
        (job_id, now_iso(), stage, level, message),
    )
    conn.commit()


def record_failure(conn: sqlite3.Connection, s: Settings, job_id: str, error: str) -> bool:
    """A stage failed. Queue the job for another try, or give up after MAX_ATTEMPTS.

    Returns True when the job is now permanently failed.
    """
    row = conn.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return False
    if row["attempts"] >= MAX_ATTEMPTS:
        fail_permanently(conn, s, job_id, error)
        return True
    add_event(conn, job_id, "worker", "warning", f"attempt {row['attempts']} failed: {error}")
    release(conn, job_id, "received", error)
    return False


def fail_permanently(conn: sqlite3.Connection, s: Settings, job_id: str, error: str) -> None:
    """Mark the job failed and leave a note in failed/<id>/. Its files stay in place."""
    release(conn, job_id, "failed", error)
    add_event(conn, job_id, "worker", "error", error)
    note_dir = layout.failed_dir(s) / layout.job_rel_dir(job_id).rsplit("/", 1)[1]
    note_dir.mkdir(parents=True, exist_ok=True)
    (note_dir / "error.txt").write_text(f"{now_iso()}\njob {job_id}\n{error}\n")


def fail_exhausted(conn: sqlite3.Connection, s: Settings) -> list[str]:
    """Fail jobs whose worker died on every attempt (they never reported an error themselves)."""
    marks = ",".join("?" * len(WORKABLE))
    rows = conn.execute(
        f"""SELECT id, error FROM jobs
            WHERE status IN ({marks}) AND attempts >= ? AND (locked_by IS NULL OR locked_at < ?)
            ORDER BY id""",
        (*WORKABLE, MAX_ATTEMPTS, _stale_before()),
    ).fetchall()
    for row in rows:
        fail_permanently(conn, s, row["id"], row["error"] or f"processing stopped unexpectedly {MAX_ATTEMPTS} times")
    return [row["id"] for row in rows]


def retry(conn: sqlite3.Connection, s: Settings, job_id: str) -> None:
    """Give a failed job a fresh set of attempts."""
    note_dir = layout.failed_dir(s) / layout.job_rel_dir(job_id).rsplit("/", 1)[1]
    conn.execute(
        "UPDATE jobs SET status = 'received', attempts = 0, error = NULL, locked_by = NULL,"
        " locked_at = NULL, updated_at = ? WHERE id = ?",
        (now_iso(), job_id),
    )
    conn.commit()
    add_event(conn, job_id, "worker", "info", "retry requested")
    shutil.rmtree(note_dir, ignore_errors=True)


def read_manifest(job_dir: Path) -> dict:
    return json.loads((Path(job_dir) / "job.json").read_text())


def write_manifest(job_dir: Path, manifest: dict) -> None:
    """Replace job.json in one step, so a reader never sees half a file."""
    job_dir = Path(job_dir)
    tmp = job_dir / f".job.json.{secrets.token_hex(4)}.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, job_dir / "job.json")


def _check_status(status: str) -> None:
    if status not in JOB_STATUSES:
        raise ValueError(f"unknown job status: {status!r}")
