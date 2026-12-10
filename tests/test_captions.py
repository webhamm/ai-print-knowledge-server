"""Describing pictures after the text is searchable: which pictures, when, and what happens when the model is away."""
import json
import random
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import img2pdf
import pytest
from PIL import Image, ImageDraw

import pdfs
from ai_print_knowledge_server import assets, captions, db, index, inbox, jobs, layout, pipeline, vlm, worker
from ai_print_knowledge_server.clientmap import ClientMap
from ai_print_knowledge_server.config import Settings
from ai_print_knowledge_server.parse import PageInfo, ParsedDoc

T0 = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
GOOD = {"caption": "Bar chart of rainfall by month", "description": "Four blue bars. March is the tallest.",
        "visible_text": "Rainfall by month Jan Feb Mar Apr", "kind": "chart"}
TRANSCRIPT = "Buy milk and eggs.\n\nCall the plumber on Tuesday."


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Vision:
    """A vision model that answers from memory and remembers what it was asked."""

    def __init__(self, s, *, caption=GOOD, transcript=TRANSCRIPT, down=False, on_chat=None):
        self.requests, self.caption, self.transcript, self.down, self.on_chat = [], caption, transcript, down, on_chat
        self.client = vlm.VisionClient(s, transport=httpx.MockTransport(self._answer))

    def _answer(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        if self.on_chat:
            self.on_chat()
        system = json.loads(request.content)["messages"][0]["content"].lower()
        content = self.transcript if "transcribe" in system else json.dumps(self.caption)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    def chats(self, word=""):
        posts = [json.loads(r.content) for r in self.requests if r.method == "POST"]
        return [b for b in posts if word in b["messages"][0]["content"].lower()]


@dataclass
class Lib:
    s: Settings
    conn: object
    job_id: str
    job_dir: object

    def asset(self, suffix):
        return self.conn.execute("SELECT * FROM assets WHERE id = ?", (f"{self.job_id}-{suffix}",)).fetchone()

    def job(self, job_id=None):
        return self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id or self.job_id,)).fetchone()

    def text(self):
        return (self.job_dir / "document.md").read_text()


def settings_at(root):
    return Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                    portal_base_url="http://printhost.local:8630")


def run_job(s, conn, pdf, vision=None, **kw):
    clients = ClientMap(s.data_dir / "logs" / "ippeveprinter.log", s.data_dir / "logs" / "clientmap.json")
    job_id = inbox.submit(s, pdf, **kw)
    (item,) = [p for p in inbox.scan(s) if p.name == job_id]
    inbox.intake(conn, s, item, clients)
    pipeline.process_job(conn, s, job_id, vision=vision)
    return job_id


@pytest.fixture(scope="module")
def processed(tmp_path_factory, testpage_pdf):
    """Two finished libraries to copy from: the test page (one chart) and three pages with the same logo."""
    root = tmp_path_factory.mktemp("captions")
    made = {}
    for name, pdf in (("page", testpage_pdf), ("logos", pdfs.logos(root / "logos.pdf"))):
        s = settings_at(root / name)
        conn = db.connect(s.db_path)
        db.migrate(conn)
        made[name] = (root / name, run_job(s, conn, pdf, job_name=name))
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    return made


@pytest.fixture
def library(processed, tmp_path):
    opened = []

    def _open(name="page"):
        source, job_id = processed[name]
        shutil.copytree(source, tmp_path / name)
        s = settings_at(tmp_path / name)
        conn = db.connect(s.db_path)
        opened.append(conn)
        return Lib(s, conn, job_id, layout.job_dir(s, job_id))

    yield _open
    for conn in opened:
        conn.close()


def at(moment):
    return lambda: moment


# --- which pictures are described --------------------------------------------

def test_processing_queues_the_chart_and_nothing_else(library):
    lib = library()
    assert lib.job()["status"] == "ready" and lib.job()["caption_status"] == "pending"
    assert lib.asset("f0001")["caption_status"] == "pending" and lib.asset("f0001")["caption_next_at"] is None
    assert [lib.asset(x)["caption_status"] for x in ("p0001", "t0001", "b0001")] == ["none"] * 3


