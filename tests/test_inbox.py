"""Taking a hand-off folder from the printer into the library."""
import hashlib
import json

import pytest

from ai_print_knowledge_server import inbox, jobs, layout
from ai_print_knowledge_server.clientmap import ClientMap

A = "20261205T153326Z-9f2c41aa"
B = "20261205T153400Z-00000002"
C = "20261206T010000Z-00000003"


def row(conn, job_id):
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def test_scan_ignores_tmp_and_incomplete(s, make_item):
    make_item(A)
    half = layout.inbox_dir(s) / B
    half.mkdir()
    (half / "payload.pdf").write_bytes(b"x")          # no meta.json yet
    tmp = layout.inbox_dir(s) / f".tmp-{C}"
    tmp.mkdir()
    (tmp / "meta.json").write_text("{}")
    (layout.inbox_dir(s) / "stray-file").write_text("x")
    assert [p.name for p in inbox.scan(s)] == [A]


def test_scan_oldest_first(s, make_item):
    for job_id in (C, A, B):
        make_item(job_id)
    assert [p.name for p in inbox.scan(s)] == [A, B, C]


def test_scan_without_an_inbox_is_empty(s):
    assert inbox.scan(s) == []


def test_intake_moves_and_records(s, conn, make_item, clients):
    payload = b"%PDF-1.4 hello\n"
    item = make_item(A, payload, job_name="Trip plan", user_name="sam", ipp_job_id=7)
    meta = json.loads((item / "meta.json").read_text())

    assert inbox.intake(conn, s, item, clients) == A

    job_dir = layout.job_dir(s, A)
    assert not item.exists()
    assert (job_dir / "original.pdf").read_bytes() == payload
    assert not (job_dir / "payload.pdf").exists()
    r = row(conn, A)
    assert r["status"] == "received" and r["attempts"] == 0
    assert r["job_name"] == "Trip plan" and r["user_name"] == "sam"
    assert r["ipp_job_id"] == 7 and r["ipp_job_uuid"] == meta["ipp_job_uuid"]
    assert r["received_at"] == meta["received_at"]
    assert r["source_format"] == "application/pdf"
    assert r["size_bytes"] == len(payload)
    assert r["source_sha256"] == hashlib.sha256(payload).hexdigest()
    assert r["dir"] == f"jobs/2026/12/{A}"
    assert r["duplicate_of"] is None
    manifest = jobs.read_manifest(job_dir)
    assert manifest["id"] == A and manifest["original"] == "original.pdf"
    assert manifest["job_name"] == "Trip plan" and manifest["source_sha256"] == r["source_sha256"]
    events = [e["stage"] for e in conn.execute("SELECT stage FROM events WHERE job_id = ?", (A,))]
    assert events == ["intake"]


def test_intake_marks_duplicate(s, conn, make_item, clients):
    first = inbox.intake(conn, s, make_item(A, b"%PDF same bytes"), clients)
    second = inbox.intake(conn, s, make_item(B, b"%PDF same bytes"), clients)
    third = inbox.intake(conn, s, make_item(C, b"%PDF same bytes"), clients)
    assert row(conn, first)["duplicate_of"] is None
    assert row(conn, second)["duplicate_of"] == first
    assert row(conn, third)["duplicate_of"] == first       # always the first copy
    assert jobs.read_manifest(layout.job_dir(s, second))["duplicate_of"] == first


def test_a_reprint_of_a_failed_print_is_not_a_duplicate(s, conn, make_item, clients):
    first = inbox.intake(conn, s, make_item(A, b"%PDF same bytes"), clients)
    conn.execute("UPDATE jobs SET status = 'failed' WHERE id = ?", (first,))
    conn.commit()
    second = inbox.intake(conn, s, make_item(B, b"%PDF same bytes"), clients)
    assert row(conn, second)["duplicate_of"] is None


