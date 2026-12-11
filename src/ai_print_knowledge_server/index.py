"""Chunk storage and search."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Literal

import sqlite_vec

from . import layout, localtime
from .chunk import Chunk
from .config import RemoteInferenceBlocked, Settings
from .embed import EmbedClient, EmbedUnavailable
from .embeddings import unit

KEYWORD_POOL = 50           # how many of the best by words go into the merge
VECTOR_POOL = 50            # and how many of the nearest by meaning
RRF_K = 60                  # reciprocal rank fusion: a result's score is the sum of 1 / (RRF_K + its rank) over the lists
_SNIPPET_CHARS = 240
CAPTION_SEQ = 100_000       # chunks numbered from here hold picture descriptions and belong to the caption queue
_MAX_QUERY_WORDS = 32
_FILLER = frozenset("""
a about all an and any are as at be been by can could did do does for from had has have how i in is it its
me my of on or our please show tell that the their there these this those to was were what when where which
who whom why will with would you your find give list
""".split())


@dataclass
class Hit:
    chunk_id: int
    job_id: str
    job_name: str
    title: str
    printed_at: str
    user: str
    page: int
    kind: str
    heading: str
    snippet: str
    score: float
    assets: list[dict] = field(default_factory=list)


@dataclass
class SearchResult:
    mode: Literal["hybrid", "keyword"]
    hits: list[Hit]


def write_chunks(conn: sqlite3.Connection, job_id: str, chunks: list[Chunk]) -> None:
    """Replace the chunks made from the job's own text. Caption chunks belong to the caption queue."""
    conn.execute("DELETE FROM chunks WHERE job_id = ? AND seq < ?", (job_id, CAPTION_SEQ))
    for c in chunks:
        asset = layout.asset_id(job_id, c.asset_kind, c.asset_seq) if c.asset_kind and c.asset_seq is not None else None
        cur = conn.execute(
            "INSERT INTO chunks(job_id, seq, kind, page_start, page_end, heading_path, content, asset_id, embed_status)"
            " VALUES (?,?,?,?,?,?,?,?, 'pending')",
            (job_id, c.seq, c.kind, c.page_start, c.page_end, c.heading_path, c.content, asset),
        )
        for kind, seq in c.linked:
            conn.execute("INSERT OR IGNORE INTO chunk_assets(chunk_id, asset_id) VALUES (?, ?)",
                         (cur.lastrowid, layout.asset_id(job_id, kind, seq)))
    conn.execute("UPDATE jobs SET embed_status = 'pending' WHERE id = ?", (job_id,))
    conn.commit()


def replace_chunks(conn: sqlite3.Connection, job_id: str, chunks: list[Chunk]) -> None:
    """Like `write_chunks`, but a chunk that comes out the same keeps its row and
    its vector, so a small edit is not paid for by embedding the whole print
    again. Does not commit: it runs inside the caller's change."""
    def key(seq, kind, page_start, page_end, heading, content, asset):
        return (seq, kind, page_start, page_end, heading or "", content, asset)

    stored = {key(r["seq"], r["kind"], r["page_start"], r["page_end"], r["heading_path"], r["content"],
                  r["asset_id"]): r["id"]
              for r in conn.execute("SELECT * FROM chunks WHERE job_id = ? AND seq < ?", (job_id, CAPTION_SEQ))}
    kept: set[int] = set()
    added = False
    for c in chunks:
        asset = layout.asset_id(job_id, c.asset_kind, c.asset_seq) if c.asset_kind and c.asset_seq is not None else None
        found = stored.get(key(c.seq, c.kind, c.page_start, c.page_end, c.heading_path, c.content, asset))
        if found is not None and found not in kept:
            kept.add(found)
            chunk_id = found
            conn.execute("DELETE FROM chunk_assets WHERE chunk_id = ?", (chunk_id,))
        else:
            chunk_id = conn.execute(
                "INSERT INTO chunks(job_id, seq, kind, page_start, page_end, heading_path, content, asset_id,"
                " embed_status) VALUES (?,?,?,?,?,?,?,?, 'pending')",
                (job_id, c.seq, c.kind, c.page_start, c.page_end, c.heading_path, c.content, asset)).lastrowid
            kept.add(chunk_id)
            added = True
        for kind, seq in c.linked:
            conn.execute("INSERT OR IGNORE INTO chunk_assets(chunk_id, asset_id) VALUES (?, ?)",
                         (chunk_id, layout.asset_id(job_id, kind, seq)))
    for chunk_id in set(stored.values()) - kept:
        conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
    if added:
        conn.execute("UPDATE jobs SET embed_status = 'pending' WHERE id = ?", (job_id,))


