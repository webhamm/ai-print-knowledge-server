"""One job through its stages: normalize → parse → chunk and index.

Each stage records itself in `job.json` and is skipped when its output is
already there, so a retry after a crash carries on instead of starting over.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import sqlite3
from pathlib import Path

from . import index, jobs, layout, normalize
from .chunk import chunk_blocks
from .config import Settings
from .jobs import write_manifest  # noqa: F401  (the manifest is written through here)
from .parse import Block, PageInfo, ParsedDoc, ParseError, Table, parse_pdf

log = logging.getLogger(__name__)

READY = ("ready", "ready_degraded")
_PARSE_OUTPUTS = ("document.md", "parsed.json", "docling.json")


def process_job(conn: sqlite3.Connection, s: Settings, job_id: str) -> None:
    """Run every stage that still needs running, then release the job as ready (or failed)."""
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise KeyError(job_id)
    job_dir = layout.job_dir(s, job_id)
    manifest = jobs.read_manifest(job_dir)
    manifest.setdefault("stages", {})
    try:
        _normalize(conn, job, job_dir, manifest)
        parsed = _parse(conn, s, job, job_dir, manifest)
        _index(conn, job_id, job_dir, manifest, parsed)
    except (ParseError, normalize.UnsupportedFormat, normalize.RasterError) as exc:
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


def load_parsed(job_dir: Path) -> ParsedDoc:
    """The parse result saved beside the document, as the stages after parsing need it."""
    data = json.loads((Path(job_dir) / "parsed.json").read_text())
    return ParsedDoc(
        markdown=(Path(job_dir) / "document.md").read_text(),
        blocks=[Block(**b) for b in data["blocks"]],
        pages=[PageInfo(**p) for p in data["pages"]],
        figures=[],
        tables=[Table(t["seq"], t["page_no"], tuple(t["bbox"]), Path(job_dir) / t["csv_path"], t["markdown"])
                for t in data["tables"]],
        engine=data["engine"],
        title=data["title"],
        note=data.get("note", ""),
        layer_chars={int(k): v for k, v in data.get("layer_chars", {}).items()},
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
    reused = _copy_from_first_print(conn, s, job, job_dir)
    if reused:
        parsed = load_parsed(job_dir)
        message, level = f"same file as {reused}; its parse was reused", "info"
    else:
        def progress(done: int, total: int) -> None:
            manifest["progress"] = {"stage": "parse", "done": done, "total": total}
            jobs.write_manifest(job_dir, manifest)

        parsed = parse_pdf(job_dir / "document.pdf", job_dir, job_name=job["job_name"] or "",
                           force_ocr=bool(manifest.get("raster_origin")), s=s, progress=progress)
        _save_parsed(job_dir, parsed)
        if parsed.engine == "docling":
            message, level = f"{len(parsed.pages)} page(s), {len(parsed.tables)} table(s)", "info"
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
    _mark(manifest, job_dir, "parse", engine=parsed.engine, **({"reused_from": reused} if reused else {}))
    jobs.add_event(conn, job["id"], "parse", level, message)
    return parsed


def _index(conn, job_id: str, job_dir: Path, manifest: dict, parsed: ParsedDoc) -> None:
    stored = conn.execute(
        "SELECT count(*) FROM chunks WHERE job_id = ? AND kind IN ('text', 'table')", (job_id,)).fetchone()[0]
    if _done(manifest, "index") and stored == manifest["stages"]["index"].get("chunks"):
        return
    jobs.set_status(conn, job_id, "indexing")
    chunks = chunk_blocks(parsed.blocks)
    index.write_chunks(conn, job_id, chunks)
    _mark(manifest, job_dir, "index", chunks=len(chunks))
    jobs.add_event(conn, job_id, "index", "info", f"{len(chunks)} chunk(s) searchable")


def _save_parsed(job_dir: Path, parsed: ParsedDoc) -> None:
    data = {
        "engine": parsed.engine,
        "title": parsed.title,
        "note": parsed.note,
        "blocks": [dataclasses.asdict(b) for b in parsed.blocks],
        "pages": [dataclasses.asdict(p) for p in parsed.pages],
        "tables": [{"seq": t.seq, "page_no": t.page_no, "bbox": list(t.bbox),
                    "csv_path": str(t.csv_path.relative_to(job_dir)), "markdown": t.markdown}
                   for t in parsed.tables],
        "layer_chars": parsed.layer_chars,
    }
    _write_atomic(job_dir / "parsed.json", json.dumps(data))
    _write_atomic(job_dir / "document.md", parsed.markdown)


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
    for name in _PARSE_OUTPUTS:
        if (source / name).is_file():
            tmp = job_dir / f".{name}.tmp"
            shutil.copyfile(source / name, tmp)
            os.replace(tmp, job_dir / name)
    if (source / "tables").is_dir():
        shutil.copytree(source / "tables", job_dir / "tables", dirs_exist_ok=True)
    return first_id


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
