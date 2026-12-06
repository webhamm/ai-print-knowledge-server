"""The owner's edits to a print.

The machine's reading of a print stays as it is. What the owner changes is kept
beside it in the job folder, the way everything else about a print is kept:

  edits.json   the changed details and the history of changes
  edited.md    the edited text, page by page (see `mdblocks`)
  history/     earlier versions of edited text, for undo

The index holds the merged view and is rebuilt from these files (`sync_index`),
so a reprocess, a re-description or a whole `reindex` never loses an edit.
A detail missing from edits.json is the machine's value.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from . import index, jobs, layout
from .chunk import Chunk, chunk_blocks
from .config import Settings

EDITS_FILE = "edits.json"
TEXT_FILE = "edited.md"
HISTORY_DIR = "history"
HISTORY_MAX = 50
TAGS_MAX = 20
NOTES_MAX = 20_000
FIELDS_MAX = 30
FIELD_NAME_MAX = 40
FIELD_VALUE_MAX = 2_000
NAME_MAX = 500
DESCRIPTION_MAX = 4_000
BY = ("portal", "hermes")
READY = ("ready", "ready_degraded")

_TAG_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"
_UNREADABLE = "The edits file of this print could not be read. Fix or remove edits.json in its folder first."
# Labels in the order details and history list them.
_KEY_LABELS = (("title", "title"), ("user_name", "user"), ("tags", "tags"), ("notes", "notes"), ("fields", "fields"))


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()        # "not given"; None means "back to the machine's value"


class EditError(ValueError):
    """An edit that was refused. The message says why, in plain words."""


class Conflict(EditError):
    """The print changed after the editor read it. `current` is how it stands now."""

    def __init__(self, message: str, current: dict):
        super().__init__(message)
        self.current = current


class NotFound(EditError):
    pass


# --- reading -----------------------------------------------------------------

def details(conn: sqlite3.Connection, s: Settings, job_id: str) -> dict:
    """The print's details as they stand: edited values where there are any."""
    row = _row(conn, job_id)
    data = _load_quiet(layout.job_dir(s, job_id))
    keys = [label for key, label in _KEY_LABELS if key in data]
    if data.get("pictures"):
        keys.append("pictures")
    if data.get("text_pages"):
        keys.append("text")
    return {
        "title": data.get("title") or row["title"] or "",
        "user": data.get("user_name") or row["user_name"] or "",
        "original_title": row["title"] or "",
        "original_user": row["user_name"] or "",
        "tags": list(data.get("tags") or []),
        "notes": data.get("notes") or "",
        "fields": dict(data.get("fields") or {}),
        "pictures": copy.deepcopy(data.get("pictures") or {}),
        "edited": bool(keys),
        "edited_keys": keys,
        "updated_at": data.get("updated_at"),
        "text_pages": [list(p) for p in data.get("text_pages") or []],
        "text_warning": _text_warning(row, data),
    }


def history(s: Settings, job_id: str) -> list[dict]:
    """The print's changes, oldest first, with whether each can be undone now."""
    entries = _load_quiet(layout.job_dir(s, job_id)).get("history") or []
    out = []
    for i, entry in enumerate(entries):
        later = _later_overlap(entries, i)
        out.append({"n": entry["n"], "at": entry["at"], "by": entry["by"], "changed": list(entry["changed"]),
                    "undoes": entry.get("undoes"), "undoable": later is None,
                    "blocked_by": later["n"] if later else None})
    return out


# --- changing ----------------------------------------------------------------

def update(conn: sqlite3.Connection, s: Settings, job_id: str, *, by: str, base: str | None = None,
           title=UNSET, user=UNSET, tags=UNSET, add_tags=(), remove_tags=(), notes=UNSET, fields=UNSET,
           pictures=UNSET, text=UNSET, page_from: int | None = None, page_to: int | None = None) -> dict:
    """Change any of the print's editable details. A detail left out stays as
    it is; None puts the machine's value back. `base` is the `updated_at` the
    caller started from ("" for a print never edited): a print changed since
    then is refused with Conflict. Returns `details` after the change."""
    _check_by(by)
    with _writing(conn):
        row = _row(conn, job_id)
        job_dir = layout.job_dir(s, job_id)
        data = _load(job_dir)
        _check_base(conn, s, job_id, data, base)
        change = _Change(data)
        if title is not UNSET:
            change.put("title", "title", _name(title, "title"))
        if user is not UNSET:
            change.put("user_name", "user", _name(user, "sender"))
        if tags is not UNSET or add_tags or remove_tags:
            change.put("tags", "tags", _tags(data, tags, add_tags, remove_tags))
        if notes is not UNSET:
            change.put("notes", "notes", _notes(notes))
        if fields is not UNSET:
            change.put("fields", "fields", _fields(fields))
        if pictures is not UNSET:
            _pictures(conn, job_id, change, pictures)
        if text is not UNSET:
            _text(conn, s, row, job_dir, change, text, page_from, page_to)
        if change.labels:
            _commit(conn, s, job_id, job_dir, change, by=by)
    return details(conn, s, job_id)