def fts_query(text: str) -> str:
    """User text → an FTS5 query that cannot raise: each word quoted, any word may match.

    Filler words are dropped (unless the query is nothing else) so that a
    question in plain language does not match every document containing "the".
    """
    words = re.findall(r"\w+", text or "", re.UNICODE)
    useful = [w for w in words if w.lower() not in _FILLER] or words
    return " OR ".join(f'"{w}"' for w in useful[:_MAX_QUERY_WORDS])


def search(conn: sqlite3.Connection, s: Settings | None, query: str, *, limit: int = 8,
           kinds: list[str] | None = None, date_from: str | None = None, date_to: str | None = None,
           user: str | None = None, job_ids: list[str] | None = None, include_duplicates: bool = False,
           query_vec: list[float] | None = None, tags: list[str] | None = None) -> SearchResult:
    """Find chunks by their words (BM25). With `query_vec`, also by meaning:
    the best by words and the nearest by meaning are merged by reciprocal rank
    fusion, so a chunk found both ways comes before one found only one way."""
    mode = "keyword" if query_vec is None else "hybrid"
    where, args = _filters(kinds, date_from, date_to, user, job_ids, include_duplicates, tags)
    match = fts_query(query)
    if where is None or not (match or query_vec is not None):
        return SearchResult(mode, [])
    limit = max(1, min(int(limit), KEYWORD_POOL))
    by_words = _by_words(conn, match, where, args, limit if query_vec is None else KEYWORD_POOL) if match else []
    rows = {r["chunk_id"]: r for r in by_words}
    if query_vec is None:
        scores = {r["chunk_id"]: -float(r["rank"]) for r in by_words}
    else:
        by_meaning = _by_meaning(conn, query_vec, where, args, VECTOR_POOL)
        scores = {}
        for ranked in ([r["chunk_id"] for r in by_words], by_meaning):
            for rank, chunk_id in enumerate(ranked, start=1):
                scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
        rows.update(_rows(conn, [c for c in by_meaning if c not in rows]))
    best = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:limit]
    hits = [
        Hit(r["chunk_id"], r["job_id"], r["job_name"] or "", r["title"] or "", r["received_at"] or "",
            r["user_name"] or "", r["page_start"] or 1, r["kind"], r["heading_path"] or "",
            r["snippet"] or "", scores[r["chunk_id"]])
        for r in (rows[chunk_id] for chunk_id in best)
    ]
    _attach_assets(conn, s, hits, {r["chunk_id"]: r["asset_id"] for r in (rows[c] for c in best)})
    return SearchResult(mode, hits)


def search_text(conn: sqlite3.Connection, s: Settings, client: EmbedClient | None, query: str,
                **filters) -> SearchResult:
    """Search the way the portal and the tools do: by words and by meaning when
    the embedding model can be asked, by words alone (`mode == "keyword"`) when it cannot."""
    return search(conn, s, query, query_vec=_query_vector(conn, s, client, query), **filters)


_COLUMNS = """c.id AS chunk_id, c.job_id, j.job_name, coalesce(j.title_edited, j.title) AS title, j.received_at,
               coalesce(j.user_edited, j.user_name) AS user_name,
               c.page_start, c.kind, c.heading_path, c.asset_id"""


def _by_words(conn, match: str, where: str, args: list, pool: int) -> list:
    return conn.execute(
        f"""
        SELECT {_COLUMNS},
               snippet(chunks_fts, 0, '', '', ' … ', 40) AS snippet,
               bm25(chunks_fts, 1.0, 2.0, 1.5) AS rank
        FROM chunks_fts
        JOIN chunks c ON c.id = chunks_fts.rowid
        JOIN jobs j ON j.id = c.job_id
        WHERE chunks_fts MATCH ? {where}
        ORDER BY rank, c.id LIMIT ?
        """,
        (match, *args, pool),
    ).fetchall()


def _by_meaning(conn, query_vec: list[float], where: str, args: list, pool: int) -> list[int]:
    """Ids of the chunks nearest to the query, nearest first. Every vector that
    passes the filters is compared, so a narrow filter still gets its nearest."""
    return [r[0] for r in conn.execute(
        f"""
        SELECT c.id FROM chunks_vec v
        JOIN chunks c ON c.id = v.chunk_id
        JOIN jobs j ON j.id = c.job_id
        WHERE 1 = 1 {where}
        ORDER BY vec_distance_cosine(v.embedding, ?), c.id LIMIT ?
        """,
        (*args, sqlite_vec.serialize_float32(unit(query_vec)), pool),
    )]


