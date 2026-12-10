"""Turning chunks into vectors, a batch at a time, so search can match by
meaning. A chunk with `embed_status` `pending` waits its turn; the vectors
live in `chunks_vec` and can always be made again (`ai-print-knowledge-server reembed`)."""
from __future__ import annotations

import logging
import math
import sqlite3

import sqlite_vec

from .config import RemoteInferenceBlocked, Settings
from .embed import EmbedClient, EmbedRejected, EmbedUnavailable

log = logging.getLogger(__name__)


class DimensionMismatch(Exception):
    """The embedding model, or the size of its vectors, is not what the index was built with."""


def pending(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT count(*) FROM chunks WHERE embed_status = 'pending'").fetchone()[0]


def run_once(conn: sqlite3.Connection, s: Settings, client: EmbedClient, *, batch: int = 32) -> int:
    """Embed up to `batch` waiting chunks. Returns how many now have a vector;
    0 when none waits or the model cannot be reached (they stay waiting)."""
    rows = conn.execute(
        "SELECT id, job_id, heading_path, content FROM chunks WHERE embed_status = 'pending' ORDER BY id LIMIT ?",
        (max(1, int(batch)),)).fetchall()
    if not rows:
        return 0
    meta = _meta(conn)
    built_with, size = meta.get("embed_model") or "", int(meta.get("embed_dim") or 0)
    if built_with and built_with != s.embed_model:
        _note(conn, False)
        raise DimensionMismatch(
            f"the index holds vectors from {built_with} but the settings name {s.embed_model}; "
            "run `ai-print-knowledge-server reembed` to embed everything again with the new model")
    try:
        vectors = _embed(client, rows)
        if all(vector is None for vector in vectors):
            _must_take_something(client)
    except (EmbedUnavailable, RemoteInferenceBlocked) as exc:
        log.warning("embedding is waiting: %s", exc)
        _note(conn, False)
        return 0
    sizes = {len(v) for v in vectors if v is not None}
    if sizes - {size}:
        _note(conn, False)
        raise DimensionMismatch(
            f"the embedding model returned {sorted(sizes - {size})[0]} numbers per text and the index is built for "
            f"{size}; set EMBED_DIM to match the model and run `ai-print-knowledge-server reembed`")
    done = 0
    for row, vector in zip(rows, vectors):
        if vector is None:
            conn.execute("UPDATE chunks SET embed_status = 'failed' WHERE id = ?", (row["id"],))
            continue
        # The owner may have changed the words while the model was asked: the
        # vector is kept only if the chunk still holds the words it was made from.
        still = conn.execute("UPDATE chunks SET embed_status = 'done' WHERE id = ? AND content = ?"
                             " AND coalesce(heading_path, '') = ?",
                             (row["id"], row["content"], row["heading_path"] or "")).rowcount
        if not still:
            continue
        conn.execute("DELETE FROM chunks_vec WHERE chunk_id = ?", (row["id"],))
        conn.execute("INSERT INTO chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                     (row["id"], sqlite_vec.serialize_float32(unit(vector))))
        done += 1
    if done and not built_with:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('embed_model', ?)", (s.embed_model,))
    for job_id in sorted({row["job_id"] for row in rows}):
        conn.execute(
            "UPDATE jobs SET embed_status = CASE"
            " WHEN EXISTS (SELECT 1 FROM chunks WHERE job_id = jobs.id AND embed_status = 'pending') THEN 'pending'"
            " WHEN EXISTS (SELECT 1 FROM chunks WHERE job_id = jobs.id AND embed_status = 'failed') THEN 'failed'"
            " ELSE 'done' END WHERE id = ?", (job_id,))
    _note(conn, True)
    return done


def reset(conn: sqlite3.Connection, s: Settings) -> int:
    """Forget every vector and queue every chunk again, for the model and
    vector size the settings name now. Returns how many chunks wait."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP TABLE IF EXISTS chunks_vec")
        conn.execute("CREATE VIRTUAL TABLE chunks_vec USING vec0("
                     f"chunk_id INTEGER PRIMARY KEY, embedding FLOAT[{int(s.embed_dim)}])")
        waiting = conn.execute("UPDATE chunks SET embed_status = 'pending'").rowcount
        conn.execute("UPDATE jobs SET embed_status = 'pending'")
        conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         [("embed_model", s.embed_model), ("embed_dim", str(int(s.embed_dim)))])
        conn.execute("DELETE FROM meta WHERE key = 'embeddings_ok'")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return waiting


def unit(vector: list[float]) -> list[float]:
    """The vector at length one, so that distances compare directions only."""
    length = math.sqrt(sum(x * x for x in vector))
    return [x / length for x in vector] if length else list(vector)


def _embed(client: EmbedClient, rows: list) -> list[list[float] | None]:
    """A vector for each row; None for a text the model refuses. A refused
    batch is asked again one text at a time to find which one it was."""
    try:
        return client.embed([_text(row) for row in rows], kind="document")
    except EmbedRejected as exc:
        if len(rows) == 1:
            log.warning("chunk %s cannot be embedded: %s", rows[0]["id"], exc)
            return [None]
        return [vector for row in rows for vector in _embed(client, [row])]


def _must_take_something(client: EmbedClient) -> None:
    """When every text of a batch was refused, the trouble is more likely the
    model (none loaded, the wrong name) than the texts. One plain word tells
    which: a model that refuses that too is not working, and the texts wait."""
    try:
        client.embed(["hello"], kind="document")
    except EmbedRejected as exc:
        raise EmbedUnavailable(f"the embedding model refuses every text, even one plain word: {exc}") from None


def _text(row) -> str:
    """What is embedded for a chunk: the section it sits in, then its text."""
    heading = (row["heading_path"] or "").strip()
    return f"{heading}\n{row['content']}" if heading else row["content"]


def _meta(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}


def _note(conn, ok: bool) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('embeddings_ok', ?)", ("1" if ok else "0",))
    conn.commit()
