"""Pairing each spool file with the client that sent it, from the printer's log.

The two fixture logs were recorded from /usr/bin/ippeveprinter -v on the
development Mac (paths, host name and LAN address replaced)."""
from pathlib import Path

from ai_print_knowledge_server.clientmap import ClientMap, parse_log, split_client

LOGS = Path(__file__).parent / "fixtures" / "logs"
SPOOL = "/Users/owner/AIPrintKnowledge/spool/"


def op(client, name="Print-Job"):
    return f'{client} {name} document-format="application/pdf"\n'


def created(path):
    return f'Created job file "{path}", format "application/pdf".\n'


def ok(client, name="Print-Job"):
    return f"{client} {name} successful-ok\n"


def test_parse_real_log():
    with open(LOGS / "ippeveprinter-sample.log") as fh:
        assert parse_log(fh) == {
            SPOOL + "1-untitled.pdf": "localhost",
            SPOOL + "2-untitled.jpg": "localhost",
            SPOOL + "3-untitled.pdf": "localhost",      # Create-Job + Send-Document
            SPOOL + "4-untitled.pdf": "192.168.1.50",
        }


def test_parse_real_log_with_rejected_jobs():
    # Two submissions were refused as "busy" between the accepted ones; their
    # op lines must not be paired with the next client's file.
    with open(LOGS / "ippeveprinter-busy.log") as fh:
        assert parse_log(fh) == {
            SPOOL + "1-untitled.pdf": "localhost",
            SPOOL + "2-untitled.pdf": "192.168.1.50",
        }


def test_parse_interleaved_is_none():
    lines = [op("alpha"), op("beta"), created("/s/1.pdf"), created("/s/2.pdf")]
    assert parse_log(lines) == {"/s/1.pdf": None, "/s/2.pdf": None}


def test_parse_recovers_after_interleaving():
    lines = [op("alpha"), op("beta"), created("/s/1.pdf"), op("alpha"), created("/s/2.pdf"),
             created("/s/3.pdf"), op("gamma"), created("/s/4.pdf")]
    assert parse_log(lines) == {"/s/1.pdf": None, "/s/2.pdf": None, "/s/3.pdf": None, "/s/4.pdf": "gamma"}


def test_parse_same_client_twice_ok():
    lines = [op("alpha"), op("alpha"), created("/s/1.pdf"), created("/s/2.pdf")]
    assert parse_log(lines) == {"/s/1.pdf": "alpha", "/s/2.pdf": "alpha"}


def test_created_without_op_is_none():
    assert parse_log([created("/s/1.pdf")]) == {"/s/1.pdf": None}


def test_status_lines_are_not_ops():
    lines = [ok("alpha"), "alpha Print-Job client-error-document-format-not-supported\n",
             op("beta"), created("/s/1.pdf")]
    assert parse_log(lines) == {"/s/1.pdf": "beta"}


def test_lookup_resumes_and_handles_truncation(tmp_path):
    log, state = tmp_path / "ipp.log", tmp_path / "state.json"
    log.write_text(op("alpha") + created("/s/1.pdf") + ok("alpha"))
    assert ClientMap(log, state).lookup("/s/1.pdf") == "alpha"

    # A new process continues from the saved offset.
    with open(log, "a") as fh:
        fh.write(op("beta") + created("/s/2.pdf"))
    assert ClientMap(log, state).lookup("/s/2.pdf") == "beta"

    # A line still being written is left for the next read.
    with open(log, "a") as fh:
        fh.write(op("gamma") + 'Created job file "/s/3')
    cm = ClientMap(log, state)
    assert cm.lookup("/s/3.pdf") is None
    with open(log, "a") as fh:
        fh.write('.pdf", format "application/pdf".\n')
    assert cm.lookup("/s/3.pdf") == "gamma"

    # The log was rotated: shorter than the saved offset, so start again.
    log.write_text(op("delta") + created("/s/1.pdf"))
    assert ClientMap(log, state).lookup("/s/1.pdf") == "delta"


def test_lookup_same_spool_path_in_order(tmp_path):
    # The printer restarted (job ids back to 1) before the first job was taken in.
    log, state = tmp_path / "ipp.log", tmp_path / "state.json"
    log.write_text(op("alpha") + created("/s/1.pdf") + op("beta") + created("/s/1.pdf"))
    cm = ClientMap(log, state)
    assert [cm.lookup("/s/1.pdf") for _ in range(3)] == ["alpha", "beta", None]


def test_lookup_remembers_interleaving_between_reads(tmp_path):
    log, state = tmp_path / "ipp.log", tmp_path / "state.json"
    log.write_text(op("alpha") + op("beta") + created("/s/1.pdf"))
    assert ClientMap(log, state).lookup("/s/1.pdf") is None
    with open(log, "a") as fh:
        fh.write(created("/s/2.pdf"))
    assert ClientMap(log, state).lookup("/s/2.pdf") is None


def test_lookup_missing_log_is_none(tmp_path):
    assert ClientMap(tmp_path / "nope.log", tmp_path / "state.json").lookup("/s/1.pdf") is None


def test_lookup_survives_a_corrupt_state_file(tmp_path):
    log, state = tmp_path / "ipp.log", tmp_path / "state.json"
    log.write_text(op("alpha") + created("/s/1.pdf"))
    state.write_text("{not json")
    assert ClientMap(log, state).lookup("/s/1.pdf") == "alpha"


def test_split_client():
    assert split_client("192.168.1.50") == ("", "192.168.1.50")
    assert split_client("localhost") == ("localhost", "127.0.0.1")
    assert split_client(None) == ("", "")
    assert split_client("pixel-8.local", resolve=lambda name: "192.168.1.77") == ("pixel-8.local", "192.168.1.77")
    assert split_client("pixel-8.local", resolve=lambda name: None) == ("pixel-8.local", "")
