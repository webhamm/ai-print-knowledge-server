"""The worker loop: take in what the printer left, process one job at a time,
and describe pictures whenever no job is waiting."""
from __future__ import annotations

import logging
import os
import socket
import sqlite3
import threading
import time

from . import captions, db, drafts, embeddings, inbox, jobs, layout, ops, pipeline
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
BACKUP_CHECK_SECONDS = 60.0     # how often to look whether the day's backup is due
BACKUP_RETRY_SECONDS = 3600.0   # after a backup that failed


def run(s: Settings, *, once: bool = False, vision: VisionClient | None = None,
        embedder: EmbedClient | None = None) -> None:
    """Poll forever; with `once`, stop when the inbox and the queue are empty
    and nothing is due to be embedded or described.

    A waiting job always goes first, then a batch of text to embed, then one
    picture to describe, then one rewrite the owner asked for. In `once` mode
    whatever fails is left for the next run rather than retried straight away.

    While less than 2 GB is free on the library's disk, prints are still taken
    in (so they show on the portal) but nothing is read, embedded or described.
    Once a day, at 03:30 local time or as soon after as the worker runs, the
    index is copied to backups/ (not in `once` mode).
    """
    client = vision or VisionClient(s)
    embed_client = embedder or EmbedClient(s)
    embed_after = 0.0       # no embedding before this time (the model did not answer)
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    conn = db.connect(s.db_path)
    db.migrate(conn, embed_dim=s.embed_dim)
    clients = ClientMap(layout.logs_dir(s) / "ippeveprinter.log", layout.logs_dir(s) / "clientmap.json")
    waiting: dict[str, float] = {}      # job id → earliest time for its next try
    backup_check = 0.0                  # no look at the backup before this time
    was_low = False
    stop = threading.Event()
    alive = None
    try:
        _stamp(conn)
        drafts.recover(conn, s)          # a rewrite a stopped worker left half done
        if not once:
            # Its own thread: reading a long document must not make the worker look stopped.
            alive = threading.Thread(target=_alive, args=(s, stop), daemon=True)
            alive.start()
        while True:
            low = ops.disk_low(s)
            if low != was_low:
                if low:
                    log.warning("less than 2 GB of free space: prints are taken in but wait to be read")
                else:
                    log.info("there is free space again: reading carries on")
                was_low = low
            intake_all(conn, s, clients)
            jobs.fail_exhausted(conn, s)
            if low:
                if once:
                    return
                time.sleep(POLL_SECONDS)
                continue
            if not once and time.monotonic() >= backup_check:
                backup_check = time.monotonic() + BACKUP_CHECK_SECONDS
                try:
                    made = ops.backup_if_due(s)
                    drafts.prune(conn, s)
                    if made:
                        log.info("backed up the index to %s", made)
                except Exception:
                    log.exception("the backup of the index failed; trying again in an hour")
                    backup_check = time.monotonic() + BACKUP_RETRY_SECONDS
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
            if drafts.run_one(conn, s, client):
                continue        # a rewrite the owner asked for
            if once:
                return
            time.sleep(POLL_SECONDS)
    finally:
        stop.set()
        if alive is not None:
            alive.join(timeout=5)
        conn.close()
        if vision is None:
            client.close()
        if embedder is None:
            embed_client.close()


def _stamp(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_seen_at', ?)", (jobs.now_iso(),))
    conn.commit()


def _alive(s: Settings, stop: threading.Event) -> None:
    """Note every ALIVE_SECONDS that the worker is running, until `stop` is set."""
    conn = None
    try:
        while not stop.wait(ALIVE_SECONDS):
            try:
                conn = conn or db.connect(s.db_path)
                _stamp(conn)
            except sqlite3.Error as exc:
                log.warning("could not note that the worker is running: %s", exc)
    finally:
        if conn is not None:
            conn.close()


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
