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
from .markdown import apply_caption, link_assets
from .mdblocks import Section, join_marked, markdown_to_blocks, split_marked
from .parse import Block, blocks_to_markdown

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
TEXT_MAX = 2_000_000
BY = ("portal", "assistant", "hermes")
READY = ("ready", "ready_degraded")

TEXT_CHANGED = "The text changed since this draft was made."

_TAG_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
# A picture link followed, on the very next lines, by the quoted description the
# text is shown with (see markdown.apply_caption). The description is the
# picture's own; it is taken off before saved text is read back into pages.
_SHOWN_DESCRIPTION_RE = re.compile(r"^(!\[[^\]\n]*\]\(asset://[^)\s]+\)[ \t]*)(?:\n>[^\n]*)+", re.MULTILINE)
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
        standing, later = _standing(entries, i)
        out.append({"n": entry["n"], "at": entry["at"], "by": entry["by"], "changed": list(entry["changed"]),
                    "undoes": entry.get("undoes"), "undone": not standing,
                    "undoable": standing and later is None, "blocked_by": later["n"] if later else None})
    return out


def all_tags(conn: sqlite3.Connection) -> list[dict]:
    """Every tag in use and on how many prints, by name."""
    return [{"tag": r[0], "count": r[1]}
            for r in conn.execute("SELECT tag, count(*) FROM job_tags GROUP BY tag ORDER BY tag")]


def saved(s: Settings, job_id: str) -> dict:
    """What the owner changed on a print, for an export: edits.json without its history."""
    data = _load_quiet(layout.job_dir(s, job_id))
    return {k: v for k, v in data.items() if k not in ("history", "next_n", "version")}


# --- changing ----------------------------------------------------------------

def update(conn: sqlite3.Connection, s: Settings, job_id: str, *, by: str, base: str | None = None,
           title=UNSET, user=UNSET, tags=UNSET, add_tags=(), remove_tags=(), notes=UNSET, fields=UNSET,
           pictures=UNSET, text=UNSET, page_from: int | None = None, page_to: int | None = None,
           expect_text: str | None = None) -> dict:
    """Change any of the print's editable details. A detail left out stays as
    it is; None puts the machine's value back. `base` is the `updated_at` the
    caller started from ("" for a print never edited): a print changed since
    then is refused with Conflict. `expect_text` is the editor text of the
    pages the caller started from (a rewrite keeps it): if those pages read
    differently now, the change is refused. Returns `details` after the change."""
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
        if expect_text is not None:
            first, last = _range(row, job_dir, _units(data, job_dir), page_from, page_to)
            if not _same_text(editor_text(conn, s, job_id, first, last), expect_text):
                raise EditError(TEXT_CHANGED)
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
        standing, later = _standing(entries, position)
        if not standing:
            raise EditError(f"Change {n} has already been undone.")
        if later is not None:
            raise EditError(f"Undo the later change first: change {later['n']} ({', '.join(later['changed'])}).")
        change = _Change(data)
        for key, label in _KEY_LABELS:
            if key in entry["before"]:
                change.put(key, label, entry["before"][key])
        for asset_id, old in (entry["before"].get("pictures") or {}).items():
            change.put_picture(asset_id, old)
        if any(label.startswith("text:") for label in entry["changed"]):
            _undo_text(job_dir, change, entry["before"].get("text") or [], entry["changed"])
        change.labels = list(entry["changed"])
        _commit(conn, s, job_id, job_dir, change, by=by, undoes=n)
    return details(conn, s, job_id)


def sync_index(conn: sqlite3.Connection, s: Settings, job_id: str, *, chunks: bool = True) -> None:
    """Bring the index in line with the print's edit files: the job's edited
    columns, its tags, its pictures' edited words and, unless `chunks` is
    False (the pipeline writes them itself), its searchable text."""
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
    if chunks and (job_dir / "parsed.json").is_file():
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
    merged = merged_blocks(s, job_id, parsed)
    chunks = chunk_blocks([b for b, _ in merged])
    spans = {b.page_no: span for b, span in merged if span[1] > span[0]}
    for c in chunks:                    # a chunk of text edited for several pages stands for all of them
        if c.page_start in spans:
            c.page_end = max(c.page_end, spans[c.page_start][1])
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
    where = "the portal" if by == "portal" else s.assistant_name
    jobs.add_event(conn, job_id, "edit", "info",
                   f"{'undone' if undoes else 'changed'} from {where}: {', '.join(change.labels)}")