def undo(conn: sqlite3.Connection, s: Settings, job_id: str, n: int, *, by: str, base: str | None = None) -> dict:
    """Put back what change `n` replaced. Refused while a later change touched
    the same details; recorded as a change of its own."""
    _check_by(by)
    with _writing(conn):
        _row(conn, job_id)
        job_dir = layout.job_dir(s, job_id)
        data = _load(job_dir)
        _check_base(conn, s, job_id, data, base)
        entries = data.get("history") or []
        position = next((i for i, e in enumerate(entries) if e["n"] == n), None)
        if position is None:
            raise EditError(f"There is no change {n} in this print's history.")
        entry = entries[position]
        later = _later_overlap(entries, position)
        if later is not None:
            raise EditError(f"Undo the later change first: change {later['n']} ({', '.join(later['changed'])}).")
        change = _Change(data)
        for key, label in _KEY_LABELS:
            if key in entry["before"]:
                change.put(key, label, entry["before"][key])
        for asset_id, old in (entry["before"].get("pictures") or {}).items():
            change.put_picture(asset_id, old)
        if "text" in entry["before"]:
            _undo_text(job_dir, change, entry["before"]["text"])
        change.labels = list(entry["changed"])
        _commit(conn, s, job_id, job_dir, change, by=by, undoes=n)
    return details(conn, s, job_id)


def sync_index(conn: sqlite3.Connection, s: Settings, job_id: str) -> None:
    """Bring the index in line with the print's edit files: the job's edited
    columns, its tags, its pictures' edited words and its searchable text."""
    job_dir = layout.job_dir(s, job_id)
    data = _load_quiet(job_dir)
    tags = list(data.get("tags") or [])
    conn.execute(
        "UPDATE jobs SET title_edited = ?, user_edited = ?, notes = ?, fields = ?, tags = ?, edited_at = ? WHERE id = ?",
        (data.get("title"), data.get("user_name"), data.get("notes"),
         json.dumps(data["fields"], ensure_ascii=False) if data.get("fields") else None,
         json.dumps(tags) if tags else None, data.get("updated_at"), job_id))
    conn.execute("DELETE FROM job_tags WHERE job_id = ?", (job_id,))
    conn.executemany("INSERT INTO job_tags(job_id, tag) VALUES (?, ?)", [(job_id, t) for t in tags])
    conn.execute("UPDATE assets SET caption_edited = NULL, description_edited = NULL WHERE job_id = ?", (job_id,))
    for asset_id, words in (data.get("pictures") or {}).items():
        conn.execute("UPDATE assets SET caption_edited = ?, description_edited = ? WHERE id = ? AND job_id = ?",
                     (words.get("caption"), words.get("description"), asset_id, job_id))
    if (job_dir / "parsed.json").is_file():
        index.replace_chunks(conn, job_id, chunks_for(s, job_id))
        from . import captions          # captions imports the pipeline, which will import this module
        captions.sync_job(conn, s, job_id)
    conn.commit()


def chunks_for(s: Settings, job_id: str, parsed=None) -> list[Chunk]:
    """What the print is searched by: its text chunks and, when it has notes,
    fields or tags, one note chunk after them."""
    from .pipeline import load_parsed

    job_dir = layout.job_dir(s, job_id)
    parsed = parsed or load_parsed(job_dir)
    chunks = chunk_blocks(parsed.blocks)
    note = _note_text(_load_quiet(job_dir))
    if note:
        seq = max((c.seq for c in chunks), default=-1) + 1
        chunks.append(Chunk(seq=seq, kind="note", page_start=1, page_end=1, heading_path="Notes", content=note))
    return chunks


# --- the change being made ---------------------------------------------------

