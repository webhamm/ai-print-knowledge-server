"""Access: open on the LAN by default; passwords are opt-in; admin actions need their own."""
import pytest

from ai_print_knowledge_server import layout

P = "20261205T110000Z-000000aa"
PATHS = ["/", "/status", "/search?q=x", "/api/v1/jobs", "/api/v1/status", f"/files/jobs/{P}/original"]


def test_open_by_default(fresh):
    _, client = fresh()
    assert client.get("/").status_code == 200
    assert client.get("/api/v1/jobs").status_code == 200


@pytest.mark.parametrize("path", PATHS)
def test_view_password(fresh, path):
    _, client = fresh(portal_password="open-sesame")
    r = client.get(path)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    assert client.get(path, auth=("anyone", "wrong")).status_code == 401
    assert client.get(path, auth=("anyone", "open-sesame")).status_code in (200, 404)


def test_health_check_needs_no_password(fresh):
    _, client = fresh(portal_password="open-sesame")
    assert client.get("/healthz").status_code == 200


def test_admin_password_also_opens_viewing(fresh):
    _, client = fresh(portal_password="open-sesame", portal_admin_password="boss")
    assert client.get("/", auth=("x", "boss")).status_code == 200


@pytest.mark.parametrize("method,path", [("post", f"/api/v1/jobs/{P}/reprocess"), ("delete", f"/api/v1/jobs/{P}")])
def test_admin_disabled_without_password(fresh, add_job_row, method, path):
    s, client = fresh()
    add_job_row(s, P)
    r = getattr(client, method)(path)
    assert r.status_code == 403 and "PORTAL_ADMIN_PASSWORD" in r.json()["detail"]
    assert client.get(f"/api/v1/jobs/{P}").status_code == 200           # nothing was deleted


def test_admin_needs_the_admin_password(fresh, add_job_row):
    s, client = fresh(portal_password="open-sesame", portal_admin_password="boss")
    add_job_row(s, P)
    assert client.delete(f"/api/v1/jobs/{P}").status_code == 401
    assert client.delete(f"/api/v1/jobs/{P}", auth=("x", "open-sesame")).status_code == 401
    assert client.get(f"/api/v1/jobs/{P}", auth=("x", "open-sesame")).status_code == 200


def test_admin_delete_removes_row_files_and_search_hits(fresh, testpage_pdf):
    from ai_print_knowledge_server import inbox, worker

    s, client = fresh(portal_admin_password="boss")
    job_id = inbox.submit(s, testpage_pdf)
    worker.run(s, once=True)
    assert client.get("/api/v1/search", params={"q": "7391"}).json()["results"]

    r = client.delete(f"/api/v1/jobs/{job_id}", auth=("x", "boss"))
    assert r.status_code == 200 and r.json() == {"deleted": job_id}
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert client.get("/api/v1/search", params={"q": "7391"}).json()["results"] == []
    assert not layout.job_dir(s, job_id).exists()
    assert client.delete(f"/api/v1/jobs/{job_id}", auth=("x", "boss")).status_code == 404


def test_admin_reprocess_queues_the_job_again(fresh, testpage_pdf):
    from ai_print_knowledge_server import inbox, jobs, worker

    s, client = fresh(portal_admin_password="boss")
    job_id = inbox.submit(s, testpage_pdf)
    worker.run(s, once=True)
    md = layout.job_dir(s, job_id) / "document.md"
    md.write_text("stale text that a reprocess must replace")

    r = client.post(f"/api/v1/jobs/{job_id}/reprocess", auth=("x", "boss"))
    assert r.status_code == 202
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["status"] == "received" and job["stages"] == {}
    assert jobs.read_manifest(layout.job_dir(s, job_id))["original"] == "original.pdf"
    worker.run(s, once=True)
    assert client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "ready"
    assert "7391" in md.read_text()


def test_job_page_shows_admin_buttons_only_when_enabled(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, P)
    assert "Reprocess" not in client.get(f"/jobs/{P}").text
    s2, client2 = fresh(portal_admin_password="boss")
    assert "Reprocess" in client2.get(f"/jobs/{P}").text


PDF = ("plan.pdf", b"%PDF-1.4\n", "application/pdf")


def test_upload_from_another_website_is_refused(fresh):
    # A page on some other site, open in a browser on this network, must not be able to add prints.
    s, client = fresh()
    r = client.post("/api/v1/jobs", files={"file": PDF}, headers={"Origin": "http://elsewhere.example"})
    assert r.status_code == 403
    inbox_dir = s.data_dir / "inbox"
    assert not inbox_dir.exists() or list(inbox_dir.iterdir()) == []
    r = client.post("/api/v1/jobs", files={"file": PDF}, headers={"Origin": "http://testserver"})
    assert r.status_code == 202


@pytest.mark.parametrize("host", [
    "attacker.example", "attacker.example:8630", "printhost.local.attacker.example", "localhost.attacker.example",
])
@pytest.mark.parametrize("path", ["/", "/api/v1/jobs", "/healthz", "/static/app.css"])
def test_a_name_that_is_not_this_machine_gets_nothing(fresh, host, path):
    # A website can point its own name at this machine's address and then read
    # the portal through the browser of anyone on the network who visits it.
    s, client = fresh()
    r = client.get(path, headers={"Host": host})
    assert r.status_code == 421
    assert "PORTAL_BASE_URL" in r.text and "attacker.example" in r.text


@pytest.mark.parametrize("host", [
    "printhost.local:8630", "PrintHost.local.", "192.168.1.20:8630", "[fd00::1]:8630", "127.0.0.1", "localhost:8630",
    "mac-mini", "mac-mini:8630", "box.lan", "nas.home.arpa:8630", "prints.internal", "testserver",
])
def test_the_names_a_home_network_uses_are_answered(fresh, host):
    s, client = fresh()
    assert client.get("/", headers={"Host": host}).status_code == 200


def test_the_address_in_the_settings_is_answered_whatever_it_is(tmp_path):
    from fastapi.testclient import TestClient

    from ai_print_knowledge_server.api.app import create_app
    from ai_print_knowledge_server.config import Settings

    s = Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite",
                 portal_base_url="https://prints.example.org")
    client = TestClient(create_app(s))
    assert client.get("/", headers={"Host": "prints.example.org"}).status_code == 200
    assert client.get("/", headers={"Host": "other.example.org"}).status_code == 421
