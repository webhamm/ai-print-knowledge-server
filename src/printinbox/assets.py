"""The files that belong to a job besides its text: page pictures, thumbnails,
figures and tables. Each has a row in `assets` and an id built from the job id,
its kind and a number."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import layout
from .config import Settings

# Where each kind lives inside a job's folder. A path is always built from
# this table and the asset's number, never from text stored elsewhere.
_PLACE = {
    "page": ("pages", "p", "webp", "image/webp"),
    "thumb": ("thumbs", "p", "webp", "image/webp"),
    "figure": ("figures", "f", "png", "image/png"),
    "table": ("tables", "t", "csv", "text/csv"),
}


@dataclass
class AssetRecord:
    kind: str
    page_no: int
    seq: int
    path: str                 # relative to the job's folder
    mime: str
    sha256: str
    width: int | None = None
    height: int | None = None
    bbox: tuple | None = None  # left, top, right, bottom as page fractions
    caption_status: str = "none"
    caption: str | None = None          # what the vision model said, once it has
    description: str | None = None
    visible_text: str | None = None
    image_kind: str | None = None
    caption_model: str | None = None


def rel_path(kind: str, seq: int) -> str:
    folder, letter, ext, _ = _PLACE[kind]
    return f"{folder}/{letter}{seq:04d}.{ext}"


def record_for_file(job_dir: Path, kind: str, page_no: int, seq: int, *, width: int | None = None,
                    height: int | None = None, bbox: tuple | None = None) -> AssetRecord:
    """The record for a file already written at its place in `job_dir`."""
    rel = rel_path(kind, seq)
    digest = hashlib.sha256()
    with open(Path(job_dir) / rel, "rb") as fh:
        for piece in iter(lambda: fh.read(1 << 20), b""):
            digest.update(piece)
    return AssetRecord(kind, page_no, seq, rel, _PLACE[kind][3], digest.hexdigest(), width, height, bbox)


def register(conn: sqlite3.Connection, job_id: str, records: list[AssetRecord]) -> list[str]:
    """Store the records, replacing the job's assets of the kinds given. Returns their ids."""
    ids = [layout.asset_id(job_id, r.kind, r.seq) for r in records]
    kinds = sorted({r.kind for r in records})
    if kinds:
        conn.execute(f"DELETE FROM assets WHERE job_id = ? AND kind IN ({','.join('?' * len(kinds))})",
                     (job_id, *kinds))
    conn.executemany(
        "INSERT INTO assets(id, job_id, kind, page_no, seq, path, mime, sha256, width, height, bbox, caption_status,"
        " caption, description, visible_text, image_kind, caption_model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(asset_id, job_id, r.kind, r.page_no, r.seq, r.path, r.mime, r.sha256, r.width, r.height,
          json.dumps(list(r.bbox)) if r.bbox is not None else None, r.caption_status,
          r.caption, r.description, r.visible_text, r.image_kind, r.caption_model)
         for asset_id, r in zip(ids, records)],
    )
    conn.commit()
    return ids


def get(conn: sqlite3.Connection, asset_id: str) -> sqlite3.Row | None:
    """The asset's row, or None for anything that is not the id of a stored asset."""
    try:
        layout.parse_asset_id(asset_id)
    except ValueError:
        return None
    return conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()


def path(s: Settings, row) -> Path:
    """Where the asset's file is. Built from its id alone."""
    job_id, kind, seq = layout.parse_asset_id(row["id"])
    return layout.job_dir(s, job_id) / rel_path(kind, seq)


def records_of(conn: sqlite3.Connection, job_id: str) -> list[AssetRecord]:
    """The job's assets as stored now, captions included, in the order they were registered."""
    return [
        AssetRecord(r["kind"], r["page_no"], r["seq"], r["path"], r["mime"], r["sha256"], r["width"], r["height"],
                    tuple(json.loads(r["bbox"])) if r["bbox"] else None, r["caption_status"], r["caption"],
                    r["description"], r["visible_text"], r["image_kind"], r["caption_model"])
        for r in conn.execute("SELECT * FROM assets WHERE job_id = ? ORDER BY rowid", (job_id,))
    ]


def to_manifest(records: list[AssetRecord]) -> list[dict]:
    return [dataclasses.asdict(r) for r in records]


def from_manifest(entries: list[dict]) -> list[AssetRecord]:
    return [AssetRecord(**{**e, "bbox": tuple(e["bbox"]) if e.get("bbox") is not None else None}) for e in entries]
