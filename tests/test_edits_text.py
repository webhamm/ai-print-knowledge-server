"""Editing a print's text: page by page, stored in edited.md, searched and shown merged."""
import pytest

from ai_print_knowledge_server import edits, layout
from ai_print_knowledge_server.mdblocks import join_marked, split_marked


def _page_count(conn, job_id) -> int:
    return conn.execute("SELECT page_count FROM jobs WHERE id=?", (job_id,)).fetchone()[0]


def _with_page(text: str, page: int, new: str) -> str:
    sections = [(a, b, new if a == page else t) for a, b, t in split_marked(text, 1, 10**6)]
    return join_marked(sections)


def test_the_editor_shows_every_page_with_its_marker(s, conn, processed_job):
    text = edits.editor_text(conn, s, processed_job)
    sections = split_marked(text, 1, 3)
    assert [(a, b) for a, b, _ in sections] == [(1, 1), (2, 2), (3, 3)]
    assert "Section 2" in sections[1][2]


def test_edit_one_page_keeps_the_others_following_the_machine(s, conn, processed_job):
    current = edits.editor_text(conn, s, processed_job)
    edits.update(conn, s, processed_job, by="portal",
                 text=_with_page(current, 2, "# New heading\n\nNew words on page two."))
    assert edits.details(conn, s, processed_job)["text_pages"] == [[2, 2]]
    rows = conn.execute("SELECT kind, page_start, heading_path, content FROM chunks WHERE job_id=? AND page_start=2"
                        " AND seq < 100000", (processed_job,)).fetchall()
    assert any("New words on page two." in r["content"] and r["heading_path"].endswith("New heading") for r in rows)
    assert not any("Section 2" in r["content"] for r in rows)
    merged = edits.document_markdown(conn, s, processed_job)
    assert "New words on page two." in merged and "Section 1" in merged and "Section 3" in merged
    assert "New words" not in (layout.job_dir(s, processed_job) / "document.md").read_text()
    assert "<!-- page 2 -->" in (layout.job_dir(s, processed_job) / "edited.md").read_text()


def test_saving_the_editor_unchanged_changes_nothing(s, conn, processed_job):
    out = edits.update(conn, s, processed_job, by="portal", text=edits.editor_text(conn, s, processed_job))
    assert out["text_pages"] == [] and edits.history(s, processed_job) == []


def test_text_without_markers_covers_every_page(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", text="A one-paragraph summary.")
    assert edits.details(conn, s, processed_job)["text_pages"] == [[1, _page_count(conn, processed_job)]]
    assert edits.document_markdown(conn, s, processed_job, 2, 2).strip() == "A one-paragraph summary."
    chunk = conn.execute("SELECT page_start, page_end FROM chunks WHERE job_id=? AND content LIKE '%one-paragraph%'",
                         (processed_job,)).fetchone()
    assert tuple(chunk) == (1, 3)


def test_a_range_without_markers_is_one_edit(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", text="Pages two and three, shorter.", page_from=2, page_to=3)
    assert edits.details(conn, s, processed_job)["text_pages"] == [[2, 3]]
    assert "Section 1" in edits.document_markdown(conn, s, processed_job, 1, 1)
    assert "<!-- pages 2-3 -->" in edits.editor_text(conn, s, processed_job)


def test_a_range_inside_an_edit_of_more_pages_is_refused(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", text="Summary.")
    with pytest.raises(edits.EditError, match="were edited together"):
        edits.update(conn, s, processed_job, by="hermes", text="x", page_from=2, page_to=2)


def test_a_new_edit_replaces_the_edits_it_covers(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", text="Two.", page_from=2, page_to=2)
    edits.update(conn, s, processed_job, by="hermes", text="All of it.")
    assert edits.details(conn, s, processed_job)["text_pages"] == [[1, 3]]


@pytest.mark.parametrize("text", ["<!-- page 99 -->\nx", "<!-- page 1 -->\na\n<!-- page 1 -->\nb",
                                  "<!-- page 1 -->\na\n<!-- page 3 -->\nc"])
def test_bad_markers_save_nothing(s, conn, processed_job, text):
    with pytest.raises(edits.EditError):
        edits.update(conn, s, processed_job, by="portal", text=text)
    assert not (layout.job_dir(s, processed_job) / "edited.md").exists()
    assert not (layout.job_dir(s, processed_job) / "edits.json").exists()


def test_a_range_outside_the_print_is_refused(s, conn, processed_job):
    with pytest.raises(edits.EditError, match="page"):
        edits.update(conn, s, processed_job, by="hermes", text="x", page_from=2, page_to=9)


def test_revert_the_text(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="Mine.", page_from=1, page_to=1)
    out = edits.update(conn, s, processed_job, by="portal", text=None)
    assert out["text_pages"] == [] and "text" not in out["edited_keys"]
    assert not (layout.job_dir(s, processed_job) / "edited.md").exists()
    assert "Section 1" in edits.document_markdown(conn, s, processed_job, 1, 1)


def test_undo_text_restores_the_previous_version(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="v1", page_from=1, page_to=1)
    edits.update(conn, s, processed_job, by="portal", text="v2", page_from=1, page_to=1)
    edits.undo(conn, s, processed_job, 2, by="portal")
    assert edits.document_markdown(conn, s, processed_job, 1, 1).strip() == "v1"
    edits.undo(conn, s, processed_job, 1, by="portal")
    assert "Section 1" in edits.document_markdown(conn, s, processed_job, 1, 1)
    assert edits.details(conn, s, processed_job)["text_pages"] == []


def test_undo_of_text_is_blocked_by_a_later_edit_of_the_same_page(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="one", page_from=1, page_to=1)
    edits.update(conn, s, processed_job, by="portal", text="two", page_from=2, page_to=2)
    edits.update(conn, s, processed_job, by="portal", text="one again", page_from=1, page_to=1)
    with pytest.raises(edits.EditError, match="change 3"):
        edits.undo(conn, s, processed_job, 1, by="portal")
    edits.undo(conn, s, processed_job, 2, by="portal")
    assert edits.details(conn, s, processed_job)["text_pages"] == [[1, 1]]


def test_text_cannot_change_while_the_print_is_being_read(s, conn, processed_job):
    conn.execute("UPDATE jobs SET status='parsing' WHERE id=?", (processed_job,))
    conn.commit()
    with pytest.raises(edits.EditError, match="still being read"):
        edits.update(conn, s, processed_job, by="portal", text="x")


def test_old_text_versions_are_forgotten_with_their_history(s, conn, processed_job):
    for i in range(52):
        edits.update(conn, s, processed_job, by="portal", text=f"version {i}", page_from=1, page_to=1)
    kept = list((layout.job_dir(s, processed_job) / "history").iterdir())
    # Changes 3 to 52 are kept, and each kept the version it replaced; change 1 replaced the machine's text.
    assert len(kept) == 50