def bare_job(conn, s, make_item, clients, records, coverage=0.0):
    job_id = "20261205T101500Z-0000aaaa"
    inbox.intake(conn, s, make_item(job_id), clients)
    assets.register(conn, job_id, records)
    doc = ParsedDoc("", [], [PageInfo(1, 500, False, coverage, 0.1)], [], [], "docling", "t")
    captions.select_targets(conn, job_id, doc)
    return job_id


def figure(seq, width=640, height=400, share=0.15, sha=None):
    side = share ** 0.5
    return assets.AssetRecord("figure", 1, seq, f"figures/f{seq:04d}.png", "image/png", sha or f"{seq:064x}",
                              width, height, (0.0, 0.0, side, side))


def page(seq=1):
    return assets.AssetRecord("page", seq, seq, f"pages/p{seq:04d}.webp", "image/webp", f"{1000 + seq:064x}", 1275, 1650)


def statuses(conn, kind="figure"):
    return [r["caption_status"] for r in conn.execute("SELECT caption_status FROM assets WHERE kind = ? ORDER BY seq", (kind,))]


@pytest.mark.parametrize("record", [figure(1, 64, 64), figure(1, 800, 50), figure(1, 95, 400), figure(1, share=0.01)],
                         ids=["64x64", "strip", "narrow", "one-percent-of-the-page"])
