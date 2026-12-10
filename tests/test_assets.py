"""Pictures, tables and page renders as assets: files on disk, rows in the index, links in the text."""
import csv
import hashlib
import json
from dataclasses import dataclass

import pytest
from PIL import Image

import pdfs
from ai_print_knowledge_server import assets, db, index, inbox, jobs, layout, pipeline, render
from ai_print_knowledge_server.clientmap import ClientMap
from ai_print_knowledge_server.config import Settings


@dataclass
class Done:
    s: Settings
    conn: object
    job_id: str
    job_dir: object


def run_job(s, conn, pdf, **kw):
    clients = ClientMap(s.data_dir / "logs" / "ippeveprinter.log", s.data_dir / "logs" / "clientmap.json")
    job_id = inbox.submit(s, pdf, **kw)
    (item,) = [p for p in inbox.scan(s) if p.name == job_id]
    inbox.intake(conn, s, item, clients)
    pipeline.process_job(conn, s, job_id)
    return job_id


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    root = tmp_path_factory.mktemp("assets")
    s = Settings(data_dir=root / "data", db_path=root / "db" / "index.sqlite",
                 portal_base_url="http://printhost.local:8630")
    conn = db.connect(s.db_path)
    db.migrate(conn)
    yield s, conn, root
    conn.close()


@pytest.fixture(scope="module")
def done(library, testpage_pdf):
    s, conn, _ = library
    job_id = run_job(s, conn, testpage_pdf, job_name="Untitled", user_name="sam")
    return Done(s, conn, job_id, layout.job_dir(s, job_id))


def rows(conn, job_id, kind):
    return conn.execute("SELECT * FROM assets WHERE job_id = ? AND kind = ? ORDER BY seq", (job_id, kind)).fetchall()


def test_job_is_ready_with_a_render_stage(done):
    job = done.conn.execute("SELECT * FROM jobs WHERE id = ?", (done.job_id,)).fetchone()
    assert (job["status"], job["error"]) == ("ready", None)
    manifest = jobs.read_manifest(done.job_dir)
    assert set(manifest["stages"]) == {"normalize", "parse", "render", "index"}
    assert all(stage["status"] == "done" for stage in manifest["stages"].values())


def test_page_and_thumb_assets(done):
    (page,) = rows(done.conn, done.job_id, "page")
    (thumb,) = rows(done.conn, done.job_id, "thumb")
    assert (page["id"], page["path"], page["mime"], page["page_no"]) == (
        f"{done.job_id}-p0001", "pages/p0001.webp", "image/webp", 1)
    assert (thumb["id"], thumb["path"], thumb["width"]) == (f"{done.job_id}-t0001", "thumbs/p0001.webp", 320)
    assert (done.job_dir / "pages" / "p0001.webp").is_file() and (done.job_dir / "thumbs" / "p0001.webp").is_file()


def test_figure_and_table_assets(done):
    (figure,) = rows(done.conn, done.job_id, "figure")
    assert (figure["id"], figure["path"], figure["mime"], figure["page_no"]) == (
        f"{done.job_id}-f0001", "figures/f0001.png", "image/png", 1)
    assert figure["width"] >= 600 and figure["caption_status"] == "pending"
    with Image.open(done.job_dir / "figures" / "f0001.png") as image:
        assert image.format == "PNG" and image.size == (figure["width"], figure["height"]) == (640, 400)
        # The chart itself, not a neighbouring part of the page: blue bars on white.
        assert image.convert("RGB").getpixel((100, 300)) == (40, 90, 200)
    left, top, right, bottom = json.loads(figure["bbox"])
    assert 0 < left < right < 1 and 0 < top < bottom < 1 and right - left > 0.4
    assert figure["sha256"] == hashlib.sha256((done.job_dir / figure["path"]).read_bytes()).hexdigest()

    (table,) = rows(done.conn, done.job_id, "table")
    assert (table["id"], table["path"], table["mime"]) == (f"{done.job_id}-b0001", "tables/t0001.csv", "text/csv")
    with open(done.job_dir / table["path"], newline="") as fh:
        assert next(csv.reader(fh)) == ["Item", "Qty", "Price"]
    assert len(json.loads(table["bbox"])) == 4


def test_manifest_lists_the_assets(done):
    listed = jobs.read_manifest(done.job_dir)["assets"]
    assert sorted(a["kind"] for a in listed) == ["figure", "page", "table", "thumb"]
    figure = next(a for a in listed if a["kind"] == "figure")
    assert figure["path"] == "figures/f0001.png" and figure["width"] == 640 and len(figure["sha256"]) == 64


def test_markdown_has_asset_link(done):
    text = (done.job_dir / "document.md").read_text()
    link = f"asset://{done.job_id}-f0001"
    assert text.count(link) == 1 and "<!--" not in text
    assert text.index("7391") < text.index(link) < text.index("Order summary")


def test_words_inside_the_picture_are_not_a_heading(done):
    text = (done.job_dir / "document.md").read_text()
    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert headings == ["# Apks Server Check", "## Order summary"]
    assert f"![Rainfall by month](asset://{done.job_id}-f0001)" in text
    hit = index.search(done.conn, done.s, "rainfall").hits[0]
    assert hit.job_id == done.job_id and hit.assets[0]["asset_id"].endswith("f0001")


def test_chunk_links_figure(done):
    chunk = done.conn.execute(
        "SELECT id FROM chunks WHERE job_id = ? AND content LIKE '%7391%'", (done.job_id,)).fetchone()
    linked = [r["asset_id"] for r in done.conn.execute(
        "SELECT asset_id FROM chunk_assets WHERE chunk_id = ?", (chunk["id"],))]
    assert linked == [f"{done.job_id}-f0001"]


