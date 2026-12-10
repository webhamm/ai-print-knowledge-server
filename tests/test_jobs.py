"""Job locking, retries, events and the per-job manifest."""
from datetime import datetime, timedelta, timezone

import pytest

from ai_print_knowledge_server import db, inbox, jobs, layout

A = "20261205T153326Z-9f2c41aa"
B = "20261205T153400Z-00000002"
WORKABLE = ("received", "normalizing", "parsing", "indexing")


def add_job(conn, job_id, status="received"):
    conn.execute("INSERT INTO jobs(id, status, received_at) VALUES (?,?,?)", (job_id, status, "2026-12-05T15:33:26Z"))
    conn.commit()


def row(conn, job_id):
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def age_lock(conn, job_id, minutes):
    then = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    conn.execute("UPDATE jobs SET locked_at = ? WHERE id = ?", (then.strftime("%Y-%m-%dT%H:%M:%SZ"), job_id))
    conn.commit()


def test_claim_is_exclusive(s, conn):
    add_job(conn, A)
    other = db.connect(s.db_path)
    try:
        got = [jobs.claim(conn, "w1", WORKABLE), jobs.claim(other, "w2", WORKABLE)]
    finally:
        other.close()
    assert got == [A, None]
    assert row(conn, A)["locked_by"] == "w1"


def test_claim_oldest_first_and_only_listed_statuses(conn):
    add_job(conn, B)
    add_job(conn, A)
    add_job(conn, "20261205T150000Z-00000000", status="ready")
    assert jobs.claim(conn, "w1", WORKABLE) == A
    assert jobs.claim(conn, "w1", WORKABLE) == B
    assert jobs.claim(conn, "w1", WORKABLE) is None


def test_claim_increments_attempts(conn):
    add_job(conn, A)
    jobs.claim(conn, "w1", WORKABLE)
    assert row(conn, A)["attempts"] == 1


def test_stale_lock_reclaimed(conn):
    add_job(conn, A)
    assert jobs.claim(conn, "w1", WORKABLE) == A
    age_lock(conn, A, 14)
    assert jobs.claim(conn, "w2", WORKABLE) is None
    age_lock(conn, A, 16)
    assert jobs.claim(conn, "w2", WORKABLE) == A
    assert row(conn, A)["locked_by"] == "w2" and row(conn, A)["attempts"] == 2


def test_heartbeat_keeps_the_lock(conn):
    add_job(conn, A)
    jobs.claim(conn, "w1", WORKABLE)
    age_lock(conn, A, 16)
    jobs.heartbeat(conn, A, "w1")
    assert jobs.claim(conn, "w2", WORKABLE) is None


def test_heartbeat_from_another_worker_does_nothing(conn):
    add_job(conn, A)
    jobs.claim(conn, "w1", WORKABLE)
    age_lock(conn, A, 16)
    jobs.heartbeat(conn, A, "someone-else")
    assert jobs.claim(conn, "w2", WORKABLE) == A


def test_release_sets_status_and_unlocks(conn):
    add_job(conn, A)
    jobs.claim(conn, "w1", WORKABLE)
    jobs.release(conn, A, "ready")
    r = row(conn, A)
    assert (r["status"], r["locked_by"], r["locked_at"], r["error"]) == ("ready", None, None, None)
    assert jobs.claim(conn, "w1", WORKABLE) is None


def test_release_rejects_unknown_status(conn):
    add_job(conn, A)
    with pytest.raises(ValueError):
        jobs.release(conn, A, "finished")


def test_failure_before_the_limit_requeues(s, conn):
    add_job(conn, A)
    jobs.claim(conn, "w1", WORKABLE)
    assert jobs.record_failure(conn, s, A, "parse blew up") is False
    r = row(conn, A)
    assert (r["status"], r["locked_by"], r["error"]) == ("received", None, "parse blew up")
    assert jobs.claim(conn, "w1", WORKABLE) == A