class _Change:
    """A copy of edits.json being changed, with what each change replaced."""

    def __init__(self, data: dict):
        self.old = data
        self.new = copy.deepcopy(data)
        self.labels: list[str] = []
        self.before: dict = {}
        self.files: dict[str, str | None] = {}     # files to write (None: remove), relative to the job folder

    def put(self, key: str, label: str, value) -> None:
        if value == self.new.get(key):
            return
        if key not in self.before:
            self.before[key] = copy.deepcopy(self.old.get(key))
        self.labels.append(label)
        if value is None:
            self.new.pop(key, None)
        else:
            self.new[key] = value

    def put_picture(self, asset_id: str, words: dict | None) -> None:
        pictures = self.new.setdefault("pictures", {})
        if words == pictures.get(asset_id):
            if not pictures:
                self.new.pop("pictures", None)
            return
        self.before.setdefault("pictures", {}).setdefault(
            asset_id, copy.deepcopy((self.old.get("pictures") or {}).get(asset_id)))
        self.labels.append(f"picture:{asset_id}")
        if words is None:
            pictures.pop(asset_id, None)
        else:
            pictures[asset_id] = words
        if not pictures:
            self.new.pop("pictures", None)


def _commit(conn: sqlite3.Connection, s: Settings, job_id: str, job_dir: Path, change: _Change, *, by: str,
            undoes: int | None = None) -> None:
    now = _stamp(change.old.get("updated_at"))
    entries = list(change.new.get("history") or [])
    n = int(change.new.get("next_n") or 1)
    entry = {"n": n, "at": now, "by": by, "changed": change.labels, "before": change.before}
    if undoes is not None:
        entry["undoes"] = undoes
    entries.append(entry)
    dropped, entries = entries[:-HISTORY_MAX], entries[-HISTORY_MAX:]
    change.new.update(version=1, history=entries, next_n=n + 1, updated_at=now)
    for rel, text in change.files.items():
        path = job_dir / rel
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(path, text)
    _write_atomic(job_dir / EDITS_FILE, json.dumps(change.new, indent=2, ensure_ascii=False) + "\n")
    _forget_files(job_dir, dropped, entries)
    sync_index(conn, s, job_id)
    where = "the portal" if by == "portal" else "Hermes"
    jobs.add_event(conn, job_id, "edit", "info",
                   f"{'undone' if undoes else 'changed'} from {where}: {', '.join(change.labels)}")


def _later_overlap(entries: list[dict], position: int) -> dict | None:
    """The first change after entries[position] that touched any of the same details."""
    mine = set(entries[position]["changed"])
    return next((e for e in entries[position + 1:] if mine & set(e["changed"])), None)


def _forget_files(job_dir: Path, dropped: list[dict], kept: list[dict]) -> None:
    """Delete the history text files only the dropped entries pointed at."""
    still = {f for e in kept for f in _files_of(e)}
    for name in {f for e in dropped for f in _files_of(e)} - still:
        (job_dir / name).unlink(missing_ok=True)


def _files_of(entry: dict) -> list[str]:
    return [unit["file"] for unit in entry.get("before", {}).get("text") or [] if unit.get("file")]


# --- checking what was given ---------------------------------------------------

def _name(value, what: str) -> str | None:
    if value is None:
        return None
    value = " ".join(str(value).split())
    if not value:
        raise EditError(f"The {what} cannot be empty. Leave it out, or ask for the original back.")
    if len(value) > NAME_MAX:
        raise EditError(f"The {what} is longer than {NAME_MAX} characters.")
    return value


def _tags(data: dict, tags, add, remove) -> list[str] | None:
    current = list(data.get("tags") or []) if tags is UNSET else list(tags or [])
    wanted = [_tag(t) for t in [*current, *(add or ())]]
    gone = {_tag(t) for t in remove or ()}
    result = sorted({t for t in wanted if t not in gone})
    if len(result) > TAGS_MAX:
        raise EditError(f"A print can have at most {TAGS_MAX} tags.")
    return result or None


def _tag(value) -> str:
    tag = "-".join(str(value).strip().lower().split())
    if not _TAG_RE.match(tag):
        raise EditError(f"The tag {str(value)!r} is not allowed: use letters, digits, - and _, "
                        "at most 32 characters.")
    return tag