def test_search_hit_carries_assets(done):
    hit = index.search(done.conn, done.s, "TEST PAGE 7391").hits[0]
    assert hit.assets[0]["asset_id"].endswith("f0001")
    assert hit.assets[0] == {"asset_id": f"{done.job_id}-f0001", "kind": "figure", "page": 1, "caption": "",
                             "url": f"http://printhost.local:8630/files/assets/{done.job_id}-f0001"}
    table_hit = next(h for h in index.search(done.conn, done.s, "Gasket").hits if h.kind == "table")
    assert table_hit.assets[0]["asset_id"] == f"{done.job_id}-b0001"


def test_repeated_logo_same_sha(library, tmp_path):
    s, conn, _ = library
    job_id = run_job(s, conn, pdfs.logos(tmp_path / "logos.pdf"))
    figures = rows(conn, job_id, "figure")
    assert [(f["page_no"], f["seq"]) for f in figures] == [(1, 1), (2, 2), (3, 3)]
    assert len({f["sha256"] for f in figures}) == 1
    assert all((f["width"], f["height"]) == (300, 120) for f in figures)
    text = (layout.job_dir(s, job_id) / "document.md").read_text()
    assert [text.index(f"asset://{job_id}-f000{n}") < text.index(f"LOGODOC000{n}") for n in (1, 2, 3)] == [True] * 3
    assert len(rows(conn, job_id, "page")) == 3 and len(rows(conn, job_id, "thumb")) == 3


def test_reprint_gets_its_own_assets(library, done, testpage_pdf):
    s, conn, _ = library
    second = run_job(s, conn, testpage_pdf, job_name="Second print")
    assert conn.execute("SELECT duplicate_of FROM jobs WHERE id = ?", (second,)).fetchone()[0] == done.job_id
    text = (layout.job_dir(s, second) / "document.md").read_text()
    assert f"asset://{second}-f0001" in text and done.job_id not in text
    (figure,) = rows(conn, second, "figure")
    assert figure["sha256"] == rows(conn, done.job_id, "figure")[0]["sha256"]
    assert assets.path(s, figure).is_file() and assets.path(s, figure).parent.parent == layout.job_dir(s, second)
    assert len(rows(conn, done.job_id, "figure")) == 1, "the first print keeps its own"


def test_lost_asset_rows_come_back_without_rendering_again(library, tmp_path, monkeypatch):
    s, conn, _ = library
    job_id = run_job(s, conn, pdfs.headings(tmp_path / "headings.pdf"))
    before = [dict(r) for r in conn.execute("SELECT * FROM assets WHERE job_id = ? ORDER BY id", (job_id,))]
    assert before
    conn.execute("DELETE FROM assets WHERE job_id = ?", (job_id,))
    conn.commit()
    monkeypatch.setattr(render, "render_pages", lambda *a, **k: (_ for _ in ()).throw(AssertionError("rendered again")))
    pipeline.process_job(conn, s, job_id)
    assert [dict(r) for r in conn.execute("SELECT * FROM assets WHERE job_id = ? ORDER BY id", (job_id,))] == before


def test_missing_render_file_is_made_again(library, tmp_path):
    s, conn, _ = library
    job_id = run_job(s, conn, pdfs.headings(tmp_path / "again.pdf"))
    thumb = layout.job_dir(s, job_id) / "thumbs" / "p0001.webp"
    thumb.unlink()
    pipeline.process_job(conn, s, job_id)
    assert thumb.is_file()


def test_register_replaces_only_the_kinds_given(conn, s, make_item, clients):
    job_id = "20261205T101500Z-0000aaaa"
    inbox.intake(conn, s, make_item(job_id), clients)
    page = assets.AssetRecord("page", 1, 1, "pages/p0001.webp", "image/webp", "a" * 64, 100, 200)
    figure = assets.AssetRecord("figure", 1, 1, "figures/f0001.png", "image/png", "b" * 64, 640, 400,
                                (0.1, 0.2, 0.5, 0.6), "pending")
    assert assets.register(conn, job_id, [page, figure]) == [f"{job_id}-p0001", f"{job_id}-f0001"]
    conn.execute("UPDATE assets SET caption = 'kept' WHERE kind = 'figure'")
    other = assets.AssetRecord("page", 1, 1, "pages/p0001.webp", "image/webp", "c" * 64, 300, 400)
    assets.register(conn, job_id, [other])
    stored = {r["kind"]: r for r in conn.execute("SELECT * FROM assets WHERE job_id = ?", (job_id,))}
    assert stored["page"]["sha256"] == "c" * 64 and stored["figure"]["caption"] == "kept"
    assert json.loads(stored["figure"]["bbox"]) == [0.1, 0.2, 0.5, 0.6] and stored["figure"]["caption_status"] == "pending"
    assert assets.register(conn, job_id, []) == []


def test_get_only_answers_real_ids(done):
    assert assets.get(done.conn, f"{done.job_id}-f0001")["kind"] == "figure"
    for bad in ("", "../x", f"{done.job_id}-f0002", f"{done.job_id}-z0001", f"{done.job_id}-f0001/..",
                "20261205T101500Z-0000aaaa-p0001"):
        assert assets.get(done.conn, bad) is None


def test_path_is_built_from_the_id_not_the_stored_text(done):
    figure = dict(assets.get(done.conn, f"{done.job_id}-f0001"))
    assert assets.path(done.s, figure) == done.job_dir / "figures" / "f0001.png"
    figure["path"] = "../../../../etc/passwd"
    assert assets.path(done.s, figure) == done.job_dir / "figures" / "f0001.png"
