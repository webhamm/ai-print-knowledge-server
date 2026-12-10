"""Server-rendered portal pages."""
P = "20261205T110000Z-000000aa"


def test_index_lists_job(lib):
    r = lib.client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Apks Server Check" in r.text                      # title from the document
    assert "Microsoft Word - orders.docx" in r.text           # raw job name
    assert "sam" in r.text
    assert 'class="badge badge-ready"' in r.text
    assert f'href="/jobs/{lib.job_id}"' in r.text


def test_index_filters(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, "20261201T100000Z-00000001", user_name="sam", title="Garden plan")
    add_job_row(s, "20261203T100000Z-00000002", user_name="alex", title="Boiler manual", status="failed")
    page = client.get("/", params={"user": "alex"}).text
    assert "Boiler manual" in page and "Garden plan" not in page
    page = client.get("/", params={"status": "ready"}).text
    assert "Garden plan" in page and "Boiler manual" not in page


def test_empty_library_explains_what_to_do(fresh):
    _, client = fresh()
    page = client.get("/").text
    assert "Nothing has been printed yet" in page and "/status" in page


def test_job_page(lib):
    r = lib.client.get(f"/jobs/{lib.job_id}")
    assert r.status_code == 200
    assert "Apks Server Check" in r.text and "APKS SERVER TEST PAGE 7391" in r.text
    assert "<table>" in r.text and "<td>Gasket</td>" in r.text          # Markdown rendered
    assert f"/files/jobs/{lib.job_id}/original" in r.text
    assert f"/files/jobs/{lib.job_id}/document.pdf" in r.text
    for stage in ("intake", "normalize", "parse", "index"):
        assert stage in r.text


def test_unknown_job_page_404(lib):
    assert lib.client.get(f"/jobs/{P}").status_code == 404
    assert lib.client.get("/jobs/not-an-id").status_code == 404


def test_names_from_clients_are_escaped(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, P, job_name='<script>alert("x")</script>', title="<img src=x onerror=alert(1)>",
                user_name="<b>bob</b>")
    for path in ("/", f"/jobs/{P}"):
        page = client.get(path).text
        assert "<script>alert" not in page and "<img src=x" not in page and "<b>bob</b>" not in page
        assert "&lt;script&gt;" in page


def test_markdown_html_is_not_passed_through(fresh, tmp_path):
    from ai_print_knowledge_server import inbox, worker
    import pdfs

    s, client = fresh()
    doc = pdfs.html_to_pdf("<h1>Notes</h1><p>&lt;script&gt;alert(1)&lt;/script&gt; and "
                           "&lt;img src=x onerror=alert(2)&gt; appear here as text.</p>", tmp_path / "x.pdf")
    job_id = inbox.submit(s, doc)
    worker.run(s, once=True)
    page = client.get(f"/jobs/{job_id}").text
    assert "<script>alert(1)" not in page and "<img src=x" not in page
    assert "appear here as text" in page


def test_search_page(lib):
    r = lib.client.get("/search", params={"q": "7391"})
    assert r.status_code == 200
    assert "Apks Server Check" in r.text and f'href="/jobs/{lib.job_id}' in r.text and "7391" in r.text
    assert "No matches" in lib.client.get("/search", params={"q": "zebra-unicorn"}).text
    assert lib.client.get("/search").status_code == 200


def test_status_shows_manual_address(lib):
    page = lib.client.get("/status").text
    assert "printhost.local:8631/ipp/print" in page
    for system in ("Windows", "macOS", "iPhone", "Android"):
        assert system in page
    assert "Waiting" in page and "Free disk space" in page


def test_unfinished_job_polls(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, P, status="parsing")
    add_job_row(s, "20261205T120000Z-000000bb", status="ready")
    page = client.get("/").text
    card = page.split(f'id="job-{P}"')[1].split("</article>")[0]
    assert 'hx-trigger="every 5s"' in card and f'hx-get="/ui/jobs/{P}/card"' in card
    done = page.split('id="job-20261205T120000Z-000000bb"')[1].split("</article>")[0]
    assert "hx-trigger" not in done

    fragment = client.get(f"/ui/jobs/{P}/card")
    assert fragment.status_code == 200 and fragment.text.lstrip().startswith("<article")
    assert "<html" not in fragment.text


def test_parse_progress_is_shown(fresh, add_job_row):
    from ai_print_knowledge_server import jobs, layout

    s, client = fresh()
    add_job_row(s, P, status="parsing")
    job_dir = layout.job_dir(s, P)
    job_dir.mkdir(parents=True)
    jobs.write_manifest(job_dir, {"id": P, "stages": {}, "progress": {"stage": "parse", "done": 40, "total": 312}})
    assert "page 40 of 312" in client.get(f"/ui/jobs/{P}/card").text


def test_static_assets_are_served(lib):
    assert "hx-get" in lib.client.get("/static/app.js").text
    assert lib.client.get("/static/app.css").status_code == 200


def test_card_says_how_far_the_pictures_are(fresh, add_job_row):
    import re

    s, client = fresh()
    for n, status in enumerate(["none", "pending", "done", "partial", "failed"], start=1):
        add_job_row(s, f"2026120{n}T100000Z-0000000{n}", title=f"Doc {status}", caption_status=status)
    page = client.get("/").text
    said = {}
    for card in re.findall(r'<article class="card".*?</article>', page, re.DOTALL):
        name = re.search(r"Doc (\w+)", card).group(1)
        said[name] = ("Describing pictures" in card, "Some pictures not described" in card)
    assert said == {"none": (False, False), "pending": (True, False), "done": (False, False),
                    "partial": (False, True), "failed": (False, True)}


def test_history_and_exports_show_the_assistant_name(lib):
    from fastapi.testclient import TestClient

    from ai_print_knowledge_server import db, edits, export
    from ai_print_knowledge_server.api.app import create_app
    from ai_print_knowledge_server.config import Settings

    conn = db.connect(lib.s.db_path)
    try:
        edits.update(conn, lib.s, lib.job_id, by="assistant", notes="one")
        edits.update(conn, lib.s, lib.job_id, by="hermes", notes="two")
        edits.update(conn, lib.s, lib.job_id, by="portal", notes="three")
        export.create_export(conn, lib.s, export.ExportRequest(
            format="md", title="Old", content="x", created_by="hermes"))
    finally:
        conn.close()
    try:
        named = TestClient(create_app(Settings(**{**lib.s.model_dump(), "assistant_name": "Hermes"})))
        job = named.get(f"/jobs/{lib.job_id}").text
        assert job.count('change-by">from Hermes') == 2 and "from the portal" in job
        assert "made by Hermes" in named.get("/exports").text
        # The name is a Jinja global shared by every app in the process: the last create_app wins.
        plain = TestClient(create_app(lib.s))
        default = plain.get(f"/jobs/{lib.job_id}").text
        assert default.count('change-by">from the assistant') == 2 and "from Hermes" not in default
        assert "made by the assistant" in plain.get("/exports").text
    finally:
        lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"notes": None})
