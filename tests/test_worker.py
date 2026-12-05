"""The worker loop: take in what the printer left, then process jobs one at a time."""
import json

from printinbox import cli, db, index, inbox, layout, pipeline, worker


def rows(s):
    conn = db.connect(s.db_path)
    try:
        return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id")}
    finally:
        conn.close()


def test_pdf_end_to_end(s, testpage_pdf, run_worker):
    job_id = inbox.submit(s, testpage_pdf, job_name="Untitled", user_name="sam")
    run_worker()

    job = rows(s)[job_id]
    assert job["status"] == "ready" and job["user_name"] == "sam"
    job_dir = layout.job_dir(s, job_id)
    for name in ("original.pdf", "document.pdf", "document.md", "docling.json", "job.json"):
        assert (job_dir / name).is_file(), name
    assert list(layout.inbox_dir(s).iterdir()) == []
    conn = db.connect(s.db_path)
    try:
        hit = index.search(conn, s, "7391").hits[0]
    finally:
        conn.close()
    assert hit.job_id == job_id and hit.page == 1


def test_queued_jobs_processed_in_order(s, testpage_pdf, tmp_path, run_worker):
    # Printed while the containers were off: three hand-offs are waiting when the worker starts.
    import pdfs

    ids = []
    for n in range(3):
        doc = pdfs.html_to_pdf(f"<h1>Queued {n}</h1><p>Waiting document number {n}, marker QUEUED{n}.</p>",
                               tmp_path / f"q{n}.pdf")
        ids.append(inbox.submit(s, doc, job_name=f"queued-{n}", received_at=f"2026-12-05T10:00:0{n}Z",
                                job_id=f"20261205T10000{n}Z-0000000{n}"))
    run_worker()

    jobs_now = rows(s)
    assert [jobs_now[i]["status"] for i in ids] == ["ready"] * 3
    conn = db.connect(s.db_path)
    try:
        finished = [r["job_id"] for r in conn.execute("SELECT job_id FROM events WHERE stage = 'index' ORDER BY id")]
        assert finished == ids
        for n, job_id in enumerate(ids):
            assert [h.job_id for h in index.search(conn, s, f"QUEUED{n}").hits] == [job_id]
    finally:
        conn.close()


def test_parse_crash_then_retry(s, testpage_pdf, run_worker, monkeypatch):
    job_id = inbox.submit(s, testpage_pdf)
    real = pipeline.parse_pdf
    state = {"calls": 0}

    def flaky(*a, **k):
        state["calls"] += 1
        if state["calls"] == 1:
            raise MemoryError("worker ran out of memory")
        return real(*a, **k)

    monkeypatch.setattr(pipeline, "parse_pdf", flaky)
    run_worker()
    job = rows(s)[job_id]
    assert (job["status"], job["attempts"], job["locked_by"]) == ("received", 1, None)
    assert "out of memory" in job["error"]

    run_worker()
    job = rows(s)[job_id]
    assert (job["status"], job["attempts"], job["error"]) == ("ready", 2, None)


def test_three_crashes_park_the_job(s, testpage_pdf, run_worker, monkeypatch):
    job_id = inbox.submit(s, testpage_pdf)
    monkeypatch.setattr(pipeline, "parse_pdf", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("always broken")))
    for _ in range(4):
        run_worker()
    job = rows(s)[job_id]
    assert (job["status"], job["attempts"]) == ("failed", 3)
    assert "always broken" in (layout.failed_dir(s) / job_id / "error.txt").read_text()
    assert (layout.job_dir(s, job_id) / "original.pdf").exists()


def test_broken_handoff_is_set_aside_and_the_rest_continue(s, testpage_pdf, run_worker):
    bad = layout.inbox_dir(s) / "not-a-job"
    bad.mkdir(parents=True)
    (bad / "meta.json").write_text("{}")
    job_id = inbox.submit(s, testpage_pdf)
    run_worker()
    assert rows(s)[job_id]["status"] == "ready"
    assert (layout.failed_dir(s) / "not-a-job" / "error.txt").exists()
    assert list(layout.inbox_dir(s).iterdir()) == []


def test_worker_with_nothing_to_do_returns(s, run_worker):
    run_worker()
    assert rows(s) == {}


def test_cli_submit_then_worker_once(s, testpage_pdf, monkeypatch, capsys):
    monkeypatch.setenv("PRINTINBOX_DATA", str(s.data_dir))
    monkeypatch.setenv("PRINTINBOX_DB", str(s.db_path))
    assert cli.main(["submit", str(testpage_pdf), "--name", "From the CLI", "--user", "pat"]) == 0
    job_id = capsys.readouterr().out.strip().splitlines()[-1]
    assert layout.is_job_id(job_id)
    meta = json.loads((layout.inbox_dir(s) / job_id / "meta.json").read_text())
    assert (meta["job_name"], meta["user_name"]) == ("From the CLI", "pat")

    assert cli.main(["worker", "--once"]) == 0
    job = rows(s)[job_id]
    assert (job["status"], job["job_name"], job["user_name"]) == ("ready", "From the CLI", "pat")


def test_cli_submit_missing_file(s, monkeypatch, capsys):
    monkeypatch.setenv("PRINTINBOX_DATA", str(s.data_dir))
    assert cli.main(["submit", "/nonexistent/file.pdf"]) == 2
    assert "not found" in capsys.readouterr().err


def test_worker_notes_that_it_is_alive(s, run_worker):
    run_worker()
    conn = db.connect(s.db_path)
    try:
        seen = conn.execute("SELECT value FROM meta WHERE key = 'worker_seen_at'").fetchone()[0]
    finally:
        conn.close()
    assert seen.startswith("20") and seen.endswith("Z")
