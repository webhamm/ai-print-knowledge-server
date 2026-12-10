"""Exports over REST, as downloads, and on the portal's pages."""
import base64
import re

import pytest

CONTENT = "# Rainfall report\n\nMarch was the wettest month.\n\n| Month | mm |\n|---|---|\n| Mar | 48 |\n"


def post(client, **body):
    body = {"format": "txt", "title": "Rainfall report", "content": CONTENT, **body}
    return client.post("/api/v1/exports", json=body)


def admin(password="boss"):
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


def test_download_url_and_route(lib):
    r = post(lib.client, request="rain numbers as text", source_job_ids=[lib.job_id])
    assert r.status_code == 200
    made = r.json()
    assert set(made) == {"export_id", "filename", "format", "size_bytes", "download_url", "portal_url"}
    assert made["download_url"].startswith("http://printhost.local:8630/files/exports/")
    assert made["download_url"].endswith("/rainfall-report.txt") and made["format"] == "txt"

    path = made["download_url"].removeprefix("http://printhost.local:8630")
    got = lib.client.get(path)
    assert got.status_code == 200 and b"March was the wettest month." in got.content
    assert len(got.content) == made["size_bytes"]
    assert got.headers["content-disposition"].startswith("attachment") and "rainfall-report.txt" in got.headers["content-disposition"]
    assert got.headers["content-type"].startswith("text/plain") and got.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [
    "/files/exports/{id}/other-name.txt", "/files/exports/{id}/..%2F..%2Fjob.json",
    "/files/exports/20200101T000000Z-00000000/rainfall-report.txt", "/files/exports/nonsense/rainfall-report.txt",
])
def test_only_the_recorded_file_is_served(lib, path):
    made = post(lib.client).json()
    assert lib.client.get(path.format(id=made["export_id"])).status_code == 404


def test_post_unknown_format_names_the_formats(lib):
    r = post(lib.client, format="xyz")
    assert r.status_code == 400
    assert "docx" in r.json()["detail"] and "publish_file" in r.json()["detail"]


def test_post_that_cannot_be_made_says_why(lib):
    r = post(lib.client, format="csv", content="No table in here.")
    assert r.status_code == 400 and "table" in r.json()["detail"]
    assert lib.client.post("/api/v1/exports", json={"title": "No format"}).status_code == 422


def test_post_with_sheets(lib):
    r = post(lib.client, format="csv", content=None,
             sheets=[{"name": "Rain", "columns": ["Month", "mm"], "rows": [["Mar", 48]]}])
    assert r.status_code == 200
    got = lib.client.get(r.json()["download_url"].removeprefix("http://printhost.local:8630"))
    assert got.content.decode("utf-8-sig").splitlines() == ["Month,mm", "Mar,48"]


def test_list_and_get(lib):
    made = post(lib.client, title="Listed export", request="list me").json()
    listing = lib.client.get("/api/v1/exports", params={"limit": 2}).json()
    assert listing["total"] >= 1 and len(listing["exports"]) <= 2
    assert listing["exports"][0]["export_id"] == made["export_id"]
    one = lib.client.get(f"/api/v1/exports/{made['export_id']}").json()
    assert one["title"] == "Listed export" and one["request"] == "list me" and one["created_by"] == "portal"
    assert one["download_url"] == made["download_url"] and one["source_job_ids"] == []
    assert lib.client.get("/api/v1/exports/20200101T000000Z-00000000").status_code == 404
    assert lib.client.get("/api/v1/exports/nonsense").status_code == 404


def test_delete_needs_the_admin_password(lib, fresh):
    made = post(lib.client).json()
    assert lib.client.delete(f"/api/v1/exports/{made['export_id']}").status_code == 403    # admin is off here

    s, client = fresh(portal_admin_password="boss")
    made = post(client).json()
    path = made["download_url"].removeprefix("http://printhost.local:8630")
    assert client.delete(f"/api/v1/exports/{made['export_id']}").status_code == 401
    assert client.delete(f"/api/v1/exports/{made['export_id']}", headers=admin()).json() == {"deleted": made["export_id"]}
    assert client.get(path).status_code == 404
    assert client.delete(f"/api/v1/exports/{made['export_id']}", headers=admin()).status_code == 404


def test_exports_page_lists_it(lib):
    made = post(lib.client, title="Insurance letters summary", format="docx", source_job_ids=[lib.job_id],
                request="a Word summary of the insurance letters, with the charts").json()
    page = lib.client.get("/exports")
    assert page.status_code == 200
    assert "Insurance letters summary" in page.text and "a Word summary of the insurance letters, with the charts" in page.text
    assert "docx" in page.text
    link = f'/files/exports/{made["export_id"]}/insurance-letters-summary.docx'
    assert f'href="{link}"' in page.text and f'href="/exports/{made["export_id"]}"' in page.text
    assert f'href="/jobs/{lib.job_id}"' in page.text, "the print it was made from is one click away"
    assert 'href="/exports"' in lib.client.get("/").text, "the Exports page is in the navigation"


