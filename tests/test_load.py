"""Load: one very long print, and several prints at the same moment.
Slow; run with `scripts/test.sh -m slow`."""
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import pdfs
import ai_print_knowledge_server
from ai_print_knowledge_server import db, inbox, layout, worker
from ai_print_knowledge_server.api.app import create_app
from ai_print_knowledge_server.config import Settings

pytestmark = pytest.mark.slow


def settings_at(root):
    return Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                    portal_base_url="http://printhost.local:8630")


def test_300_page_job(tmp_path):
    # Review Focus 4: memory stays bounded, progress is visible, the job finishes.
    pages = 300
    s = settings_at(tmp_path)
    job_id = inbox.submit(s, pdfs.many_pages(tmp_path / "long.pdf", pages), job_name="long manual")
    manifest = layout.job_dir(s, job_id) / "job.json"
    # The worker runs as its own process so that its memory can be measured. The
    # model address is a closed local port: nothing leaves this machine.
    env = {**os.environ, "APKS_DATA": str(s.data_dir), "APKS_DB": str(s.db_path),
           "VLM_BASE_URL": "http://127.0.0.1:9/v1", "EMBED_BASE_URL": "http://127.0.0.1:9/v1",
           "PYTHONPATH": str(Path(ai_print_knowledge_server.__file__).resolve().parents[1])}
    log = tmp_path / "worker.log"
    started = time.monotonic()
    with open(log, "w") as out:
        child = subprocess.Popen([sys.executable, "-m", "ai_print_knowledge_server.cli", "worker", "--once"], env=env,
                                 stdout=out, stderr=subprocess.STDOUT)
        seen = set()
        while True:
            # wait4 instead of Popen.poll: it also says how much memory the process used at its peak.
            pid, status, usage = os.wait4(child.pid, os.WNOHANG)
            if pid:
                child.returncode = os.waitstatus_to_exitcode(status)
                break
            try:
                progress = json.loads(manifest.read_text()).get("progress") or {}
            except (OSError, ValueError):
                progress = {}
            if progress.get("stage") == "parse":
                assert progress["total"] == pages
                seen.add(progress["done"])
            time.sleep(0.05)
    took = time.monotonic() - started
    text = log.read_text()
    assert child.returncode == 0, text[-3000:]

    conn = db.connect(s.db_path)
    try:
        row = conn.execute("SELECT status, page_count, parse_engine FROM jobs WHERE id = ?", (job_id,)).fetchone()
        assert (row["status"], row["page_count"], row["parse_engine"]) == ("ready", pages, "docling")
        found = conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'LONGDOC0300'").fetchone()[0]
        assert found == 1
        assert conn.execute("SELECT count(*) FROM assets WHERE job_id = ? AND kind = 'page'",
                            (job_id,)).fetchone()[0] == pages
    finally:
        conn.close()
    # One step of progress per window of 20 pages. The last one is replaced
    # within moments by the next stage, so it may go unseen.
    assert set(range(20, pages, 20)) <= seen, sorted(seen)
    peak = usage.ru_maxrss * 1024          # Linux reports kilobytes
    print(f"\n{pages} pages: {took:.0f} s, peak memory {peak / 2**30:.2f} GB, progress steps seen: {len(seen)}")
    assert peak < 3 * 2**30, f"the worker used {peak / 2**30:.2f} GB at its peak"
    assert took < 120 + 30 * pages
    assert "database is locked" not in text


NORMALIZE = """
import sys
from pathlib import Path
from ai_print_knowledge_server import normalize
print(normalize.normalize(Path(sys.argv[1]), "image/pwg-raster", Path(sys.argv[2])).page_count)
"""