def _standing(entries: list[dict], position: int) -> tuple[bool, dict | None]:
    """Whether entries[position] is still in effect, and the first later change
    still in effect that touched any of the same details. A change and the undo
    that took it back cancel out, so after undoing change 3 one can undo change 2."""
    mine = entries[position]
    in_effect = [mine]
    for later in entries[position + 1:]:
        target = next((e for e in in_effect if e["n"] == later.get("undoes")), None)
        if target is not None:
            in_effect.remove(target)
        else:
            in_effect.append(later)
    if mine not in in_effect:
        return False, None
    touched = set(mine["changed"])
    return True, next((e for e in in_effect[1:] if touched & set(e["changed"])), None)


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
    figures = {r["id"]: r for r in conn.execute(
        "SELECT id, caption, description FROM assets WHERE job_id = ? AND kind = 'figure'", (job_id,))}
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
            if value and _same_text(figures[asset_id][key] or "", value):
                value = ""          # the model's own words, sent back unchanged: not the owner's
            if value:
                merged[key] = value
            else:
                merged.pop(key, None)
        change.put_picture(asset_id, merged or None)


def _text(conn, s, row, job_dir: Path, change: _Change, text, page_from, page_to) -> None:
    """Replace the text of a range of pages (the whole print by default).

    With page markers, each marked section is its own edit and only sections
    that differ from what is shown now are kept; without them, the text is one
    edit covering the range. None puts the machine's text back for the range."""
    units = _units(change.new, job_dir)
    first, last = _range(row, job_dir, units, page_from, page_to)
    pages = _page_count(row, job_dir)
    whole = first == 1 and last == pages
    # A unit is inside the range by the pages the print has now; after a
    # reprocess that left fewer pages, the pages it had past the end go with it.
    inside = [u for u in units if first <= u[0] and min(u[1], pages) <= last and u[0] <= pages]
    stranded = [u for u in units if u[0] > pages]
    if text is None:
        new_units: list[Section] = []
        gone = inside + (stranded if whole else [])
    else:
        text = _SHOWN_DESCRIPTION_RE.sub(r"\1", str(text).replace("\r\n", "\n"))
        if len(text) > TEXT_MAX:
            raise EditError(f"The text is longer than {TEXT_MAX:,} characters.")
        try:
            sections = split_marked(text, first, last)
        except ValueError as exc:
            raise EditError(str(exc)) from exc
        if sections is None:
            sections = [(first, last, text.strip())]
        else:
            named = {p for a, b, _ in sections for p in range(a, b + 1)}
            missing = [p for p in range(first, last + 1) if p not in named]
            if missing:
                raise EditError(f"Page {missing[0]} has no marker. Keep one marker for each page, or remove them all.")
        shown = {(a, b): t for a, b, t in split_marked(editor_text(conn, s, row["id"], first, last), first, last)}
        new_units = [(a, b, t) for a, b, t in sections if _same_text(shown.get((a, b)), t) is False]
        gone = [u for u in inside if any(u[0] <= b and min(u[1], pages) >= a for a, b, _ in new_units)]
        if not new_units:
            return
    touched = sorted({p for a, b, _ in [*new_units, *gone] for p in range(a, b + 1)})
    if not touched:
        return
    kept = [u for u in units if u not in gone]
    _put_units(job_dir, change, sorted([*kept, *new_units]), removed=gone, touched=touched)


def text_range(conn: sqlite3.Connection, s: Settings, job_id: str, page_from: int | None = None,
               page_to: int | None = None) -> tuple[int, int]:
    """The pages a text edit or a rewrite of `page_from`..`page_to` covers (the
    whole print by default). Refused while the print is being read, for pages it
    does not have, and for a range that cuts through pages edited together."""
    row = _row(conn, job_id)
    job_dir = layout.job_dir(s, job_id)
    return _range(row, job_dir, _units(_load_quiet(job_dir), job_dir), page_from, page_to)