def _notes(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    if len(value) > NOTES_MAX:
        raise EditError(f"The notes are longer than {NOTES_MAX:,} characters.")
    return value or None


def _fields(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise EditError("Fields must be names with values.")
    out: dict[str, str] = {}
    for name, text in value.items():
        name = " ".join(str(name).split())
        if not name:
            raise EditError("Every field needs a name.")
        if len(name) > FIELD_NAME_MAX:
            raise EditError(f"The field name {name[:20]!r}… is longer than {FIELD_NAME_MAX} characters.")
        text = "" if text is None else str(text).strip()
        if len(text) > FIELD_VALUE_MAX:
            raise EditError(f"The value of {name!r} is longer than {FIELD_VALUE_MAX:,} characters.")
        out[name] = text
    if len(out) > FIELDS_MAX:
        raise EditError(f"A print can have at most {FIELDS_MAX} fields.")
    return out or None


def _pictures(conn: sqlite3.Connection, job_id: str, change: _Change, pictures) -> None:
    if not isinstance(pictures, dict):
        raise EditError("Picture descriptions must be given per picture.")
    figures = {r[0] for r in conn.execute("SELECT id FROM assets WHERE job_id = ? AND kind = 'figure'", (job_id,))}
    for asset_id, words in pictures.items():
        if asset_id not in figures:
            raise EditError(f"This print has no picture {asset_id!r}.")
        if words is None:
            change.put_picture(asset_id, None)
            continue
        if not isinstance(words, dict) or not set(words) <= {"caption", "description"}:
            raise EditError("A picture takes a caption and a description.")
        merged = dict((change.new.get("pictures") or {}).get(asset_id) or {})
        for key in ("caption", "description"):
            if key not in words:
                continue
            value = "" if words[key] is None else str(words[key]).strip()
            limit = NAME_MAX if key == "caption" else DESCRIPTION_MAX
            if len(value) > limit:
                raise EditError(f"The picture's {key} is longer than {limit:,} characters.")
            if value:
                merged[key] = value
            else:
                merged.pop(key, None)
        change.put_picture(asset_id, merged or None)


def _text(conn, s, row, job_dir, change, text, page_from, page_to) -> None:
    raise EditError("Text editing is not available yet.")


def _undo_text(job_dir: Path, change: _Change, units: list[dict]) -> None:
    raise EditError("Text editing is not available yet.")


def _text_warning(row, data: dict) -> str | None:
    return None


def _note_text(data: dict) -> str:
    lines = []
    if data.get("tags"):
        lines.append("Tags: " + ", ".join(data["tags"]))
    lines += [f"{name}: {value}" for name, value in (data.get("fields") or {}).items()]
    head = "\n".join(lines)
    notes = data.get("notes") or ""
    return "\n\n".join(part for part in (head, notes) if part)


# --- plumbing ------------------------------------------------------------------

def _check_by(by: str) -> None:
    if by not in BY:
        raise ValueError(f"by must be one of {BY}, not {by!r}")


def _row(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
    row = None
    if layout.is_job_id(job_id or ""):
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise NotFound(f"No print with id {job_id}")
    return row


def _check_base(conn, s, job_id: str, data: dict, base: str | None) -> None:
    if base is None:
        return
    if (data.get("updated_at") or "") != base:
        raise Conflict("This was changed since you opened it.", current=details(conn, s, job_id))


@contextlib.contextmanager
def _writing(conn: sqlite3.Connection) -> Iterator[None]:
    """One edit at a time across the portal, the Hermes server and the worker."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    if conn.in_transaction:
        conn.commit()


def _load(job_dir: Path) -> dict:
    """edits.json, checked. A file that cannot be trusted stops the edit."""
    path = job_dir / EDITS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise EditError(_UNREADABLE) from exc
    if not _well_formed(data):
        raise EditError(_UNREADABLE)
    return data


def _load_quiet(job_dir: Path) -> dict:
    """edits.json for showing: an unreadable file shows the machine's values."""
    try:
        return _load(job_dir)
    except EditError:
        return {}


def _well_formed(data) -> bool:
    def strings(values) -> bool:
        return all(isinstance(v, str) for v in values)

    if not isinstance(data, dict):
        return False
    tags, fields = data.get("tags", []), data.get("fields", {})
    pictures, entries, pages = data.get("pictures", {}), data.get("history", []), data.get("text_pages", [])
    return all([
        all(isinstance(data.get(k, ""), str) for k in ("title", "user_name", "notes", "updated_at")),
        isinstance(tags, list) and strings(tags),
        isinstance(fields, dict) and strings(fields.values()),
        isinstance(pictures, dict) and all(isinstance(v, dict) and strings(v.values()) for v in pictures.values()),
        isinstance(entries, list) and all(
            isinstance(e, dict) and isinstance(e.get("n"), int) and isinstance(e.get("changed"), list)
            and isinstance(e.get("before"), dict) for e in entries),
        isinstance(pages, list) and all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(x, int) for x in p) for p in pages),
        isinstance(data.get("next_n", 1), int),
    ])


def _stamp(previous: str | None) -> str:
    """Now, to the microsecond, and always later than the previous stamp."""
    now = datetime.now(timezone.utc)
    if previous:
        try:
            last = datetime.strptime(previous, _STAMP).replace(tzinfo=timezone.utc)
        except ValueError:
            last = None
        if last is not None and now <= last:
            now = last + timedelta(microseconds=1)
    return now.strftime(_STAMP)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
