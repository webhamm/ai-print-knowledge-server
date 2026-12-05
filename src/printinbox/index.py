"""Chunk storage and search."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Literal

from . import layout
from .chunk import Chunk
from .config import Settings

KEYWORD_POOL = 50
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
    conn.commit()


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
           query_vec: list[float] | None = None) -> SearchResult:
    """Find chunks. Keyword search (BM25) when `query_vec` is None."""
    where, args = _filters(kinds, date_from, date_to, user, job_ids, include_duplicates)
    match = fts_query(query)
    if not match or where is None:
        return SearchResult("keyword", [])
    rows = conn.execute(
        f"""
        SELECT c.id AS chunk_id, c.job_id, j.job_name, j.title, j.received_at, j.user_name,
               c.page_start, c.kind, c.heading_path, c.asset_id,
               snippet(chunks_fts, 0, '', '', ' … ', 40) AS snippet,
               bm25(chunks_fts, 1.0, 2.0, 1.5) AS rank
        FROM chunks_fts
        JOIN chunks c ON c.id = chunks_fts.rowid
        JOIN jobs j ON j.id = c.job_id
        WHERE chunks_fts MATCH ? {where}
        ORDER BY rank LIMIT ?
        """,
        (match, *args, max(1, min(int(limit), KEYWORD_POOL))),
    ).fetchall()
    hits = [
        Hit(r["chunk_id"], r["job_id"], r["job_name"] or "", r["title"] or "", r["received_at"] or "",
            r["user_name"] or "", r["page_start"] or 1, r["kind"], r["heading_path"] or "",
            r["snippet"] or "", -float(r["rank"]))
        for r in rows
    ]
    _attach_assets(conn, s, hits, {r["chunk_id"]: r["asset_id"] for r in rows})
    return SearchResult("keyword", hits)


def _filters(kinds, date_from, date_to, user, job_ids, include_duplicates) -> tuple[str | None, list]:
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
        parts.append("substr(j.received_at, 1, 10) >= ?")
        args.append(str(date_from)[:10])
    if date_to:
        parts.append("substr(j.received_at, 1, 10) <= ?")
        args.append(str(date_to)[:10])
    if user:
        parts.append("lower(j.user_name) = lower(?)")
        args.append(user)
    if not include_duplicates:
        # A reprint is hidden only while the print it copies still exists.
        parts.append("(j.duplicate_of IS NULL OR NOT EXISTS (SELECT 1 FROM jobs o WHERE o.id = j.duplicate_of))")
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