def _rows(conn, chunk_ids: list[int]) -> dict:
    """Hit rows for chunks found by meaning only; the snippet is how the chunk starts."""
    if not chunk_ids:
        return {}
    found = conn.execute(
        f"""
        SELECT {_COLUMNS},
               substr(c.content, 1, {_SNIPPET_CHARS}) || CASE WHEN length(c.content) > {_SNIPPET_CHARS} THEN ' …' ELSE '' END
                 AS snippet
        FROM chunks c JOIN jobs j ON j.id = c.job_id
        WHERE c.id IN ({','.join('?' * len(chunk_ids))})
        """,
        chunk_ids,
    ).fetchall()
    return {r["chunk_id"]: r for r in found}


def _query_vector(conn, s: Settings, client: EmbedClient | None, query: str) -> list[float] | None:
    """The query as a vector, or None when search has to do without: no model,
    nothing embedded yet, vectors from another model, or the model is away."""
    if client is None or not fts_query(query):
        return None
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta WHERE key LIKE 'embed_%'")}
    if meta.get("embed_model") != s.embed_model:
        return None
    if conn.execute("SELECT 1 FROM chunks_vec LIMIT 1").fetchone() is None:
        return None
    try:
        (vector,) = client.embed([query], kind="query")
    except (EmbedUnavailable, RemoteInferenceBlocked):
        return None
    return vector if len(vector) == int(meta.get("embed_dim") or 0) else None


def _filters(kinds, date_from, date_to, user, job_ids, include_duplicates, tags=None) -> tuple[str | None, list]:
    """SQL conditions on chunks `c` and jobs `j`. Returns (None, []) when nothing can match."""
    parts: list[str] = []
    args: list = []
    if kinds is not None:
        if not kinds:
            return None, []
        parts.append(f"c.kind IN ({','.join('?' * len(kinds))})")
        args += list(kinds)
    if job_ids is not None:
        if not job_ids:
            return None, []
        parts.append(f"c.job_id IN ({','.join('?' * len(job_ids))})")
        args += list(job_ids)
    if date_from:
        parts.append("j.received_at >= ?")
        args.append(localtime.day_start(date_from))
    if date_to:
        parts.append("j.received_at < ?")
        args.append(localtime.day_start(date_to, after=1))
    if user:
        parts.append("lower(?) IN (lower(j.user_name), lower(coalesce(j.user_edited, '')))")
        args.append(user)
    if tags:
        wanted = sorted({str(t).strip().lower() for t in tags})
        parts.append(f"j.id IN (SELECT job_id FROM job_tags WHERE tag IN ({','.join('?' * len(wanted))})"
                     " GROUP BY job_id HAVING count(DISTINCT tag) = ?)")
        args += [*wanted, len(wanted)]
    if not include_duplicates:
        # A reprint is hidden only while the print it copies still exists and was
        # read: a reprint of a print that failed is the only copy there is to find.
        parts.append("(j.duplicate_of IS NULL OR NOT EXISTS (SELECT 1 FROM jobs o WHERE o.id = j.duplicate_of"
                     " AND o.status IN ('ready', 'ready_degraded')))")
    return "".join(f" AND {p}" for p in parts), args


def _attach_assets(conn: sqlite3.Connection, s: Settings | None, hits: list[Hit], own: dict[int, str | None]) -> None:
    """Give every hit the pictures and tables that belong to its chunk."""
    if not hits:
        return
    ids = [h.chunk_id for h in hits]
    wanted: dict[int, list[str]] = {h.chunk_id: ([own[h.chunk_id]] if own.get(h.chunk_id) else []) for h in hits}
    for r in conn.execute(
            f"SELECT chunk_id, asset_id FROM chunk_assets WHERE chunk_id IN ({','.join('?' * len(ids))})", ids):
        if r["asset_id"] not in wanted[r["chunk_id"]]:
            wanted[r["chunk_id"]].append(r["asset_id"])
    all_ids = sorted({a for v in wanted.values() for a in v})
    if not all_ids:
        return
    base = s.portal_base_url if s else ""
    known = {
        r["id"]: {"asset_id": r["id"], "kind": r["kind"], "page": r["page_no"], "caption": r["caption"] or "",
                  "url": f"{base}/files/assets/{r['id']}"}
        for r in conn.execute(
            f"SELECT id, kind, page_no, caption FROM assets WHERE id IN ({','.join('?' * len(all_ids))})", all_ids)
    }
    for h in hits:
        h.assets = [known[a] for a in wanted[h.chunk_id] if a in known]
