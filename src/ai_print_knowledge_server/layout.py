"""Where things live on disk, and how assets are named.

Ids are validated here so that nothing built from a URL or a tool argument
can become a path outside the data directory.
"""
from __future__ import annotations

import re
from pathlib import Path

from .config import Settings

JOB_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")

_KIND_LETTER = {"page": "p", "thumb": "t", "figure": "f", "table": "b", "original": "o", "pdf": "d"}
_LETTER_KIND = {letter: kind for kind, letter in _KIND_LETTER.items()}
_ASSET_ID_RE = re.compile(r"^(\d{8}T\d{6}Z-[0-9a-f]{8})-([a-z])(\d{4})$")


def is_job_id(value: str) -> bool:
    return bool(JOB_ID_RE.match(value))


def inbox_dir(s: Settings) -> Path:
    return s.data_dir / "inbox"


def exports_dir(s: Settings) -> Path:
    return s.data_dir / "exports"


def failed_dir(s: Settings) -> Path:
    return s.data_dir / "failed"


def logs_dir(s: Settings) -> Path:
    return s.data_dir / "logs"


def backups_dir(s: Settings) -> Path:
    return s.data_dir / "backups"


def job_rel_dir(job_id: str) -> str:
    """Path of a job's folder relative to the data dir: jobs/YYYY/MM/<id>."""
    if not is_job_id(job_id):
        raise ValueError(f"not a job id: {job_id!r}")
    return f"jobs/{job_id[:4]}/{job_id[4:6]}/{job_id}"


def job_dir(s: Settings, job_id: str) -> Path:
    return s.data_dir / job_rel_dir(job_id)


def asset_id(job_id: str, kind: str, seq: int) -> str:
    if not is_job_id(job_id):
        raise ValueError(f"not a job id: {job_id!r}")
    if kind not in _KIND_LETTER:
        raise ValueError(f"unknown asset kind: {kind!r}")
    if not 0 <= seq <= 9999:
        raise ValueError(f"asset sequence out of range: {seq}")
    return f"{job_id}-{_KIND_LETTER[kind]}{seq:04d}"


def parse_asset_id(value: str) -> tuple[str, str, int]:
    match = _ASSET_ID_RE.match(value or "")
    if not match or match.group(2) not in _LETTER_KIND:
        raise ValueError(f"not an asset id: {value!r}")
    return match.group(1), _LETTER_KIND[match.group(2)], int(match.group(3))
