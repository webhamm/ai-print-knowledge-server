"""The owner's edits to a print's details: stored in the job folder, mirrored in the index, undoable."""
import json

import pytest

from ai_print_knowledge_server import edits, layout


def _saved(s, job_id) -> dict:
    return json.loads((layout.job_dir(s, job_id) / "edits.json").read_text())


def test_rename_and_tag_are_stored_in_the_folder_and_index(s, conn, ready_job):
    out = edits.update(conn, s, ready_job, by="portal", title="Reddit offer", tags=["Jobs", "applied now"])
    assert out["title"] == "Reddit offer" and out["original_title"] == "Machine title"
    assert out["tags"] == ["applied-now", "jobs"]
    assert out["edited"] is True and set(out["edited_keys"]) == {"title", "tags"}
    saved = _saved(s, ready_job)
    assert saved["title"] == "Reddit offer" and saved["tags"] == ["applied-now", "jobs"]
    assert saved["history"][0]["by"] == "portal" and saved["history"][0]["before"] == {"title": None, "tags": None}
    row = conn.execute("SELECT title, title_edited, tags FROM jobs WHERE id=?", (ready_job,)).fetchone()
    assert (row["title"], row["title_edited"], json.loads(row["tags"])) == ("Machine title", "Reddit offer",
                                                                            ["applied-now", "jobs"])
    assert {r[0] for r in conn.execute("SELECT tag FROM job_tags WHERE job_id=?", (ready_job,))} == {"jobs", "applied-now"}


def test_sender_notes_and_fields(s, conn, ready_job):
    out = edits.update(conn, s, ready_job, by="hermes", user="Chris", notes="Applied 6 Dec.",
                       fields={"Company": "Reddit", "Status": "applied"})
    assert (out["user"], out["original_user"]) == ("Chris", "sam")
    assert out["notes"] == "Applied 6 Dec." and out["fields"] == {"Company": "Reddit", "Status": "applied"}
    row = conn.execute("SELECT user_edited, notes, fields FROM jobs WHERE id=?", (ready_job,)).fetchone()
    assert row["user_edited"] == "Chris" and json.loads(row["fields"])["Company"] == "Reddit"


def test_add_and_remove_tags(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="hermes", tags=["a", "b"])
    assert edits.update(conn, s, ready_job, by="hermes", add_tags=["c"], remove_tags=["a"])["tags"] == ["b", "c"]


def test_none_goes_back_to_the_machine_value(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="portal", title="X")
    out = edits.update(conn, s, ready_job, by="hermes", title=None)
    assert out["title"] == "Machine title" and out["edited"] is False
    assert "title" not in _saved(s, ready_job)
    assert conn.execute("SELECT title_edited FROM jobs WHERE id=?", (ready_job,)).fetchone()[0] is None


def test_nothing_given_changes_nothing(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="portal", notes="n")
    edits.update(conn, s, ready_job, by="portal", notes="n")
    assert len(edits.history(s, ready_job)) == 1


@pytest.mark.parametrize("kw", [
    dict(tags=["no!"]), dict(tags=["x" * 33]), dict(tags=[f"t{i}" for i in range(21)]),
    dict(notes="x" * 20_001), dict(fields={"": "v"}), dict(fields={"n" * 41: "v"}),
    dict(fields={f"f{i}": "v" for i in range(31)}), dict(fields={"n": "v" * 2001}),
    dict(pictures={"nope": {"caption": "c"}}), dict(title="x" * 501), dict(title="  "),
])
def test_bad_input_saves_nothing(s, conn, ready_job, kw):
    with pytest.raises(edits.EditError):
        edits.update(conn, s, ready_job, by="portal", **kw)
    assert not (layout.job_dir(s, ready_job) / "edits.json").exists()
    assert conn.execute("SELECT edited_at FROM jobs WHERE id=?", (ready_job,)).fetchone()[0] is None


def test_an_unknown_print(s, conn):
    with pytest.raises(edits.NotFound):
        edits.update(conn, s, "20261206T120000Z-ffffffff", by="portal", notes="x")


def test_by_is_portal_assistant_or_legacy_hermes(s, conn, ready_job):
    for by in ("portal", "assistant", "hermes"):
        edits.update(conn, s, ready_job, by=by, notes=by)
    with pytest.raises(ValueError):
        edits.update(conn, s, ready_job, by="codex", notes="x")


def test_legacy_hermes_change_still_undoes(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="hermes", tags=["a"])
    n = edits.history(s, ready_job)[-1]["n"]
    assert edits.undo(conn, s, ready_job, n, by="assistant")["tags"] == []


def test_stale_base_is_refused(s, conn, ready_job):
    first = edits.update(conn, s, ready_job, by="portal", notes="a")
    edits.update(conn, s, ready_job, by="hermes", notes="b")
    with pytest.raises(edits.Conflict, match="This was changed since you opened it.") as caught:
        edits.update(conn, s, ready_job, by="portal", notes="c", base=first["updated_at"])
    assert caught.value.current["notes"] == "b"


def test_the_current_base_is_accepted(s, conn, ready_job):
    first = edits.update(conn, s, ready_job, by="portal", notes="a")
    assert edits.update(conn, s, ready_job, by="portal", notes="b", base=first["updated_at"])["notes"] == "b"


def test_an_empty_base_means_nothing_was_edited_yet(s, conn, ready_job):
    assert edits.update(conn, s, ready_job, by="portal", notes="a", base="")["notes"] == "a"
    with pytest.raises(edits.Conflict):
        edits.update(conn, s, ready_job, by="portal", notes="b", base="")


