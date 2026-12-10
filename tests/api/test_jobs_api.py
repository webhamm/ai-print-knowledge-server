"""REST endpoints under /api/v1."""
import json

from ai_print_knowledge_server import layout

P = "20261205T110000Z-000000aa"


def test_healthz(lib):
    r = lib.client.get("/healthz")
    assert r.status_code == 200 and r.text == "ok"


def test_jobs_api_shape(lib):
    body = lib.client.get("/api/v1/jobs").json()
    assert body["total"] == 1
    (job,) = body["jobs"]
    assert set(job) >= {"job_id", "job_name", "title", "user", "client_host", "printed_at", "pages",
                        "status", "caption_status", "portal_url"}
    assert job["job_id"] == lib.job_id and job["job_name"] == "Microsoft Word - orders.docx"
    assert job["title"] == "Apks Server Check" and job["user"] == "sam"
    assert job["pages"] == 1 and job["status"] == "ready"
    assert job["portal_url"] == f"http://printhost.local:8630/jobs/{lib.job_id}"


def test_jobs_api_filters_and_paging(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, "20261201T100000Z-00000001", user_name="sam", title="Garden plan", received_at="2026-12-01T10:00:00Z")
    add_job_row(s, "20261203T100000Z-00000002", user_name="alex", title="Boiler manual", received_at="2026-12-03T10:00:00Z",
                status="failed")
    add_job_row(s, "20261205T100000Z-00000003", user_name="sam", job_name="trip.pdf", received_at="2026-12-05T10:00:00Z")

    def ids(**params):
        return [j["job_id"][:8] for j in client.get("/api/v1/jobs", params=params).json()["jobs"]]

    assert ids() == ["20261205", "20261203", "20261201"]          # newest first
    assert ids(user="sam") == ["20261205", "20261201"]
    assert ids(status="failed") == ["20261203"]
    assert ids(q="boiler") == ["20261203"] and ids(q="trip") == ["20261205"]
    assert ids(date_from="2026-12-03") == ["20261205", "20261203"]
    assert ids(date_to="2026-12-03") == ["20261203", "20261201"]
    assert ids(limit=1, offset=1) == ["20261203"]
    assert client.get("/api/v1/jobs", params={"limit": 1}).json()["total"] == 3


def test_job_detail_api(lib):
    job = lib.client.get(f"/api/v1/jobs/{lib.job_id}").json()
    assert job["job_id"] == lib.job_id and job["parse_engine"] == "docling"
    assert job["source_format"] == "application/pdf" and job["size_bytes"] == len(lib.original)
    assert [e["stage"] for e in job["events"]] == ["intake", "normalize", "parse", "render", "index"]
    assert job["stages"]["parse"]["status"] == "done"
    assert job["counts"]["chunks"] >= 2
    assert (job["counts"]["pages"], job["counts"]["figures"], job["counts"]["tables"]) == (1, 1, 1)
    assert job["original_url"] == f"http://printhost.local:8630/files/jobs/{lib.job_id}/original"


def test_markdown_endpoint(lib):
    r = lib.client.get(f"/api/v1/jobs/{lib.job_id}/markdown")
    assert r.status_code == 200 and "7391" in r.text
    assert r.headers["content-type"].startswith("text/markdown")


def test_chunks_endpoint(lib):
    chunks = lib.client.get(f"/api/v1/jobs/{lib.job_id}/chunks").json()["chunks"]
    assert {c["kind"] for c in chunks} == {"text", "table"}
    assert all({"chunk_id", "seq", "page_start", "page_end", "heading", "content"} <= set(c) for c in chunks)
    assert any("7391" in c["content"] for c in chunks)


def test_assets_endpoint_lists_nothing_yet_for_unknown_kind(lib):
    r = lib.client.get(f"/api/v1/jobs/{lib.job_id}/assets", params={"kind": "nonsense"})
    assert r.status_code == 200 and r.json() == {"assets": []}


def test_unknown_job_404(lib):
    for path in (f"/api/v1/jobs/{P}", f"/api/v1/jobs/{P}/markdown", f"/api/v1/jobs/{P}/chunks",
                 "/api/v1/jobs/nope", "/api/v1/jobs/nope/markdown"):
        assert lib.client.get(path).status_code == 404, path


def test_search_endpoint_shape(lib):
    body = lib.client.get("/api/v1/search", params={"q": "7391"}).json()
    assert body["mode"] == "keyword"
    first = body["results"][0]
    assert {"chunk_id", "job_id", "job_name", "title", "printed_at", "user", "page", "kind", "heading",
            "snippet", "score", "assets"} <= set(first)
    assert first["job_id"] == lib.job_id and first["page"] == 1 and "7391" in first["snippet"]
    assert lib.client.get("/api/v1/search", params={"q": "7391", "user": "nobody"}).json()["results"] == []
    assert lib.client.get("/api/v1/search", params={"q": "Gasket", "kinds": "table"}).json()["results"][0]["kind"] == "table"
    assert lib.client.get("/api/v1/search", params={"q": '"AND (((', "limit": 500}).status_code == 200


def test_status_api_shape(lib):
    status = lib.client.get("/api/v1/status").json()
    assert set(status) >= {"queue_depth", "processing", "failed", "last_job_at", "vision_ok", "embeddings_ok",
                           "disk_free_gb"}
    assert status["queue_depth"] == 0 and status["failed"] == 0 and status["disk_free_gb"] > 0
    assert status["last_job_at"].startswith("20")


def test_upload_creates_inbox_item(fresh, testpage_pdf):
    s, client = fresh()
    r = client.post("/api/v1/jobs", files={"file": ("holiday plan.pdf", testpage_pdf.read_bytes(), "application/pdf")},
                    data={"user": "pat"})
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    (item,) = list(layout.inbox_dir(s).iterdir())
    assert item.name == job_id
    meta = json.loads((item / "meta.json").read_text())
    assert (meta["job_name"], meta["user_name"], meta["content_type"]) == ("holiday plan.pdf", "pat", "application/pdf")
    assert (item / "payload.pdf").read_bytes() == testpage_pdf.read_bytes()
    assert client.get("/api/v1/status").json()["queue_depth"] == 1


def test_upload_name_cannot_escape(fresh, testpage_pdf):
    s, client = fresh()
    r = client.post("/api/v1/jobs", files={"file": ("../../../etc/cron.d/x.pdf", testpage_pdf.read_bytes(), "application/pdf")})
    assert r.status_code == 202
    (item,) = list(layout.inbox_dir(s).iterdir())
    assert sorted(p.name for p in item.iterdir()) == ["meta.json", "payload.pdf"]
    assert not (s.data_dir.parent / "etc").exists()


def test_upload_too_large_is_refused(fresh):
    s, client = fresh(max_job_bytes=1000)
    r = client.post("/api/v1/jobs", files={"file": ("big.pdf", b"%PDF-1.4" + b"0" * 5000, "application/pdf")})
    assert r.status_code == 413
    assert not layout.inbox_dir(s).exists() or list(layout.inbox_dir(s).iterdir()) == []


def test_upload_without_file_is_422(fresh):
    _, client = fresh()
    assert client.post("/api/v1/jobs").status_code == 422
