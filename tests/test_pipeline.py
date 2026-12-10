"""One job through the stages: normalize → parse → chunk → index."""
import json
import threading

import pytest

from ai_print_knowledge_server import index, inbox, jobs, layout, normalize, pipeline

WORKABLE = jobs.WORKABLE


def take_in(conn, s, clients, pdf_path, **kw):
    job_id = inbox.submit(s, pdf_path, **kw)
    (item,) = [p for p in inbox.scan(s) if p.name == job_id]
    inbox.intake(conn, s, item, clients)
    return job_id


def row(conn, job_id):
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def test_submit_matches_the_hook_contract(s, testpage_pdf):
    job_id = inbox.submit(s, testpage_pdf, job_name="Trip plan", user_name="sam")
    item = layout.inbox_dir(s) / job_id
    meta = json.loads((item / "meta.json").read_text())
    assert layout.is_job_id(job_id) and meta["id"] == job_id
    assert set(meta) == {"id", "received_at", "ipp_job_id", "ipp_job_uuid", "job_name", "user_name",
                         "content_type", "spool_path", "payload", "size_bytes"}
    assert meta["job_name"] == "Trip plan" and meta["user_name"] == "sam"
    assert meta["content_type"] == "application/pdf" and meta["payload"] == "payload.pdf"
    assert (item / "payload.pdf").read_bytes() == testpage_pdf.read_bytes()
    assert meta["size_bytes"] == testpage_pdf.stat().st_size
    assert [p.name for p in layout.inbox_dir(s).iterdir()] == [job_id]      # no temp folder left


def test_submit_defaults_the_name_to_the_file(s, testpage_pdf):
    job_id = inbox.submit(s, testpage_pdf)
    meta = json.loads((layout.inbox_dir(s) / job_id / "meta.json").read_text())
    assert meta["job_name"] == "testpage.pdf"


def test_process_job_writes_everything(s, conn, clients, testpage_pdf):
    job_id = take_in(conn, s, clients, testpage_pdf, job_name="Untitled", user_name="sam")
    assert jobs.claim(conn, "w1", WORKABLE) == job_id
    pipeline.process_job(conn, s, job_id)

    r = row(conn, job_id)
    assert (r["status"], r["locked_by"], r["error"]) == ("ready", None, None)
    assert r["title"] == "Apks Server Check" and r["page_count"] == 1
    assert r["parse_engine"] == "docling" and r["ocr_used"] == 0
    job_dir = layout.job_dir(s, job_id)
    names = {p.name for p in job_dir.iterdir()}
    assert {"original.pdf", "document.pdf", "document.md", "docling.json", "job.json", "parsed.json", "tables",
            "figures", "pages", "thumbs"} <= names
    assert (job_dir / "document.pdf").read_bytes() == testpage_pdf.read_bytes()
    assert "APKS SERVER TEST PAGE 7391" in (job_dir / "document.md").read_text()
    manifest = jobs.read_manifest(job_dir)
    assert manifest["title"] == "Apks Server Check" and manifest["page_count"] == 1
    assert {k: v["status"] for k, v in manifest["stages"].items()} == {
        "normalize": "done", "parse": "done", "render": "done", "index": "done"}
    stages = [e["stage"] for e in conn.execute("SELECT stage FROM events WHERE job_id = ? ORDER BY id", (job_id,))]
    assert stages == ["intake", "normalize", "parse", "render", "index"]
    hit = index.search(conn, s, "7391").hits[0]
    assert hit.job_id == job_id and hit.page == 1


def test_stage_outputs_not_recomputed(s, conn, clients, testpage_pdf, monkeypatch):
    job_id = take_in(conn, s, clients, testpage_pdf)
    pipeline.process_job(conn, s, job_id)
    job_dir = layout.job_dir(s, job_id)
    before = {n: (job_dir / n).stat().st_mtime_ns for n in (
        "document.pdf", "document.md", "docling.json", "pages/p0001.webp", "thumbs/p0001.webp", "figures/f0001.png")}

    def must_not_run(*a, **k):
        raise AssertionError("stage ran again")

    monkeypatch.setattr(pipeline, "parse_pdf", must_not_run)
    monkeypatch.setattr(pipeline.normalize, "normalize", must_not_run)
    monkeypatch.setattr(pipeline.render, "render_pages", must_not_run)
    pipeline.process_job(conn, s, job_id)
    assert before == {n: (job_dir / n).stat().st_mtime_ns for n in before}
    assert row(conn, job_id)["status"] == "ready"
    assert len(index.search(conn, s, "7391").hits) == 1


def test_lost_index_is_rebuilt_from_files(s, conn, clients, testpage_pdf, monkeypatch):
    job_id = take_in(conn, s, clients, testpage_pdf)
    pipeline.process_job(conn, s, job_id)
    conn.execute("DELETE FROM chunks WHERE job_id = ?", (job_id,))
    conn.commit()
    monkeypatch.setattr(pipeline, "parse_pdf", lambda *a, **k: (_ for _ in ()).throw(AssertionError("parsed again")))
    pipeline.process_job(conn, s, job_id)
    assert index.search(conn, s, "7391").hits[0].job_id == job_id