def test_small_figure_not_selected(conn, s, make_item, clients, record):
    job_id = bare_job(conn, s, make_item, clients, [record, page()])
    assert statuses(conn) == ["none"]
    assert conn.execute("SELECT caption_status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0] == "none"


def test_figure_at_the_thresholds_is_selected(conn, s, make_item, clients):
    bare_job(conn, s, make_item, clients, [figure(1, 96, 96, share=0.0151), page()])
    assert statuses(conn) == ["pending"]


def test_cap_of_60(conn, s, make_item, clients):
    records = [figure(n, share=0.02 + n * 0.001) for n in range(1, 62)]
    job_id = bare_job(conn, s, make_item, clients, [*records, page()])
    found = statuses(conn)
    assert found.count("pending") == 60 and found.count("skipped") == 1
    assert found[0] == "skipped", "the smallest one waits for a manual re-caption"
    assert conn.execute("SELECT caption_status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0] == "pending"


def test_the_same_picture_counts_once_toward_the_cap(conn, s, make_item, clients):
    bare_job(conn, s, make_item, clients, [*[figure(n, sha="a" * 64) for n in range(1, 71)], page()])
    assert statuses(conn) == ["pending"] * 70


@pytest.mark.parametrize("coverage, expected", [(0.5, "pending"), (0.35, "pending"), (0.2, "none")])
def test_picture_heavy_page_is_captioned(conn, s, make_item, clients, coverage, expected):
    bare_job(conn, s, make_item, clients, [page()], coverage=coverage)
    assert statuses(conn, "page") == [expected]


def test_selecting_again_keeps_what_is_already_described(conn, s, make_item, clients):
    job_id = bare_job(conn, s, make_item, clients, [figure(1), figure(2), page()])
    conn.execute("UPDATE assets SET caption_status = 'done', caption = 'kept' WHERE seq = 1 AND kind = 'figure'")
    captions.select_targets(conn, job_id, ParsedDoc("", [], [PageInfo(1, 500, False, 0.0, 0.1)], [], [], "docling", "t"))
    assert statuses(conn) == ["done", "pending"]


# --- describing one picture ---------------------------------------------------

def test_caption_success_updates_everything(library):
    lib = library()
    vision = Vision(lib.s)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1

    chart = lib.asset("f0001")
    assert (chart["caption"], chart["description"], chart["visible_text"], chart["image_kind"]) == (
        GOOD["caption"], GOOD["description"], GOOD["visible_text"], "chart")
    assert (chart["caption_status"], chart["caption_model"], chart["caption_error"]) == ("done", lib.s.vlm_model, None)
    assert f"![Bar chart of rainfall by month](asset://{lib.job_id}-f0001)\n> Four blue bars. March is the tallest." in lib.text()

    hit = index.search(lib.conn, lib.s, "tallest bars").hits[0]
    assert hit.kind == "image" and hit.page == 1 and hit.heading == "Apks Server Check"
    assert hit.assets[0]["asset_id"] == f"{lib.job_id}-f0001" and hit.assets[0]["caption"] == GOOD["caption"]
    chunk = lib.conn.execute("SELECT * FROM chunks WHERE kind = 'image'").fetchone()
    assert chunk["content"] == f"{GOOD['caption']}\n{GOOD['description']}\n{GOOD['visible_text']}"
    assert chunk["embed_status"] == "pending"

    assert lib.job()["caption_status"] == "done" and lib.job()["status"] == "ready"
    assert lib.conn.execute("SELECT value FROM meta WHERE key = 'vision_ok'").fetchone()[0] == "1"
    listed = next(a for a in jobs.read_manifest(lib.job_dir)["assets"] if a["kind"] == "figure")
    assert listed["caption"] == GOOD["caption"] and listed["caption_status"] == "done"

    (asked,) = vision.chats()
    words = " ".join(p["text"] for p in asked["messages"][-1]["content"] if p["type"] == "text")
    assert "Apks Server Check" in words and "page 1" in words and "7391" in words
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 0 and len(vision.chats()) == 1


def test_vision_down_job_stays_ready(library):
    lib = library()
    vision = Vision(lib.s, down=True)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    chart = lib.asset("f0001")
    assert lib.job()["status"] == "ready" and lib.job()["caption_status"] == "pending"
    assert chart["caption_status"] == "pending" and chart["caption_next_at"] == iso(T0 + timedelta(seconds=60))
    assert chart["caption_attempts"] == 1 and "did not answer" in chart["caption_error"]
    assert lib.conn.execute("SELECT value FROM meta WHERE key = 'vision_ok'").fetchone()[0] == "0"
    assert index.search(lib.conn, lib.s, "7391").hits, "the text stays searchable"
    # Not due yet: nothing is asked again until the minute has passed.
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0 + timedelta(seconds=59))) == 0
    assert len(vision.requests) == 1


def test_vision_comes_back(library):
    lib = library()
    vision = Vision(lib.s, down=True)
    captions.run_once(lib.conn, lib.s, vision.client, now=at(T0))
    vision.down = False
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0 + timedelta(seconds=60))) == 1
    assert lib.asset("f0001")["caption_status"] == "done" and lib.asset("f0001")["caption_error"] is None
    assert lib.job()["caption_status"] == "done"


