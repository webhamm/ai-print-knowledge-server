"""Rewrites of a print's text by the model, as drafts the owner keeps or throws away.

The portal asks for a rewrite; the worker sends the text and the instruction to
the model set for pictures (VLM_BASE_URL, VLM_MODEL) and saves its answer. Like
everything else about a print, a draft lives in the job folder:

  drafts/<id>.json     what was asked, by whom, for which pages, and where it stands
  drafts/<id>.src.md   the text as it was when the rewrite was asked for
  drafts/<id>.md       the model's rewrite, once it is ready

The `drafts` table only lets the worker find the waiting ones quickly; `reindex`
fills it again from the files.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import edits, jobs, layout
from .config import RemoteInferenceBlocked, Settings
from .mdblocks import join_marked, split_marked
from .vlm import VisionClient, VisionUnavailable

log = logging.getLogger(__name__)

DRAFTS_DIR = "drafts"
INPUT_MAX = 60_000          # characters of text one rewrite may take
ONE_REQUEST_MAX = 12_000    # up to this, one request; longer text goes page by page
INSTRUCTION_MAX = 2_000
KEEP_DAYS = 30
_ID_OK = set("0123456789abcdef")


def create(conn: sqlite3.Connection, s: Settings, job_id: str, instruction: str, *, page_from: int | None = None,
           page_to: int | None = None, by: str = "portal") -> dict:
    """Queue a rewrite of pages `page_from`..`page_to` (the whole print by default)."""
    if by not in edits.BY:
        raise ValueError(f"by must be one of {edits.BY}, not {by!r}")
    instruction = " ".join(str(instruction or "").split())
    if not instruction:
        raise edits.EditError("Say how the text should be rewritten.")
    if len(instruction) > INSTRUCTION_MAX:
        raise edits.EditError(f"The instruction is longer than {INSTRUCTION_MAX:,} characters.")
    first, last = edits.text_range(conn, s, job_id, page_from, page_to)
    source = edits.editor_text(conn, s, job_id, first, last)
    if len(source) > INPUT_MAX:
        raise edits.EditError(f"This text is too long to rewrite in one go (over {INPUT_MAX:,} characters). "
                              "Rewrite a range of pages instead.")
    draft_id = secrets.token_hex(6)
    folder = _folder(s, job_id)
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / f"{draft_id}.src.md", source)
    draft = {"id": draft_id, "job_id": job_id, "instruction": instruction, "first": first, "last": last, "by": by,
             "status": "pending", "created_at": jobs.now_iso(), "error": None}
    _save(folder, draft)
    conn.execute("INSERT INTO drafts(id, job_id, status, created_at) VALUES (?, ?, 'pending', ?)",
                 (draft_id, job_id, draft["created_at"]))
    conn.commit()
    jobs.add_event(conn, job_id, "rewrite", "info", f"a rewrite was asked for: {instruction[:120]}")
    return get(conn, s, job_id, draft_id)


def get(conn: sqlite3.Connection, s: Settings, job_id: str, draft_id: str) -> dict:
    """The draft, its rewritten `text` (None until ready) and the `current` text of its pages."""
    folder = _folder(s, job_id)
    draft = _load(folder, draft_id)
    text_path = folder / f"{draft_id}.md"
    draft["text"] = text_path.read_text() if text_path.is_file() else None
    try:
        draft["current"] = edits.editor_text(conn, s, job_id, draft["first"], draft["last"])
    except (OSError, ValueError, edits.EditError):
        draft["current"] = ""
    return draft


def for_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> list[dict]:
    """The print's drafts, newest first."""
    rows = conn.execute("SELECT id FROM drafts WHERE job_id = ? ORDER BY created_at DESC, rowid DESC", (job_id,))
    out = []
    for (draft_id,) in rows.fetchall():
        try:
            out.append(get(conn, s, job_id, draft_id))
        except edits.NotFound:
            continue
    return out