def test_duplicate_reuses_parse(s, conn, clients, testpage_pdf, monkeypatch):
    calls = []
    real = pipeline.parse_pdf
    monkeypatch.setattr(pipeline, "parse_pdf", lambda *a, **k: calls.append(1) or real(*a, **k))
    first = take_in(conn, s, clients, testpage_pdf, job_name="First print")
    pipeline.process_job(conn, s, first)
    second = take_in(conn, s, clients, testpage_pdf, job_name="Second print")
    assert row(conn, second)["duplicate_of"] == first
    pipeline.process_job(conn, s, second)

    assert len(calls) == 1
    assert row(conn, first)["status"] == row(conn, second)["status"] == "ready"
    assert row(conn, second)["title"] == "Apks Server Check"
    # The same text; each print links to its own copy of the picture.
    assert (layout.job_dir(s, second) / "document.md").read_text() == (
        layout.job_dir(s, first) / "document.md").read_text().replace(first, second)
    assert (layout.job_dir(s, second) / "tables" / "t0001.csv").exists()
    assert [h.job_id for h in index.search(conn, s, "7391").hits] == [first]
    assert len(index.search(conn, s, "7391", include_duplicates=True).hits) == 2


def test_unsupported_format_fails_clearly(s, conn, clients, tmp_path):
    archive = tmp_path / "files.zip"
    archive.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    job_id = take_in(conn, s, clients, archive, content_type="application/zip")
    jobs.claim(conn, "w1", WORKABLE)
    pipeline.process_job(conn, s, job_id)
    r = row(conn, job_id)
    assert r["status"] == "failed" and "application/zip" in r["error"] and r["locked_by"] is None
    assert (layout.job_dir(s, job_id) / "original.bin").read_bytes().startswith(b"PK")
    assert "application/zip" in (layout.failed_dir(s) / job_id / "error.txt").read_text()
    assert jobs.claim(conn, "w1", WORKABLE) is None


def test_encrypted_pdf_fails_with_a_plain_message(s, conn, clients, testpage_pdf, tmp_path):
    import pdfs

    job_id = take_in(conn, s, clients, pdfs.encrypted(tmp_path / "locked.pdf", testpage_pdf))
    pipeline.process_job(conn, s, job_id)
    r = row(conn, job_id)
    assert r["status"] == "failed" and "encrypted" in r["error"]
    assert (layout.job_dir(s, job_id) / "original.pdf").exists()


def test_fallback_parse_is_ready_degraded(s, conn, clients, testpage_pdf, monkeypatch):
    from ai_print_knowledge_server import parse

    monkeypatch.setattr(parse, "_convert_window", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    job_id = take_in(conn, s, clients, testpage_pdf)
    pipeline.process_job(conn, s, job_id)
    r = row(conn, job_id)
    assert (r["status"], r["parse_engine"]) == ("ready_degraded", "pdfium-fallback")
    assert index.search(conn, s, "7391").hits[0].job_id == job_id
    warnings = [e["message"] for e in conn.execute(
        "SELECT message FROM events WHERE job_id = ? AND level = 'warning'", (job_id,))]
    assert any("no model" in m for m in warnings)


def test_normalize_pdf_links_and_counts(tmp_path, testpage_pdf):
    out = tmp_path / "document.pdf"
    result = normalize.normalize(testpage_pdf, "application/pdf", out)
    assert (result.page_count, result.raster_origin) == (1, False)
    assert out.read_bytes() == testpage_pdf.read_bytes()


def test_normalize_trusts_the_bytes_over_the_label(tmp_path, testpage_pdf):
    # Some clients label a PDF as application/octet-stream.
    result = normalize.normalize(testpage_pdf, "application/octet-stream", tmp_path / "document.pdf")
    assert result.page_count == 1


def test_normalize_rejects_other_formats(tmp_path):
    other = tmp_path / "x.bin"
    other.write_bytes(b"\x00\x01\x02 not a document")
    with pytest.raises(normalize.UnsupportedFormat) as err:
        normalize.normalize(other, "application/vnd.hp-pcl", tmp_path / "document.pdf")
    assert "application/vnd.hp-pcl" in str(err.value)
    assert not (tmp_path / "document.pdf").exists()


def test_manifest_is_atomic(tmp_path):
    big = {"id": "x", "assets": [{"n": i, "pad": "p" * 200} for i in range(400)]}
    pipeline.write_manifest(tmp_path, big)
    stop = threading.Event()

    def writer():
        n = 0
        while not stop.is_set():
            n += 1
            pipeline.write_manifest(tmp_path, {**big, "round": n})

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        for _ in range(300):
            assert len(jobs.read_manifest(tmp_path)["assets"]) == 400
    finally:
        stop.set()
        thread.join()