def test_backoff_then_failed(library):
    lib = library()
    vision = Vision(lib.s, down=True)
    moment, waits = T0, []
    for _ in range(40):
        if not captions.run_once(lib.conn, lib.s, vision.client, now=at(moment)):
            break
        chart = lib.asset("f0001")
        if chart["caption_status"] != "pending":
            break
        due = datetime.strptime(chart["caption_next_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        waits.append(int((due - moment).total_seconds()))
        moment = due
    assert waits[:5] == [60, 300, 1800, 7200, 7200] and set(waits[3:]) == {7200}
    assert timedelta(hours=22) < moment - T0 <= timedelta(hours=24), "kept trying for a day"
    chart = lib.asset("f0001")
    assert chart["caption_status"] == "failed" and chart["caption_attempts"] == len(waits) + 1
    assert lib.job()["caption_status"] == "failed" and lib.job()["status"] == "ready"
    asked = len(vision.requests)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(moment + timedelta(days=3))) == 0
    assert len(vision.requests) == asked


def test_blocked_endpoint_is_treated_as_down_and_asks_nothing(library):
    lib = library()
    lib.s.vlm_base_url = "http://8.8.8.8/v1"
    vision = Vision(lib.s)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    chart = lib.asset("f0001")
    assert chart["caption_status"] == "pending" and "ALLOW_REMOTE_INFERENCE" in chart["caption_error"]
    assert vision.requests == []


def test_unreadable_picture_fails_at_once(library):
    lib = library()
    (lib.job_dir / "figures" / "f0001.png").write_bytes(b"not a picture")
    vision = Vision(lib.s)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    assert lib.asset("f0001")["caption_status"] == "failed" and vision.requests == []
    assert lib.job()["caption_status"] == "failed"


def test_same_image_captioned_once(library):
    lib = library("logos")
    logo = {"caption": "ACME company logo", "description": "A red circle beside a blue box.",
            "visible_text": "ACME", "kind": "other"}
    vision = Vision(lib.s, caption=logo)
    assert [lib.asset(f"f000{n}")["caption_status"] for n in (1, 2, 3)] == ["pending"] * 3
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    assert len(vision.chats()) == 1
    assert [lib.asset(f"f000{n}")["caption"] for n in (1, 2, 3)] == ["ACME company logo"] * 3
    assert lib.text().count("![ACME company logo](asset://") == 3 and lib.text().count("> A red circle") == 3
    chunks = lib.conn.execute("SELECT page_start, asset_id FROM chunks WHERE kind = 'image' ORDER BY page_start").fetchall()
    assert [(c["page_start"], c["asset_id"][-5:]) for c in chunks] == [(1, "f0001"), (2, "f0002"), (3, "f0003")]
    assert lib.job()["caption_status"] == "done"
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 0


def test_a_picture_described_before_is_not_sent_again(library, testpage_pdf):
    lib = library()
    vision = Vision(lib.s)
    captions.run_once(lib.conn, lib.s, vision.client, now=at(T0))
    reprint = run_job(lib.s, lib.conn, testpage_pdf, job_name="again")
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    again = lib.conn.execute("SELECT * FROM assets WHERE id = ?", (f"{reprint}-f0001",)).fetchone()
    assert (again["caption"], again["caption_status"]) == (GOOD["caption"], "done")
    assert len(vision.chats()) == 1, "the first description was reused"
    assert f"![{GOOD['caption']}](asset://{reprint}-f0001)" in (layout.job_dir(lib.s, reprint) / "document.md").read_text()


def test_whole_page_caption_makes_a_page_chunk(library):
    lib = library()
    lib.conn.execute("UPDATE assets SET caption_status = 'done' WHERE kind = 'figure'")
    lib.conn.execute("UPDATE assets SET caption_status = 'pending' WHERE id = ?", (f"{lib.job_id}-p0001",))
    lib.conn.commit()
    before = lib.text()
    vision = Vision(lib.s)
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 1
    chunk = lib.conn.execute("SELECT * FROM chunks WHERE kind = 'page'").fetchone()
    assert chunk["asset_id"] == f"{lib.job_id}-p0001" and GOOD["description"] in chunk["content"]
    assert lib.text() == before, "a page caption does not change the document's text"
    assert "whole page" in " ".join(p["text"] for p in vision.chats()[0]["messages"][-1]["content"] if p["type"] == "text")


def test_lost_index_gets_its_captions_back_from_the_files(library, monkeypatch):
    lib = library()
    captions.run_once(lib.conn, lib.s, Vision(lib.s).client, now=at(T0))
    lib.conn.execute("DELETE FROM assets WHERE job_id = ?", (lib.job_id,))
    lib.conn.execute("DELETE FROM chunks WHERE job_id = ?", (lib.job_id,))
    lib.conn.commit()
    pipeline.process_job(lib.conn, lib.s, lib.job_id)
    chart = lib.asset("f0001")
    assert (chart["caption"], chart["caption_status"], chart["image_kind"]) == (GOOD["caption"], "done", "chart")
    assert index.search(lib.conn, lib.s, "tallest bars").hits[0].kind == "image"
    assert lib.job()["caption_status"] == "done"


# --- pages that text recognition cannot read -----------------------------------

@pytest.fixture(scope="module")
def scribble_pdf(tmp_path_factory):
    """A page of loops and strokes: plenty of ink, nothing a text recogniser can read."""
    rng = random.Random(7391)
    image = Image.new("RGB", (1275, 1650), "white")
    draw = ImageDraw.Draw(image)
    for _ in range(7):
        x, y = rng.randint(80, 700), rng.randint(80, 1000)
        draw.ellipse([x, y, x + rng.randint(300, 500), y + rng.randint(300, 550)], outline="black", width=14)
    for _ in range(3):
        draw.line([rng.randint(50, 600), rng.randint(50, 1600), rng.randint(650, 1220), rng.randint(50, 1600)],
                  fill="black", width=14)
    folder = tmp_path_factory.mktemp("scribble")
    image.save(folder / "page.png", dpi=(150, 150))
    (folder / "note.pdf").write_bytes(img2pdf.convert(str(folder / "page.png")))
    return folder / "note.pdf"


def test_transcription_fallback(s, conn, scribble_pdf):
    vision = Vision(s)
    job_id = run_job(s, conn, scribble_pdf, vision=vision.client, job_name="note")
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    assert job["status"] == "ready"
    assert len(vision.chats("transcribe")) == 1
    (chunk,) = conn.execute("SELECT * FROM chunks WHERE job_id = ? AND kind = 'page'", (job_id,)).fetchall()
    assert chunk["content"] == TRANSCRIPT and chunk["asset_id"] == f"{job_id}-p0001" and chunk["page_start"] == 1
    hit = index.search(conn, s, "plumber").hits[0]
    assert hit.kind == "page" and hit.assets[0]["asset_id"] == f"{job_id}-p0001"
    assert "Call the plumber on Tuesday." in (layout.job_dir(s, job_id) / "document.md").read_text()
    # The page is described as a whole as well, later, from the queue.
    page_asset = conn.execute("SELECT * FROM assets WHERE id = ?", (f"{job_id}-p0001",)).fetchone()
    assert page_asset["caption_status"] == "pending"
    stages = [e["stage"] for e in conn.execute("SELECT stage FROM events WHERE job_id = ? ORDER BY id", (job_id,))]
    assert stages == ["intake", "normalize", "parse", "render", "transcribe", "index"]

    # Processing again asks nothing more and keeps the text.
    pipeline.process_job(conn, s, job_id, vision=vision.client)
    assert len(vision.chats("transcribe")) == 1
    assert conn.execute("SELECT count(*) FROM chunks WHERE job_id = ? AND kind = 'page'", (job_id,)).fetchone()[0] == 1


def test_transcription_waits_when_vision_is_down(s, conn, scribble_pdf):
    vision = Vision(s, down=True)
    job_id = run_job(s, conn, scribble_pdf, vision=vision.client, job_name="note")
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0] == "ready"
    assert vision.chats() == [] and len(vision.requests) == 1, "one quick check, no page sent"
    assert conn.execute("SELECT count(*) FROM chunks WHERE job_id = ? AND kind = 'page'", (job_id,)).fetchone()[0] == 0
    page_asset = conn.execute("SELECT * FROM assets WHERE id = ?", (f"{job_id}-p0001",)).fetchone()
    assert page_asset["caption_status"] == "pending", "the page waits in the caption queue instead"


