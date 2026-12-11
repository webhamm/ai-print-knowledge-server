"""Taking hand-off folders from the printer into the library.

The IPP hook leaves `inbox/<id>/{payload.<ext>, meta.json}`. Intake records
the job and moves the folder to `jobs/YYYY/MM/<id>/`. Nothing from the client
(job name, user name) is ever used to build a path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import jobs, layout
from .clientmap import ClientMap, split_client
from .config import Settings

_EXTENSIONS = {"application/pdf": "pdf", "image/urf": "urf", "image/pwg-raster": "pwg", "image/jpeg": "jpg"}
_PAYLOAD_RE = re.compile(r"^payload\.([a-z0-9]{1,8})$")
_RECEIVED_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class IntakeError(Exception):
    """The hand-off folder is not something this program wrote; see the message."""


def scan(s: Settings) -> list[Path]:
    """Complete hand-off folders, oldest first. `.tmp-*` folders are still being written."""
    inbox = layout.inbox_dir(s)
    if not inbox.is_dir():
        return []
    items = [
        p for p in inbox.iterdir()
        if not p.name.startswith(".") and p.is_dir() and not p.is_symlink() and (p / "meta.json").is_file()
    ]
    return sorted(items, key=lambda p: p.name)


def intake(conn: sqlite3.Connection, s: Settings, item: Path, clients: ClientMap) -> str:
    """Record one hand-off folder as a job and move it into the library. Returns the job id.

    Safe to repeat: if it stopped part-way last time, it carries on from there.
    """
    item = Path(item)
    job_id = item.name
    if not layout.is_job_id(job_id):
        raise IntakeError(f"folder name is not a job id: {job_id!r}")
    try:
        # The hook passes names on byte for byte, and not every program sends UTF-8.
        meta = json.loads((item / "meta.json").read_bytes().decode("utf-8", errors="replace"))
    except (OSError, ValueError) as exc:
        raise IntakeError(f"meta.json cannot be read: {exc}") from exc
    if not isinstance(meta, dict) or meta.get("id") != job_id:
        raise IntakeError("meta.json does not belong to this folder")
    named = _PAYLOAD_RE.match(str(meta.get("payload", "")))
    if not named:
        raise IntakeError(f"payload name not allowed: {meta.get('payload')!r}")

    original = item / f"original.{named.group(1)}"
    payload = item / f"payload.{named.group(1)}"
    if payload.is_file() and not payload.is_symlink():
        os.rename(payload, original)
    if not original.is_file() or original.is_symlink():
        raise IntakeError("the payload file is missing")

    already = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not already:
        manifest = _manifest(conn, item, original, meta, clients)
        jobs.write_manifest(item, manifest)
        now = jobs.now_iso()
        conn.execute(
            """INSERT INTO jobs(id, ipp_job_id, ipp_job_uuid, job_name, user_name, client_host, client_ip,
                                received_at, source_format, source_sha256, size_bytes, status,
                                duplicate_of, dir, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?, 'received', ?,?,?,?)""",
            (job_id, manifest["ipp_job_id"], manifest["ipp_job_uuid"], manifest["job_name"],
             manifest["user_name"], manifest["client_host"], manifest["client_ip"], manifest["received_at"],
             manifest["source_format"], manifest["source_sha256"], manifest["size_bytes"],
             manifest["duplicate_of"], layout.job_rel_dir(job_id), now, now),
        )
        conn.commit()
        jobs.add_event(conn, job_id, "intake", "info",
                       f"received {manifest['size_bytes']} bytes of {manifest['source_format']}")

    target = layout.job_dir(s, job_id)
    if target.exists():
        raise IntakeError(f"a job folder already exists for {job_id}")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.rename(item, target)
    return job_id


def new_job_id() -> str:
    """Same shape as the hook's ids: UTC time plus eight random hex digits."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)


def submit(s: Settings, source: Path, *, job_name: str | None = None, user_name: str = "",
           content_type: str | None = None, received_at: str | None = None, job_id: str | None = None) -> str:
    """Put a file into the inbox exactly as the IPP hook would. Returns the job id."""
    from .normalize import sniff

    source = Path(source)
    job_id = job_id or new_job_id()
    if not layout.is_job_id(job_id):
        raise ValueError(f"not a job id: {job_id!r}")
    content_type = content_type or sniff(source) or "application/octet-stream"
    ext = _EXTENSIONS.get(content_type, "bin")
    inbox = layout.inbox_dir(s)
    tmp = inbox / f".tmp-{job_id}"
    tmp.mkdir(parents=True)
    try:
        shutil.copyfile(source, tmp / f"payload.{ext}")
        meta = {
            "id": job_id,
            "received_at": received_at or jobs.now_iso(),
            "ipp_job_id": 0,
            "ipp_job_uuid": "",
            "job_name": job_name if job_name is not None else source.name,
            "user_name": user_name,
            "content_type": content_type,
            "spool_path": "",
            "payload": f"payload.{ext}",
            "size_bytes": (tmp / f"payload.{ext}").stat().st_size,
        }
        (tmp / "meta.json").write_text(json.dumps(meta))
        os.rename(tmp, inbox / job_id)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return job_id


def quarantine(s: Settings, item: Path, reason: str) -> Path:
    """Move a folder that cannot be taken in to failed/, with a note saying why."""
    failed = layout.failed_dir(s)
    failed.mkdir(parents=True, exist_ok=True)
    dest = failed / item.name
    n = 1
    while dest.exists():
        n += 1
        dest = failed / f"{item.name}.{n}"
    os.rename(item, dest)
    (dest / "error.txt").write_text(f"{jobs.now_iso()}\n{reason}\n")
    return dest


def _manifest(conn: sqlite3.Connection, item: Path, original: Path, meta: dict, clients: ClientMap) -> dict:
    existing = item / "job.json"
    if existing.is_file():  # written by an attempt that stopped before the row was saved
        try:
            saved = jobs.read_manifest(item)
            if saved.get("id") == meta["id"] and saved.get("original") == original.name:
                return saved
        except (OSError, ValueError):
            pass
    job_id = meta["id"]
    sha, size = _sha256(original)
    first = conn.execute(
        # A print that failed is not a first copy: the reprint is the one to read.
        "SELECT id FROM jobs WHERE source_sha256 = ? AND duplicate_of IS NULL AND id != ? AND status != 'failed'"
        " ORDER BY id LIMIT 1",
        (sha, job_id),
    ).fetchone()
    host, ip = split_client(clients.lookup(str(meta.get("spool_path", ""))))
    received = str(meta.get("received_at", ""))
    if not _RECEIVED_RE.match(received):
        received = f"{job_id[0:4]}-{job_id[4:6]}-{job_id[6:8]}T{job_id[9:11]}:{job_id[11:13]}:{job_id[13:15]}Z"
    ipp_id = meta.get("ipp_job_id")
    return {
        "id": job_id,
        "received_at": received,
        "ipp_job_id": ipp_id if isinstance(ipp_id, int) and not isinstance(ipp_id, bool) else None,
        "ipp_job_uuid": str(meta.get("ipp_job_uuid") or ""),
        "job_name": str(meta.get("job_name") or ""),
        "user_name": str(meta.get("user_name") or ""),
        "client_host": host,
        "client_ip": ip,
        "source_format": str(meta.get("content_type") or "application/octet-stream"),
        "source_sha256": sha,
        "size_bytes": size,
        "original": original.name,
        "duplicate_of": first["id"] if first else None,
        "stages": {},
        "assets": [],
    }


def _sha256(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size
