"""Fixtures for portal and API tests: an app over a library with one processed job."""
from dataclasses import dataclass

import pytest


@dataclass
class Lib:
    s: object
    job_id: str
    client: object
    original: bytes


def make_client(s):
    from fastapi.testclient import TestClient

    from ai_print_knowledge_server.api.app import create_app

    return TestClient(create_app(s))


@pytest.fixture(scope="module")
def lib(tmp_path_factory, testpage_pdf):
    """One real job (the generated test page), printed by sam, fully processed."""
    from ai_print_knowledge_server import inbox, worker
    from ai_print_knowledge_server.config import Settings

    root = tmp_path_factory.mktemp("portal")
    s = Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                 portal_base_url="http://printhost.local:8630")
    job_id = inbox.submit(s, testpage_pdf, job_name="Microsoft Word - orders.docx", user_name="sam")
    worker.run(s, once=True)
    return Lib(s, job_id, make_client(s), testpage_pdf.read_bytes())


@pytest.fixture
def fresh(tmp_path):
    """An empty library and a way to build a client for it with other settings."""
    from ai_print_knowledge_server import db
    from ai_print_knowledge_server.config import Settings

    def _make(**overrides):
        s = Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite",
                     portal_base_url="http://printhost.local:8630", **overrides)
        conn = db.connect(s.db_path)
        db.migrate(conn)
        conn.close()
        return s, make_client(s)

    return _make


@pytest.fixture
def add_job_row():
    """Insert a bare job row (no files) for tests about listing and status display."""
    return _add_job_row


def _add_job_row(s, job_id, **fields):
    from ai_print_knowledge_server import db

    values = {"id": job_id, "job_name": "doc", "title": "", "user_name": "sam", "status": "ready",
              "received_at": "2026-12-05T10:00:00Z", "dir": f"jobs/{job_id[:4]}/{job_id[4:6]}/{job_id}",
              "source_format": "application/pdf", **fields}
    conn = db.connect(s.db_path)
    try:
        conn.execute(f"INSERT INTO jobs({','.join(values)}) VALUES ({','.join('?' * len(values))})",
                     list(values.values()))
        conn.commit()
    finally:
        conn.close()
