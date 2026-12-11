"""Shared fixtures. Imports of the package stay inside fixtures so the
host-only front-end tests can run without the package's dependencies."""
import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True, scope="session")
def offline():
    """No test reaches a real model server: a client built without its own
    transport gets one that refuses every connection. Session-wide, so that
    fixtures of any scope are covered too."""
    try:
        import httpx

        from ai_print_knowledge_server import embed, vlm
    except ImportError:          # the host-only front-end tests run without the package
        yield
        return

    def refuse(request):
        raise httpx.ConnectError("the test suite does not use the network", request=request)

    before = vlm.DEFAULT_TRANSPORT, embed.DEFAULT_TRANSPORT
    vlm.DEFAULT_TRANSPORT = embed.DEFAULT_TRANSPORT = httpx.MockTransport(refuse)
    yield
    vlm.DEFAULT_TRANSPORT, embed.DEFAULT_TRANSPORT = before


@pytest.fixture(autouse=True, scope="session")
def model_address():
    """The settings ship without a model address. The tests give them a private
    one, which the `offline` transport answers or refuses; a test that wants
    none removes it."""
    import os

    before = os.environ.get("VLM_BASE_URL")
    os.environ["VLM_BASE_URL"] = "http://10.0.0.9:1234/v1"
    yield
    if before is None:
        os.environ.pop("VLM_BASE_URL", None)
    else:
        os.environ["VLM_BASE_URL"] = before


@pytest.fixture
def eastern(monkeypatch):
    """The process clock set to New York for one test: five hours behind UTC in
    winter, four in summer."""
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def s(tmp_path):
    from ai_print_knowledge_server.config import Settings

    return Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite")


@pytest.fixture
def conn(s):
    from ai_print_knowledge_server import db

    c = db.connect(s.db_path)
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture
def make_item(s):
    """Create an inbox item exactly as the IPP hook leaves it."""

    def _make(job_id, payload=b"%PDF-1.4 test\n", *, ext="pdf", content_type="application/pdf",
              job_name="Untitled", user_name="alex", spool_path=None, ipp_job_id=1, **extra):
        item = s.data_dir / "inbox" / job_id
        item.mkdir(parents=True)
        (item / f"payload.{ext}").write_bytes(payload)
        meta = {
            "id": job_id,
            "received_at": f"{job_id[0:4]}-{job_id[4:6]}-{job_id[6:8]}T{job_id[9:11]}:{job_id[11:13]}:{job_id[13:15]}Z",
            "ipp_job_id": ipp_job_id,
            "ipp_job_uuid": f"urn:uuid:00000000-0000-0000-0000-{ipp_job_id:012d}",
            "job_name": job_name,
            "user_name": user_name,
            "content_type": content_type,
            "spool_path": spool_path or f"/Users/owner/AIPrintKnowledge/spool/{ipp_job_id}-untitled.{ext}",
            "payload": f"payload.{ext}",
            "size_bytes": len(payload),
        }
        meta.update(extra)
        (item / "meta.json").write_text(json.dumps(meta))
        return item

    return _make


@pytest.fixture
def clients(s):
    """A client map over a log that does not exist yet: every lookup is unknown."""
    from ai_print_knowledge_server.clientmap import ClientMap

    return ClientMap(s.data_dir / "logs" / "ippeveprinter.log", s.data_dir / "logs" / "clientmap.json")


@pytest.fixture(scope="session")
def testpage_pdf(tmp_path_factory):
    """The generated one-page test document (heading, sentence with 7391, a table)."""
    import pdfs

    return pdfs.testpage(tmp_path_factory.mktemp("docs") / "testpage.pdf")


@pytest.fixture
def run_worker(s):
    """Run the worker until the inbox and the queue are empty."""
    from ai_print_knowledge_server import worker

    def _run():
        worker.run(s, once=True)

    return _run


# --- prints for the editing tests ---------------------------------------------
# Reading a PDF takes seconds, so each kind of print is read once per session
# into a template library; a test gets its own copy of the folders and the index.

@pytest.fixture(scope="session")
def _read_once(tmp_path_factory):
    """A library holding a three-page print, a two-page print with a logo on each
    page, and a second plain print from someone else."""
    import pdfs

    from ai_print_knowledge_server import inbox, worker
    from ai_print_knowledge_server.config import Settings

    root = tmp_path_factory.mktemp("edit-template")
    s = Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite")
    docs = tmp_path_factory.mktemp("edit-docs")
    ids = {
        "pages": inbox.submit(s, pdfs.many_pages(docs / "pages.pdf", 3), job_name="Three pages", user_name="sam"),
        "figure": inbox.submit(s, pdfs.logos(docs / "logos.pdf", 2), job_name="Logos", user_name="sam"),
        "other": inbox.submit(s, pdfs.many_pages(docs / "other.pdf", 2), job_name="Other", user_name="kim"),
    }
    worker.run(s, once=True)
    return s, ids


def _copy_library(template, s, conn) -> None:
    import shutil

    from ai_print_knowledge_server import db

    shutil.copytree(template.data_dir, s.data_dir, dirs_exist_ok=True)
    source = db.connect(template.db_path)
    try:
        source.backup(conn)
    finally:
        source.close()


@pytest.fixture
def processed_job(_read_once, s, conn):
    """A read three-page print (a heading and a sentence on each page), sent by sam."""
    template, ids = _read_once
    _copy_library(template, s, conn)
    return ids["pages"]


@pytest.fixture
def job_with_figure(_read_once, s, conn):
    """A read two-page print with one figure on each page."""
    template, ids = _read_once
    _copy_library(template, s, conn)
    return ids["figure"]


@pytest.fixture
def two_processed_jobs(_read_once, s, conn):
    """Two read prints: three pages from sam, two pages from kim."""
    template, ids = _read_once
    _copy_library(template, s, conn)
    return ids["pages"], ids["other"]


@pytest.fixture
def fake_vision(s):
    """A vision client whose model is a stand-in: `.reply(text)` sets its answer,
    `.down()` makes it fail, `.calls` counts requests, `.bodies` keeps them."""
    import json

    import httpx

    from ai_print_knowledge_server import vlm

    class Fake:
        def __init__(self):
            self.answer, self.broken, self.calls, self.bodies, self.finish = "", False, 0, [], "stop"
            self.client = vlm.VisionClient(s, transport=httpx.MockTransport(self.handle))

        def reply(self, text):
            self.answer = text

        def down(self):
            self.broken = True

        def handle(self, request):
            self.calls += 1
            self.bodies.append(json.loads(request.content))
            if self.broken:
                raise httpx.ConnectError("the model is not answering", request=request)
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": self.answer},
                                                           "finish_reason": self.finish}]})

    fake = Fake()
    yield fake
    fake.client.close()


@pytest.fixture
def ready_job(s, conn):
    """A finished print with no text: a row (title "Machine title", sent by sam) and a job folder."""
    from ai_print_knowledge_server import jobs, layout

    job_id = "20261206T120000Z-0a1b2c3d"
    conn.execute("INSERT INTO jobs(id, job_name, title, user_name, received_at, status, page_count, dir)"
                 " VALUES (?, 'sent.pdf', 'Machine title', 'sam', '2026-12-06T12:00:00Z', 'ready', 1, ?)",
                 (job_id, layout.job_rel_dir(job_id)))
    conn.commit()
    job_dir = layout.job_dir(s, job_id)
    job_dir.mkdir(parents=True)
    jobs.write_manifest(job_dir, {"id": job_id, "received_at": "2026-12-06T12:00:00Z", "stages": {}})
    return job_id
