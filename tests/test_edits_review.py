"""What the whole-branch review of editing found, pinned so it stays fixed."""
import json

import pytest

from ai_print_knowledge_server import drafts, edits, layout, mcp_server
from ai_print_knowledge_server.mdblocks import join_marked, split_marked


def _figure(conn, job_id) -> tuple[str, int]:
    row = conn.execute("SELECT id, page_no FROM assets WHERE job_id=? AND kind='figure' ORDER BY seq",
                       (job_id,)).fetchone()
    return row["id"], row["page_no"]


# 1. Text read for editing, saved back, does not double the picture descriptions.

def test_saving_text_that_carries_picture_descriptions_does_not_double_them(s, conn, job_with_figure):
    fig, page = _figure(conn, job_with_figure)
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"description": "A blue square logo."}})
    shown = edits.document_markdown(conn, s, job_with_figure, page, page)
    assert shown.count("> A blue square logo.") == 1
    edits.update(conn, s, job_with_figure, by="hermes", text=shown + "\n\nOne more line.", page_from=page, page_to=page)
    again = edits.document_markdown(conn, s, job_with_figure, page, page)
    assert again.count("> A blue square logo.") == 1 and "One more line." in again
    chunks = [r[0] for r in conn.execute("SELECT content FROM chunks WHERE job_id=? AND kind='text' AND page_start=?",
                                         (job_with_figure, page))]
    assert not any("A blue square logo." in c for c in chunks)


def test_hermes_can_read_the_text_the_way_the_editor_shows_it(s, conn, processed_job):
    out = _call(mcp_server.build_server(s), "get_print", job_id=processed_job, for_editing=True)
    assert out["markdown"].startswith("<!-- page 1 -->") and "<!-- page 3 -->" in out["markdown"]


def _call(server, name, **args):
    import asyncio

    from mcp import Client

    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args)

    result = asyncio.run(go())
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


# 2. A change only in line breaks is a change.

def test_a_change_of_line_breaks_is_saved(s, conn, processed_job):
    text = edits.editor_text(conn, s, processed_job, 1, 1)
    (a, b, body), = split_marked(text, 1, 1)
    broken = body.replace("Section 1", "Section\n\n1", 1)      # the heading is split: only line breaks differ
    assert " ".join(broken.split()) == " ".join(body.split())
    edits.update(conn, s, processed_job, by="portal", text=join_marked([(a, b, broken)]), page_from=1, page_to=1)
    assert edits.details(conn, s, processed_job)["text_pages"] == [[1, 1]]


def test_trailing_spaces_alone_are_not_a_change(s, conn, processed_job):
    text = edits.editor_text(conn, s, processed_job)
    spaced = "\n".join(line + "  " for line in text.splitlines()).replace("\n", "\r\n")
    assert edits.update(conn, s, processed_job, by="portal", text=spaced)["text_pages"] == []


# 3. After the print is read again with fewer pages, its text can still be edited and reverted.

def test_an_edit_straddling_a_new_last_page_can_be_saved_over(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="Two and three.", page_from=2, page_to=3)
    conn.execute("UPDATE jobs SET page_count = 2 WHERE id = ?", (processed_job,))
    conn.commit()
    text = edits.editor_text(conn, s, processed_job)
    assert "<!-- pages 2-3 -->" not in text and "<!-- page 2 -->" in text
    edits.update(conn, s, processed_job, by="portal", text=text.replace("Two and three.", "Just two."))
    assert edits.details(conn, s, processed_job)["text_pages"] == [[2, 2]]


def test_a_stranded_edit_goes_with_revert(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="Tail.", page_from=3, page_to=3)
    conn.execute("UPDATE jobs SET page_count = 2 WHERE id = ?", (processed_job,))
    conn.commit()
    out = edits.update(conn, s, processed_job, by="portal", text=None)
    assert out["text_pages"] == [] and out["text_warning"] is None


# 4. A hand-edited edits.json never breaks the print's page.

@pytest.mark.parametrize("history", [
    [{"n": 1, "by": "portal", "changed": ["title"], "before": {}}],                   # no "at"
    [{"n": 1, "at": "x", "by": "portal", "changed": [{"a": 1}], "before": {}}],       # changed not text
    [{"n": 1, "at": "x", "by": 7, "changed": ["title"], "before": {}}],               # by not text
    [{"n": 1, "at": "x", "by": "portal", "changed": ["title"], "before": {}, "undoes": "one"}],
    [{"n": 1, "at": "x", "by": "portal", "changed": ["text:1"], "before": {"text": [{"first": "a"}]}}],
])
def test_a_badly_shaped_history_shows_the_machine_values(s, conn, ready_job, history):
    (layout.job_dir(s, ready_job) / "edits.json").write_text(json.dumps({"title": "Mine", "history": history}))
    assert edits.details(conn, s, ready_job)["title"] == "Machine title"
    assert edits.history(s, ready_job) == []
    with pytest.raises(edits.EditError, match="could not be read"):
        edits.update(conn, s, ready_job, by="portal", notes="x")


# 5. Saving the picture form unchanged is not an edit.

def test_saving_the_machine_words_back_is_not_an_edit(s, conn, job_with_figure):
    fig, _ = _figure(conn, job_with_figure)
    conn.execute("UPDATE assets SET caption='Logo', description='A logo.', caption_status='done' WHERE id=?", (fig,))
    conn.commit()
    out = edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"caption": "Logo", "description": "A logo."}})
    assert "pictures" not in out["edited_keys"]


# 7. Keep checks the text inside the same lock as the save.

def test_keep_checks_the_text_inside_the_save(s, conn, processed_job, fake_vision, monkeypatch):
    fake_vision.reply("new")
    d = drafts.create(conn, s, processed_job, "Shorter", page_from=1, page_to=1)
    drafts.run_one(conn, s, fake_vision.client)
    real = edits.update

    def hermes_gets_in_first(*args, **kwargs):
        if kwargs.get("by") == "portal" and "expect_text" in kwargs:
            real(conn, s, processed_job, by="hermes", text="Hermes was here.", page_from=1, page_to=1)
        return real(*args, **kwargs)

    monkeypatch.setattr(edits, "update", hermes_gets_in_first)
    with pytest.raises(edits.EditError, match="The text changed since this draft was made."):
        drafts.keep(conn, s, processed_job, d["id"])
    assert "Hermes was here." in edits.document_markdown(conn, s, processed_job, 1, 1)


# 8. A rewrite the model cut short is not offered as ready.

def test_a_cut_off_rewrite_fails(s, conn, processed_job, fake_vision):
    fake_vision.reply("half a page")
    fake_vision.finish = "length"
    d = drafts.create(conn, s, processed_job, "Shorter")
    drafts.run_one(conn, s, fake_vision.client)
    got = drafts.get(conn, s, processed_job, d["id"])
    assert got["status"] == "failed" and "cut off" in got["error"]