def test_exports_page_when_there_are_none(fresh):
    _, client = fresh()
    assert "No exports yet" in client.get("/exports").text


def test_export_page_previews_text_formats(lib):
    md = post(lib.client, format="md").json()
    page = lib.client.get(f"/exports/{md['export_id']}").text
    assert "<h1>Rainfall report</h1>" in page and "<table>" in page and "Download" in page

    data = post(lib.client, format="json", data={"note": "<b>not markup</b>"}).json()
    page = lib.client.get(f"/exports/{data['export_id']}").text
    assert "&lt;b&gt;not markup&lt;/b&gt;" in page and "<b>not markup</b>" not in page

    sheet = post(lib.client, format="csv").json()
    page = lib.client.get(f"/exports/{sheet['export_id']}").text
    assert re.search(r"<td>Mar</td>\s*<td>48</td>", page)

    word = post(lib.client, format="docx").json()
    page = lib.client.get(f"/exports/{word['export_id']}").text
    assert "No preview for this format" in page
    assert lib.client.get("/exports/20200101T000000Z-00000000").status_code == 404


def test_html_and_pdf_previews_are_framed_safely(lib):
    html = post(lib.client, format="html").json()
    path = html["download_url"].removeprefix("http://printhost.local:8630")
    page = lib.client.get(f"/exports/{html['export_id']}").text
    assert f'<iframe class="preview" sandbox src="{path}?inline=1"' in page
    inline = lib.client.get(path, params={"inline": 1})
    assert inline.headers["content-disposition"].startswith("inline")
    assert inline.headers["content-security-policy"] == "sandbox"
    assert lib.client.get(path).headers["content-disposition"].startswith("attachment")

    pdf = post(lib.client, format="pdf").json()
    path = pdf["download_url"].removeprefix("http://printhost.local:8630")
    assert f'data="{path}?inline=1"' in lib.client.get(f"/exports/{pdf['export_id']}").text
    inline = lib.client.get(path, params={"inline": 1})
    assert inline.headers["content-type"] == "application/pdf" and inline.headers["content-disposition"].startswith("inline")

    text = post(lib.client, format="txt").json()
    path = text["download_url"].removeprefix("http://printhost.local:8630")
    assert lib.client.get(path, params={"inline": 1}).headers["content-disposition"].startswith("attachment")


def test_quick_export_from_the_job_page(lib):
    page = lib.client.get(f"/jobs/{lib.job_id}").text
    for format in ("md", "pdf", "docx", "zip"):
        assert re.search(rf'<form method="post" action="/jobs/{lib.job_id}/export">\s*<input type="hidden" name="format" value="{format}">', page)

    r = lib.client.post(f"/jobs/{lib.job_id}/export", data={"format": "docx"}, follow_redirects=False)
    assert r.status_code == 303 and re.fullmatch(r"/exports/\d{8}T\d{6}Z-[0-9a-f]{8}", r.headers["location"])
    export_id = r.headers["location"].rsplit("/", 1)[1]
    one = lib.client.get(f"/api/v1/exports/{export_id}").json()
    assert one["created_by"] == "portal" and one["source_job_ids"] == [lib.job_id] and one["format"] == "docx"
    assert one["title"] == "Apks Server Check"

    assert lib.client.post(f"/jobs/{lib.job_id}/export", data={"format": "xyz"}).status_code == 400
    assert lib.client.post("/jobs/20200101T000000Z-00000000/export", data={"format": "pdf"}).status_code == 404


def test_job_page_lists_the_exports_made_from_it(lib):
    made = post(lib.client, title="Made from the test page", source_job_ids=[lib.job_id]).json()
    page = lib.client.get(f"/jobs/{lib.job_id}").text
    assert 'href="#exports"' in page and "Made from the test page" in page and f'href="/exports/{made["export_id"]}"' in page


def test_exports_need_the_viewing_password_when_one_is_set(fresh):
    _, client = fresh(portal_password="open-sesame")
    assert client.get("/exports").status_code == 401
    assert client.get("/api/v1/exports").status_code == 401
    assert post(client).status_code == 401
    assert client.get("/files/exports/20200101T000000Z-00000000/a.txt").status_code == 401


def test_quick_export_is_refused_from_another_site(lib):
    r = lib.client.post(f"/jobs/{lib.job_id}/export", data={"format": "md"}, follow_redirects=False,
                        headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = lib.client.post(f"/jobs/{lib.job_id}/export", data={"format": "md"}, follow_redirects=False,
                        headers={"Origin": "http://testserver"})
    assert r.status_code == 303