def test_three_failures_fail_permanently(s, conn, make_item, clients):
    job_id = inbox.intake(conn, s, make_item(A), clients)
    results = []
    for _ in range(jobs.MAX_ATTEMPTS):
        assert jobs.claim(conn, "w1", WORKABLE) == job_id
        results.append(jobs.record_failure(conn, s, job_id, "cannot read page 3"))
    assert results == [False, False, True]
    r = row(conn, job_id)
    assert (r["status"], r["locked_by"], r["error"]) == ("failed", None, "cannot read page 3")
    assert "cannot read page 3" in (layout.failed_dir(s) / job_id / "error.txt").read_text()
    # The original is still where the portal serves it from.
    assert (layout.job_dir(s, job_id) / "original.pdf").read_bytes().startswith(b"%PDF")
    assert jobs.claim(conn, "w1", WORKABLE) is None


def test_crashed_three_times_is_failed_not_retried(s, conn):
    # A job whose worker died mid-stage three times never reports a failure itself.
    add_job(conn, A, status="parsing")
    conn.execute("UPDATE jobs SET attempts = 3, locked_by = 'dead' WHERE id = ?", (A,))
    age_lock(conn, A, 20)
    assert jobs.claim(conn, "w2", WORKABLE) is None
    assert jobs.fail_exhausted(conn, s) == [A]
    assert row(conn, A)["status"] == "failed"
    assert (layout.failed_dir(s) / A / "error.txt").exists()


def test_retry_makes_a_failed_job_workable_again(s, conn):
    add_job(conn, A)
    for _ in range(jobs.MAX_ATTEMPTS):
        jobs.claim(conn, "w1", WORKABLE)
        jobs.record_failure(conn, s, A, "boom")
    jobs.retry(conn, s, A)
    r = row(conn, A)
    assert (r["status"], r["attempts"], r["error"]) == ("received", 0, None)
    assert not (layout.failed_dir(s) / A).exists()
    assert jobs.claim(conn, "w1", WORKABLE) == A


def test_add_event(conn):
    add_job(conn, A)
    jobs.add_event(conn, A, "parse", "warning", "fell back to plain text")
    e = conn.execute("SELECT * FROM events WHERE job_id = ?", (A,)).fetchone()
    assert (e["stage"], e["level"], e["message"]) == ("parse", "warning", "fell back to plain text")
    assert e["at"].endswith("Z")


def test_manifest_roundtrip_leaves_no_temp_files(tmp_path):
    jobs.write_manifest(tmp_path, {"id": A, "stages": {"parse": "done"}})
    jobs.write_manifest(tmp_path, {"id": A, "stages": {"parse": "done", "render": "done"}})
    assert jobs.read_manifest(tmp_path)["stages"] == {"parse": "done", "render": "done"}
    assert [p.name for p in tmp_path.iterdir()] == ["job.json"]


def _manifest_writers():
    import json

    from ai_print_knowledge_server import captions, pipeline

    return {
        "jobs": jobs.write_manifest,
        "pipeline": lambda folder, data: pipeline._write_atomic(folder / "job.json", json.dumps(data)),
        "captions": lambda folder, data: captions._write_atomic(folder / "job.json", json.dumps(data)),
    }


@pytest.mark.parametrize("writer", ["jobs", "pipeline", "captions"])
def test_two_containers_writing_one_file_do_not_trip_over_each_other(tmp_path, monkeypatch, writer):
    # The worker and the portal each run as process 1 of their own container and
    # write into the same job folder, so a process number does not tell them apart.
    import os

    write = _manifest_writers()[writer]
    monkeypatch.setattr(os, "getpid", lambda: 1)
    real, seen = os.replace, []

    def the_other_one_gets_in_first(src, dst):
        if not seen:
            seen.append(src)
            write(tmp_path, {"writer": "portal"})
        real(src, dst)

    monkeypatch.setattr(os, "replace", the_other_one_gets_in_first)
    write(tmp_path, {"writer": "worker"})
    assert jobs.read_manifest(tmp_path) == {"writer": "worker"}
    assert [p.name for p in tmp_path.iterdir()] == ["job.json"]
