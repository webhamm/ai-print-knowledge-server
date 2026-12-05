"""Pictures and tables over HTTP, and where the portal shows them."""
import io

from PIL import Image


def test_asset_route_and_resize(lib):
    asset = f"{lib.job_id}-f0001"
    r = lib.client.get(f"/files/assets/{asset}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline")
    assert Image.open(io.BytesIO(r.content)).size == (640, 400)

    small = lib.client.get(f"/files/assets/{asset}?w=320")
    assert small.status_code == 200 and small.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(small.content)).size == (320, 200)

    assert lib.client.get(f"/files/assets/{asset}?w=99999").status_code == 422
    assert lib.client.get(f"/files/assets/{asset}?w=10").status_code == 422
    assert lib.client.get(f"/files/assets/{asset}?w=abc").status_code == 422


def test_resize_never_enlarges(lib):
    r = lib.client.get(f"/files/assets/{lib.job_id}-f0001?w=2000")
    assert Image.open(io.BytesIO(r.content)).size == (640, 400)


def test_page_and_thumb_assets_are_webp(lib):
    page = lib.client.get(f"/files/assets/{lib.job_id}-p0001")
    assert page.status_code == 200 and page.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(page.content)).size == (1275, 1650)
    resized = lib.client.get(f"/files/assets/{lib.job_id}-p0001?w=640")
    image = Image.open(io.BytesIO(resized.content))
    assert image.format == "WEBP" and image.size == (640, 828)
    thumb = lib.client.get(f"/files/assets/{lib.job_id}-t0001")
    assert Image.open(io.BytesIO(thumb.content)).size[0] == 320


def test_table_asset_is_a_csv_download(lib):
    r = lib.client.get(f"/files/assets/{lib.job_id}-b0001?w=320")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith("attachment") and ".csv" in r.headers["content-disposition"]
    assert r.text.splitlines()[0] == "Item,Qty,Price"


def test_asset_route_rejects_bad_id(lib):
    secret = lib.s.data_dir.parent / "secret.png"
    Image.new("RGB", (8, 8)).save(secret)
    for bad in ("../x", "..%2Fx", "%2e%2e%2f%2e%2e%2fsecret.png", "nope", f"{lib.job_id}-f0002",
                f"{lib.job_id}-z0001", f"{lib.job_id}-f0001%2F..%2F..%2F..%2F..%2F..%2Fsecret.png",
                "20261205T101500Z-0000aaaa-p0001"):
        assert lib.client.get(f"/files/assets/{bad}").status_code == 404, bad


def test_asset_whose_file_is_gone_is_404(lib):
    path = lib.s.data_dir / "jobs" / lib.job_id[:4] / lib.job_id[4:6] / lib.job_id / "thumbs" / "p0001.webp"
    kept = path.read_bytes()
    path.unlink()
    try:
        assert lib.client.get(f"/files/assets/{lib.job_id}-t0001").status_code == 404
    finally:
        path.write_bytes(kept)


def test_index_card_has_thumbnail(lib):
    html = lib.client.get("/").text
    assert f'<img src="/files/assets/{lib.job_id}-t0001"' in html


def test_card_without_a_render_shows_the_page_count(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, "20261205T101500Z-0000aaaa", page_count=3)
    html = client.get("/").text
    assert "<img" not in html and "thumb-blank" in html


def test_job_page_has_pages_and_images(lib):
    html = lib.client.get(f"/jobs/{lib.job_id}").text
    assert 'href="#pages"' in html and 'id="pages"' in html
    assert f'href="/files/assets/{lib.job_id}-p0001"' in html and f'src="/files/assets/{lib.job_id}-t0001"' in html
    assert 'href="#images"' in html and 'id="images"' in html
    assert f'src="/files/assets/{lib.job_id}-f0001?w=640"' in html
    # In the text, the picture sits where it was printed and loads from the portal.
    assert f'src="/files/assets/{lib.job_id}-f0001"' in html and "asset://" not in html


def test_job_page_without_pictures_has_no_images_tab(fresh, add_job_row):
    s, client = fresh()
    add_job_row(s, "20261205T101500Z-0000aaaa")
    html = client.get("/jobs/20261205T101500Z-0000aaaa").text
    assert 'id="images"' not in html and 'id="pages"' not in html


def test_api_lists_assets_with_urls(lib):
    listed = lib.client.get(f"/api/v1/jobs/{lib.job_id}/assets").json()["assets"]
    assert sorted(a["kind"] for a in listed) == ["figure", "page", "table", "thumb"]
    figure = next(a for a in listed if a["kind"] == "figure")
    assert figure["url"] == f"http://printhost.local:8630/files/assets/{lib.job_id}-f0001"
    assert (figure["width"], figure["height"], figure["page"]) == (640, 400, 1)