def test_300_page_raster_job_becomes_a_pdf_in_bounded_memory(tmp_path):
    # Phones and "print as image" send pictures of pages, not a PDF. A long one
    # must not need memory in step with its page count.
    import numpy as np

    import rasters
    from ai_print_knowledge_server import parse

    pages, width, height = 300, 2480, 3508          # A4 at 300 dpi, gray
    rng = np.random.default_rng(3)
    page = np.full((height, width), 255, dtype=np.uint8)
    for top in range(300, height - 300, 100):        # lines of "text": dark specks on white
        ink = rng.random((20, 1800)) < 0.35
        page[top:top + 20, 340:2140][ink] = rng.integers(0, 90, int(ink.sum()), dtype=np.uint8)
    one = rasters.pwg_page(width, height, 300, 8, rasters.CSPACE_SGRAY,
                           rasters.lines_from_rows([row.tobytes() for row in page]))
    original, out = tmp_path / "long.pwg", tmp_path / "document.pdf"
    with open(original, "wb") as fh:
        fh.write(b"RaS2")
        for _ in range(pages):
            fh.write(one)
    size = original.stat().st_size
    assert size < Settings(data_dir=tmp_path).max_job_bytes, "the test file must be one the worker would accept"

    env = {**os.environ, "PYTHONPATH": str(Path(ai_print_knowledge_server.__file__).resolve().parents[1])}
    log = tmp_path / "normalize.log"
    started = time.monotonic()
    with open(log, "w") as fh:
        child = subprocess.Popen([sys.executable, "-c", NORMALIZE, str(original), str(out)], env=env,
                                 stdout=fh, stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
    took = time.monotonic() - started
    text = log.read_text()
    assert child.returncode == 0, text[-3000:]
    assert text.split()[-1] == str(pages) and parse.page_count(out) == pages
    assert sorted(p.name for p in tmp_path.iterdir()) == ["document.pdf", "long.pwg", "normalize.log"]
    peak = usage.ru_maxrss * 1024          # Linux reports kilobytes
    print(f"\n{pages} raster pages ({size / 2**20:.0f} MB): {took:.0f} s, peak memory {peak / 2**30:.2f} GB, "
          f"PDF {out.stat().st_size / 2**20:.0f} MB")
    assert peak < 1 * 2**30, f"normalizing used {peak / 2**30:.2f} GB at its peak"
    assert took < 60 + 4 * pages


def test_five_jobs_at_once(tmp_path, caplog):
    s = settings_at(tmp_path)
    client = TestClient(create_app(s))
    docs = [pdfs.html_to_pdf(f"<h1>Burst {n}</h1><p>Five at once, marker BURSTDOC{n}.</p>", tmp_path / f"b{n}.pdf")
            for n in range(5)]
    caplog.set_level(logging.INFO)
    problems, ids = [], []
    go, done = threading.Event(), threading.Event()

    def guarded(work):
        def run():
            try:
                work()
            except Exception as exc:       # reported by the test, not lost in a thread
                problems.append(repr(exc))
        return threading.Thread(target=run)

    def submit(n):
        def work():
            go.wait()
            with open(docs[n], "rb") as fh:
                r = client.post("/api/v1/jobs", files={"file": (f"b{n}.pdf", fh, "application/pdf")},
                                data={"user": f"user{n}"})
            assert r.status_code == 202, r.text
            ids.append(r.json()["job_id"])
        return work

    def read():
        # The portal keeps reading while the worker writes.
        while not done.is_set():
            assert client.get("/api/v1/status").status_code == 200
            assert client.get("/api/v1/jobs").status_code == 200
            assert client.get("/api/v1/search", params={"q": "BURSTDOC1"}).status_code == 200

    def work():
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            worker.run(s, once=True)
            if len(ids) == 5 and _statuses(s, ids) == ["ready"] * 5:
                return
            time.sleep(0.2)
        raise AssertionError(f"not finished in time: {_statuses(s, ids)}")

    senders = [guarded(submit(n)) for n in range(5)]
    reader, working = guarded(read), guarded(work)
    for t in (*senders, reader, working):
        t.start()
    began = time.monotonic()
    go.set()
    for t in senders:
        t.join()
    assert time.monotonic() - began < 1.0, "the five were not submitted within one second"
    working.join()
    done.set()
    reader.join()

    assert problems == []
    assert len(set(ids)) == 5 and _statuses(s, ids) == ["ready"] * 5
    conn = db.connect(s.db_path)
    try:
        for n in range(5):
            found = [r[0] for r in conn.execute(
                "SELECT c.job_id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid WHERE chunks_fts MATCH ?",
                (f"BURSTDOC{n}",))]
            assert len(found) == 1 and found[0] in ids
        # Each print was read exactly once.
        assert conn.execute("SELECT count(*) FROM events WHERE stage = 'parse'").fetchone()[0] == 5
    finally:
        conn.close()
    assert "database is locked" not in caplog.text


def _statuses(s, ids):
    conn = db.connect(s.db_path)
    try:
        return [r[0] for i in ids for r in conn.execute("SELECT status FROM jobs WHERE id = ?", (i,))]
    finally:
        conn.close()