def test_readable_pages_are_never_sent_for_transcription(library, testpage_pdf):
    lib = library()
    vision = Vision(lib.s)
    run_job(lib.s, lib.conn, pdfs.headings(lib.s.data_dir.parent / "headings.pdf"), vision=vision.client)
    assert vision.requests == []


# --- the worker ---------------------------------------------------------------

def test_caption_does_not_block_next_job(library, tmp_path):
    lib = library()                                      # one picture is waiting to be described
    new_job = inbox.submit(lib.s, pdfs.headings(tmp_path / "headings.pdf"), job_name="Printed just now")
    seen = []

    def note_status():
        other = db.connect(lib.s.db_path)
        try:
            seen.append(other.execute("SELECT status FROM jobs WHERE id = ?", (new_job,)).fetchone()[0])
        finally:
            other.close()

    vision = Vision(lib.s, on_chat=note_status)
    worker.run(lib.s, once=True, vision=vision.client)
    assert seen == ["ready"], "the new print was finished before any picture was sent"
    assert lib.asset("f0001")["caption_status"] == "done"


def test_worker_keeps_going_when_vision_is_down(library, tmp_path):
    lib = library()
    new_job = inbox.submit(lib.s, pdfs.headings(tmp_path / "headings.pdf"))
    worker.run(lib.s, once=True)                         # built the usual way: offline in the test suite
    assert lib.job(new_job)["status"] == "ready"
    assert lib.asset("f0001")["caption_status"] == "pending" and lib.asset("f0001")["caption_attempts"] == 1


