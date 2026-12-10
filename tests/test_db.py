"""The index database: schema, full-text triggers, vectors, cascades."""
import sqlite3

import pytest
import sqlite_vec

from ai_print_knowledge_server import db

JOB = "20261205T153326Z-9f2c41aa"
OTHER = "20261205T160000Z-00000001"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "sub" / "index.sqlite")
    db.migrate(c)
    yield c
    c.close()


def add_job(conn, job_id=JOB, job_name="Untitled", title="Quarterly report"):
    conn.execute(
        "INSERT INTO jobs(id, job_name, title, status, received_at) VALUES (?,?,?,?,?)",
        (job_id, job_name, title, "ready", "2026-12-05T15:33:26Z"),
    )


def add_chunk(conn, content, job_id=JOB, seq=0, heading="Report"):
    cur = conn.execute(
        "INSERT INTO chunks(job_id, seq, kind, page_start, page_end, heading_path, content, embed_status)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (job_id, seq, "text", 1, 1, heading, content, "pending"),
    )
    return cur.lastrowid


def fts_ids(conn, query):
    return [r[0] for r in conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", (query,))]


def test_migrate_creates_all_tables(conn):
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"jobs", "assets", "chunks", "chunk_assets", "chunks_fts", "chunks_vec",
            "exports", "events", "meta", "job_tags", "drafts"} <= names


def test_migrate_is_idempotent(conn):
    add_job(conn)
    conn.commit()
    assert db.migrate(conn) == 2 == db.SCHEMA_VERSION
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def test_meta_records_schema_and_embedding(conn):
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    assert meta["schema_version"] == "2"
    assert meta["embed_dim"] == "768"


def test_rows_are_addressable_by_name(conn):
    add_job(conn)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["id"] == JOB and row["title"] == "Quarterly report"


