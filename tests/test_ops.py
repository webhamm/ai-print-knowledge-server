"""Looking after the library: rebuilding the index from the files, backups,
limits, a full disk, and the admin actions (reprocess, describe again, delete)."""
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import pdfs
from ai_print_knowledge_server import cli, db, export, inbox, jobs, layout, library, ops, parse, pipeline, vlm, worker
from ai_print_knowledge_server.api.app import create_app
from ai_print_knowledge_server.config import Settings

HOOK = Path(__file__).resolve().parents[1] / "frontend" / "ipp-hook.sh"
ADMIN = ("x", "boss")
CAPTION = {"caption": "Bar chart of rainfall by month", "description": "Four blue bars. March is the tallest.",
           "visible_text": "Rainfall by month Jan Feb Mar Apr", "kind": "chart"}


class Vision:
    """A vision model that always gives the same description and counts what it was asked."""

    def __init__(self, s):
        self.asked = 0
        self.client = vlm.VisionClient(s, transport=httpx.MockTransport(self._answer))

    def _answer(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        self.asked += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(CAPTION)}}]})


@dataclass
class Lib:
    s: Settings
    ids: list
    export_id: str

    def open(self):
        return db.connect(self.s.db_path)

    def client(self):
        return TestClient(create_app(self.s))


def settings_at(root, **overrides):
    return Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                    portal_base_url="http://printhost.local:8630", portal_admin_password="boss", **overrides)


