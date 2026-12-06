"""REST: edit a print, see and undo its changes, list tags, ask for and keep rewrites."""
import pytest

EVIL = {"Origin": "http://evil.example"}


@pytest.fixture(autouse=True)
def clean(lib):
    """Each test starts from the machine's reading of the print."""
    yield
    lib.client.patch(f"/api/v1/jobs/{lib.job_id}", json={
        "title": None, "user": None, "tags": None, "notes": None, "fields": None, "text": None})


def url(lib, rest=""):
    return f"/api/v1/jobs/{lib.job_id}{rest}"


def test_patch_and_revert(lib):
    r = lib.client.patch(url(lib), json={"title": "Mine", "tags": ["jobs"]})
    assert r.status_code == 200 and r.json()["title"] == "Mine" and r.json()["tags"] == ["jobs"]
    assert lib.client.patch(url(lib), json={"title": None}).json()["edited_keys"] == ["tags"]
    assert lib.client.get(url(lib)).json()["title"] != "Mine"


def test_patch_text_and_read_it_back(lib):
    assert lib.client.patch(url(lib), json={"text": "Short version."}).status_code == 200
    assert lib.client.get(url(lib, "/markdown")).text.strip() == "Short version."


def test_conflict_is_409_with_current(lib):
    base = lib.client.patch(url(lib), json={"notes": "a"}).json()["updated_at"]
    lib.client.patch(url(lib), json={"notes": "b"})
    r = lib.client.patch(url(lib), json={"notes": "c", "base": base})
    assert r.status_code == 409
    assert r.json()["detail"] == "This was changed since you opened it." and r.json()["current"]["notes"] == "b"


def test_another_site_cannot_edit(lib):
    assert lib.client.patch(url(lib), json={"title": "x"}, headers=EVIL).status_code == 403
    assert lib.client.post(url(lib, "/undo"), json={"n": 1}, headers=EVIL).status_code == 403
    assert lib.client.post(url(lib, "/drafts"), json={"instruction": "x"}, headers=EVIL).status_code == 403


@pytest.mark.parametrize("body", [{"tags": ["!"]}, {"notes": "x" * 20_001}, {"colour": "red"}, {"text": 5},
                                  {"page_from": "two", "text": "x"}])
def test_bad_input_is_400(lib, body):
    r = lib.client.patch(url(lib), json=body)
    assert r.status_code == 400 and r.json()["detail"]


def test_unknown_print_is_404(lib):
    assert lib.client.patch("/api/v1/jobs/20261206T120000Z-ffffffff", json={"title": "x"}).status_code == 404


def test_tags_history_and_undo(lib):
    lib.client.patch(url(lib), json={"tags": ["jobs"]})
    assert {"tag": "jobs", "count": 1} in lib.client.get("/api/v1/tags").json()
    last = lib.client.get(url(lib, "/history")).json()[-1]
    assert last["changed"] == ["tags"] and last["undoable"] is True
    r = lib.client.post(url(lib, "/undo"), json={"n": last["n"]})
    assert r.status_code == 200 and r.json()["tags"] == []
    again = lib.client.post(url(lib, "/undo"), json={"n": last["n"]})
    assert again.status_code == 400 and "already been undone" in again.json()["detail"]


def test_drafts_over_rest(lib):
    r = lib.client.post(url(lib, "/drafts"), json={"instruction": "Make it shorter"})
    assert r.status_code == 202 and r.json()["status"] == "pending"
    draft_id = r.json()["id"]
    assert lib.client.get(url(lib, f"/drafts/{draft_id}")).json()["instruction"] == "Make it shorter"
    assert [d["id"] for d in lib.client.get(url(lib, "/drafts")).json()] == [draft_id]
    keep = lib.client.post(url(lib, f"/drafts/{draft_id}/keep"))
    assert keep.status_code == 400 and "not ready" in keep.json()["detail"]
    assert lib.client.post(url(lib, f"/drafts/{draft_id}/discard")).status_code == 200
    assert lib.client.get(url(lib, f"/drafts/{draft_id}")).status_code == 404


def test_a_draft_needs_an_instruction(lib):
    assert lib.client.post(url(lib, "/drafts"), json={"instruction": " "}).status_code == 400