def run_one(conn: sqlite3.Connection, s: Settings, client: VisionClient) -> bool:
    """Rewrite the oldest waiting draft. Returns whether there was one."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT id, job_id FROM drafts WHERE status = 'pending' ORDER BY created_at, rowid LIMIT 1").fetchone()
    if row is None:
        conn.commit()
        return False
    conn.execute("UPDATE drafts SET status = 'running' WHERE id = ?", (row["id"],))
    conn.commit()
    folder = _folder(s, row["job_id"])
    try:
        draft = _load(folder, row["id"])
    except edits.NotFound:
        conn.execute("DELETE FROM drafts WHERE id = ?", (row["id"],))
        conn.commit()
        return True
    _set(conn, folder, draft, "running")
    try:
        source = (folder / f"{draft['id']}.src.md").read_text()
        text = _rewrite(client, source, draft)
    except (VisionUnavailable, RemoteInferenceBlocked) as exc:
        _set(conn, folder, draft, "failed", error=f"The model did not answer: {exc}")
        return True
    except Exception as exc:        # a draft must never stop the worker
        log.exception("the rewrite %s of %s failed", draft["id"], row["job_id"])
        _set(conn, folder, draft, "failed", error=f"The rewrite failed: {type(exc).__name__}: {exc}")
        return True
    _write(folder / f"{draft['id']}.md", text)
    _set(conn, folder, draft, "ready")
    jobs.add_event(conn, row["job_id"], "rewrite", "info", "a rewrite is ready to keep or throw away")
    return True


def keep(conn: sqlite3.Connection, s: Settings, job_id: str, draft_id: str) -> dict:
    """Save the draft as the text of its pages. Refused if that text changed since the draft was asked for."""
    folder = _folder(s, job_id)
    draft = _load(folder, draft_id)
    if draft["status"] != "ready":
        raise edits.EditError("This rewrite is not ready to keep.")
    source = (folder / f"{draft_id}.src.md").read_text()
    now = edits.editor_text(conn, s, job_id, draft["first"], draft["last"])
    if " ".join(now.split()) != " ".join(source.split()):
        raise edits.EditError("The text changed since this draft was made.")
    text = (folder / f"{draft_id}.md").read_text()
    try:
        result = edits.update(conn, s, job_id, by=draft["by"], text=text, page_from=draft["first"],
                              page_to=draft["last"])
    except edits.Conflict as exc:
        raise edits.EditError("The text changed since this draft was made.") from exc
    _set(conn, folder, draft, "kept")
    return result


def discard(conn: sqlite3.Connection, s: Settings, job_id: str, draft_id: str) -> None:
    folder = _folder(s, job_id)
    _load(folder, draft_id)
    _remove(conn, folder, draft_id)


def prune(conn: sqlite3.Connection, s: Settings, now: datetime | None = None) -> int:
    """Remove drafts older than KEEP_DAYS, whatever became of them. Returns how many."""
    before = ((now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = conn.execute("SELECT id, job_id FROM drafts WHERE created_at < ? AND status != 'running'", (before,)).fetchall()
    for draft_id, job_id in old:
        _remove(conn, _folder(s, job_id), draft_id)
    return len(old)


def recover(conn: sqlite3.Connection, s: Settings) -> None:
    """At worker start: a draft left running by a stopped worker waits to be run again."""
    for draft_id, job_id in conn.execute("SELECT id, job_id FROM drafts WHERE status = 'running'").fetchall():
        folder = _folder(s, job_id)
        try:
            _set(conn, folder, _load(folder, draft_id), "pending")
        except edits.NotFound:
            conn.execute("DELETE FROM drafts WHERE id = ?", (draft_id,))
    conn.commit()


def restore(conn: sqlite3.Connection, s: Settings, job_id: str) -> None:
    """Fill the drafts table from the print's draft files (for `reindex`)."""
    for path in sorted(_folder(s, job_id).glob("*.json")):
        try:
            draft = _load(path.parent, path.stem)
        except edits.NotFound:
            continue
        status = "pending" if draft["status"] == "running" else draft["status"]
        conn.execute("INSERT OR REPLACE INTO drafts(id, job_id, status, created_at) VALUES (?, ?, ?, ?)",
                     (draft["id"], job_id, status, draft["created_at"]))


# --- plumbing ------------------------------------------------------------------

def _rewrite(client: VisionClient, source: str, draft: dict) -> str:
    sections = split_marked(source, draft["first"], draft["last"])
    if len(source) <= ONE_REQUEST_MAX or not sections or len(sections) == 1:
        return client.rewrite(source, draft["instruction"])
    return join_marked([(a, b, client.rewrite(text, draft["instruction"]) if text.strip() else "")
                        for a, b, text in sections])


def _folder(s: Settings, job_id: str) -> Path:
    return layout.job_dir(s, job_id) / DRAFTS_DIR


def _load(folder: Path, draft_id: str) -> dict:
    if not draft_id or not set(draft_id) <= _ID_OK:
        raise edits.NotFound(f"No draft {draft_id!r}")
    path = folder / f"{draft_id}.json"
    try:
        draft = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise edits.NotFound(f"No draft {draft_id!r}") from exc
    if not isinstance(draft, dict) or draft.get("id") != draft_id:
        raise edits.NotFound(f"No draft {draft_id!r}")
    return draft


def _set(conn: sqlite3.Connection, folder: Path, draft: dict, status: str, *, error: str | None = None) -> None:
    draft["status"], draft["error"] = status, error
    _save(folder, draft)
    conn.execute("UPDATE drafts SET status = ? WHERE id = ?", (status, draft["id"]))
    conn.commit()


def _remove(conn: sqlite3.Connection, folder: Path, draft_id: str) -> None:
    for name in (f"{draft_id}.json", f"{draft_id}.md", f"{draft_id}.src.md"):
        (folder / name).unlink(missing_ok=True)
    conn.execute("DELETE FROM drafts WHERE id = ?", (draft_id,))
    conn.commit()


def _save(folder: Path, draft: dict) -> None:
    keep = {k: v for k, v in draft.items() if k not in ("text", "current")}
    _write(folder / f"{draft['id']}.json", json.dumps(keep, indent=2, ensure_ascii=False) + "\n")


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
