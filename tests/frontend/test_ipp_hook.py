"""The hook is the contract between ippeveprinter and the worker.

Each test runs frontend/ipp-hook.sh the way ippeveprinter does: spool file
path as argv[1], job attributes as IPP_* environment variables.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
HOOK = FRONTEND / "ipp-hook.sh"
RUN = FRONTEND / "run-ipp.sh"
ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")
PDF_BYTES = b"%PDF-1.4\n% not a real document, only bytes to carry\n"


def make_spool(data: Path, name: str = "1-untitled.pdf", content: bytes = PDF_BYTES) -> Path:
    spool = data / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    path = spool / name
    path.write_bytes(content)
    return path


def run_hook(data: Path, spool_file: Path, **env: str) -> subprocess.CompletedProcess:
    full = {
        "PATH": os.environ["PATH"],
        "PRINTINBOX_DATA": str(data),
        "CONTENT_TYPE": "application/pdf",
        "IPP_JOB_ID": "1",
        "IPP_JOB_UUID": "urn:uuid:0a58c822-ed34-318b-4d51-1adce21c090e",
        "IPP_JOB_NAME": "Untitled",
        "IPP_JOB_ORIGINATING_USER_NAME": "chris",
        "IPP_DATE_TIME_AT_CREATION": "2026-12-05T15:33:26Z",
    }
    full.update(env)
    return subprocess.run(
        ["/bin/sh", str(HOOK), str(spool_file)], env=full, capture_output=True, text=True
    )


def job_dirs(data: Path) -> list[Path]:
    inbox = data / "inbox"
    return sorted(p for p in inbox.iterdir()) if inbox.exists() else []


def read_meta(job: Path) -> dict:
    return json.loads((job / "meta.json").read_text(encoding="utf-8"))


def test_hook_creates_one_job_dir(tmp_path):
    spool_file = make_spool(tmp_path)

    result = run_hook(tmp_path, spool_file)

    assert result.returncode == 0, result.stderr
    dirs = job_dirs(tmp_path)
    assert len(dirs) == 1
    assert ID_RE.match(dirs[0].name)
    assert (dirs[0] / "payload.pdf").read_bytes() == PDF_BYTES
    meta = read_meta(dirs[0])
    assert meta == {
        "id": dirs[0].name,
        "received_at": "2026-12-05T15:33:26Z",
        "ipp_job_id": 1,
        "ipp_job_uuid": "urn:uuid:0a58c822-ed34-318b-4d51-1adce21c090e",
        "job_name": "Untitled",
        "user_name": "chris",
        "content_type": "application/pdf",
        "spool_path": str(spool_file),
        "payload": "payload.pdf",
        "size_bytes": len(PDF_BYTES),
    }


def test_hostile_job_name_is_valid_json(tmp_path):
    spool_file = make_spool(tmp_path)

    result = run_hook(tmp_path, spool_file, IPP_JOB_NAME='a"b\\c/../d\nx')

    assert result.returncode == 0, result.stderr
    (job,) = job_dirs(tmp_path)
    assert ID_RE.match(job.name)
    assert read_meta(job)["job_name"] == 'a"b\\c/../dx'


def test_a_name_that_is_not_utf8_is_passed_on_byte_for_byte(tmp_path):
    # Older Windows programs send Latin-1. The worker reads the name leniently
    # (tests/test_inbox.py uses these same bytes); the hook must not drop it,
    # whatever language the printer was started under.
    name = b'Caf\xe9 "menu" \xff'.decode("utf-8", "surrogateescape")
    result = run_hook(tmp_path, make_spool(tmp_path), IPP_JOB_NAME=name, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
    assert result.returncode == 0, result.stderr
    (job,) = job_dirs(tmp_path)
    raw = (job / "meta.json").read_bytes()
    assert b'"job_name": "Caf\xe9 \\"menu\\" \xff"' in raw
    assert json.loads(raw.decode("utf-8", "replace"))["job_name"] == 'Caf� "menu" �'


def test_same_name_twice_two_jobs(tmp_path):
    first = make_spool(tmp_path, content=b"%PDF first")
    assert run_hook(tmp_path, first).returncode == 0
    second = make_spool(tmp_path, content=b"%PDF second")  # same name, same IPP job id
    assert run_hook(tmp_path, second).returncode == 0

    dirs = job_dirs(tmp_path)
    assert len(dirs) == 2
    assert {(d / "payload.pdf").read_bytes() for d in dirs} == {b"%PDF first", b"%PDF second"}


def test_unknown_content_type_is_bin(tmp_path):
    spool_file = make_spool(tmp_path, name="1-untitled.prn")

    result = run_hook(tmp_path, spool_file, CONTENT_TYPE="application/octet-stream")

    assert result.returncode == 0, result.stderr
    (job,) = job_dirs(tmp_path)
    assert (job / "payload.bin").exists()
    assert read_meta(job)["payload"] == "payload.bin"


@pytest.mark.parametrize(
    "content_type,ext",
    [("image/urf", "urf"), ("image/pwg-raster", "pwg"), ("image/jpeg", "jpg")],
)
def test_extension_follows_content_type(tmp_path, content_type, ext):
    spool_file = make_spool(tmp_path, name=f"1-untitled.{ext}")

    assert run_hook(tmp_path, spool_file, CONTENT_TYPE=content_type).returncode == 0

    (job,) = job_dirs(tmp_path)
    assert (job / f"payload.{ext}").exists()


def test_missing_spool_file_exits_nonzero_and_leaves_no_dir(tmp_path):
    result = run_hook(tmp_path, tmp_path / "spool" / "nope.pdf")

    assert result.returncode != 0
    assert job_dirs(tmp_path) == []


def test_data_dir_falls_back_to_spool_parent(tmp_path):
    """ippeveprinter may not pass our variable through; the spool path is enough."""
    spool_file = make_spool(tmp_path)

    result = run_hook(tmp_path, spool_file, PRINTINBOX_DATA="")

    assert result.returncode == 0, result.stderr
    assert len(job_dirs(tmp_path)) == 1


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


needs_real_printer = pytest.mark.skipif(
    not (shutil.which("ippeveprinter") and shutil.which("ipptool")),
    reason="needs the CUPS ippeveprinter and ipptool programs",
)
SAMPLE = Path("/usr/share/cups/ipptool/onepage-letter.pdf")


def print_for_real(data: Path, test_file: str) -> Path:
    """Start the real printer on a free port, send it the sample document with
    the given ipptool test, and return the job folder the hook made."""
    if not SAMPLE.exists():
        pytest.skip("no CUPS sample document on this machine")
    port = _free_port()
    env = dict(
        os.environ,
        PRINTINBOX_DATA=str(data),
        PRINTINBOX_PORT=str(port),
        PRINTINBOX_MDNS="off",
    )
    printer = subprocess.Popen(["/bin/sh", str(RUN)], env=env)
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.2)
        sent = subprocess.run(
            ["ipptool", "-t", "-f", str(SAMPLE), "-d", "filetype=application/pdf",
             f"ipp://localhost:{port}/ipp/print", test_file],
            capture_output=True, text=True,
        )
        assert "[PASS]" in sent.stdout, sent.stdout + sent.stderr
        deadline = time.time() + 5
        while time.time() < deadline and not job_dirs(data):
            time.sleep(0.2)
    finally:
        printer.terminate()
        printer.wait(timeout=10)
    (job,) = job_dirs(data)
    return job


@pytest.mark.ipp
@needs_real_printer
def test_real_printer_roundtrip(tmp_path):
    job = print_for_real(tmp_path, "print-job.test")
    meta = read_meta(job)
    assert meta["content_type"] == "application/pdf"
    assert meta["job_name"] == "Untitled"
    payload = (job / "payload.pdf").read_bytes()
    assert payload.startswith(b"%PDF")  # the CUPS sample is gzipped on disk; the printer stores the PDF
    assert meta["size_bytes"] == len(payload)
    assert (tmp_path / "logs" / "ippeveprinter.log").read_text().count("Print-Job") >= 1


@pytest.mark.ipp
@needs_real_printer
def test_names_arrive_as_the_sender_wrote_them(tmp_path):
    # A Windows PC signs its prints "COMPUTER\User". ippeveprinter hands names
    # to the hook with a backslash put before each backslash, double quote and
    # opening square bracket; the hook has to take those back out.
    test_file = tmp_path / "awkward-names.test"
    test_file.write_text(r"""{
    NAME "Print with awkward names"
    OPERATION Print-Job
    GROUP operation-attributes-tag
    ATTR charset attributes-charset utf-8
    ATTR naturalLanguage attributes-natural-language en
    ATTR uri printer-uri $uri
    ATTR name requesting-user-name "DESKTOP-ABC\\Owner"
    ATTR name job-name "Report [draft] \"final\" C:\\docs"
    ATTR mimeMediaType document-format application/pdf
    FILE $filename
    STATUS successful-ok
}
""")
    data = tmp_path / "data"
    meta = read_meta(print_for_real(data, str(test_file)))
    assert meta["user_name"] == "DESKTOP-ABC\\Owner"
    assert meta["job_name"] == 'Report [draft] "final" C:\\docs'
