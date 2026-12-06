"""One job through its stages: normalize → parse → render → chunk and index.
Pages that text recognition could not read are given to the vision model on
the way, and the job's pictures are queued to be described afterwards.

Each stage records itself in `job.json` and is skipped when its output is
already there, so a retry after a crash carries on instead of starting over.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import secrets
import shutil
import sqlite3
from pathlib import Path

from . import assets, captions, edits, index, jobs, layout, normalize, render
from .config import RemoteInferenceBlocked, Settings
from .jobs import write_manifest  # noqa: F401  (the manifest is written through here)
from .markdown import link_assets
from .parse import Block, Figure, PageInfo, ParsedDoc, ParseError, Table, blocks_to_markdown, parse_pdf
from .vlm import PictureUnreadable, VisionClient, VisionUnavailable

log = logging.getLogger(__name__)

READY = ("ready", "ready_degraded")
_PARSE_FILES = ("parsed.json", "docling.json")      # what a reprint takes over from the first print,
_PARSE_FOLDERS = ("tables", "figures")              # besides writing its own document.md
_ASSET_KINDS = ("page", "thumb", "figure", "table")
TRANSCRIBE_MAX_PAGES = 10       # unread pages given to the vision model while the job is processed


class TooLarge(Exception):
    """The printed file is over MAX_JOB_BYTES."""


def process_job(conn: sqlite3.Connection, s: Settings, job_id: str, vision: VisionClient | None = None) -> None:
    """Run every stage that still needs running, then release the job as ready (or failed).

    With `vision`, pages that text recognition could not read are transcribed by the vision model.
    """
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise KeyError(job_id)
    job_dir = layout.job_dir(s, job_id)
    manifest = jobs.read_manifest(job_dir)
    manifest.setdefault("stages", {})
    try:
        _check_size(job, s)
        _normalize(conn, job, job_dir, manifest)
        parsed = _parse(conn, s, job, job_dir, manifest)
        _render(conn, job_id, job_dir, manifest, parsed)
        parsed = _transcribe(conn, job, job_dir, manifest, parsed, vision)
        captions.select_targets(conn, job_id, parsed)
        _index(conn, s, job_id, job_dir, manifest, parsed)
        edits.sync_index(conn, s, job_id, chunks=False)     # the owner's words for pictures, before captions
        captions.sync_job(conn, s, job_id, manifest)
    except (ParseError, TooLarge, normalize.UnsupportedFormat, normalize.RasterError) as exc:
        # Nothing a retry could fix: say why and keep the original for download.
        manifest["error"] = str(exc)
        manifest.pop("progress", None)
        jobs.write_manifest(job_dir, manifest)
        jobs.fail_permanently(conn, s, job_id, str(exc))
        return
    manifest.pop("progress", None)
    manifest.pop("error", None)
    jobs.write_manifest(job_dir, manifest)
    jobs.release(conn, job_id, "ready" if manifest.get("parse_engine") == "docling" else "ready_degraded")


def _check_size(job, s: Settings) -> None:
    size = job["size_bytes"] or 0
    if size > s.max_job_bytes:
        raise TooLarge(f"This print is {_size(size)}, over the limit of {_size(s.max_job_bytes)} (MAX_JOB_BYTES). "
                       "It was not read. The original file is kept and can be downloaded.")


def _size(count: int) -> str:
    return f"{count / 2**20:.0f} MB" if count >= 2**20 else f"{count} bytes"


def load_parsed(job_dir: Path) -> ParsedDoc:
    """The parse result saved beside the document, as the stages after parsing need it."""
    job_dir = Path(job_dir)
    data = json.loads((job_dir / "parsed.json").read_text())
    blocks = [Block(**b) for b in data["blocks"]]
    return ParsedDoc(
        markdown=blocks_to_markdown(blocks),
        blocks=blocks,
        pages=[PageInfo(**p) for p in data["pages"]],
        figures=[Figure(f["seq"], f["page_no"], tuple(f["bbox"]), job_dir / f["path"], f["width"], f["height"],
                        f.get("text", "")) for f in data.get("figures", [])],
        tables=[Table(t["seq"], t["page_no"], tuple(t["bbox"]), Path(job_dir) / t["csv_path"], t["markdown"])
                for t in data["tables"]],
        engine=data["engine"],
        title=data["title"],
        note=data.get("note", ""),
        layer_chars={int(k): v for k, v in data.get("layer_chars", {}).items()},
        text_only_from=data.get("text_only_from"),
    )


def _done(manifest: dict, stage: str) -> bool:
    return manifest["stages"].get(stage, {}).get("status") == "done"


def _mark(manifest: dict, job_dir: Path, stage: str, **info) -> None:
    manifest["stages"][stage] = {"status": "done", "at": jobs.now_iso(), **info}
    jobs.write_manifest(job_dir, manifest)


def _normalize(conn, job, job_dir: Path, manifest: dict) -> None:
    if _done(manifest, "normalize") and (job_dir / "document.pdf").is_file():
        return
    jobs.set_status(conn, job["id"], "normalizing")
    result = normalize.normalize(job_dir / manifest["original"], job["source_format"], job_dir / "document.pdf")
    conn.execute("UPDATE jobs SET page_count = ? WHERE id = ?", (result.page_count, job["id"]))
    conn.commit()
    manifest["page_count"] = result.page_count
    manifest["raster_origin"] = result.raster_origin
    _mark(manifest, job_dir, "normalize", pages=result.page_count)
    jobs.add_event(conn, job["id"], "normalize", "info", f"{result.page_count} page(s)")


def _parse(conn, s: Settings, job, job_dir: Path, manifest: dict) -> ParsedDoc:
    if _done(manifest, "parse") and all((job_dir / n).is_file() for n in ("document.md", "parsed.json")):
        return load_parsed(job_dir)
    jobs.set_status(conn, job["id"], "parsing")
    for folder in _PARSE_FOLDERS:          # nothing from an earlier run may linger
        shutil.rmtree(job_dir / folder, ignore_errors=True)
    reused = _copy_from_first_print(conn, s, job, job_dir)
    if reused:
        parsed = load_parsed(job_dir)
        # The same text, with the picture links pointing at this job's own copies.
        _write_atomic(job_dir / "document.md", link_assets(parsed.markdown, parsed.figures, job["id"]))
        message, level = f"same file as {reused}; its parse was reused", "info"
    else:
        def progress(done: int, total: int) -> None:
            manifest["progress"] = {"stage": "parse", "done": done, "total": total}
            jobs.write_manifest(job_dir, manifest)

        parsed = parse_pdf(job_dir / "document.pdf", job_dir, job_name=job["job_name"] or "",
                           force_ocr=bool(manifest.get("raster_origin")), s=s, progress=progress)
        _save_parsed(job_dir, parsed, job["id"])
        if parsed.engine == "docling":
            message = f"{len(parsed.pages)} page(s), {len(parsed.tables)} table(s), {len(parsed.figures)} picture(s)"
            level = "info"
        else:
            message, level = f"layout parsing failed, plain text used instead ({parsed.note})", "warning"
    ocr_used = any(p.ocr_used for p in parsed.pages)
    conn.execute(
        "UPDATE jobs SET title = ?, parse_engine = ?, ocr_used = ?, page_count = ?, updated_at = ? WHERE id = ?",
        (parsed.title, parsed.engine, int(ocr_used), len(parsed.pages), jobs.now_iso(), job["id"]),
    )
    conn.commit()
    manifest.update(title=parsed.title, parse_engine=parsed.engine, ocr_used=ocr_used, page_count=len(parsed.pages))
    manifest.pop("progress", None)
    manifest.pop("pages_text_only_from", None)
    if parsed.text_only_from:
        manifest["pages_text_only_from"] = parsed.text_only_from
    _mark(manifest, job_dir, "parse", engine=parsed.engine, **({"reused_from": reused} if reused else {}))
    jobs.add_event(conn, job["id"], "parse", level, message)
    if parsed.text_only_from:
        first, last = parsed.text_only_from, len(parsed.pages)
        which = f"Pages {first} to {last} are" if last > first else f"Page {first} is"
        jobs.add_event(conn, job["id"], "parse", "warning",
                       f"{which} over the limit of {s.max_pages} pages (MAX_PAGES): the text was taken as it is, "
                       "without layout, tables or text recognition")
    return parsed


def _render(conn, job_id: str, job_dir: Path, manifest: dict, parsed: ParsedDoc) -> None:
    """Page pictures and thumbnails, then every asset of the job into the index."""
    marks = ",".join("?" * len(_ASSET_KINDS))
    listed = manifest.get("assets")
    if _done(manifest, "render") and listed is not None and all((job_dir / a["path"]).is_file() for a in listed):
        stored = conn.execute(f"SELECT count(*) FROM assets WHERE job_id = ? AND kind IN ({marks})",
                              (job_id, *_ASSET_KINDS)).fetchone()[0]
        if stored != len(listed):
            # The index lost them; the files and the manifest still have everything.
            conn.execute(f"DELETE FROM assets WHERE job_id = ? AND kind IN ({marks})", (job_id, *_ASSET_KINDS))
            assets.register(conn, job_id, assets.from_manifest(listed))
        return

    def progress(done: int, total: int) -> None:
        if done % 10 == 0 and done < total:
            manifest["progress"] = {"stage": "render", "done": done, "total": total}
            jobs.write_manifest(job_dir, manifest)

    records = render.render_pages(job_dir / "document.pdf", job_dir, progress=progress)
    pages = len(records) // 2
    records += [assets.record_for_file(job_dir, "figure", f.page_no, f.seq, width=f.width, height=f.height,
                                       bbox=f.bbox) for f in parsed.figures]
    records += [assets.record_for_file(job_dir, "table", t.page_no, t.seq, bbox=t.bbox) for t in parsed.tables]
    _keep_captions(conn, job_id, manifest, records)
    conn.execute(f"DELETE FROM assets WHERE job_id = ? AND kind IN ({marks})", (job_id, *_ASSET_KINDS))
    assets.register(conn, job_id, records)
    manifest["assets"] = assets.to_manifest(records)
    manifest.pop("progress", None)
    _mark(manifest, job_dir, "render", pages=pages)
    jobs.add_event(conn, job_id, "render", "info",
                   f"{pages} page picture(s), {len(parsed.figures)} figure(s), {len(parsed.tables)} table file(s)")


def _keep_captions(conn, job_id: str, manifest: dict, records: list[assets.AssetRecord]) -> None:
    """Rendering again must not lose what the vision model already said: a
    picture with the same bytes as one described before keeps its description."""
    said = {(a.kind, a.sha256): a
            for a in [*assets.from_manifest(manifest.get("assets") or []), *assets.records_of(conn, job_id)]
            if a.caption_status == "done"}
    for record in records:
        old = said.get((record.kind, record.sha256))
        if old is not None:
            record.caption_status = "done"
            record.caption, record.description, record.visible_text = old.caption, old.description, old.visible_text
            record.image_kind, record.caption_model = old.image_kind, old.caption_model


def _transcribe(conn, job, job_dir: Path, manifest: dict, parsed: ParsedDoc,
                vision: VisionClient | None) -> ParsedDoc:
    """Give pages that text recognition could not read to the vision model, a few
    per job; what it reads becomes part of the document. Pages it does not get
    to are described later from the caption queue instead."""
    read_before = {b.page_no for b in parsed.blocks if b.kind == "page"}
    unread = [p.page_no for p in parsed.pages if captions.needs_reading(p) and p.page_no not in read_before]
    if not unread or vision is None:
        return parsed
    if not vision.healthy():
        jobs.add_event(conn, job["id"], "transcribe", "warning",
                       f"{len(unread)} page(s) could not be read as text and the vision model is not answering; "
                       "they will be described when it is back")
        return parsed
    texts: dict[int, str] = {}
    failures = 0
    for page_no in unread[:TRANSCRIBE_MAX_PAGES]:
        try:
            texts[page_no] = vision.transcribe_page(job_dir / assets.rel_path("page", page_no))
        except (VisionUnavailable, PictureUnreadable, RemoteInferenceBlocked) as exc:
            log.warning("page %s of %s was not transcribed: %s", page_no, job["id"], exc)
            failures += 1
            if failures == 2:       # the model is not coping; do not hold the job up for the rest
                break
    left = len(unread) - len(texts)
    later = f"; {left} more will be described later" if left else ""
    if not texts:
        jobs.add_event(conn, job["id"], "transcribe", "warning", f"the vision model could not read any page{later}")
        return parsed
    blocks = _with_page_text(parsed.blocks, texts)
    parsed = dataclasses.replace(parsed, blocks=blocks, markdown=blocks_to_markdown(blocks))
    manifest["stages"].pop("index", None)       # the text changed: whatever was indexed is out of date
    jobs.write_manifest(job_dir, manifest)
    _save_parsed(job_dir, parsed, job["id"])
    jobs.add_event(conn, job["id"], "transcribe", "info", f"{len(texts)} page(s) read by the vision model{later}")
    return parsed


def _with_page_text(blocks: list[Block], texts: dict[int, str]) -> list[Block]:
    """The blocks with each transcribed page's text in place of what recognition
    made of that page. Pictures and tables found on the page stay."""
    out: list[Block] = []
    waiting = sorted(texts)

    def place(upto: int) -> None:
        while waiting and waiting[0] <= upto:
            page_no = waiting.pop(0)
            out.append(Block("page", 0, texts[page_no], page_no, page_no))

    for block in blocks:
        place(block.page_no)
        if block.page_no in texts and block.kind in ("heading", "text"):
            continue
        out.append(block)
    place(max(texts))
    return out


def _index(conn, s: Settings, job_id: str, job_dir: Path, manifest: dict, parsed: ParsedDoc) -> None:
    """The print's searchable text: the machine's reading with the owner's edited pages in place."""
    stored = conn.execute(
        "SELECT count(*) FROM chunks WHERE job_id = ? AND seq < ?", (job_id, index.CAPTION_SEQ)).fetchone()[0]
    if _done(manifest, "index") and stored == manifest["stages"]["index"].get("chunks"):
        return
    jobs.set_status(conn, job_id, "indexing")
    chunks = edits.chunks_for(s, job_id, parsed)
    index.write_chunks(conn, job_id, chunks)
    _mark(manifest, job_dir, "index", chunks=len(chunks))
    jobs.add_event(conn, job_id, "index", "info", f"{len(chunks)} chunk(s) searchable")


