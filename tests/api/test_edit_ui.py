"""The portal's pages for editing a print, its text, its pictures, and for rewrites."""
import re

import pytest

EVIL = {"Origin": "http://evil.example"}


@pytest.fixture(autouse=True)
def clean(lib):
    yield
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={
        "title": None, "user": None, "tags": None, "notes": None, "fields": None, "text": None})


def _hidden(html: str, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert match, f"no hidden {name}"
    return match.group(1)


def test_edit_details_from_the_form(lib):
    page = lib.client.get(f"/jobs/{lib.job_id}/edit").text
    assert 'list="tag-suggestions"' in page
    r = lib.client.post(f"/jobs/{lib.job_id}/edit", data={
        "title": "Mine", "user": "", "tags": "jobs, Applied", "notes": "Call **Pat**",
        "field_name": ["Company", ""], "field_value": ["Reddit", ""], "base": _hidden(page, "base")},
        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/jobs/{lib.job_id}"
    job = lib.client.get(f"/jobs/{lib.job_id}").text
    assert "<h1>Mine" in job and 'href="/?tag=applied"' in job and "Reddit" in job
    assert "Revert to original" in job and "<strong>Pat</strong>" in job
    assert "sam" in job        # the sender as printed is kept


def test_a_blank_title_goes_back_to_the_original(lib):
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"title": "Mine"})
    page = lib.client.get(f"/jobs/{lib.job_id}/edit").text
    lib.client.post(f"/jobs/{lib.job_id}/edit", data={"title": "", "base": _hidden(page, "base")})
    assert lib.client.get(f"/api/v1/jobs/{lib.job_id}").json()["title"] != "Mine"


def test_bad_input_shows_the_form_again(lib):
    page = lib.client.get(f"/jobs/{lib.job_id}/edit").text
    r = lib.client.post(f"/jobs/{lib.job_id}/edit", data={"title": "Kept", "tags": "bad tag!", "base": _hidden(page, "base")})
    assert r.status_code == 400 and 'role="alert"' in r.text and 'value="Kept"' in r.text


def test_stale_form_shows_the_conflict(lib):
    base = _hidden(lib.client.get(f"/jobs/{lib.job_id}/edit").text, "base")
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"notes": "elsewhere"})
    r = lib.client.post(f"/jobs/{lib.job_id}/edit", data={"title": "x", "notes": "mine", "base": base})
    assert r.status_code == 409 and "changed since you opened it" in r.text and "elsewhere" in r.text


def test_list_filters_and_cards_show_tags(lib):
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"tags": ["jobs"]})
    listing = lib.client.get("/?tag=jobs").text
    assert lib.job_id in listing and 'class="tag"' in listing
    assert lib.job_id not in lib.client.get("/?tag=receipts").text


def test_text_editor_round_trip(lib):
    page = lib.client.get(f"/jobs/{lib.job_id}/text/edit").text
    assert "&lt;!-- page 1 --&gt;" in page
    r = lib.client.post(f"/jobs/{lib.job_id}/text", data={"text": "<!-- page 1 -->\nHello there",
                                                         "base": _hidden(page, "base")}, follow_redirects=False)
    assert r.status_code == 303
    job = lib.client.get(f"/jobs/{lib.job_id}").text
    assert "Hello there" in job and "Revert to original" in job


def test_bad_markers_show_the_editor_again(lib):
    page = lib.client.get(f"/jobs/{lib.job_id}/text/edit").text
    r = lib.client.post(f"/jobs/{lib.job_id}/text", data={"text": "<!-- page 9 -->\nx", "base": _hidden(page, "base")})
    assert r.status_code == 400 and "page 9" in r.text and "&lt;!-- page 9 --&gt;" in r.text


def test_revert_from_the_print_page(lib):
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"title": "Mine"})
    base = lib.client.get(f"/api/v1/jobs/{lib.job_id}").json()["updated_at"]
    r = lib.client.post(f"/jobs/{lib.job_id}/revert", data={"what": "title", "base": base}, follow_redirects=False)
    assert r.status_code == 303
    assert lib.client.get(f"/api/v1/jobs/{lib.job_id}").json()["title"] != "Mine"


def test_undo_from_the_changes_list(lib):
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"notes": "to undo"})
    job = lib.client.get(f"/jobs/{lib.job_id}").text
    assert "<h3>Changes</h3>" in job
    n = lib.client.get(f"/api/v1/jobs/{lib.job_id}/history").json()[-1]["n"]
    r = lib.client.post(f"/jobs/{lib.job_id}/undo", data={"n": n, "base": _hidden(job, "base")}, follow_redirects=False)
    assert r.status_code == 303
    assert "to undo" not in lib.client.get(f"/jobs/{lib.job_id}").text


def test_a_refused_undo_says_why_on_the_print_page(lib):
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"notes": "a"})
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={"notes": "b"})
    first = lib.client.get(f"/api/v1/jobs/{lib.job_id}/history").json()[-2]["n"]
    r = lib.client.post(f"/jobs/{lib.job_id}/undo", data={"n": first})
    assert r.status_code == 400 and "Undo the later change first" in r.text and 'role="alert"' in r.text


def test_ask_for_a_rewrite_and_see_the_draft(lib):
    r = lib.client.post(f"/jobs/{lib.job_id}/drafts", data={"instruction": "Make it a list", "page_from": "",
                                                           "page_to": ""}, follow_redirects=False)
    assert r.status_code == 303
    draft_page = lib.client.get(r.headers["location"]).text
    assert "Make it a list" in draft_page and "Rewriting" in draft_page and 'hx-trigger="every 5s"' in draft_page
    draft_id = r.headers["location"].rsplit("/", 1)[1]
    lib.client.post(f"/jobs/{lib.job_id}/drafts/{draft_id}/discard")


def test_a_rewrite_needs_an_instruction(lib):
    r = lib.client.post(f"/jobs/{lib.job_id}/drafts", data={"instruction": " "})
    assert r.status_code == 400 and "Say how the text should be rewritten." in r.text


def test_edit_a_picture_description(s, conn, job_with_figure):
    from fastapi.testclient import TestClient

    from ai_print_knowledge_server.api.app import create_app

    client = TestClient(create_app(s))
    fig = conn.execute("SELECT id FROM assets WHERE job_id=? AND kind='figure'", (job_with_figure,)).fetchone()[0]
    page = client.get(f"/jobs/{job_with_figure}/pictures/{fig}/edit").text
    assert "Edit picture description" in page
    r = client.post(f"/jobs/{job_with_figure}/pictures/{fig}", data={
        "caption": "Logo", "description": "Our logo.", "base": _hidden(page, "base")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/jobs/{job_with_figure}#asset-{fig}"
    job = client.get(f"/jobs/{job_with_figure}").text
    assert "Our logo." in job and "Revert to original" in job


def test_forms_from_another_site_are_refused(lib):
    for path, data in [("/edit", {"title": "x"}), ("/text", {"text": "x"}), ("/revert", {"what": "title"}),
                       ("/undo", {"n": "1"}), ("/drafts", {"instruction": "x"})]:
        assert lib.client.post(f"/jobs/{lib.job_id}{path}", data=data, headers=EVIL).status_code == 403, path
