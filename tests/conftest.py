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

        from printinbox import embed, vlm
    except ImportError:          # the host-only front-end tests run without the package
        yield
        return

    def refuse(request):
        raise httpx.ConnectError("the test suite does not use the network", request=request)

    before = vlm.DEFAULT_TRANSPORT, embed.DEFAULT_TRANSPORT
    vlm.DEFAULT_TRANSPORT = embed.DEFAULT_TRANSPORT = httpx.MockTransport(refuse)
    yield
    vlm.DEFAULT_TRANSPORT, embed.DEFAULT_TRANSPORT = before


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
    from printinbox.config import Settings

    return Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite")


@pytest.fixture
def conn(s):
    from printinbox import db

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
            "spool_path": spool_path or f"/Users/owner/PrintInbox/spool/{ipp_job_id}-untitled.{ext}",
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
    from printinbox.clientmap import ClientMap

    return ClientMap(s.data_dir / "logs" / "ippeveprinter.log", s.data_dir / "logs" / "clientmap.json")


@pytest.fixture(scope="session")
def testpage_pdf(tmp_path_factory):
    """The generated one-page test document (heading, sentence with 7391, a table)."""
    import pdfs

    return pdfs.testpage(tmp_path_factory.mktemp("docs") / "testpage.pdf")


@pytest.fixture
def run_worker(s):
    """Run the worker until the inbox and the queue are empty."""
    from printinbox import worker

    def _run():
        worker.run(s, once=True)

    return _run
