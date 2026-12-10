"""Edits outlive what the machine does to a print: reprocess, reindex, re-describing pictures."""
from ai_print_knowledge_server import captions, db, edits, layout, library, ops
from ai_print_knowledge_server.mdblocks import join_marked, split_marked


def _figure(conn, job_id) -> tuple[str, int]:
    row = conn.execute("SELECT id, page_no FROM assets WHERE job_id=? AND kind='figure' ORDER BY seq",
                       (job_id,)).fetchone()
    return row["id"], row["page_no"]


def test_reprocess_keeps_every_edit(s, conn, processed_job, run_worker):
    edits.update(conn, s, processed_job, by="portal", title="Mine", tags=["jobs"], notes="kept",
                 text="Edited page one.", page_from=1, page_to=1)
    assert library.reprocess_job(conn, s, processed_job)
    job_dir = layout.job_dir(s, processed_job)
    assert (job_dir / "edits.json").is_file() and (job_dir / "edited.md").is_file()
    run_worker()
    d = edits.details(conn, s, processed_job)
    assert (d["title"], d["tags"], d["notes"], d["text_pages"]) == ("Mine", ["jobs"], "kept", [[1, 1]])
    assert "Edited page one." in edits.document_markdown(conn, s, processed_job, 1, 1)
    contents = [r[0] for r in conn.execute("SELECT content FROM chunks WHERE job_id=?", (processed_job,))]
    assert any("Edited page one." in c for c in contents) and any(c.startswith("Tags: jobs") for c in contents)
    assert conn.execute("SELECT title_edited FROM jobs WHERE id=?", (processed_job,)).fetchone()[0] == "Mine"


def test_reindex_rebuilds_the_edits(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", notes="kept", tags=["jobs"],
                 text="Edited page one.", page_from=1, page_to=1)
    conn.close()
    ops.reindex(s, force=True)
    conn = db.connect(s.db_path)
    try:
        assert edits.details(conn, s, processed_job)["notes"] == "kept"
        assert conn.execute("SELECT tag FROM job_tags WHERE job_id=?", (processed_job,)).fetchone()[0] == "jobs"
        assert conn.execute("SELECT count(*) FROM chunks WHERE job_id=? AND content LIKE '%Edited page one.%'",
                            (processed_job,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM chunks WHERE job_id=? AND kind='note'",
                            (processed_job,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_reindex_keeps_edited_picture_words(s, conn, job_with_figure):
    fig, _ = _figure(conn, job_with_figure)
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"description": "My words."}})
    conn.close()
    ops.reindex(s, force=True)
    conn = db.connect(s.db_path)
    try:
        assert conn.execute("SELECT description_edited FROM assets WHERE id=?", (fig,)).fetchone()[0] == "My words."
    finally:
        conn.close()


def test_units_past_a_shorter_document_are_kept_with_a_warning(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="Tail.", page_from=3, page_to=3)
    conn.execute("UPDATE jobs SET page_count = 2 WHERE id = ?", (processed_job,))
    conn.commit()
    warning = edits.details(conn, s, processed_job)["text_warning"]
    assert "page 3" in warning and "2 pages" in warning
    assert "Tail." in (layout.job_dir(s, processed_job) / "edited.md").read_text()


def test_an_edited_description_wins_over_describing_again(s, conn, job_with_figure):
    fig, _ = _figure(conn, job_with_figure)
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"caption": "Logo", "description": "My words."}})
    conn.execute("UPDATE assets SET caption='Machine', description='Machine words', caption_status='done' WHERE id=?",
                 (fig,))
    conn.commit()
    captions.sync_job(conn, s, job_with_figure)
    assert "My words." in edits.document_markdown(conn, s, job_with_figure)
    assert "Machine words" not in edits.document_markdown(conn, s, job_with_figure)
    chunk = conn.execute("SELECT content FROM chunks WHERE asset_id=? AND kind='image'", (fig,)).fetchone()[0]
    assert "My words." in chunk and "Machine words" not in chunk


def test_an_edited_description_is_searchable_before_the_machine_describes_it(s, conn, job_with_figure):
    fig, _ = _figure(conn, job_with_figure)
    conn.execute("UPDATE assets SET caption_status='pending' WHERE id=?", (fig,))
    conn.commit()
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"description": "A blue square logo."}})
    assert conn.execute("SELECT 1 FROM chunks WHERE asset_id=? AND content LIKE '%blue square%'", (fig,)).fetchone()


def test_a_removed_picture_link_stays_out(s, conn, job_with_figure):
    fig, page = _figure(conn, job_with_figure)
    text = edits.editor_text(conn, s, job_with_figure, page, page)
    (a, b, body), = split_marked(text, page, page)
    kept = "\n".join(line for line in body.splitlines() if fig not in line) or "No picture here."
    edits.update(conn, s, job_with_figure, by="portal", text=join_marked([(a, b, kept)]), page_from=page, page_to=page)
    conn.execute("UPDATE assets SET caption='Later', description='Described later', caption_status='done' WHERE id=?",
                 (fig,))
    conn.commit()
    captions.sync_job(conn, s, job_with_figure)
    assert "Described later" not in edits.document_markdown(conn, s, job_with_figure, page, page)
    assert conn.execute("SELECT 1 FROM chunks WHERE asset_id=? AND content LIKE '%Described later%'", (fig,)).fetchone()


def test_delete_takes_the_edits_with_it(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", tags=["jobs"])
    library.delete_job(conn, s, processed_job)
    assert not layout.job_dir(s, processed_job).exists()
    assert conn.execute("SELECT count(*) FROM job_tags").fetchone()[0] == 0