def _range(row, job_dir: Path, units: list[Section], page_from, page_to) -> tuple[int, int]:
    if row["status"] not in READY:
        raise EditError("The text can be changed once the print has been read; it is still being read.")
    pages = _page_count(row, job_dir)
    first, last = page_from or 1, page_to or pages
    if not 1 <= first <= last <= pages:
        raise EditError(f"This print has pages 1 to {pages}; pages {first} to {last} are not all in it.")
    for a, b, _ in units:
        b = min(b, pages)           # pages past the end, after a reprocess, do not count
        if a <= last and b >= first and (a < first or b > last):
            raise EditError(f"Pages {a}–{b} were edited together; edit them together.")
    return first, last


def _undo_text(job_dir: Path, change: _Change, removed: list[dict], labels: list[str]) -> None:
    """Take out the edits the undone change made and put back the ones it replaced."""
    pages = {int(label.split(":", 1)[1]) for label in labels if label.startswith("text:")}
    units = _units(change.new, job_dir)
    gone = [u for u in units if any(p in pages for p in range(u[0], u[1] + 1))]
    back = [(u["first"], u["last"], (job_dir / u["file"]).read_text()) for u in removed if u.get("file")]
    kept = [u for u in units if u not in gone]
    _put_units(job_dir, change, sorted([*kept, *back]), removed=gone, touched=sorted(pages))


def _put_units(job_dir: Path, change: _Change, units: list[Section], *, removed: list[Section],
               touched: list[int]) -> None:
    """Record the print's new set of edited sections, keeping the ones replaced for undo."""
    saved = []
    for a, b, t in removed:
        name = f"{HISTORY_DIR}/text-{secrets.token_hex(6)}-{a}.md"
        change.files[name] = t
        saved.append({"first": a, "last": b, "file": name})
    change.before.setdefault("text", []).extend(saved)
    change.labels.extend(f"text:{p}" for p in touched)
    change.files[TEXT_FILE] = join_marked(units) if units else None
    if units:
        change.new["text_pages"] = [[a, b] for a, b, _ in units]
    else:
        change.new.pop("text_pages", None)


def _same_text(shown: str | None, given: str) -> bool:
    """Whether two texts read the same. Line breaks count (in Markdown they make
    headings, paragraphs and table rows); spaces at line ends and Windows line
    endings do not."""
    if shown is None:
        return False
    return _plain(shown) == _plain(given)


