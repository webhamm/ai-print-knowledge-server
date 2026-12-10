"""The index database. Everything here can be rebuilt from the job folders;
see the `reindex` command."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import sqlite_vec

SCHEMA_VERSION = 2

JOB_STATUSES = ("received", "normalizing", "parsing", "indexing", "ready", "ready_degraded", "failed")

# chunks_fts keeps its own copy of the text rather than reading it from
# `chunks`: it has a column (`job_name`) that `chunks` does not, and removing a
# row from an external-content index needs the original values, which are
# already gone when a job delete cascades.
_SCHEMA_V1 = [
    """
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY,
      ipp_job_id INTEGER, ipp_job_uuid TEXT,
      job_name TEXT, title TEXT,
      user_name TEXT, client_host TEXT, client_ip TEXT,
      received_at TEXT,
      source_format TEXT,
      source_sha256 TEXT, size_bytes INTEGER, page_count INTEGER,
      status TEXT NOT NULL DEFAULT 'received',
      caption_status TEXT NOT NULL DEFAULT 'none',
      embed_status TEXT NOT NULL DEFAULT 'pending',
      parse_engine TEXT,
      ocr_used INTEGER NOT NULL DEFAULT 0, duplicate_of TEXT,
      attempts INTEGER NOT NULL DEFAULT 0, locked_by TEXT, locked_at TEXT, error TEXT,
      dir TEXT,
      created_at TEXT, updated_at TEXT)
    """,
    "CREATE INDEX jobs_received ON jobs(received_at)",
    "CREATE INDEX jobs_status ON jobs(status)",
    "CREATE INDEX jobs_sha ON jobs(source_sha256)",
    """
    CREATE TABLE assets(
      id TEXT PRIMARY KEY,
      job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
      kind TEXT NOT NULL,
      page_no INTEGER, seq INTEGER,
      path TEXT,
      mime TEXT, sha256 TEXT, width INTEGER, height INTEGER,
      bbox TEXT,
      caption TEXT, description TEXT, visible_text TEXT, image_kind TEXT,
      caption_status TEXT NOT NULL DEFAULT 'none',
      caption_model TEXT, caption_attempts INTEGER NOT NULL DEFAULT 0,
      caption_next_at TEXT, caption_error TEXT)
    """,
    "CREATE INDEX assets_job ON assets(job_id, kind, seq)",
    "CREATE INDEX assets_caption_queue ON assets(caption_status, caption_next_at)",
    "CREATE INDEX assets_sha ON assets(sha256)",
    """
    CREATE TABLE chunks(
      id INTEGER PRIMARY KEY,
      job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
      seq INTEGER,
      kind TEXT NOT NULL DEFAULT 'text',
      page_start INTEGER, page_end INTEGER, heading_path TEXT,
      content TEXT NOT NULL, asset_id TEXT,
      embed_status TEXT NOT NULL DEFAULT 'pending')
    """,
    "CREATE INDEX chunks_job ON chunks(job_id, seq)",
    "CREATE INDEX chunks_embed_queue ON chunks(embed_status)",
    "CREATE INDEX chunks_asset ON chunks(asset_id)",
    """
    CREATE TABLE chunk_assets(
      chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
      asset_id TEXT NOT NULL,
      PRIMARY KEY(chunk_id, asset_id))
    """,
    "CREATE INDEX chunk_assets_asset ON chunk_assets(asset_id)",
    """
    CREATE VIRTUAL TABLE chunks_fts USING fts5(
      content, heading_path, job_name, tokenize='porter unicode61')
    """,
    "CREATE VIRTUAL TABLE chunks_vec USING vec0(chunk_id INTEGER PRIMARY KEY, embedding FLOAT[{embed_dim}])",
    """
    CREATE TABLE exports(
      id TEXT PRIMARY KEY, created_at TEXT, title TEXT, format TEXT,
      filename TEXT, path TEXT, size_bytes INTEGER, sha256 TEXT,
      source_job_ids TEXT,
      request TEXT,
      created_by TEXT)
    """,
    "CREATE INDEX exports_created ON exports(created_at)",
    """
    CREATE TABLE events(
      id INTEGER PRIMARY KEY,
      job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
      at TEXT, stage TEXT, level TEXT, message TEXT)
    """,
    "CREATE INDEX events_job ON events(job_id, id)",
    """
    CREATE TRIGGER chunks_fts_insert AFTER INSERT ON chunks BEGIN
      INSERT INTO chunks_fts(rowid, content, heading_path, job_name)
      VALUES (new.id, new.content, coalesce(new.heading_path, ''),
              (SELECT coalesce(title, '') || ' ' || coalesce(job_name, '') FROM jobs WHERE id = new.job_id));
    END
    """,
    """
    CREATE TRIGGER chunks_fts_update AFTER UPDATE OF content, heading_path ON chunks BEGIN
      UPDATE chunks_fts SET content = new.content, heading_path = coalesce(new.heading_path, '')
      WHERE rowid = old.id;
    END
    """,
    """
    CREATE TRIGGER chunks_cleanup AFTER DELETE ON chunks BEGIN
      DELETE FROM chunks_fts WHERE rowid = old.id;
      DELETE FROM chunks_vec WHERE chunk_id = old.id;
    END
    """,
    """
    CREATE TRIGGER jobs_fts_names AFTER UPDATE OF title, job_name ON jobs BEGIN
      UPDATE chunks_fts SET job_name = coalesce(new.title, '') || ' ' || coalesce(new.job_name, '')
      WHERE rowid IN (SELECT id FROM chunks WHERE job_id = new.id);
    END
    """,
]


# Version 2: the owner's edits. The machine's values stay in their columns; an
# edited value sits beside it and readers prefer it. Search follows the edited title.
_SCHEMA_V2 = [
    "ALTER TABLE jobs ADD COLUMN title_edited TEXT",
    "ALTER TABLE jobs ADD COLUMN user_edited TEXT",
    "ALTER TABLE jobs ADD COLUMN notes TEXT",
    "ALTER TABLE jobs ADD COLUMN fields TEXT",
    "ALTER TABLE jobs ADD COLUMN tags TEXT",
    "ALTER TABLE jobs ADD COLUMN edited_at TEXT",
    "ALTER TABLE assets ADD COLUMN caption_edited TEXT",
    "ALTER TABLE assets ADD COLUMN description_edited TEXT",
    """
    CREATE TABLE job_tags(
      job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
      tag TEXT NOT NULL,
      PRIMARY KEY(job_id, tag))
    """,
    "CREATE INDEX job_tags_tag ON job_tags(tag)",
    """
    CREATE TABLE drafts(
      id TEXT PRIMARY KEY,
      job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
      status TEXT NOT NULL,
      created_at TEXT)
    """,
    "CREATE INDEX drafts_status ON drafts(status, created_at)",
    "DROP TRIGGER chunks_fts_insert",
    """
    CREATE TRIGGER chunks_fts_insert AFTER INSERT ON chunks BEGIN
      INSERT INTO chunks_fts(rowid, content, heading_path, job_name)
      VALUES (new.id, new.content, coalesce(new.heading_path, ''),
              (SELECT coalesce(title_edited, title, '') || ' ' || coalesce(job_name, '') FROM jobs WHERE id = new.job_id));
    END
    """,
    "DROP TRIGGER jobs_fts_names",
    """
    CREATE TRIGGER jobs_fts_names AFTER UPDATE OF title, title_edited, job_name ON jobs BEGIN
      UPDATE chunks_fts SET job_name = coalesce(new.title_edited, new.title, '') || ' ' || coalesce(new.job_name, '')
      WHERE rowid IN (SELECT id FROM chunks WHERE job_id = new.id);
    END
    """,
]


def connect(db_path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open the index: WAL, a 5 s busy wait, foreign keys, vectors, rows by name.

    The web app passes check_same_thread=False: a request's connection is
    opened and used on different pool threads, never by two at once.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
    if not has_meta:
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else 0


def migrate(conn: sqlite3.Connection, *, embed_dim: int = 768) -> int:
    """Bring the schema up to SCHEMA_VERSION, one version at a time. Safe to call from two processes at once."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if schema_version(conn) < 1:
            conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            for statement in _SCHEMA_V1:
                conn.execute(statement.format(embed_dim=int(embed_dim)))
            conn.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                [("schema_version", "1"), ("embed_dim", str(int(embed_dim))), ("embed_model", "")],
            )
        if schema_version(conn) < 2:
            for statement in _SCHEMA_V2:
                conn.execute(statement)
            conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return schema_version(conn)