def test_job_columns_match_spec(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
    assert cols == {
        "id", "ipp_job_id", "ipp_job_uuid", "job_name", "title", "user_name", "client_host",
        "client_ip", "received_at", "source_format", "source_sha256", "size_bytes", "page_count",
        "status", "caption_status", "embed_status", "parse_engine", "ocr_used", "duplicate_of",
        "attempts", "locked_by", "locked_at", "error", "dir", "created_at", "updated_at",
        "title_edited", "user_edited", "notes", "fields", "tags", "edited_at",
    }


def test_asset_columns_match_spec(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(assets)")}
    assert cols == {
        "id", "job_id", "kind", "page_no", "seq", "path", "mime", "sha256", "width", "height",
        "bbox", "caption", "description", "visible_text", "image_kind", "caption_status",
        "caption_model", "caption_attempts", "caption_next_at", "caption_error",
        "caption_edited", "description_edited",
    }


def test_fts_follows_chunks(conn):
    add_job(conn)
    cid = add_chunk(conn, "quarterly revenue rose in the north region")
    assert fts_ids(conn, "revenue") == [cid]
    conn.execute("UPDATE chunks SET content = ? WHERE id = ?", ("headcount stayed flat", cid))
    assert fts_ids(conn, "revenue") == []
    assert fts_ids(conn, "headcount") == [cid]
    conn.execute("DELETE FROM chunks WHERE id = ?", (cid,))
    assert fts_ids(conn, "headcount") == []


def test_fts_stems_words(conn):
    add_job(conn)
    cid = add_chunk(conn, "the printers were running")
    assert fts_ids(conn, "printer run") == [cid]


def test_fts_finds_job_title_and_name(conn):
    add_job(conn, job_name="Microsoft Word - budget.docx", title="Household plan")
    cid = add_chunk(conn, "nothing relevant here")
    assert fts_ids(conn, "budget") == [cid]
    assert fts_ids(conn, "household") == [cid]


def test_vec_accepts_768_floats(conn):
    add_job(conn)
    near = add_chunk(conn, "a", seq=0)
    far = add_chunk(conn, "b", seq=1)
    conn.execute("INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                 (near, sqlite_vec.serialize_float32([1.0] + [0.0] * 767)))
    conn.execute("INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                 (far, sqlite_vec.serialize_float32([0.0] * 767 + [1.0])))
    rows = conn.execute(
        "SELECT chunk_id FROM chunks_vec WHERE embedding MATCH ? AND k = 2 ORDER BY distance",
        (sqlite_vec.serialize_float32([0.9] + [0.0] * 767),),
    ).fetchall()
    assert [r[0] for r in rows] == [near, far]


def test_vec_rejects_wrong_dimension(conn):
    add_job(conn)
    cid = add_chunk(conn, "a")
    with pytest.raises(sqlite3.Error):
        conn.execute("INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                     (cid, sqlite_vec.serialize_float32([1.0, 2.0, 3.0])))


def test_delete_job_cascades(conn):
    add_job(conn)
    add_job(conn, OTHER, title="Other")
    cid = add_chunk(conn, "quarterly revenue")
    keep = add_chunk(conn, "quarterly costs", job_id=OTHER)
    conn.execute("INSERT INTO assets(id, job_id, kind, seq, path) VALUES (?,?,?,?,?)",
                 (JOB + "-f0001", JOB, "figure", 1, "figures/f0001.png"))
    conn.execute("INSERT INTO chunk_assets(chunk_id, asset_id) VALUES (?, ?)", (cid, JOB + "-f0001"))
    conn.execute("INSERT INTO events(job_id, at, stage, level, message) VALUES (?,?,?,?,?)",
                 (JOB, "2026-12-05T15:33:27Z", "parse", "info", "started"))
    for chunk_id in (cid, keep):
        conn.execute("INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                     (chunk_id, sqlite_vec.serialize_float32([0.5] * 768)))
    conn.commit()

    conn.execute("DELETE FROM jobs WHERE id = ?", (JOB,))
    conn.commit()

    def count(sql, *args):
        return conn.execute(sql, args).fetchone()[0]

    assert count("SELECT count(*) FROM assets WHERE job_id = ?", JOB) == 0
    assert count("SELECT count(*) FROM chunks WHERE job_id = ?", JOB) == 0
    assert count("SELECT count(*) FROM chunk_assets") == 0
    assert count("SELECT count(*) FROM events WHERE job_id = ?", JOB) == 0
    assert [r[0] for r in conn.execute("SELECT chunk_id FROM chunks_vec")] == [keep]
    assert fts_ids(conn, "quarterly") == [keep]


def test_wal_mode(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_two_connections_share_the_file(tmp_path):
    path = tmp_path / "index.sqlite"
    a = db.connect(path)
    db.migrate(a)
    b = db.connect(path)
    assert db.migrate(b) == db.SCHEMA_VERSION
    add_job(a)
    a.commit()
    assert b.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    a.close()
    b.close()


def _migrate_v1_only(conn):
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    for statement in db._SCHEMA_V1:
        conn.execute(statement.format(embed_dim=768))
    conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)",
                     [("schema_version", "1"), ("embed_dim", "768"), ("embed_model", "")])
    conn.commit()


def test_migrate_from_version_1_adds_editing(tmp_path):
    conn = db.connect(tmp_path / "i.sqlite")
    _migrate_v1_only(conn)
    conn.execute("INSERT INTO jobs(id, title, job_name) VALUES ('j', 'Old', 'sent')")
    conn.execute("INSERT INTO chunks(job_id, seq, content) VALUES ('j', 0, 'body')")
    conn.commit()
    assert db.migrate(conn) == 2
    cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    assert {"title_edited", "user_edited", "notes", "fields", "tags", "edited_at"} <= cols
    assert {"caption_edited", "description_edited"} <= {r[1] for r in conn.execute("PRAGMA table_info(assets)")}
    assert conn.execute("SELECT title FROM jobs WHERE id='j'").fetchone()[0] == "Old"
    assert db.migrate(conn) == 2
    conn.execute("UPDATE jobs SET title_edited = 'Renamed offer' WHERE id = 'j'")
    assert conn.execute("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH 'renamed'").fetchone()


def test_edited_title_is_searchable(conn):
    conn.execute("INSERT INTO jobs(id, title, job_name) VALUES ('j', 'Machine', 'sent')")
    conn.execute("INSERT INTO chunks(job_id, seq, content) VALUES ('j', 0, 'body')")
    conn.execute("UPDATE jobs SET title_edited = 'Reddit offer' WHERE id = 'j'")
    hit = conn.execute("SELECT job_name FROM chunks_fts WHERE chunks_fts MATCH 'reddit'").fetchone()
    assert hit is not None and "Reddit offer" in hit[0]
    conn.execute("INSERT INTO chunks(job_id, seq, content) VALUES ('j', 1, 'more')")
    assert conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'reddit'").fetchone()[0] == 2


def test_tags_and_drafts_go_with_their_job(conn):
    conn.execute("INSERT INTO jobs(id) VALUES ('j')")
    conn.execute("INSERT INTO job_tags(job_id, tag) VALUES ('j', 'jobs')")
    conn.execute("INSERT INTO drafts(id, job_id, status, created_at) VALUES ('d', 'j', 'pending', 'now')")
    conn.execute("DELETE FROM jobs WHERE id = 'j'")
    assert conn.execute("SELECT count(*) FROM job_tags").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM drafts").fetchone()[0] == 0


def test_new_database_is_version_2(conn):
    assert db.schema_version(conn) == 2