def test_undo_rules(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="portal", tags=["a"])        # 1
    edits.update(conn, s, ready_job, by="portal", notes="n")         # 2
    edits.update(conn, s, ready_job, by="portal", tags=["b"])        # 3
    with pytest.raises(edits.EditError, match="Undo the later change first: change 3"):
        edits.undo(conn, s, ready_job, 1, by="portal")
    assert edits.undo(conn, s, ready_job, 2, by="portal")["notes"] == ""
    assert edits.undo(conn, s, ready_job, 3, by="hermes")["tags"] == ["a"]
    last = edits.history(s, ready_job)[-1]
    assert last["undoes"] == 3 and last["by"] == "hermes" and last["changed"] == ["tags"]
    assert edits.undo(conn, s, ready_job, last["n"], by="portal")["tags"] == ["b"]


def test_a_change_and_its_undo_cancel_out(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="portal", notes="first")      # 1
    edits.update(conn, s, ready_job, by="portal", notes="second")     # 2
    edits.undo(conn, s, ready_job, 2, by="portal")                    # 3 takes 2 back
    with pytest.raises(edits.EditError, match="Change 2 has already been undone."):
        edits.undo(conn, s, ready_job, 2, by="portal")
    assert edits.undo(conn, s, ready_job, 1, by="portal")["notes"] == ""     # 4 takes 1 back
    with pytest.raises(edits.EditError, match="change 4"):
        edits.undo(conn, s, ready_job, 3, by="portal")                # redoing 2 would hide 4's undo
    assert edits.undo(conn, s, ready_job, 4, by="portal")["notes"] == "first"
    states = {e["n"]: (e["undone"], e["undoable"]) for e in edits.history(s, ready_job)}
    assert states[2] == (True, False) and states[5] == (False, True)


def test_history_says_what_can_be_undone(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="portal", tags=["a"])
    edits.update(conn, s, ready_job, by="portal", tags=["b"])
    first, second = edits.history(s, ready_job)
    assert (first["undoable"], first["blocked_by"]) == (False, 2)
    assert (second["undoable"], second["blocked_by"]) == (True, None)


def test_an_unknown_change_cannot_be_undone(s, conn, ready_job):
    with pytest.raises(edits.EditError):
        edits.undo(conn, s, ready_job, 7, by="portal")


def test_history_keeps_the_last_50(s, conn, ready_job):
    for i in range(55):
        edits.update(conn, s, ready_job, by="portal", notes=str(i))
    entries = edits.history(s, ready_job)
    assert len(entries) == 50 and entries[0]["n"] == 6 and entries[-1]["n"] == 55


def test_a_broken_edits_file(s, conn, ready_job):
    (layout.job_dir(s, ready_job) / "edits.json").write_text("{not json")
    assert edits.details(conn, s, ready_job)["title"] == "Machine title"
    with pytest.raises(edits.EditError, match="could not be read"):
        edits.update(conn, s, ready_job, by="portal", notes="x")
    assert (layout.job_dir(s, ready_job) / "edits.json").read_text() == "{not json"


def test_an_edits_file_of_the_wrong_shape(s, conn, ready_job):
    (layout.job_dir(s, ready_job) / "edits.json").write_text('{"tags": "jobs", "history": 3}')
    assert edits.details(conn, s, ready_job)["tags"] == []
    with pytest.raises(edits.EditError, match="could not be read"):
        edits.update(conn, s, ready_job, by="portal", notes="x")


def test_picture_descriptions(s, conn, job_with_figure):
    fig = conn.execute("SELECT id FROM assets WHERE job_id=? AND kind='figure' ORDER BY seq",
                       (job_with_figure,)).fetchone()[0]
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"caption": "Logo", "description": "Our logo."}})
    row = conn.execute("SELECT caption_edited, description_edited FROM assets WHERE id=?", (fig,)).fetchone()
    assert tuple(row) == ("Logo", "Our logo.")
    assert _saved(s, job_with_figure)["pictures"] == {fig: {"caption": "Logo", "description": "Our logo."}}
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: None})
    row = conn.execute("SELECT caption_edited, description_edited FROM assets WHERE id=?", (fig,)).fetchone()
    assert tuple(row) == (None, None)


def test_the_note_chunk_and_only_it_is_embedded_again(s, conn, processed_job):
    conn.execute("UPDATE chunks SET embed_status='done' WHERE job_id=?", (processed_job,))
    conn.commit()
    before = {r["id"] for r in conn.execute("SELECT id FROM chunks WHERE job_id=?", (processed_job,))}
    edits.update(conn, s, processed_job, by="portal", tags=["jobs"], fields={"Company": "Reddit"}, notes="Call Pat")
    note = conn.execute("SELECT id, content, embed_status, heading_path FROM chunks WHERE job_id=? AND kind='note'",
                        (processed_job,)).fetchone()
    assert note["content"] == "Tags: jobs\nCompany: Reddit\n\nCall Pat"
    assert note["embed_status"] == "pending" and note["heading_path"] == "Notes"
    others = conn.execute("SELECT id, embed_status FROM chunks WHERE job_id=? AND kind!='note'",
                          (processed_job,)).fetchall()
    assert {r["id"] for r in others} == before and {r["embed_status"] for r in others} == {"done"}


def test_no_note_chunk_without_notes_tags_or_fields(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", title="Renamed")
    assert conn.execute("SELECT count(*) FROM chunks WHERE job_id=? AND kind='note'",
                        (processed_job,)).fetchone()[0] == 0
