"""Rewrites by the model: queued as drafts, run by the worker, kept or thrown away by the owner."""
from datetime import datetime, timedelta, timezone

import pytest

from ai_print_knowledge_server import db, drafts, edits, layout, ops


def _draft_files(s, job_id):
    return sorted(p.name for p in (layout.job_dir(s, job_id) / "drafts").glob("*"))


def test_rewrite_flow(s, conn, processed_job, fake_vision):
    fake_vision.reply("| col |\n|---|\n| v |")
    d = drafts.create(conn, s, processed_job, "Make it a table", page_from=1, page_to=1)
    assert d["status"] == "pending" and (d["first"], d["last"]) == (1, 1)
    assert drafts.run_one(conn, s, fake_vision.client)
    got = drafts.get(conn, s, processed_job, d["id"])
    assert got["status"] == "ready" and "| v |" in got["text"] and "Section 1" in got["current"]
    sent = fake_vision.bodies[0]["messages"]
    assert "Make it a table" in sent[-1]["content"] and "Section 1" in sent[-1]["content"]
    drafts.keep(conn, s, processed_job, d["id"])
    assert edits.details(conn, s, processed_job)["text_pages"] == [[1, 1]]
    assert edits.history(s, processed_job)[-1]["by"] == "portal"
    assert drafts.get(conn, s, processed_job, d["id"])["status"] == "kept"
    assert not drafts.run_one(conn, s, fake_vision.client)


def test_the_model_is_asked_not_to_think_at_length(s, conn, processed_job, fake_vision):
    fake_vision.reply("x")
    drafts.create(conn, s, processed_job, "Shorter")
    drafts.run_one(conn, s, fake_vision.client)
    assert fake_vision.bodies[0].get("reasoning_effort") == "none"


def test_a_fenced_answer_is_unwrapped(s, conn, processed_job, fake_vision):
    fake_vision.reply("```markdown\nPlain words.\n```")
    d = drafts.create(conn, s, processed_job, "Shorter", page_from=2, page_to=2)
    drafts.run_one(conn, s, fake_vision.client)
    assert drafts.get(conn, s, processed_job, d["id"])["text"] == "Plain words."


def test_keep_is_refused_after_the_text_changed(s, conn, processed_job, fake_vision):
    fake_vision.reply("new")
    d = drafts.create(conn, s, processed_job, "Shorter")
    drafts.run_one(conn, s, fake_vision.client)
    edits.update(conn, s, processed_job, by="hermes", text="Hermes was here.")
    with pytest.raises(edits.EditError, match="The text changed since this draft was made."):
        drafts.keep(conn, s, processed_job, d["id"])
    assert drafts.get(conn, s, processed_job, d["id"])["status"] == "ready"


def test_keep_is_allowed_after_other_details_changed(s, conn, processed_job, fake_vision):
    fake_vision.reply("new")
    d = drafts.create(conn, s, processed_job, "Shorter", page_from=3, page_to=3)
    drafts.run_one(conn, s, fake_vision.client)
    edits.update(conn, s, processed_job, by="hermes", tags=["jobs"])
    drafts.keep(conn, s, processed_job, d["id"])
    assert edits.details(conn, s, processed_job)["text_pages"] == [[3, 3]]


def test_a_draft_must_be_ready_to_keep(s, conn, processed_job):
    d = drafts.create(conn, s, processed_job, "Shorter")
    with pytest.raises(edits.EditError, match="not ready"):
        drafts.keep(conn, s, processed_job, d["id"])


@pytest.mark.parametrize("instruction", ["", "   ", "x" * 2001])
def test_the_instruction_is_checked(s, conn, processed_job, instruction):
    with pytest.raises(edits.EditError):
        drafts.create(conn, s, processed_job, instruction)


def test_too_long_is_refused(s, conn, processed_job, monkeypatch):
    monkeypatch.setattr(edits, "editor_text", lambda *a, **k: "x" * 60_001)
    with pytest.raises(edits.EditError, match="range of pages"):
        drafts.create(conn, s, processed_job, "Summarise")


def test_a_range_that_cuts_an_edit_is_refused(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", text="Two and three.", page_from=2, page_to=3)
    with pytest.raises(edits.EditError, match="were edited together"):
        drafts.create(conn, s, processed_job, "Shorter", page_from=3, page_to=3)


def test_a_print_still_being_read_cannot_be_rewritten(s, conn, processed_job):
    conn.execute("UPDATE jobs SET status='parsing' WHERE id=?", (processed_job,))
    conn.commit()
    with pytest.raises(edits.EditError, match="still being read"):
        drafts.create(conn, s, processed_job, "Shorter")


def test_model_down_fails_the_draft_and_changes_nothing(s, conn, processed_job, fake_vision):
    fake_vision.down()
    d = drafts.create(conn, s, processed_job, "Shorter")
    assert drafts.run_one(conn, s, fake_vision.client)
    got = drafts.get(conn, s, processed_job, d["id"])
    assert got["status"] == "failed" and "did not answer" in got["error"]
    assert edits.details(conn, s, processed_job)["text_pages"] == []


def test_long_text_is_rewritten_page_by_page(s, conn, processed_job, fake_vision, monkeypatch):
    monkeypatch.setattr(drafts, "ONE_REQUEST_MAX", 10)
    fake_vision.reply("rewritten")
    d = drafts.create(conn, s, processed_job, "Shorter")
    drafts.run_one(conn, s, fake_vision.client)
    text = drafts.get(conn, s, processed_job, d["id"])["text"]
    assert fake_vision.calls == 3 and text.count("<!-- page") == 3 and text.count("rewritten") == 3


def test_discard_removes_the_draft(s, conn, processed_job):
    d = drafts.create(conn, s, processed_job, "Shorter")
    drafts.discard(conn, s, processed_job, d["id"])
    assert _draft_files(s, processed_job) == []
    assert drafts.for_job(conn, s, processed_job) == []
    with pytest.raises(edits.NotFound):
        drafts.get(conn, s, processed_job, d["id"])


def test_old_drafts_are_pruned(s, conn, processed_job):
    d = drafts.create(conn, s, processed_job, "x")
    assert drafts.prune(conn, s, datetime.now(timezone.utc) + timedelta(days=29)) == 0
    assert drafts.prune(conn, s, datetime.now(timezone.utc) + timedelta(days=31)) == 1
    assert not (layout.job_dir(s, processed_job) / "drafts" / f"{d['id']}.json").exists()


def test_a_draft_left_running_is_run_again(s, conn, processed_job, fake_vision):
    d = drafts.create(conn, s, processed_job, "Shorter")
    conn.execute("UPDATE drafts SET status='running' WHERE id=?", (d["id"],))
    conn.commit()
    drafts.recover(conn, s)
    fake_vision.reply("again")
    assert drafts.run_one(conn, s, fake_vision.client)
    assert drafts.get(conn, s, processed_job, d["id"])["status"] == "ready"


def test_reindex_brings_drafts_back(s, conn, processed_job):
    d = drafts.create(conn, s, processed_job, "Shorter")
    conn.close()
    ops.reindex(s, force=True)
    conn = db.connect(s.db_path)
    try:
        assert [x["id"] for x in drafts.for_job(conn, s, processed_job)] == [d["id"]]
    finally:
        conn.close()


def test_an_unknown_draft(s, conn, processed_job):
    with pytest.raises(edits.NotFound):
        drafts.get(conn, s, processed_job, "nope")