# --- limits and second runs ---------------------------------------------------

def test_reprocessing_keeps_what_was_said(library):
    from ai_print_knowledge_server import library as portal

    lib = library()
    vision = Vision(lib.s)
    captions.run_once(lib.conn, lib.s, vision.client, now=at(T0))
    portal.reprocess_job(lib.conn, lib.s, lib.job_id)
    pipeline.process_job(lib.conn, lib.s, lib.job_id, vision=vision.client)
    chart = lib.asset("f0001")
    assert (chart["caption"], chart["caption_status"], chart["image_kind"]) == (GOOD["caption"], "done", "chart")
    assert f"![{GOOD['caption']}](asset://{lib.job_id}-f0001)\n> Four blue bars." in lib.text()
    assert index.search(lib.conn, lib.s, "tallest bars").hits[0].kind == "image"
    assert lib.job()["caption_status"] == "done"
    assert captions.run_once(lib.conn, lib.s, vision.client, now=at(T0)) == 0
    assert len(vision.chats()) == 1, "the picture was not sent a second time"


@pytest.fixture(scope="module")
def scribbles_pdf(scribble_pdf):
    """Three unreadable pages."""
    page = str(scribble_pdf.parent / "page.png")
    path = scribble_pdf.parent / "notes.pdf"
    path.write_bytes(img2pdf.convert([page, page, page]))
    return path


def test_only_a_few_pages_are_transcribed_while_the_job_waits(s, conn, scribbles_pdf, monkeypatch):
    monkeypatch.setattr(pipeline, "TRANSCRIBE_MAX_PAGES", 1)
    vision = Vision(s)
    job_id = run_job(s, conn, scribbles_pdf, vision=vision.client, job_name="notes")
    assert len(vision.chats("transcribe")) == 1
    chunks = conn.execute("SELECT page_start FROM chunks WHERE job_id = ? AND kind = 'page'", (job_id,)).fetchall()
    assert [c["page_start"] for c in chunks] == [1]
    assert statuses(conn, "page") == ["pending"] * 3, "every unread page is still described later"
    text = (layout.job_dir(s, job_id) / "document.md").read_text()
    assert text.count("Call the plumber on Tuesday.") == 1


def test_transcription_stops_when_the_model_keeps_failing(s, conn, scribbles_pdf):
    vision = Vision(s, transcript="")           # an empty answer counts as a failure
    job_id = run_job(s, conn, scribbles_pdf, vision=vision.client, job_name="notes")
    assert len(vision.chats("transcribe")) == 2, "two failures, then the third page is left for later"
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0] == "ready"
    assert conn.execute("SELECT count(*) FROM chunks WHERE job_id = ? AND kind = 'page'", (job_id,)).fetchone()[0] == 0
    assert statuses(conn, "page") == ["pending"] * 3
