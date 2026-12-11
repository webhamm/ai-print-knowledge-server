"""Storing chunks and finding them again by keyword."""
import pytest

from ai_print_knowledge_server import index
from ai_print_knowledge_server.chunk import Chunk

A = "20261201T090000Z-0000000a"
B = "20261203T090000Z-0000000b"
C = "20261205T090000Z-0000000c"


def add_job(conn, job_id, *, user="sam", title="Untitled", job_name="doc", duplicate_of=None):
    received = f"{job_id[0:4]}-{job_id[4:6]}-{job_id[6:8]}T09:00:00Z"
    conn.execute(
        "INSERT INTO jobs(id, job_name, title, user_name, received_at, status, duplicate_of) VALUES (?,?,?,?,?,?,?)",
        (job_id, job_name, title, user, received, "ready", duplicate_of),
    )
    conn.commit()


def text(seq, content, page=1, heading="Notes"):
    return Chunk(seq, "text", page, page, heading, content)


@pytest.fixture
def library(conn):
    add_job(conn, A, user="sam", title="Garden plan")
    add_job(conn, B, user="Alex", title="Boiler manual")
    add_job(conn, C, user="sam", title="Trip notes")
    index.write_chunks(conn, A, [text(0, "Plant tomatoes after the last frost.", page=1),
                                 text(1, "Water the tomatoes twice a week.", page=2)])
    index.write_chunks(conn, B, [text(0, "Bleed the radiators before winter. Pressure should read 1.5 bar.", page=4,
                                      heading="Boiler manual > Maintenance"),
                                 Chunk(1, "table", 5, 5, "Boiler manual > Faults", "| Code | Meaning |\n|---|---|\n| E119 | Low pressure |",
                                       asset_kind="table", asset_seq=1)])
    index.write_chunks(conn, C, [text(0, "The ferry leaves at nine; pack the tomatoes sandwich.")])
    return conn


def test_write_chunks_replaces(conn):
    add_job(conn, A)
    index.write_chunks(conn, A, [text(0, "first version"), text(1, "more")])
    index.write_chunks(conn, A, [text(0, "second version")])
    rows = conn.execute("SELECT seq, content, embed_status FROM chunks WHERE job_id = ?", (A,)).fetchall()
    assert [(r["seq"], r["content"], r["embed_status"]) for r in rows] == [(0, "second version", "pending")]
    assert index.search(conn, None, "first").hits == []


def test_write_chunks_records_table_and_figure_links(conn):
    add_job(conn, A)
    index.write_chunks(conn, A, [
        Chunk(0, "text", 1, 1, "", "see the chart", linked=[("figure", 3)]),
        Chunk(1, "table", 1, 1, "", "| a |\n|---|\n| 1 |", asset_kind="table", asset_seq=2),
    ])
    rows = conn.execute("SELECT id, asset_id FROM chunks WHERE job_id = ? ORDER BY seq", (A,)).fetchall()
    assert rows[1]["asset_id"] == f"{A}-b0002" and rows[0]["asset_id"] is None
    links = conn.execute("SELECT chunk_id, asset_id FROM chunk_assets").fetchall()
    assert [(r["chunk_id"], r["asset_id"]) for r in links] == [(rows[0]["id"], f"{A}-f0003")]


def test_search_hit_shape(library):
    result = index.search(library, None, "radiators")
    assert result.mode == "keyword"
    (hit,) = result.hits
    assert hit.job_id == B and hit.title == "Boiler manual" and hit.job_name == "doc"
    assert hit.user == "Alex" and hit.printed_at == "2026-12-03T09:00:00Z"
    assert hit.page == 4 and hit.kind == "text" and hit.heading == "Boiler manual > Maintenance"
    assert "radiators" in hit.snippet and hit.score > 0 and hit.assets == []
    assert isinstance(hit.chunk_id, int)


def test_search_ranks_and_limits(library):
    hits = index.search(library, None, "tomatoes").hits
    assert {h.job_id for h in hits} == {A, C} and len(hits) == 3
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
    assert len(index.search(library, None, "tomatoes", limit=2).hits) == 2


def test_search_any_word_matches_and_stems(library):
    assert {h.job_id for h in index.search(library, None, "when does the ferry leave").hits} == {C}
    assert index.search(library, None, "watering tomato").hits[0].job_id == A


def test_search_finds_by_title(library):
    assert {h.job_id for h in index.search(library, None, "garden").hits} == {A}


def test_search_filters(library):
    everything = {h.job_id for h in index.search(library, None, "tomatoes pressure").hits}
    assert everything == {A, B, C}
    assert {h.job_id for h in index.search(library, None, "tomatoes pressure", user="SAM").hits} == {A, C}
    assert {h.job_id for h in index.search(library, None, "tomatoes pressure", date_from="2026-12-03").hits} == {B, C}
    assert {h.job_id for h in index.search(library, None, "tomatoes pressure", date_to="2026-12-03").hits} == {A, B}
    assert {h.job_id for h in index.search(library, None, "tomatoes pressure", job_ids=[C]).hits} == {C}
    assert [h.kind for h in index.search(library, None, "pressure", kinds=["table"]).hits] == ["table"]
    assert index.search(library, None, "tomatoes", job_ids=[]).hits == []


def test_search_collapses_duplicates(library):
    add_job(library, "20261206T090000Z-0000000d", title="Trip notes", duplicate_of=C)
    index.write_chunks(library, "20261206T090000Z-0000000d",
                       [text(0, "The ferry leaves at nine; pack the tomatoes sandwich.")])
    assert [h.job_id for h in index.search(library, None, "ferry").hits] == [C]
    both = index.search(library, None, "ferry", include_duplicates=True).hits
    assert {h.job_id for h in both} == {C, "20261206T090000Z-0000000d"}


def test_search_shows_a_copy_whose_first_print_failed(library):
    add_job(library, "20261206T090000Z-0000000d", duplicate_of=C)
    index.write_chunks(library, "20261206T090000Z-0000000d", [text(0, "ferry timetable")])
    library.execute("UPDATE jobs SET status = 'failed' WHERE id = ?", (C,))
    library.execute("DELETE FROM chunks WHERE job_id = ?", (C,))
    library.commit()
    assert [h.job_id for h in index.search(library, None, "ferry").hits] == ["20261206T090000Z-0000000d"]
    # ...and is hidden again once the first print is read after all
    library.execute("UPDATE jobs SET status = 'ready' WHERE id = ?", (C,))
    index.write_chunks(library, C, [text(0, "ferry timetable")])
    assert [h.job_id for h in index.search(library, None, "ferry").hits] == [C]


def test_search_shows_a_copy_whose_first_print_was_deleted(library):
    add_job(library, "20261206T090000Z-0000000d", duplicate_of=C)
    index.write_chunks(library, "20261206T090000Z-0000000d", [text(0, "ferry timetable")])
    library.execute("DELETE FROM jobs WHERE id = ?", (C,))
    library.commit()
    assert [h.job_id for h in index.search(library, None, "ferry").hits] == ["20261206T090000Z-0000000d"]


@pytest.mark.parametrize("query", ['C++ (draft) "AND', "NEAR(", "a* OR", '"', "col:umn -x ^y", "*", "   ", ""])
def test_search_survives_operators(library, query):
    result = index.search(library, None, query)
    assert result.mode == "keyword" and isinstance(result.hits, list)


def test_search_treats_operators_as_words(conn):
    add_job(conn, A)
    index.write_chunks(conn, A, [text(0, "salt AND pepper"), text(1, "only pepper here")])
    assert len(index.search(conn, None, "salt NOT pepper").hits) == 2