def _save_parsed(job_dir: Path, parsed: ParsedDoc, job_id: str) -> None:
    data = {
        "engine": parsed.engine,
        "title": parsed.title,
        "note": parsed.note,
        "blocks": [dataclasses.asdict(b) for b in parsed.blocks],
        "pages": [dataclasses.asdict(p) for p in parsed.pages],
        "tables": [{"seq": t.seq, "page_no": t.page_no, "bbox": list(t.bbox),
                    "csv_path": str(t.csv_path.relative_to(job_dir)), "markdown": t.markdown}
                   for t in parsed.tables],
        "figures": [{"seq": f.seq, "page_no": f.page_no, "bbox": list(f.bbox),
                     "path": str(f.path.relative_to(job_dir)), "width": f.width, "height": f.height, "text": f.text}
                    for f in parsed.figures],
        "layer_chars": parsed.layer_chars,
        "text_only_from": parsed.text_only_from,
    }
    _write_atomic(job_dir / "parsed.json", json.dumps(data))
    _write_atomic(job_dir / "document.md", link_assets(parsed.markdown, parsed.figures, job_id))


def _copy_from_first_print(conn, s: Settings, job, job_dir: Path) -> str | None:
    """If this is a reprint of a finished job, copy that job's parse output. Returns its id."""
    first_id = job["duplicate_of"]
    if not first_id:
        return None
    first = conn.execute("SELECT status FROM jobs WHERE id = ?", (first_id,)).fetchone()
    if first is None or first["status"] not in READY:
        return None
    source = layout.job_dir(s, first_id)
    if not all((source / n).is_file() for n in ("document.md", "parsed.json")):
        return None
    for name in _PARSE_FILES:
        if (source / name).is_file():
            tmp = job_dir / f".{name}.tmp"
            shutil.copyfile(source / name, tmp)
            os.replace(tmp, job_dir / name)
    for folder in _PARSE_FOLDERS:
        if (source / folder).is_dir():
            shutil.copytree(source / folder, job_dir / folder, dirs_exist_ok=True)
    return first_id


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