def test_intake_records_the_client(s, conn, make_item, tmp_path):
    spool = "/Users/owner/AIPrintKnowledge/spool/4-untitled.pdf"
    log = tmp_path / "ipp.log"
    log.write_text('192.168.1.50 Print-Job document-format="application/pdf"\n'
                   f'Created job file "{spool}", format "application/pdf".\n')
    cm = ClientMap(log, tmp_path / "state.json")
    inbox.intake(conn, s, make_item(A, spool_path=spool), cm)
    r = row(conn, A)
    assert (r["client_host"], r["client_ip"]) == ("", "192.168.1.50")
    assert jobs.read_manifest(layout.job_dir(s, A))["client_ip"] == "192.168.1.50"


def test_intake_unknown_client_is_empty(s, conn, make_item, clients):
    inbox.intake(conn, s, make_item(A), clients)
    assert (row(conn, A)["client_host"], row(conn, A)["client_ip"]) == ("", "")


def test_intake_resumes_after_a_crash_before_the_move(s, conn, make_item, clients, monkeypatch):
    item = make_item(A)
    real_rename = inbox.os.rename

    def fail_dir_move(src, dst, *a, **k):
        if str(dst).endswith(A):
            raise OSError("power cut")
        return real_rename(src, dst, *a, **k)

    monkeypatch.setattr(inbox.os, "rename", fail_dir_move)
    with pytest.raises(OSError):
        inbox.intake(conn, s, item, clients)
    monkeypatch.undo()

    assert [p.name for p in inbox.scan(s)] == [A]          # still waiting
    assert inbox.intake(conn, s, item, clients) == A
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    assert (layout.job_dir(s, A) / "original.pdf").exists()
    assert not item.exists()


def test_intake_keeps_hostile_names_as_text(s, conn, make_item, clients):
    nasty = "../../etc/passwd\x00 ‮" + "x" * 5000
    inbox.intake(conn, s, make_item(A, job_name=nasty, user_name="a/b"), clients)
    assert row(conn, A)["job_name"] == nasty
    assert sorted(p.name for p in layout.job_dir(s, A).iterdir()) == ["job.json", "meta.json", "original.pdf"]


@pytest.mark.parametrize("breakage", ["id_mismatch", "bad_json", "no_payload", "payload_escape", "not_an_id"])
def test_intake_rejects_a_broken_item(s, conn, make_item, clients, breakage):
    item = make_item(A)
    meta_path = item / "meta.json"
    meta = json.loads(meta_path.read_text())
    if breakage == "id_mismatch":
        meta["id"] = B
        meta_path.write_text(json.dumps(meta))
    elif breakage == "bad_json":
        meta_path.write_text("{oops")
    elif breakage == "no_payload":
        (item / "payload.pdf").unlink()
    elif breakage == "payload_escape":
        meta["payload"] = "../../../etc/hosts"
        meta_path.write_text(json.dumps(meta))
    elif breakage == "not_an_id":
        renamed = item.with_name("holiday-photos")
        item.rename(renamed)
        item = renamed

    with pytest.raises(inbox.IntakeError):
        inbox.intake(conn, s, item, clients)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0

    moved = inbox.quarantine(s, item, "broken hand-off")
    assert not item.exists()
    assert moved.parent == layout.failed_dir(s)
    assert "broken hand-off" in (moved / "error.txt").read_text()
    assert inbox.scan(s) == []


def test_a_name_that_is_not_valid_utf8_does_not_lose_the_print(s, conn, make_item, clients):
    # Older Windows programs send the job name in Latin-1; the hook passes the bytes on as they came.
    item = make_item(A, job_name="NAME-HERE")
    meta_path = item / "meta.json"
    meta_path.write_bytes(meta_path.read_bytes().replace(b"NAME-HERE", b"Caf\xe9 menu \xff"))
    assert inbox.intake(conn, s, item, clients) == A
    assert row(conn, A)["job_name"] == "Caf� menu �"
    assert (layout.job_dir(s, A) / "original.pdf").exists()