def _plain(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()


def _units(data: dict, job_dir: Path) -> list[Section]:
    """The print's edited sections, from edited.md (or the change being made)."""
    if not data.get("text_pages"):
        return []
    path = job_dir / TEXT_FILE
    try:
        sections = split_marked(path.read_text(), 1, 10**6) if path.is_file() else None
    except (OSError, ValueError):
        sections = None
    return sorted(sections or [])


def _page_count(row, job_dir: Path) -> int:
    if row["page_count"]:
        return int(row["page_count"])
    from .pipeline import load_parsed

    return len(load_parsed(job_dir).pages)


def _text_warning(row, data: dict) -> str | None:
    pages = row["page_count"] or 0
    past = [p for p in data.get("text_pages") or [] if pages and p[1] > pages]
    if not past:
        return None
    a, b = past[0]
    which = f"page {a}" if a == b else f"pages {a}–{b}"
    return (f"The edited text of {which} is kept, but this print now has {pages} "
            f"page{'' if pages == 1 else 's'}: it was read again since the edit.")


# --- the merged text -------------------------------------------------------------

def merged_blocks(s: Settings, job_id: str, parsed=None) -> list[tuple[Block, tuple[int, int]]]:
    """The print's blocks with edited pages in place of the machine's, each
    with the pages it stands for."""
    from .pipeline import load_parsed

    job_dir = layout.job_dir(s, job_id)
    parsed = parsed or load_parsed(job_dir)
    units = _units(_load_quiet(job_dir), job_dir)
    covered = {p: u for u in units for p in range(u[0], u[1] + 1)}
    tables = {t.seq: t.markdown for t in parsed.tables}
    by_page: dict[int, list[Block]] = {}
    for block in parsed.blocks:
        by_page.setdefault(block.page_no, []).append(block)
    out: list[tuple[Block, tuple[int, int]]] = []
    for page in sorted({*by_page, *(u[0] for u in units)}):
        unit = covered.get(page)
        if unit is None:
            out += [(b, (page, page)) for b in by_page.get(page, [])]
        elif unit[0] == page:
            out += [(b, (unit[0], unit[1]))
                    for b in markdown_to_blocks(unit[2], page, job_id=job_id, tables=tables)]
    return out


def document_markdown(conn: sqlite3.Connection, s: Settings, job_id: str, first: int = 1,
                      last: int | None = None) -> str | None:
    """The print's text as people and the assistant see it: edited pages merged in,
    picture links in place with their (edited) descriptions. A range takes
    every block, edited or not, that touches it. None before the print is read."""
    from .pipeline import load_parsed

    job_dir = layout.job_dir(s, job_id)
    if not (job_dir / "parsed.json").is_file():
        return None
    parsed = load_parsed(job_dir)
    top = last if last is not None else 10**9
    blocks = [b for b, (a, z) in merged_blocks(s, job_id, parsed) if a <= top and z >= first]
    text = link_assets(blocks_to_markdown(blocks), parsed.figures, job_id)
    for r in conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind = 'figure'", (job_id,)):
        description = r["description_edited"] or (r["description"] if r["caption_status"] == "done" else "") or ""
        caption = r["caption_edited"] or (r["caption"] if r["caption_status"] == "done" else "") \
            or description.split("\n")[0]
        if caption or description:
            text = apply_caption(text, r["id"], caption, description)
    return text


def editor_text(conn: sqlite3.Connection, s: Settings, job_id: str, first: int = 1, last: int | None = None) -> str:
    """The text for the editor: a marker line before each page (or edited range
    of pages), picture links without their descriptions."""
    from .pipeline import load_parsed

    job_dir = layout.job_dir(s, job_id)
    parsed = load_parsed(job_dir)
    pages = _page_count(_row(conn, job_id), job_dir)
    top = min(last if last is not None else pages, pages)
    units = _units(_load_quiet(job_dir), job_dir)
    covered = {p: u for u in units for p in range(u[0], u[1] + 1)}
    sections: list[Section] = []
    for page in range(first, top + 1):
        unit = covered.get(page)
        if unit is not None:
            if unit[0] == page or page == first:
                sections.append((unit[0], min(unit[1], pages), unit[2]))
            continue
        blocks = [b for b in parsed.blocks if b.page_no == page]
        sections.append((page, page, link_assets(blocks_to_markdown(blocks), parsed.figures, job_id).strip()))
    return join_marked(sections)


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
    """One edit at a time across the portal, the MCP server and the worker."""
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
        isinstance(entries, list) and all(_entry_well_formed(e) for e in entries),
        isinstance(pages, list) and all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(x, int) for x in p) for p in pages),
        isinstance(data.get("next_n", 1), int),
    ])


def _entry_well_formed(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    before = entry.get("before")
    units = before.get("text", []) if isinstance(before, dict) else None
    return all([
        isinstance(entry.get("n"), int) and not isinstance(entry.get("n"), bool),
        isinstance(entry.get("at"), str) and entry.get("by") in BY,
        isinstance(entry.get("changed"), list) and all(isinstance(c, str) for c in entry["changed"]),
        entry.get("undoes") is None or (isinstance(entry["undoes"], int) and not isinstance(entry["undoes"], bool)),
        isinstance(before, dict),
        isinstance(units, list) and all(
            isinstance(u, dict) and isinstance(u.get("first"), int) and isinstance(u.get("last"), int)
            and (u.get("file") is None or isinstance(u.get("file"), str)) for u in units),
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