def query(s, sql, args=()):
    conn = db.connect(s.db_path)
    try:
        return [tuple(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def job(s, job_id):
    conn = db.connect(s.db_path)
    try:
        return dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
    finally:
        conn.close()


def hits(s, words):
    conn = db.connect(s.db_path)
    try:
        found = library.search(conn, s, words)["results"]
    finally:
        conn.close()
    return [(h["job_id"], h["kind"], h["page"], h["heading"], h["snippet"], [a["asset_id"] for a in h["assets"]])
            for h in found]


def picture(s):
    """What the library knows about every job, picture, export and search hit."""
    return {
        "jobs": query(s, "SELECT id, job_name, title, user_name, received_at, source_format, source_sha256,"
                         " size_bytes, page_count, status, caption_status, parse_engine, ocr_used, duplicate_of,"
                         " dir, error FROM jobs ORDER BY id"),
        "assets": query(s, "SELECT id, kind, page_no, seq, path, sha256, caption_status, caption, description,"
                           " visible_text FROM assets ORDER BY id"),
        "chunks": query(s, "SELECT job_id, seq, kind, page_start, heading_path, content, asset_id FROM chunks"
                           " ORDER BY job_id, seq"),
        "exports": query(s, "SELECT id, created_at, title, format, filename, path, size_bytes, sha256,"
                            " source_job_ids, request, created_by FROM exports ORDER BY id"),
        "hits": {words: hits(s, words) for words in ("7391", "LONGDOC0003", "rainfall tallest", "Section")},
    }


def forget_the_index(s):
    for path in s.db_path.parent.glob(s.db_path.name + "*"):
        path.unlink()


@pytest.fixture(scope="module")
def built(tmp_path_factory, testpage_pdf):
    """A library with three finished prints (one has a described chart) and one export."""
    root = tmp_path_factory.mktemp("ops")
    s = settings_at(root / "lib")
    ids = [
        inbox.submit(s, testpage_pdf, job_name="orders.docx", user_name="sam",
                     received_at="2026-12-01T09:00:00Z", job_id="20261201T090000Z-00000001"),
        inbox.submit(s, pdfs.many_pages(root / "long.pdf", 4), job_name="manual", user_name="alex",
                     received_at="2026-12-02T09:00:00Z", job_id="20261202T090000Z-00000002"),
        inbox.submit(s, pdfs.headings(root / "headings.pdf"), job_name="notes", user_name="sam",
                     received_at="2026-12-03T09:00:00Z", job_id="20261203T090000Z-00000003"),
    ]
    worker.run(s, once=True, vision=Vision(s).client)
    conn = db.connect(s.db_path)
    try:
        made = export.export_print(conn, s, ids[0], "md")
    finally:
        conn.close()
    assert [job(s, i)["status"] for i in ids] == ["ready"] * 3
    assert job(s, ids[0])["caption_status"] == "done"
    return root / "lib", ids, made.export_id


@pytest.fixture
def lib(built, tmp_path):
    """A copy of the built library whose worker has stopped: nothing says it was ever seen."""
    source, ids, export_id = built
    shutil.copytree(source, tmp_path / "lib")
    s = settings_at(tmp_path / "lib")
    conn = db.connect(s.db_path)
    conn.execute("DELETE FROM meta WHERE key = 'worker_seen_at'")
    conn.commit()
    conn.close()
    return Lib(s, ids, export_id)


# --- rebuilding the index from the files -----------------------------------

def test_reindex_rebuilds_search(lib, monkeypatch):
    before = picture(lib.s)
    assert before["hits"]["7391"] and before["hits"]["LONGDOC0003"]
    assert before["hits"]["rainfall tallest"][0][1] == "image", "the chart is found by its description"
    forget_the_index(lib.s)

    counts = ops.reindex(lib.s)

    assert counts["jobs"] == 3 and counts["exports"] == 1 and counts["chunks"] == len(before["chunks"])
    assert picture(lib.s) == before
    # Search by meaning is rebuilt in the background: every chunk waits to be embedded.
    assert query(lib.s, "SELECT DISTINCT embed_status FROM chunks") == [("pending",)]
    assert query(lib.s, "SELECT count(*) FROM chunks_vec") == [(0,)]
    assert query(lib.s, "SELECT DISTINCT embed_status FROM jobs") == [("pending",)]

    # Nothing is read again: the worker finds no work, and no picture is described twice.
    monkeypatch.setattr(pipeline, "parse_pdf", lambda *a, **k: pytest.fail("a finished print was parsed again"))
    vision = Vision(lib.s)
    worker.run(lib.s, once=True, vision=vision.client)
    assert vision.asked == 0
    assert picture(lib.s) == before


def test_reindex_over_an_index_that_is_still_there_changes_nothing(lib):
    before = picture(lib.s)
    first = ops.reindex(lib.s)
    assert ops.reindex(lib.s) == first
    assert picture(lib.s) == before
    assert query(lib.s, "SELECT count(*) FROM chunks_fts") == [(len(before["chunks"]),)]


def test_reindex_is_refused_while_the_worker_runs(lib):
    conn = lib.open()
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_seen_at', ?)", (jobs.now_iso(),))
    conn.commit()
    conn.close()
    with pytest.raises(ops.WorkerRunning, match="worker"):
        ops.reindex(lib.s)
    assert ops.reindex(lib.s, force=True)["jobs"] == 3


def test_reindex_keeps_failed_and_unfinished_prints_as_they_were(lib, tmp_path, clients):
    locked = pdfs.encrypted(tmp_path / "locked.pdf", pdfs.headings(tmp_path / "plain.pdf"))
    failed_id = inbox.submit(lib.s, locked, job_name="locked", job_id="20261204T090000Z-00000004")
    worker.run(lib.s, once=True)
    waiting_id = inbox.submit(lib.s, pdfs.html_to_pdf("<p>Marker WAITINGDOC.</p>", tmp_path / "w.pdf"),
                              job_name="waiting", job_id="20261204T100000Z-00000005")
    conn = lib.open()
    (item,) = [p for p in inbox.scan(lib.s) if p.name == waiting_id]
    inbox.intake(conn, lib.s, item, clients)
    conn.close()
    error = job(lib.s, failed_id)["error"]
    assert job(lib.s, failed_id)["status"] == "failed" and error
    forget_the_index(lib.s)

    assert ops.reindex(lib.s)["jobs"] == 5

    assert job(lib.s, failed_id)["status"] == "failed" and job(lib.s, failed_id)["error"] == error
    assert job(lib.s, waiting_id)["status"] == "received"
    worker.run(lib.s, once=True)
    assert job(lib.s, waiting_id)["status"] == "ready" and hits(lib.s, "WAITINGDOC")
    assert job(lib.s, failed_id)["status"] == "failed", "a print that cannot be read is not tried again"


def test_reindex_brings_back_an_export_that_has_no_note_beside_it(lib):
    folder = layout.exports_dir(lib.s) / lib.export_id
    (kept,) = [p for p in folder.iterdir() if p.name != ".export.json"]
    (folder / ".export.json").unlink()
    forget_the_index(lib.s)
    ops.reindex(lib.s)

    conn = lib.open()
    found = export.get(conn, lib.s, lib.export_id)
    conn.close()
    # Without the note the format is read off the file's ending.
    assert found["filename"] == kept.name and found["format"] == kept.suffix[1:]
    assert found["size_bytes"] == kept.stat().st_size and found["title"] == kept.stem
    r = lib.client().get(f"/files/exports/{lib.export_id}/{kept.name}")
    assert r.status_code == 200 and r.content == kept.read_bytes()


def test_reindex_command(lib, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: lib.s)
    forget_the_index(lib.s)
    assert cli.main(["reindex"]) == 0
    assert "3 prints" in capsys.readouterr().out
    assert hits(lib.s, "7391")

    conn = lib.open()
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_seen_at', ?)", (jobs.now_iso(),))
    conn.commit()
    conn.close()
    assert cli.main(["reindex"]) == 1
    assert "worker" in capsys.readouterr().err
    assert cli.main(["reindex", "--force"]) == 0


# --- backups ----------------------------------------------------------------

def test_backup_is_readable_and_pruned(lib):
    folder = layout.backups_dir(lib.s)
    first = ops.backup(lib.s, today=date(2026, 12, 1))
    assert first == folder / "index-20261201.sqlite"
    copy = sqlite3.connect(first)
    try:
        assert copy.execute("SELECT count(*) FROM jobs").fetchone()[0] == 3
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] != "wal", "the copy is one plain file"
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        copy.close()

    (folder / "notes.txt").write_text("mine")
    for day in range(2, 15):
        ops.backup(lib.s, today=date(2026, 12, day))
    assert len(list(folder.glob("index-*.sqlite"))) == 14 and first.exists()

    ops.backup(lib.s, today=date(2026, 12, 15))     # the fifteenth: the oldest goes
    names = sorted(p.name for p in folder.iterdir())
    assert names == [f"index-202612{day:02d}.sqlite" for day in range(2, 16)] + ["notes.txt"]


def test_backup_is_built_beside_the_index_and_only_then_put_in_the_shared_folder(lib, monkeypatch):
    # The backups folder is shared from the Mac into the container, where SQLite's
    # file locking is not dependable; SQLite must only ever write beside the index.
    folder = layout.backups_dir(lib.s)
    opened, real = [], sqlite3.connect

    def watched(path, *args, **kwargs):
        opened.append(Path(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", watched)
    made = ops.backup(lib.s, today=date(2026, 12, 1))
    monkeypatch.undo()
    assert opened and [p for p in opened if folder in p.parents] == []
    assert sorted(p.name for p in folder.iterdir()) == ["index-20261201.sqlite"]
    assert not [p.name for p in lib.s.db_path.parent.iterdir() if "backup" in p.name], "nothing is left beside the index"
    copy = sqlite3.connect(made)
    try:
        assert copy.execute("SELECT count(*) FROM jobs").fetchone()[0] == 3
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        copy.close()


def test_backup_on_the_same_day_replaces_that_day(lib):
    first = ops.backup(lib.s, today=date(2026, 12, 1))
    conn = lib.open()
    library.delete_job(conn, lib.s, lib.ids[2])
    conn.close()
    assert ops.backup(lib.s, today=date(2026, 12, 1)) == first
    copy = sqlite3.connect(first)
    try:
        assert copy.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2
    finally:
        copy.close()


def test_nightly_backup_runs_once_after_half_past_three(lib):
    assert ops.backup_if_due(lib.s, now=datetime(2026, 12, 6, 3, 29)) is None
    made = ops.backup_if_due(lib.s, now=datetime(2026, 12, 6, 3, 30))
    assert made is not None and made.name == "index-20261206.sqlite"
    assert ops.backup_if_due(lib.s, now=datetime(2026, 12, 6, 4, 0)) is None
    assert ops.backup_if_due(lib.s, now=datetime(2026, 12, 7, 2, 0)) is None
    assert ops.backup_if_due(lib.s, now=datetime(2026, 12, 7, 9, 15)).name == "index-20261207.sqlite"


class Stop(Exception):
    pass


def stop_at_the_first_pause(monkeypatch):
    def pause(seconds):
        raise Stop

    monkeypatch.setattr(worker.time, "sleep", pause)


def test_worker_makes_the_nightly_backup(lib, monkeypatch):
    asked = []
    monkeypatch.setattr(ops, "backup_if_due", lambda s, now=None: asked.append(s))
    stop_at_the_first_pause(monkeypatch)
    with pytest.raises(Stop):
        worker.run(lib.s)
    assert asked == [lib.s]


def test_worker_survives_a_backup_that_fails(lib, monkeypatch, caplog):
    def broken(s, now=None):
        raise OSError("the backups folder is read-only")

    monkeypatch.setattr(ops, "backup_if_due", broken)
    stop_at_the_first_pause(monkeypatch)
    with pytest.raises(Stop):
        worker.run(lib.s)
    assert "backup" in caplog.text and "read-only" in caplog.text


def test_backup_command(lib, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: lib.s)
    assert cli.main(["backup"]) == 0
    printed = capsys.readouterr().out.strip()
    assert Path(printed.split()[-1]).is_file() and "/backups/index-" in printed


# --- the printer restarts ---------------------------------------------------

def test_restart_does_not_overwrite(s, tmp_path, run_worker):
    # Review Focus 3. After a restart the printer numbers its jobs from 1 again and
    # reuses the spool name; the first print must not be replaced by the second.
    spool = s.data_dir / "spool" / "1-untitled.pdf"
    spool.parent.mkdir(parents=True)
    docs = [pdfs.html_to_pdf(f"<h1>Letter {n}</h1><p>Marker RESTART{n}.</p>", tmp_path / f"{n}.pdf").read_bytes()
            for n in (1, 2)]
    env = {"PATH": os.environ["PATH"], "APKS_DATA": str(s.data_dir), "CONTENT_TYPE": "application/pdf",
           "IPP_JOB_ID": "1", "IPP_JOB_NAME": "Untitled", "IPP_JOB_ORIGINATING_USER_NAME": "sam"}
    for content in docs:
        spool.write_bytes(content)
        subprocess.run(["sh", str(HOOK), str(spool)], env=env, check=True)

    run_worker()

    rows = query(s, "SELECT id, status, ipp_job_id FROM jobs ORDER BY rowid")
    assert len(rows) == 2 and {r[1] for r in rows} == {"ready"} and {r[2] for r in rows} == {1}
    originals = sorted((layout.job_dir(s, r[0]) / "original.pdf").read_bytes() for r in rows)
    assert originals == sorted(docs), "each print kept its own file"
    assert {h[0] for h in hits(s, "RESTART1")} | {h[0] for h in hits(s, "RESTART2")} == {r[0] for r in rows}
    assert len(hits(s, "RESTART1")) == 1 and len(hits(s, "RESTART2")) == 1


# --- limits ------------------------------------------------------------------

def test_oversize_job_fails_clearly(tmp_path, testpage_pdf):
    s = settings_at(tmp_path, max_job_bytes=1000)
    job_id = inbox.submit(s, testpage_pdf, job_name="huge")
    worker.run(s, once=True)

    row = job(s, job_id)
    assert row["status"] == "failed" and row["attempts"] <= 1
    assert "limit" in row["error"] and "1000 bytes" in row["error"] and "MAX_JOB_BYTES" in row["error"]
    assert not (layout.job_dir(s, job_id) / "document.pdf").exists(), "nothing was read"
    client = TestClient(create_app(s))
    r = client.get(f"/files/jobs/{job_id}/original")
    assert r.status_code == 200 and r.content == testpage_pdf.read_bytes()
    assert "limit" in client.get(f"/jobs/{job_id}").text


def test_a_job_at_the_limit_is_read(tmp_path, testpage_pdf):
    s = settings_at(tmp_path, max_job_bytes=testpage_pdf.stat().st_size)
    job_id = inbox.submit(s, testpage_pdf)
    worker.run(s, once=True)
    assert job(s, job_id)["status"] == "ready"


def test_pages_over_the_limit_get_plain_text(tmp_path, monkeypatch):
    s = settings_at(tmp_path, max_pages=2)
    real, read = parse._convert_window, []

    def convert(pdf, first, last, **kw):
        read.append((first, last))
        return real(pdf, first, last, **kw)

    monkeypatch.setattr(parse, "_convert_window", convert)
    job_id = inbox.submit(s, pdfs.many_pages(tmp_path / "long.pdf", 4), job_name="long")
    worker.run(s, once=True)

    row = job(s, job_id)
    assert row["status"] == "ready" and row["page_count"] == 4
    assert read == [(1, 2)], "layout reading stopped at the limit"
    assert [h[2] for h in hits(s, "LONGDOC0001")] == [1] and len(hits(s, "LONGDOC0004")) == 1
    # Text without headings runs on from the last section, so its passage may start on an earlier page.
    assert query(s, "SELECT page_end FROM chunks WHERE content LIKE '%LONGDOC0004%'") == [(4,)]
    manifest = jobs.read_manifest(layout.job_dir(s, job_id))
    assert manifest["pages_text_only_from"] == 3
    notes = [r[0] for r in query(s, "SELECT message FROM events WHERE job_id = ? AND level = 'warning'", (job_id,))]
    assert any("3 to 4" in n and "limit of 2 pages" in n for n in notes), notes
    assert "limit of 2 pages" in TestClient(create_app(s)).get(f"/jobs/{job_id}").text
    assert len(query(s, "SELECT 1 FROM assets WHERE job_id = ? AND kind = 'page'", (job_id,))) == 4


# --- a full disk -------------------------------------------------------------

def test_low_disk_pauses_worker(tmp_path, testpage_pdf, monkeypatch, caplog):
    s = settings_at(tmp_path)
    monkeypatch.setattr(ops, "free_bytes", lambda s: 2**30)
    job_id = inbox.submit(s, testpage_pdf, job_name="while full")
    worker.run(s, once=True)

    row = job(s, job_id)      # taken in, so it shows on the portal, but not read
    assert row["status"] == "received" and row["attempts"] == 0 and row["locked_by"] is None
    assert not (layout.job_dir(s, job_id) / "document.md").exists()
    assert "free space" in caplog.text

    client = TestClient(create_app(s))
    status = client.get("/api/v1/status").json()
    assert status["disk_low"] is True and status["disk_free_gb"] == 1.0 and status["queue_depth"] == 1
    assert "wait to be read" in client.get("/status").text

    monkeypatch.setattr(ops, "free_bytes", lambda s: 50 * 2**30)
    worker.run(s, once=True)
    assert job(s, job_id)["status"] == "ready"
    assert client.get("/api/v1/status").json()["disk_low"] is False
    assert "wait to be read" not in client.get("/status").text


def test_low_disk_also_pauses_descriptions(lib, monkeypatch):
    conn = lib.open()
    conn.execute("UPDATE assets SET caption_status = 'pending', caption_attempts = 0, caption_next_at = NULL"
                 " WHERE id = ?", (f"{lib.ids[0]}-f0001",))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ops, "free_bytes", lambda s: 2**30)
    vision = Vision(lib.s)
    worker.run(lib.s, once=True, vision=vision.client)
    assert vision.asked == 0


# --- admin actions ------------------------------------------------------------

def test_delete_job_removes_everything_but_exports(lib):
    gone = lib.ids[0]
    client = lib.client()
    folder = layout.exports_dir(lib.s) / lib.export_id
    files = sorted(p.name for p in folder.iterdir())

    assert client.delete(f"/api/v1/jobs/{gone}", auth=ADMIN).json() == {"deleted": gone}

    assert not layout.job_dir(lib.s, gone).exists()
    for table in ("jobs", "assets", "chunks", "events"):
        column = "id" if table == "jobs" else "job_id"
        assert query(lib.s, f"SELECT count(*) FROM {table} WHERE {column} = ?", (gone,)) == [(0,)], table
    kept = query(lib.s, "SELECT count(*) FROM chunks")[0][0]
    assert query(lib.s, "SELECT count(*) FROM chunks_fts") == [(kept,)]
    assert query(lib.s, "SELECT count(*) FROM chunk_assets WHERE asset_id LIKE ?", (gone + "%",)) == [(0,)]
    assert hits(lib.s, "7391") == [] and hits(lib.s, "LONGDOC0003"), "the other prints are untouched"

    assert sorted(p.name for p in folder.iterdir()) == files
    listed = client.get("/api/v1/exports").json()["exports"]
    assert [e["export_id"] for e in listed] == [lib.export_id]
    assert client.get(listed[0]["download_url"].replace("http://printhost.local:8630", "")).status_code == 200
    assert client.get(f"/exports/{lib.export_id}").status_code == 200
    # A rebuild does not bring the deleted print back.
    forget_the_index(lib.s)
    assert ops.reindex(lib.s)["jobs"] == 2


def test_reprocess_and_recaption(lib):
    job_id, client = lib.ids[0], lib.client()
    job_dir = layout.job_dir(lib.s, job_id)
    chart = f"{job_id}-f0001"
    before = picture(lib.s)

    r = client.post(f"/api/v1/jobs/{job_id}/reprocess", auth=ADMIN)
    assert r.status_code == 202 and r.json() == {"job_id": job_id, "status": "received"}
    row = job(lib.s, job_id)
    assert row["status"] == "received" and row["attempts"] == 0 and row["page_count"] is None
    assert sorted(p.name for p in job_dir.iterdir()) == ["job.json", "original.pdf"], "only what was printed stays"
    assert query(lib.s, "SELECT count(*) FROM chunks WHERE job_id = ?", (job_id,)) == [(0,)]
    assert query(lib.s, "SELECT count(*) FROM assets WHERE job_id = ?", (job_id,)) == [(0,)]
    assert hits(lib.s, "7391") == []

    vision = Vision(lib.s)
    worker.run(lib.s, once=True, vision=vision.client)
    assert job(lib.s, job_id)["status"] == "ready"
    after = picture(lib.s)
    assert after["hits"] == before["hits"] and after["assets"] == before["assets"]
    assert vision.asked == 0, "the same picture keeps its description; the model is not asked again"

    # Describe again: pictures that were given up on or left out get another turn.
    page = f"{job_id}-p0001"
    conn = lib.open()
    conn.execute("UPDATE assets SET caption_status = 'failed', caption_attempts = 7, caption_error = 'timed out',"
                 " caption_next_at = NULL, caption = NULL, description = NULL WHERE id = ?", (chart,))
    conn.execute("UPDATE assets SET caption_status = 'skipped' WHERE id = ?", (page,))
    conn.commit()
    conn.close()

    r = client.post(f"/api/v1/jobs/{job_id}/recaption", auth=ADMIN)
    assert r.status_code == 202 and r.json() == {"job_id": job_id, "queued": 2}
    waiting = query(lib.s, "SELECT id, caption_status, caption_attempts, caption_error, caption_next_at FROM assets"
                           " WHERE id IN (?, ?) ORDER BY id", (chart, page))
    assert waiting == [(chart, "pending", 0, None, None), (page, "pending", 0, None, None)]
    assert job(lib.s, job_id)["caption_status"] == "pending"
    assert [h for h in hits(lib.s, "rainfall tallest") if h[1] == "image"] == [], \
        "the old description is not searchable while a new one is due"

    worker.run(lib.s, once=True, vision=vision.client)
    assert vision.asked == 2
    assert job(lib.s, job_id)["caption_status"] == "done"
    assert hits(lib.s, "rainfall tallest")[0][1] == "image"
    assert client.post(f"/api/v1/jobs/{job_id}/recaption", auth=ADMIN).json() == {"job_id": job_id, "queued": 0}


def test_admin_actions_need_the_password_and_a_real_job(lib):
    client, job_id = lib.client(), lib.ids[0]
    missing = "20261205T100000Z-0000beef"
    assert client.post(f"/api/v1/jobs/{job_id}/recaption").status_code == 401
    assert client.post(f"/api/v1/jobs/{missing}/recaption", auth=ADMIN).status_code == 404
    assert client.post(f"/api/v1/jobs/{missing}/reprocess", auth=ADMIN).status_code == 404
    assert job(lib.s, job_id)["status"] == "ready"


def test_a_print_being_read_cannot_be_reprocessed_or_deleted(lib):
    client, job_id = lib.client(), lib.ids[1]
    conn = lib.open()
    conn.execute("UPDATE jobs SET status = 'parsing', locked_by = 'worker-1', locked_at = ? WHERE id = ?",
                 (jobs.now_iso(), job_id))
    conn.commit()

    r = client.post(f"/api/v1/jobs/{job_id}/reprocess", auth=ADMIN)
    assert r.status_code == 409 and "being read" in r.json()["detail"]
    assert client.delete(f"/api/v1/jobs/{job_id}", auth=ADMIN).status_code == 409
    assert (layout.job_dir(lib.s, job_id) / "document.md").is_file()

    # A lock nobody has refreshed for 15 minutes belongs to a worker that is gone.
    old = (datetime.now(timezone.utc) - timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE jobs SET locked_at = ? WHERE id = ?", (old, job_id))
    conn.commit()
    conn.close()
    assert client.post(f"/api/v1/jobs/{job_id}/reprocess", auth=ADMIN).status_code == 202


def test_describe_again_button_on_the_job_page(lib):
    client, job_id = lib.client(), lib.ids[0]
    assert "/recaption" not in client.get(f"/jobs/{job_id}").text, "nothing was left out, so nothing to offer"
    conn = lib.open()
    conn.execute("UPDATE assets SET caption_status = 'skipped' WHERE id = ?", (f"{job_id}-p0001",))
    conn.commit()
    conn.close()
    assert f'action="/jobs/{job_id}/recaption"' in client.get(f"/jobs/{job_id}").text
    r = client.post(f"/jobs/{job_id}/recaption", auth=ADMIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/jobs/{job_id}"
    assert query(lib.s, "SELECT caption_status FROM assets WHERE id = ?", (f"{job_id}-p0001",)) == [("pending",)]


# --- status -------------------------------------------------------------------

def seen(s, seconds_ago):
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    conn = db.connect(s.db_path)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_seen_at', ?)",
                 (moment.strftime("%Y-%m-%dT%H:%M:%SZ"),))
    conn.commit()
    conn.close()


def test_status_page_shows_how_long_ago_the_worker_was_seen(lib):
    client = lib.client()
    assert client.get("/api/v1/status").json()["worker_age_s"] is None
    assert "Not seen yet" in client.get("/status").text

    seen(lib.s, 5)
    age = client.get("/api/v1/status").json()["worker_age_s"]
    assert 4 <= age <= 20
    page = client.get("/status").text
    assert "Running" in page and "seconds ago" in page

    seen(lib.s, 2 * 3600)
    page = client.get("/status").text
    assert "Not running" in page and "2 hours ago" in page
    for os_name in ("iPhone and iPad", "macOS", "Windows 10 and 11", "Android"):
        assert os_name in page


def test_status_command(lib, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: lib.s)
    seen(lib.s, 3)
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    for label in ("Waiting", "Failed", "Stored", "Last print", "Worker", "Picture descriptions", "Search by meaning",
                  "Free disk space"):
        assert label in text, label
    assert "3 prints" in text and "2026-12-03" in text

    assert cli.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["total_jobs"] == 3 and data["failed"] == 0 and data["disk_low"] is False
    assert set(data) >= {"queue_depth", "processing", "failed", "last_job_at", "vision_ok", "embeddings_ok",
                         "disk_free_gb", "worker_seen_at", "worker_age_s", "disk_low"}


def test_worker_is_seen_while_it_reads_a_long_document(s, testpage_pdf, monkeypatch):
    # The status page says "not running" after a minute without a sign of life;
    # a document that takes longer than that to read must not cause it.
    import threading

    monkeypatch.setattr(worker, "ALIVE_SECONDS", 0.05)
    refreshed = []

    def slow_read(conn, settings, job_id, vision=None):
        other = db.connect(s.db_path)
        try:
            other.execute("UPDATE meta SET value = '2020-01-01T00:00:00Z' WHERE key = 'worker_seen_at'")
            other.commit()
            for _ in range(60):
                threading.Event().wait(0.05)
                if other.execute("SELECT value FROM meta WHERE key = 'worker_seen_at'").fetchone()[0] > "2026":
                    refreshed.append(True)
                    break
        finally:
            other.close()

    monkeypatch.setattr(pipeline, "process_job", slow_read)
    stop_at_the_first_pause(monkeypatch)
    inbox.submit(s, testpage_pdf)
    with pytest.raises(Stop):
        worker.run(s)
    assert refreshed == [True]


def test_status_says_when_no_model_address_is_set(lib, monkeypatch, capsys):
    bare = lib.s.model_copy(update={"vlm_base_url": "", "embed_base_url": ""})
    monkeypatch.setattr(cli, "get_settings", lambda: bare)
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    assert text.count("no model address is set (VLM_BASE_URL in .env)") == 2
    monkeypatch.setattr(cli, "get_settings", lambda: lib.s)
    assert cli.main(["status"]) == 0
    assert "no model address" not in capsys.readouterr().out
