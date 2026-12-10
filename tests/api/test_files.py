"""File downloads: ids only, looked up in the database."""
P = "20261205T110000Z-000000aa"


def test_original_download(lib):
    r = lib.client.get(f"/files/jobs/{lib.job_id}/original")
    assert r.status_code == 200 and r.content == lib.original
    assert r.headers["content-type"] == "application/pdf"
    assert "orders" in r.headers["content-disposition"]


def test_document_pdf_download(lib):
    r = lib.client.get(f"/files/jobs/{lib.job_id}/document.pdf")
    assert r.status_code == 200 and r.content == lib.original
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")


def test_unknown_ids_404(lib):
    assert lib.client.get("/files/jobs/nope/original").status_code == 404
    assert lib.client.get(f"/files/jobs/{P}/original").status_code == 404
    assert lib.client.get(f"/files/jobs/{P}/document.pdf").status_code == 404


def test_traversal_404(lib):
    secret = lib.s.data_dir.parent / "secret.txt"
    secret.write_text("do not serve")
    for path in ("/files/jobs/..%2F..%2Fetc/original", "/files/jobs/%2e%2e%2f%2e%2e%2fsecret.txt/original",
                 "/files/jobs/../../secret.txt", f"/files/jobs/{lib.job_id}/..%2F..%2F..%2F..%2Fsecret.txt",
                 f"/files/jobs/{lib.job_id}%2F..%2F..%2F..%2F..%2Fsecret.txt/original"):
        r = lib.client.get(path)
        assert r.status_code == 404, path
        assert "do not serve" not in r.text


def test_row_pointing_outside_the_library_is_not_served(fresh, add_job_row, tmp_path):
    # Even a corrupted database row must not turn into a path outside the data dir.
    s, client = fresh()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "original.pdf").write_bytes(b"%PDF outside")
    (outside / "job.json").write_text('{"original": "original.pdf"}')
    add_job_row(s, P, dir="../outside")
    assert client.get(f"/files/jobs/{P}/original").status_code == 404


def test_failed_job_original_is_still_downloadable(fresh, tmp_path):
    from ai_print_knowledge_server import inbox, worker

    s, client = fresh()
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"%PDF-1.4 but then nonsense")
    job_id = inbox.submit(s, junk, job_name="broken")
    worker.run(s, once=True)
    assert client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "failed"
    assert client.get(f"/files/jobs/{job_id}/original").content == junk.read_bytes()
    assert client.get(f"/files/jobs/{job_id}/document.pdf").status_code == 404
