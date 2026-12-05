"""The worker loop: take in what the printer left, process one job at a time,
and describe pictures whenever no job is waiting."""
from __future__ import annotations

import logging
import os
import socket
import sqlite3
import threading
import time

from . import captions, db, embeddings, inbox, jobs, layout, pipeline
from .clientmap import ClientMap
from .config import Settings
from .embed import EmbedClient
from .vlm import VisionClient

log = logging.getLogger(__name__)

POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 30.0
RETRY_DELAY_SECONDS = 60.0
EMBED_RETRY_SECONDS = 60.0  # after the embedding model did not answer
ALIVE_SECONDS = 10.0        # how often the worker notes that it is running (shown on the status page)


def run(s: Settings, *, once: bool = False, vision: VisionClient | None = None,
        embedder: EmbedClient | None = None) -> None:
    """Poll forever; with `once`, stop when the inbox and the queue are empty
    and nothing is due to be embedded or described.

    A waiting job always goes first, then a batch of text to embed, then one
    picture to describe. In `once` mode whatever fails is left for the next
    run rather than retried straight away.
    """
    client = vision or VisionClient(s)
    embed_client = embedder or EmbedClient(s)
    embed_after = 0.0       # no embedding before this time (the model did not answer)
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    conn = db.connect(s.db_path)
    db.migrate(conn, embed_dim=s.embed_dim)
    clients = ClientMap(layout.logs_dir(s) / "ippeveprinter.log", layout.logs_dir(s) / "clientmap.json")
    waiting: dict[str, float] = {}      # job id → earliest time for its next try
    seen_at = 0.0
    try:
        while True:
            if time.monotonic() - seen_at >= ALIVE_SECONDS or not seen_at:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_seen_at', ?)", (jobs.now_iso(),))
                conn.commit()
                seen_at = time.monotonic()
            intake_all(conn, s, clients)
            jobs.fail_exhausted(conn, s)
            now = time.monotonic()
            exclude = [job_id for job_id, until in waiting.items() if once or until > now]
            job_id = jobs.claim(conn, worker_id, jobs.WORKABLE, exclude=exclude)
            if job_id:
                if process(conn, s, job_id, worker_id, vision=client):
                    waiting.pop(job_id, None)
                else:
                    waiting[job_id] = now + RETRY_DELAY_SECONDS
                continue
            if time.monotonic() >= embed_after:
                if embed_some(conn, s, embed_client):
                    continue
                if embeddings.pending(conn):
                    embed_after = float("inf") if once else time.monotonic() + EMBED_RETRY_SECONDS
            if describe_one(conn, s, client):
                continue        # look for a new print before the next picture
            if once:
                return
            time.sleep(POLL_SECONDS)
    finally:
        conn.close()
        if vision is None:
            client.close()
        if embedder is None:
            embed_client.close()


def embed_some(conn: sqlite3.Connection, s: Settings, client: EmbedClient) -> bool:
    """Embed one batch of waiting chunks. False when nothing was embedded."""
    try:
        return embeddings.run_once(conn, s, client) > 0
    except embeddings.DimensionMismatch as exc:
        log.error("search by meaning is off: %s", exc)
    except Exception:
        log.exception("the embedding queue failed")
        conn.rollback()
    return False


def describe_one(conn: sqlite3.Connection, s: Settings, client: VisionClient) -> bool:
    """Describe one waiting picture. False when none is due, or when the queue itself is in trouble."""
    try:
        return bool(captions.run_once(conn, s, client))
    except Exception:
        log.exception("the caption queue failed")
        conn.rollback()
        return False


def intake_all(conn: sqlite3.Connection, s: Settings, clients: ClientMap) -> int:
    """Take in every complete hand-off folder, oldest first. Broken ones are set aside."""
    taken = 0
    for item in inbox.scan(s):
        try:
            job_id = inbox.intake(conn, s, item, clients)
            log.info("took in %s", job_id)
            taken += 1
        except inbox.IntakeError as exc:
            log.warning("setting aside %s: %s", item.name, exc)
            inbox.quarantine(s, item, str(exc))
        except OSError as exc:
            log.error("could not take in %s (will try again): %s", item.name, exc)
    return taken


def process(conn: sqlite3.Connection, s: Settings, job_id: str, worker_id: str,
            vision: VisionClient | None = None) -> bool:
    """Process one claimed job, keeping its lock fresh. Returns False if it failed."""
    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat, args=(s, job_id, worker_id, stop), daemon=True)
    beat.start()
    try:
        pipeline.process_job(conn, s, job_id, vision=vision)
        return True
    except Exception as exc:
        log.exception("job %s failed", job_id)
        conn.rollback()
        jobs.record_failure(conn, s, job_id, f"{type(exc).__name__}: {exc}"[:1000])
        return False
    finally:
        stop.set()
        beat.join(timeout=5)


def _heartbeat(s: Settings, job_id: str, worker_id: str, stop: threading.Event) -> None:
    conn = None
    try:
        while not stop.wait(HEARTBEAT_SECONDS):
            conn = conn or db.connect(s.db_path)
            jobs.heartbeat(conn, job_id, worker_id)
    except sqlite3.Error as exc:
        log.warning("heartbeat for %s stopped: %s", job_id, exc)
    finally:
        if conn is not None:
            conn.close()
