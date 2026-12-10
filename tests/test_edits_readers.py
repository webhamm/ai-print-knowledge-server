"""Listings, search, pictures and exports show the edited version of a print."""
import zipfile

from ai_print_knowledge_server import edits, export, library


def test_list_and_search_by_tag(s, conn, two_processed_jobs):
    a, b = two_processed_jobs
    edits.update(conn, s, a, by="portal", tags=["jobs", "applied"])
    edits.update(conn, s, b, by="portal", tags=["jobs"])
    assert [j["job_id"] for j in library.list_prints(conn, s, tags=["jobs", "applied"])["jobs"]] == [a]
    assert {j["job_id"] for j in library.list_prints(conn, s, tags=["Jobs"])["jobs"]} == {a, b}
    assert library.list_prints(conn, s, tags=["nothing"])["total"] == 0
    assert {h["job_id"] for h in library.search(conn, s, "Section", tags=["applied"])["results"]} == {a}
    assert edits.all_tags(conn) == [{"tag": "applied", "count": 1}, {"tag": "jobs", "count": 2}]


def test_notes_and_fields_are_found_by_search(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", notes="Recruiter is Pat Quill", fields={"Company": "Zorblax"})
    hits = library.search(conn, s, "Quill")["results"]
    assert hits and hits[0]["kind"] == "note" and hits[0]["job_id"] == processed_job
    assert library.search(conn, s, "Zorblax")["results"][0]["job_id"] == processed_job


def test_summary_uses_the_edited_title_and_sender(s, conn, processed_job):
    machine = next(j for j in library.list_prints(conn, s)["jobs"] if j["job_id"] == processed_job)
    edits.update(conn, s, processed_job, by="portal", title="Mine", user="Chris", tags=["jobs"])
    job = next(j for j in library.list_prints(conn, s)["jobs"] if j["job_id"] == processed_job)
    assert (job["title"], job["original_title"], job["user"], job["original_user"]) == (
        "Mine", machine["title"], "Chris", "sam")
    assert job["edited"] is True and job["tags"] == ["jobs"]
    ids = lambda **kw: {j["job_id"] for j in library.list_prints(conn, s, **kw)["jobs"]}   # noqa: E731
    assert processed_job in ids(user="sam") and processed_job in ids(user="chris")
    assert processed_job in ids(name_contains="Mine")


def test_a_print_with_only_its_text_edited_counts_as_edited(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", text="Mine.", page_from=1, page_to=1)
    job = next(j for j in library.list_prints(conn, s)["jobs"] if j["job_id"] == processed_job)
    assert job["edited"] is True


def test_the_full_record_carries_the_edits(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="hermes", notes="n", fields={"Status": "applied"})
    detail = library.get_job(conn, s, processed_job)
    assert (detail["notes"], detail["fields"]) == ("n", {"Status": "applied"})
    assert detail["updated_at"] and detail["text_warning"] is None


def test_search_hits_show_the_edited_title(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", title="Renamed print", user="Chris")
    hit = next(h for h in library.search(conn, s, "Section")["results"] if h["job_id"] == processed_job)
    assert (hit["title"], hit["user"]) == ("Renamed print", "Chris")
    assert library.search(conn, s, "Renamed")["results"]


def test_pictures_show_the_edited_words(s, conn, job_with_figure):
    fig = conn.execute("SELECT id FROM assets WHERE job_id=? AND kind='figure'", (job_with_figure,)).fetchone()[0]
    edits.update(conn, s, job_with_figure, by="portal", pictures={fig: {"caption": "Logo", "description": "Ours."}})
    shown = next(a for a in library.list_assets(conn, s, job_with_figure, "figure") if a["asset_id"] == fig)
    assert (shown["caption"], shown["description"], shown["edited"]) == ("Logo", "Ours.", True)


def test_export_uses_the_edited_title_and_text(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", title="Mine", text="Edited words.", page_from=1, page_to=1)
    made = export.export_print(conn, s, processed_job, "md")
    record = export.get(conn, s, made.export_id)
    assert record["title"] == "Mine"
    assert "Edited words." in export.file_path(s, record).read_text()


def test_zip_export_carries_the_edits(s, conn, processed_job):
    edits.update(conn, s, processed_job, by="portal", tags=["jobs"])
    made = export.export_print(conn, s, processed_job, "zip", include_assets="all", include_originals=True)
    names = zipfile.ZipFile(export.file_path(s, export.get(conn, s, made.export_id))).namelist()
    assert f"edits/{processed_job}.json" in names
