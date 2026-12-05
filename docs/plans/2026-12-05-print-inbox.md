# Print Inbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A LAN printer named "Hermes Print Inbox" that any phone or computer prints to with no software installed; every job becomes searchable text and images that Hermes can query and turn into downloadable exports served by a LAN web portal.

**Architecture:** The system `ippeveprinter` runs natively on the host and drops each job into an `inbox/` folder through a tiny hook. A containerized worker turns inbox items into PDF, Markdown, images, captions and index rows (files are the truth, one SQLite file is the index). A containerized API serves the portal, downloads, and an MCP endpoint that Hermes uses through a skill.

**Tech Stack:** `ippeveprinter` (CUPS), Python 3.12, Docling, Tesseract, pypdfium2, NumPy/Pillow/img2pdf, SQLite (FTS5 + sqlite-vec), FastAPI + Jinja2 + HTMX, Python MCP SDK, Pandoc, WeasyPrint, openpyxl, Podman compose, launchd.

**Spec:** `docs/superpowers/specs/2026-12-05-print-inbox-design.md`. Read it first; section numbers below (§) refer to it.

## Global Constraints

- Discoverable by mDNS as `_ipp._tcp` and `_universal._sub._ipp._tcp`.
- Prints from Windows 10/11, macOS, iOS and Android through native print dialogs only; no client drivers or agents.
- Accepts `application/pdf`, `image/urf`, `image/pwg-raster`, `image/jpeg`.
- Preserves `job-name`, `requesting-user-name`, client IP/hostname and timestamp for every job.
- Keeps the original file, page and embedded image assets, structured Markdown and IPP metadata for every job.
- Export formats that must work: Markdown, PDF, DOCX, CSV, XLSX, JSON, HTML, zip bundle with original images.
- Ports: IPP 8631, portal 8630 (LAN), MCP 8632 (published on `127.0.0.1` only).
- Data root `PRINTINBOX_DATA` (default `~/PrintInbox`); database on the named volume `printinbox-db`, never on the bind mount.
- Python 3.12 in the container; every dependency pinned by a committed `uv.lock`.
- Document content is sent only to private or loopback addresses unless `ALLOW_REMOTE_INFERENCE=1`.
- All code lives under `print-inbox/` and `skills/print-inbox/` in this repo, on branch `feat/print-inbox` in a worktree.
- Nothing under `~/.hermes` is touched before Task 16. System installs, launchd changes and Hermes config edits need the owner's yes each time, with the command or diff shown first.
- Test command: `cd print-inbox && uv run pytest -q`. Run the full suite before every commit.
- Every task follows test-first order: write the listed tests, see them fail, implement, see them pass, commit.

## Review Focus

Failure modes the brief implies but does not spell out, most likely first. Each has a test in the task that owns the code.

1. **A Windows print arrives as raster with no text layer.** It must still be searchable by its words. → Task 10, `test_windows_pwg_is_searchable`.
2. **Someone prints while the containers or the GPU box are off.** The print must succeed, become searchable when the worker returns, and get captions when the GPU box returns. → Task 7, `test_queued_jobs_processed_in_order`; Task 12, `test_vision_down_job_stays_ready`.
3. **The printer restarts (IPP job ids go back to 1) or two files share a name.** No job may overwrite another. → Task 1, `test_same_name_twice_two_jobs`; Task 17, `test_restart_does_not_overwrite`.
4. **A 300-page document is printed.** Memory stays bounded, progress is visible, and the job finishes. → Task 17, `test_300_page_job`.
5. **An export is requested with pictures, in an unknown format, or citing an image that no longer exists.** Pictures are embedded, the error names the supported formats, and a missing image degrades to a note. → Task 14, `test_docx_embeds_images`, `test_unknown_format_lists_supported`, `test_missing_asset_is_noted`.

## File Structure

```
print-inbox/
  pyproject.toml  uv.lock  Containerfile  compose.yaml  .env.example
  frontend/
    ipp-hook.sh                 job hook: link payload, write meta.json, atomic rename
    run-ipp.sh                  rotate log, exec ippeveprinter with the decided flags
    install-macos.sh  uninstall-macos.sh
    local.print-inbox-ipp.plist.template
    local.print-inbox-stack.plist.template
  scripts/smoke.sh  scripts/install-hermes.sh
  docs/device-matrix.md
  src/printinbox/
    config.py      settings, private-address guard
    layout.py      paths and asset ids
    db.py          schema, migrations, connection
    jobs.py        claim, heartbeat, release, events
    clientmap.py   client address from the ippeveprinter log
    inbox.py       scan and intake
    raster.py      PWG and URF decoders
    normalize.py   any payload to document.pdf
    parse.py       Docling parse, OCR rules, pdfium fallback, title
    render.py      page renders and thumbnails
    assets.py      asset records
    markdown.py    asset links and caption blocks in document.md
    chunk.py       blocks to chunks
    index.py       chunk storage, keyword and hybrid search
    vlm.py  captions.py        vision client; caption queue
    embed.py  embeddings.py    embeddings client; embed queue
    pipeline.py    stage orchestration, job.json
    worker.py      loops
    export.py      exporters
    api/app.py  api/routes_jobs.py  api/routes_files.py  api/routes_exports.py  api/routes_ui.py
    api/templates/  api/static/
    mcp_server.py  tools
    cli.py         worker | serve | submit | reindex | reembed | backup | status
  tests/           mirrors src; fixtures in tests/fixtures/{source,captured,logs}
skills/print-inbox/SKILL.md
```

---

# Phase 0: Prove the front end

## Task 1: Job hook and run script

**Files:**
- Create: `print-inbox/frontend/ipp-hook.sh`, `print-inbox/frontend/run-ipp.sh`, `print-inbox/pyproject.toml`
- Test: `print-inbox/tests/frontend/test_ipp_hook.py`

**Interfaces:**
- Consumes: from `ippeveprinter`, `argv[1]` = spool file path and env `CONTENT_TYPE`, `IPP_JOB_ID`, `IPP_JOB_UUID`, `IPP_JOB_NAME`, `IPP_JOB_ORIGINATING_USER_NAME`, `IPP_DATE_TIME_AT_CREATION`; from us, env `PRINTINBOX_DATA`.
- Produces: `inbox/<id>/payload.<ext>` and `inbox/<id>/meta.json` with keys `id, received_at, ipp_job_id, ipp_job_uuid, job_name, user_name, content_type, spool_path, payload, size_bytes` (§6). `<id>` matches `^\d{8}T\d{6}Z-[0-9a-f]{8}$`. Extension map: `application/pdf→pdf`, `image/urf→urf`, `image/pwg-raster→pwg`, `image/jpeg→jpg`, anything else `→bin`.
- `run-ipp.sh` reads `PRINTINBOX_DATA`, `PRINTINBOX_PORT` (default 8631), `PRINTINBOX_FORMATS` (default the four formats), `PRINTINBOX_MDNS` (default `_print,_universal`; `off` disables advertising) and runs the flags fixed in §5.

- [ ] **Step 1: Write the failing tests** (each runs the hook with `subprocess` in a temp `PRINTINBOX_DATA`)

```python
def test_hook_creates_one_job_dir():      # one dir in inbox/, none named .tmp-*; payload bytes == spool bytes;
                                          # meta == {job_name:"Untitled", user_name:"chris", content_type:"application/pdf",
                                          #          ipp_job_id:1, payload:"payload.pdf", size_bytes:len(spool)} (+ id, received_at, …)
def test_hostile_job_name_is_valid_json(): # IPP_JOB_NAME='a"b\\c/../d\nx' -> json.loads ok; job_name == 'a"b\\c/../dx'; dir name matches the id pattern
def test_same_name_twice_two_jobs():       # same spool name and IPP_JOB_ID=1 twice -> 2 dirs, both payloads intact
def test_unknown_content_type_is_bin():    # CONTENT_TYPE=application/octet-stream -> payload.bin
def test_missing_spool_file_exits_nonzero_and_leaves_no_dir():
@pytest.mark.ipp                           # macOS only, needs ippeveprinter + ipptool
def test_real_printer_roundtrip():         # run-ipp.sh with PRINTINBOX_MDNS=off PRINTINBOX_PORT=18631; ipptool print-job.test
                                          # -> exactly 1 inbox job, content_type application/pdf, job_name "Untitled"
```

- [ ] **Step 2: Run** `cd print-inbox && uv run pytest tests/frontend -q` → fails (hook missing).
- [ ] **Step 3: Implement `ipp-hook.sh`** (POSIX `sh`, no Python): build `<id>` from `date -u` and 4 bytes of `/dev/urandom`; `mkdir inbox/.tmp-<id>`; `ln` the spool file to `payload.<ext>`, falling back to `cp`; write `meta.json` with a `json_escape` helper that drops bytes `\000-\037` and escapes `\` and `"`; `mv` to `inbox/<id>`; exit 0. Implement `run-ipp.sh`: if `logs/ippeveprinter.log` is over 20 MB move it to `.1`; `exec ippeveprinter … 2>>logs/ippeveprinter.log`.
- [ ] **Step 4: Run** the same command → all pass (the `ipp` test passes on the Mac).
- [ ] **Step 5: Commit** `feat(print-inbox): IPP job hook and run script`.

## Task 2: Device matrix (needs the owner and the four devices)

**Files:**
- Create: `print-inbox/docs/device-matrix.md`, `print-inbox/tests/fixtures/source/testpage.pdf`, `print-inbox/tests/fixtures/captured/*`, `print-inbox/tests/fixtures/logs/ippeveprinter-sample.log`

**Interfaces:**
- Produces: `testpage.pdf` (one Letter page: the line `PRINT INBOX TEST PAGE 7391`, a 3-column table with header `Item | Qty | Price`, one embedded bar-chart image at least 600 px wide); captured raster files named `<os>-<format>.<ext>`; a real `-v` log with at least one `Print-Job` and one `Send-Document` job. Later tasks use these as test oracles.

- [ ] **Step 1:** Ask the owner's yes to advertise a printer on the LAN, then run `frontend/run-ipp.sh` with defaults.
- [ ] **Step 2: Verify advertising.** `dns-sd -B _ipp._tcp,_universal local` lists `Hermes Print Inbox`; `ipptool -tv ipp://localhost:8631/ipp/print get-printer-attributes.test` shows `ipp-everywhere` and the four formats.
- [ ] **Step 3: Print `testpage.pdf` from each of Windows 10 or 11, macOS, iOS, Android** using only the built-in dialog. For each, record in `device-matrix.md`: found automatically (yes/no), format sent, operation used (`Print-Job` or `Create-Job`+`Send-Document`), `job_name`, `user_name`, client as shown in the log.
- [ ] **Step 4: Capture raster.** Restart with `PRINTINBOX_FORMATS=image/urf,image/pwg-raster`; print the test page again from each OS; copy the payloads to `tests/fixtures/captured/`. Copy the log to `tests/fixtures/logs/`.
- [ ] **Step 5: Gate.** All four OSes print successfully, and at least one `.urf` and one `.pwg` capture exist. If an OS cannot find the printer, try "add by address" `http://<host>.local:8631/ipp/print` and record it. If an OS cannot print at all, stop and bring the finding back before Phase 1 (the fallback is the PAPPL option in §3 D1).
- [ ] **Step 6: Commit** `test(print-inbox): device matrix results and captured fixtures`.

---

# Phase 1: Print a PDF, find its text, see it on the portal

## Task 3: Package scaffold, settings, layout

**Files:**
- Create: `print-inbox/src/printinbox/{__init__,config,layout}.py`; modify `print-inbox/pyproject.toml`
- Test: `print-inbox/tests/test_config.py`, `print-inbox/tests/test_layout.py`

**Interfaces:**
- Produces:
  - `config.Settings` with fields and env names: `data_dir` (`PRINTINBOX_DATA`, `/data`), `db_path` (`PRINTINBOX_DB`, `/var/lib/printinbox/index.sqlite`), `portal_base_url`, `vlm_base_url`, `vlm_model`, `vlm_api_key`, `embed_base_url`, `embed_model`, `embed_dim=768`, `allow_remote_inference=False`, `ocr_langs="eng"`, `max_job_bytes=500*2**20`, `max_pages=1000`, `portal_password=""`, `portal_admin_password=""`. Defaults for the inference fields are the values in §5.
  - `config.get_settings() -> Settings`
  - `config.assert_private_url(url: str, settings: Settings) -> None`, raising `config.RemoteInferenceBlocked`
  - `layout.inbox_dir(s) / exports_dir(s) / failed_dir(s) / logs_dir(s) -> Path`
  - `layout.job_dir(s: Settings, job_id: str) -> Path` → `data_dir/jobs/YYYY/MM/<job_id>` from the id's first six digits
  - `layout.asset_id(job_id: str, kind: str, seq: int) -> str` → `<job_id>-<letter><seq:04d>` with letters `page=p, thumb=t, figure=f, table=b, original=o, pdf=d`
  - `layout.parse_asset_id(asset_id: str) -> tuple[str, str, int]`

- [ ] **Step 1: Write the failing tests**

```python
def test_job_dir_from_id():        # job_dir(s, "20261205T153326Z-9f2c41aa") == s.data_dir/"jobs/2026/12/20261205T153326Z-9f2c41aa"
def test_asset_id_roundtrip():     # parse_asset_id(asset_id(j, "figure", 3)) == (j, "figure", 3); id endswith "-f0003"
def test_bad_asset_id_raises():    # parse_asset_id("../etc/passwd") -> ValueError
def test_private_urls_allowed():   # 192.168.1.71, 10.0.0.2, 127.0.0.1, localhost, host.containers.internal pass
def test_public_url_blocked():     # "https://api.example.com/v1" -> RemoteInferenceBlocked
def test_public_url_allowed_with_flag():
```

- [ ] **Step 2: Run** `uv run pytest tests/test_config.py tests/test_layout.py -q` → fails.
- [ ] **Step 3: Implement** with `pydantic-settings`; `uv add` the runtime dependencies named in §5 and commit `uv.lock`.
- [ ] **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): settings and layout`.

## Task 4: Database schema

**Files:**
- Create: `print-inbox/src/printinbox/db.py`
- Test: `print-inbox/tests/test_db.py`

**Interfaces:**
- Produces: `db.SCHEMA_VERSION = 1`; `db.connect(db_path: Path) -> sqlite3.Connection` (WAL, `busy_timeout=5000`, foreign keys on, `sqlite-vec` loaded, `row_factory=sqlite3.Row`); `db.migrate(conn) -> int`. Tables, columns and status values exactly as §6. Triggers keep `chunks_fts` in step with `chunks`; deleting a job cascades to assets, chunks, chunk_assets, events and removes its `chunks_vec` rows.

- [ ] **Step 1: Write the failing tests**

```python
def test_migrate_creates_all_tables():   # names ⊇ {jobs, assets, chunks, chunk_assets, chunks_fts, chunks_vec, exports, events, meta}
def test_migrate_is_idempotent():        # second call returns 1, no error
def test_fts_follows_chunks():           # insert chunk "quarterly revenue" -> MATCH 'revenue' finds it; delete -> gone
def test_vec_accepts_768_floats():
def test_delete_job_cascades():          # assets, chunks, fts and vec rows for the job are gone
def test_wal_mode():                     # PRAGMA journal_mode == "wal"
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): index schema`.

## Task 5: Intake, client address, job claiming

**Files:**
- Create: `print-inbox/src/printinbox/{jobs,clientmap,inbox}.py`
- Test: `print-inbox/tests/test_jobs.py`, `test_clientmap.py`, `test_inbox.py`

**Interfaces:**
- Consumes: Task 1 inbox contract; Task 3 `layout`; Task 4 `db`.
- Produces:
  - `clientmap.parse_log(lines: Iterable[str]) -> dict[str, str | None]` (spool path → client, `None` when ambiguous). Rule: an *op line* is `<client> Print-Job` or `<client> Send-Document` not followed by a status word (`successful-`, `client-error-`, `server-error-`). On each `Created job file "<path>"` line: if the pending op lines name exactly one distinct client, assign it and drop one pending entry; otherwise assign `None` and drop one.
  - `clientmap.ClientMap(log_path: Path, state_path: Path)` with `.lookup(spool_path: str) -> str | None` (reads from the saved offset; restarts from 0 if the file shrank)
  - `inbox.scan(s: Settings) -> list[Path]` (dirs with `meta.json`, no `.tmp-` prefix, oldest first)
  - `inbox.intake(conn, s, item: Path, clients: ClientMap) -> str` (moves the dir to `layout.job_dir`, renames `payload.*` to `original.*`, computes SHA-256, sets `duplicate_of`, writes `job.json`, inserts the row with status `received`, returns the job id)
  - `jobs.claim(conn, worker_id: str, statuses: tuple[str, ...]) -> str | None` (the single-statement lock in §9; increments `attempts`)
  - `jobs.heartbeat(conn, job_id, worker_id) -> None`; `jobs.release(conn, job_id, status: str, error: str | None = None) -> None`; `jobs.add_event(conn, job_id, stage: str, level: str, message: str) -> None`
  - `jobs.MAX_ATTEMPTS = 3`; `jobs.fail_permanently(conn, s, job_id, error) -> None` (status `failed`, writes `failed/<id>/error.txt`; the job dir stays where it is)

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_real_log():               # tests/fixtures/logs/ippeveprinter-sample.log -> every Created path maps to the client recorded in device-matrix.md
def test_parse_interleaved_is_none():    # two clients' op lines, then two Created lines -> both None
def test_parse_same_client_twice_ok():   # one client, two jobs -> both map to it
def test_lookup_resumes_and_handles_truncation():
def test_scan_ignores_tmp_and_incomplete():
def test_intake_moves_and_records():     # row fields == meta; original.pdf exists; inbox dir gone; job.json has the same id
def test_intake_marks_duplicate():       # same bytes twice -> second.duplicate_of == first.id
def test_claim_is_exclusive():           # two connections -> exactly one gets the id
def test_stale_lock_reclaimed():         # locked_at 16 min ago -> claim succeeds
def test_three_failures_fail_permanently():  # status failed, failed/<id>/error.txt exists, original still downloadable
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): intake, client map, job locking`.

## Task 6: Parse PDFs to Markdown and chunks

**Files:**
- Create: `print-inbox/src/printinbox/{parse,chunk}.py`
- Test: `print-inbox/tests/test_parse.py`, `test_chunk.py`

**Interfaces:**
- Produces:
  - `parse.Block(kind: Literal["heading","text","table","figure"], level: int, text: str, page_no: int, ref_seq: int | None)`
  - `parse.PageInfo(page_no: int, text_chars: int, ocr_used: bool, picture_coverage: float, ink: float)`
  - `parse.Figure(seq: int, page_no: int, bbox: tuple[float, float, float, float], path: Path, width: int, height: int)`; `parse.Table(seq, page_no, bbox, csv_path: Path, markdown: str)`
  - `parse.ParsedDoc(markdown: str, blocks: list[Block], pages: list[PageInfo], figures: list[Figure], tables: list[Table], engine: Literal["docling","pdfium-fallback"], title: str)`
  - `parse.parse_pdf(pdf: Path, out_dir: Path, *, job_name: str, force_ocr: bool, s: Settings, progress: Callable[[int, int], None] | None = None) -> ParsedDoc`: Docling in windows of 20 pages; Tesseract CLI OCR with `s.ocr_langs`; time limit 120 s + 30 s per page; on any Docling error or timeout calls `parse_pdf_fallback`; writes `docling.json` and `tables/tNNNN.csv`. Figures stay an empty list until Task 11.
  - `parse.parse_pdf_fallback(pdf, out_dir, *, job_name) -> ParsedDoc` (pypdfium2 text, one text block per page)
  - `parse.derive_title(job_name: str, markdown: str) -> str`: first Markdown heading if any; else `job_name` with a leading `"<App> - "` prefix removed and a file extension removed
  - `parse.ParseError` (message is shown to the user; `"encrypted"` and `"unreadable"` are the two fixed kinds)
  - `chunk.Chunk(seq, kind: Literal["text","table","image","page"], page_start, page_end, heading_path: str, content: str, asset_kind: str | None, asset_seq: int | None, linked: list[tuple[str, int]])`
  - `chunk.chunk_blocks(blocks: list[Block]) -> list[Chunk]`: limits in §6 (target 350 tokens, hard 500, tables whole to 1,500 then split by rows with the header repeated; 4 characters per token)

- [ ] **Step 1: Write the failing tests**

```python
def test_testpage_markdown():             # "PRINT INBOX TEST PAGE 7391" in markdown; a table row with "Item" "Qty" "Price"; engine == "docling"
def test_table_csv_written():             # tables/t0001.csv first row == ["Item","Qty","Price"]
def test_title_from_heading():            # derive_title("Microsoft Word - report.docx", "# Q3 Report\n…") == "Q3 Report"
def test_title_from_job_name():           # derive_title("Microsoft Word - report.docx", "plain") == "report"; ("Document","plain") == "Document"
def test_encrypted_pdf_raises():          # ParseError, "encrypted" in message
def test_garbage_file_raises():           # ParseError, "unreadable"
def test_docling_failure_falls_back():    # monkeypatch the Docling call to raise -> engine == "pdfium-fallback", text present
def test_progress_called_per_window():    # 45-page PDF -> progress(20,45), (40,45), (45,45)
def test_chunks_follow_headings():        # 3 headings -> >= 3 chunks, heading_path like "Report > Costs"
def test_no_chunk_over_hard_limit():      # all text chunks len(content) <= 2000
def test_big_table_split_repeats_header():
def test_chunk_pages():                   # page_start/page_end match the blocks they came from
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): PDF parsing and chunking`.

## Task 7: Pipeline, worker, keyword search

**Files:**
- Create: `print-inbox/src/printinbox/{normalize,index,pipeline,worker,cli}.py`
- Test: `print-inbox/tests/test_index.py`, `test_pipeline.py`, `test_worker.py`

**Interfaces:**
- Consumes: Tasks 3–6.
- Produces:
  - `normalize.NormalizeResult(page_count: int, raster_origin: bool)`; `normalize.normalize(original: Path, content_type: str, out_pdf: Path) -> NormalizeResult` (PDF: hard link and count pages; other types raise `normalize.UnsupportedFormat` until Task 10)
  - `index.write_chunks(conn, job_id: str, chunks: list[Chunk]) -> None` (replaces the job's chunks)
  - `index.Hit(chunk_id, job_id, job_name, title, printed_at, user, page, kind, heading, snippet, score, assets: list[dict])`; `index.SearchResult(mode: Literal["hybrid","keyword"], hits: list[Hit])`
  - `index.search(conn, s, query: str, *, limit=8, kinds=None, date_from=None, date_to=None, user=None, job_ids=None, include_duplicates=False, query_vec: list[float] | None = None) -> SearchResult` (keyword only when `query_vec` is `None`; user text is quoted so FTS operators in it cannot raise)
  - `pipeline.process_job(conn, s, job_id: str) -> None` (stages normalize → parse → chunk → index; each stage skipped when its output exists; status and events updated per stage; a duplicate job copies the first job's parse output)
  - `pipeline.write_manifest(job_dir: Path, manifest: dict) -> None` (temp file + rename)
  - `worker.run(s: Settings, *, once: bool = False) -> None` (poll every 2 s: intake all inbox items, then claim and process one job at a time, heartbeat every 30 s)
  - CLI: `printinbox worker [--once]`, `printinbox submit FILE [--name N] [--user U]` (creates an inbox item with the same contract as the hook)

- [ ] **Step 1: Write the failing tests**

```python
def test_pdf_end_to_end():                # submit testpage.pdf; worker.run(once=True); status == "ready";
                                          # job dir has original.pdf, document.pdf, document.md, docling.json, job.json;
                                          # search("7391").hits[0].job_id == id and .page == 1
def test_queued_jobs_processed_in_order():   # 3 inbox items before the worker starts -> all ready, events in received order
def test_parse_crash_then_retry():        # parse raises once -> status "received", attempts == 1; next run -> "ready"
def test_stage_outputs_not_recomputed():  # second process_job leaves document.md mtime unchanged
def test_duplicate_reuses_parse():        # same file twice -> parse called once, both ready
def test_unsupported_format_fails_clearly():  # a .urf before Task 10 -> status "failed", error mentions the format; original kept
def test_search_filters():                # user=, date_from=, job_ids= each narrow the hits
def test_search_collapses_duplicates():   # one hit by default; two with include_duplicates=True
def test_search_survives_operators():     # search('C++ (draft) "AND') returns without raising
def test_manifest_is_atomic():            # a reader never sees a partial job.json
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): pipeline, worker, keyword search`.

## Task 8: Portal, REST and file routes

**Files:**
- Create: `print-inbox/src/printinbox/api/{app,routes_jobs,routes_files,routes_ui}.py`, `api/templates/{base,index,job,search,status}.html`, `api/static/{app.css,htmx.min.js}`
- Test: `print-inbox/tests/api/test_jobs_api.py`, `test_files.py`, `test_ui.py`, `test_auth.py`

**Interfaces:**
- Consumes: `index.search`, `inbox`, `layout`, `db`.
- Produces: `api.app.create_app(s: Settings) -> FastAPI` exposing, from §8: pages `/`, `/jobs/{id}`, `/search`, `/status`; REST `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/markdown`, `GET /api/v1/jobs/{id}/chunks`, `GET /api/v1/jobs/{id}/assets`, `POST /api/v1/jobs`, `GET /api/v1/search`, `GET /api/v1/status`, `GET /healthz`; files `/files/jobs/{id}/original`, `/files/jobs/{id}/document.pdf`. Dependencies `require_view` and `require_admin` implement §8 "Access". CLI `printinbox serve` runs the app on `0.0.0.0:8630`.

- [ ] **Step 1: Write the failing tests** (FastAPI `TestClient`, a data dir with one processed job)

```python
def test_index_lists_job():               # GET / 200, contains the title, user and status badge
def test_jobs_api_shape():                # total == 1; job has job_id, job_name, title, user, client_host, printed_at, pages, status, caption_status, portal_url
def test_markdown_endpoint():             # contains "7391"
def test_original_download():             # bytes == original; content-type application/pdf
def test_unknown_ids_404():               # /files/jobs/nope/original and /api/v1/jobs/nope
def test_traversal_404():                 # /files/jobs/..%2F..%2Fetc/original -> 404, nothing outside data_dir read
def test_upload_creates_inbox_item():     # POST /api/v1/jobs multipart -> 202, one dir in inbox/
def test_search_endpoint_shape():         # keys mode, results[0].{chunk_id, job_id, page, kind, snippet, assets}
def test_view_password():                 # PORTAL_PASSWORD set -> 401 without credentials, 200 with
def test_admin_disabled_without_password():  # POST /api/v1/jobs/{id}/reprocess -> 403
def test_status_shows_manual_address():   # page contains ":8631/ipp/print"
def test_unfinished_job_polls():          # job card for a "parsing" job has hx-trigger "every 5s"
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): portal and REST API`.

## Task 9: Containers, macOS services, end-to-end smoke (needs the owner's yes)

**Files:**
- Create: `print-inbox/Containerfile`, `compose.yaml`, `.env.example`, `frontend/install-macos.sh`, `frontend/uninstall-macos.sh`, `frontend/local.print-inbox-ipp.plist.template`, `frontend/local.print-inbox-stack.plist.template`, `scripts/smoke.sh`
- Test: `print-inbox/tests/test_compose.py`

**Interfaces:**
- Produces: image `printinbox:local` (Python 3.12 slim + `pandoc`, `tesseract-ocr`, WeasyPrint's system libraries, fonts; `uv sync --frozen`); services, ports, volumes and limits exactly as §5; launchd labels `local.print-inbox-ipp` and `local.print-inbox-stack`. `install-macos.sh` prints what it will load and asks before `launchctl bootstrap`. `scripts/smoke.sh` exits 0 only if a test print becomes searchable.

- [ ] **Step 1: Write the failing test**

```python
def test_compose_contract():   # parse compose.yaml: api publishes "0.0.0.0:8630:8630" and "127.0.0.1:8632:8632";
                               # both services mount printinbox-db at /var/lib/printinbox; PRINTINBOX_DB is not under /data;
                               # worker has no published ports; a "linux-host" profile defines service ipp with network_mode host
```

- [ ] **Step 2: Run** → fails. **Step 3: Write** the Containerfile, compose file, plists and scripts. **Step 4: Run** → pass.
- [ ] **Step 5: Ask the owner** to approve: installing a compose provider (`brew install podman-compose`), and loading the two launchd agents. Show the commands first.
- [ ] **Step 6: Bring it up and verify.**
  - `podman compose up -d --build`, then `curl -s http://localhost:8630/healthz` → `ok`
  - `frontend/install-macos.sh`, then `launchctl list | grep print-inbox` → two lines
  - `scripts/smoke.sh` → prints `READY` and `1 hit for 7391` within 120 s
  - `dns-sd -B _ipp._tcp,_universal local` → `Hermes Print Inbox`
  - From another LAN device, `http://<host>.local:8630/` shows the test job; `curl http://<LAN-IP>:8632/mcp` from that device is refused
- [ ] **Step 7: Phase 1 gate.** Print a PDF from the Mac and the iPhone; both appear on the portal with the right job name, user and client and are found by search.
- [ ] **Step 8: Commit** `feat(print-inbox): containers and macOS services`.

---

# Phase 2: Raster jobs and OCR

## Task 10: PWG and URF decoding, normalization, OCR rules

**Files:**
- Create: `print-inbox/src/printinbox/raster.py`; modify `normalize.py`, `parse.py`, `pipeline.py`
- Test: `print-inbox/tests/test_raster.py`, `test_normalize.py`, `test_ocr_rules.py`

**Interfaces:**
- Produces:
  - `raster.sniff(path: Path) -> Literal["pdf","pwg","urf","jpeg","unknown"]` by magic bytes (`%PDF`, `RaS2`, `UNIRAST\0`, `\xff\xd8`); the pipeline trusts this over the declared content type
  - `raster.RasterPage(width: int, height: int, dpi: int, mode: Literal["1","L","RGB"], image: PIL.Image.Image)`
  - `raster.iter_pages(path: Path, *, max_dpi: int = 300) -> Iterator[RasterPage]`: streaming, a band of rows at a time; input above `max_dpi` is reduced by an integer factor while decoding. Formats per PWG 5102.4 (PWG Raster) and Apple Raster as read by libcups; the captured fixtures are the oracle.
  - `raster.RasterError`
  - `normalize.normalize` now handles `pwg`, `urf`, `jpeg`: builds `document.pdf` with `img2pdf`, page size from pixel size and dpi, written to a temp name then renamed; returns `raster_origin=True`
  - `parse.ink_coverage(image: PIL.Image.Image) -> float`
  - OCR rules from §9: `force_ocr=True` when `raster_origin`; otherwise a page with under 40 text characters and ink over 0.5 % is OCR'd; a blank page yields no blocks

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("fixture", captured("*.urf") + captured("*.pwg"))
def test_decodes_captured_page(fixture):  # 1 page; size within 1 % of Letter or A4 at its dpi;
                                          # mean abs difference vs pdfium render of testpage.pdf at the same size < 12 (0–255)
def test_truncated_file_raises_and_leaves_no_pdf():   # fixture cut at 60 % -> RasterError; out_pdf and temp files absent
def test_600dpi_reduced_to_300():
def test_gray_and_bilevel_modes():        # synthetic 8-bit gray and 1-bit pages decode to "L" and "1"
def test_decode_memory_bounded():         # synthetic 600 dpi Letter RGB page: tracemalloc peak < 200 MB
def test_jpeg_becomes_one_page_pdf():
def test_sniff_beats_declared_type():     # a PDF declared application/octet-stream is treated as PDF
def test_windows_pwg_is_searchable():     # Review Focus 1: submit the captured Windows .pwg -> status "ready", ocr_used == 1, search("7391") hits
def test_image_only_pdf_page_is_ocrd():   # PDF made from a page image -> text found, PageInfo.ocr_used True
def test_text_pdf_not_ocrd():             # testpage.pdf -> ocr_used False on every page
def test_blank_page_has_no_chunks():
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass.
- [ ] **Step 5: Verify live.** Rebuild the containers; print the test page from Windows and from Android; both become searchable.
- [ ] **Step 6: Commit** `feat(print-inbox): raster decoding and OCR`.

---

# Phase 3: Images, captions, semantic search

## Task 11: Page renders, figures, tables, asset links

**Files:**
- Create: `print-inbox/src/printinbox/{render,assets,markdown}.py`; modify `parse.py`, `chunk.py`, `pipeline.py`, `api/routes_files.py`, `api/routes_ui.py`, `api/templates/{index,job}.html`
- Test: `print-inbox/tests/test_render.py`, `test_assets.py`, `test_markdown.py`, `tests/api/test_assets_api.py`

**Interfaces:**
- Produces:
  - `assets.AssetRecord(kind, page_no, seq, path: str, mime, sha256, width, height, bbox: tuple | None, caption_status: str = "none")`
  - `assets.register(conn, job_id: str, records: list[AssetRecord]) -> list[str]` (returns asset ids; replaces the job's assets of those kinds)
  - `assets.get(conn, asset_id: str) -> sqlite3.Row | None`; `assets.path(s, row) -> Path`
  - `render.render_pages(pdf: Path, job_dir: Path, *, dpi: int = 150) -> list[AssetRecord]` (WebP quality 80 in `pages/`, 320 px wide in `thumbs/`)
  - `parse.parse_pdf` now fills `figures` (PNG crops in `figures/`) and `PageInfo.picture_coverage`, and puts a `figure` block where each picture sits in reading order
  - `markdown.link_assets(markdown: str, figures: list[Figure], job_id: str) -> str` (the n-th image placeholder becomes `![](asset://<asset_id>)`)
  - `markdown.apply_caption(markdown: str, asset_id: str, caption: str, description: str) -> str` (fills the alt text and adds or replaces the quoted description block under the image; calling it twice gives the same text)
  - `chunk.chunk_blocks` records linked figures in `Chunk.linked`; `index.write_chunks` writes `chunk_assets`; table chunks carry their table's `asset_id`
  - Routes: `GET /files/assets/{asset_id}` with optional `?w=<64..2000>`; job cards show `thumbs/p0001`; job page gains the Pages and Images tabs

- [ ] **Step 1: Write the failing tests**

```python
def test_pages_and_thumbs():              # testpage.pdf -> 1 page asset + 1 thumb; thumb width == 320; both WebP
def test_figure_and_table_assets():       # >= 1 figure (width >= 600) and 1 table asset whose CSV header is Item,Qty,Price
def test_markdown_has_asset_link():       # "asset://<job>-f0001" in document.md, at the chart's place in reading order
def test_apply_caption_idempotent():
def test_chunk_links_figure():            # the chunk around the chart has a chunk_assets row for f0001
def test_search_hit_carries_assets():     # search("PRINT INBOX").hits[0].assets[0].asset_id endswith "f0001"
def test_asset_route_and_resize():        # /files/assets/<id>?w=320 -> image 320 px wide; ?w=99999 -> 422
def test_asset_route_rejects_bad_id():    # "../x" -> 404
def test_repeated_logo_same_sha():        # 3-page PDF with one logo per page -> 3 figure assets, 1 distinct sha256
def test_index_card_has_thumbnail():
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): page renders, figures, asset links`.

## Task 12: Vision captions and the transcription fallback

**Files:**
- Create: `print-inbox/src/printinbox/{vlm,captions}.py`; modify `worker.py`, `pipeline.py`
- Test: `print-inbox/tests/test_vlm.py`, `test_captions.py`

**Interfaces:**
- Produces:
  - `vlm.Caption(caption: str, description: str, visible_text: str, kind: str)`
  - `vlm.VisionClient(s: Settings, transport: httpx.BaseTransport | None = None)` with `.caption(image: Path, *, context: str) -> Caption`, `.transcribe_page(image: Path) -> str`, `.healthy() -> bool`; raises `vlm.VisionUnavailable`; calls `config.assert_private_url` before any request; sends JPEG, longest side at most 1568 px; 120 s timeout; on a reply that is not valid JSON, one retry asking for JSON only, then the raw text is used as `description`
  - `captions.BACKOFF_S = [60, 300, 1800]`, then 7200 until 24 h after the first attempt
  - `captions.select_targets(conn, job_id: str, doc: ParsedDoc) -> None` (thresholds in §9: 96 px, 1.5 % of the page, whole page at 35 % picture coverage, 60 per job, the rest `skipped`)
  - `captions.run_once(conn, s, client: VisionClient, *, now: Callable[[], datetime] = …) -> int` (one due asset: caption it, copy the result to every asset with the same SHA-256 in the job, update `document.md` through `markdown.apply_caption`, insert the `image` or `page` chunk, recompute the job's `caption_status`)
  - `pipeline`: after OCR, a page with ink over 2 % and under 40 characters is sent to `transcribe_page`; its text becomes a `page` chunk; if the client is unavailable the page is queued as a caption target instead
  - `worker.run` gains a caption loop that calls `captions.run_once` between jobs

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport`; injected clock)

```python
def test_caption_success_updates_everything():   # asset caption/description/visible_text/kind set; document.md alt text set;
                                                 # search("bar chart").hits[0].kind == "image" and carries the asset
def test_bad_json_retries_then_keeps_text():
def test_vision_down_job_stays_ready():          # Review Focus 2: status "ready", asset "pending", caption_next_at == now + 60 s
def test_backoff_then_failed():                  # clock advanced past 24 h -> asset "failed", job caption_status "failed" or "partial"
def test_same_image_captioned_once():            # 3 logo assets -> 1 HTTP request, 3 captions
def test_small_figure_not_selected():            # 64x64 figure -> caption_status "none"
def test_cap_of_60():                            # 61 eligible figures -> 60 pending (the largest), 1 skipped
def test_image_resized_before_send():            # posted image longest side <= 1568
def test_public_endpoint_blocked():              # VLM_BASE_URL public -> RemoteInferenceBlocked, zero requests made
def test_picture_heavy_page_is_captioned():      # coverage 0.5 -> a page asset is pending
def test_transcription_fallback():               # handwriting-like page: OCR gives 10 chars -> transcribe_page called once, page chunk content == reply
def test_caption_does_not_block_next_job():      # a pending caption queue and a new inbox item -> the new job reaches "ready" first
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass.
- [ ] **Step 5: Verify live** against LM Studio: print the test page; within a few minutes the chart has a caption on the portal's Images tab and `search?q=bar chart` returns it.
- [ ] **Step 6: Commit** `feat(print-inbox): vision captions and page transcription`.

## Task 13: Embeddings and hybrid search

**Files:**
- Create: `print-inbox/src/printinbox/{embed,embeddings}.py`; modify `index.py`, `worker.py`, `cli.py`, `api/routes_jobs.py`
- Test: `print-inbox/tests/test_embed.py`, `test_hybrid.py`

**Interfaces:**
- Produces:
  - `embed.EmbedClient(s, transport=None)` with `.embed(texts: list[str], *, kind: Literal["document","query"]) -> list[list[float]]` (prefixes `search_document: ` / `search_query: `; private-address guard; raises `embed.EmbedUnavailable`), `.healthy() -> bool`
  - `embeddings.run_once(conn, s, client, *, batch: int = 32) -> int` (embeds pending chunks, writes `chunks_vec`, updates `embed_status`); refuses with `embeddings.DimensionMismatch` when the returned size differs from `meta.embed_dim`
  - `index.search(..., query_vec=…)` does the fusion in §6 (50 + 50, reciprocal rank fusion with k = 60)
  - `index.search_text(conn, s, client: EmbedClient | None, query: str, **filters) -> SearchResult` (embeds the query; on `EmbedUnavailable` returns keyword results with `mode="keyword"`). The API and, later, the MCP tools call this.
  - CLI `printinbox reembed` (clears `chunks_vec`, sets every chunk to pending, stores the new model and size in `meta`)
  - `worker.run` gains an embed loop

- [ ] **Step 1: Write the failing tests** (fake client returning hand-made vectors)

```python
def test_prefixes_sent():
def test_fusion_prefers_double_hits():     # a chunk first in both lists ranks first
def test_semantic_only_match_found():      # query shares no words with the chunk; found in hybrid, absent in keyword
def test_endpoint_down_falls_back():       # mode == "keyword", hits still returned
def test_dimension_mismatch_is_refused():  # 384-float reply -> DimensionMismatch; chunks_vec unchanged
def test_reembed_resets():
def test_filters_apply_to_vector_side():   # user= filter removes a vector-only hit from another user
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): embeddings and hybrid search`.

---

# Phase 4: Hermes and exports

## Task 14: Export engine, export routes and pages

**Files:**
- Create: `print-inbox/src/printinbox/export.py`, `api/routes_exports.py`, `api/templates/{exports,export}.html`, `api/static/print.css`; modify `api/app.py`, `api/templates/job.html`
- Test: `print-inbox/tests/test_export.py`, `tests/api/test_exports_api.py`

**Interfaces:**
- Produces:
  - `export.SUPPORTED_FORMATS = ("md","html","pdf","docx","txt","csv","xlsx","json","zip","odt","epub","rtf","rst","latex","pptx")`
  - `export.Sheet(name: str, columns: list[str], rows: list[list])`
  - `export.ExportRequest(format: str, title: str, content: str | None = None, sheets: list[Sheet] | None = None, data: Any = None, source_job_ids: list[str] = [], include_assets: Literal["none","referenced","all"] = "referenced", include_originals: bool = False, filename: str | None = None, request: str | None = None, created_by: Literal["hermes","portal"] = "hermes")`
  - `export.ExportResult(export_id: str, filename: str, format: str, size_bytes: int, download_url: str, portal_url: str)`
  - `export.create_export(conn, s, req: ExportRequest) -> ExportResult`; `export.export_print(conn, s, job_id: str, format: str, include_assets="referenced", include_originals=False, created_by="hermes") -> ExportResult`; `export.publish_file(conn, s, filename: str, data: bytes, title: str, source_job_ids: list[str] = []) -> ExportResult` (limit 100 MB)
  - `export.UnsupportedFormat` (message lists `SUPPORTED_FORMATS` and mentions `publish_file`); `export.ExportError`
  - `export.safe_filename(title: str, ext: str) -> str` (lowercase, hyphens, at most 80 characters, never empty, never a path)
  - Engines and inputs per the format table in §7. `asset://` links are resolved through `assets`; a link whose asset is missing is replaced by the text `[missing image: <asset_id>]`.
  - Routes: `GET/POST /api/v1/exports`, `GET /api/v1/exports/{id}`, `DELETE /api/v1/exports/{id}` (admin), `GET /files/exports/{export_id}/{filename}` (attachment); pages `/exports`, `/exports/{id}`; quick-export buttons on the job page call `export_print` with `created_by="portal"`

- [ ] **Step 1: Write the failing tests**

```python
def test_docx_embeds_images():            # Review Focus 5: content with one asset:// image -> the .docx zip has an entry under word/media/
def test_pdf_has_text_and_image():        # starts with %PDF; pdfium text contains the title; page has >= 1 image object
def test_html_is_self_contained():        # contains "data:image", no asset:// left
def test_zip_bundle():                    # export.md + images/<file> that the md links to + manifest.json; originals/ only when asked
def test_md_with_assets_is_zip():         # format "md", referenced assets -> filename endswith ".zip"
def test_csv_from_sheets():               # BOM present; rows equal
def test_csv_from_content_table():        # no sheets, content has a GFM table -> rows equal the table
def test_xlsx_two_sheets():               # openpyxl reads both names and a cell value
def test_json_roundtrip():
def test_pandoc_longtail_format():        # format "odt" -> file starts with PK and mimetype is opendocument text
def test_unknown_format_lists_supported():   # "xyz" -> UnsupportedFormat; message contains "docx" and "publish_file"
def test_missing_asset_is_noted():        # asset://nope -> export succeeds; output text contains "[missing image: nope]"
def test_filename_is_safe():              # title "../../Q3: Résumé 📄" -> no slash, no "..", ends with the extension
def test_export_print_whole_document():   # docx contains the document's first heading
def test_publish_file_roundtrip_and_limit():
def test_download_url_and_route():        # download_url startswith s.portal_base_url; GET returns the bytes with Content-Disposition attachment
def test_exports_page_lists_it():         # /exports shows title, format, the request text and a download link
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass. **Step 5: Commit** `feat(print-inbox): export engine and exports portal`.

## Task 15: MCP server

**Files:**
- Create: `print-inbox/src/printinbox/mcp_server.py`; modify `cli.py` (`serve` also starts MCP on 8632)
- Test: `print-inbox/tests/test_mcp.py`

**Interfaces:**
- Consumes: `index.search_text`, `assets`, `export`, `db`.
- Produces: `mcp_server.build_server(s: Settings) -> FastMCP` named `printinbox`, served over streamable HTTP at `/mcp` on port 8632, with exactly these tools, parameters, defaults and return shapes from §7: `search_prints`, `list_prints`, `get_print`, `get_asset`, `create_export`, `export_print`, `publish_file`, `list_exports`, `inbox_status`. Each tool's description is one sentence saying when to use it. Errors are returned as short messages (`No print with id <id>`), never tracebacks.

- [ ] **Step 1: Write the failing tests** (in-process MCP client session)

```python
def test_tool_names():                    # set(names) == the nine above
def test_search_prints_shape():           # mode + results[0] keys per §7; limit=100 is clamped to 25
def test_get_print_paginates():           # max_chars=500 -> next_cursor; joining all pages == document.md; asset:// links kept
def test_get_asset_table_rows():          # table asset -> columns == ["Item","Qty","Price"]
def test_get_asset_with_image():          # returns an image content block, longest side <= 1568
def test_create_export_link_works():      # download_url fetched through the API app -> 200
def test_export_print_tool():
def test_publish_file_base64():
def test_unknown_job_message():           # "No print with id nope"; no "Traceback"
def test_inbox_status_keys():
```

- [ ] **Step 2: Run** → fails. **Step 3: Implement.** **Step 4: Run** → pass.
- [ ] **Step 5: Verify live.** Rebuild; `curl -s -X POST http://127.0.0.1:8632/mcp …initialize…` answers on the Mac and is refused from another LAN device.
- [ ] **Step 6: Commit** `feat(print-inbox): MCP tools for Hermes`.

## Task 16: Hermes skill and registration (needs the owner's yes)

**Files:**
- Create: `skills/print-inbox/SKILL.md`, `skills/print-inbox/tests/test_skill.py`, `print-inbox/scripts/install-hermes.sh`

**Interfaces:**
- Consumes: the nine MCP tools.
- Produces: skill front matter `name: print-inbox`, `description: Use when the user asks about documents they printed, the print inbox, or wants a file made from printed documents.` Body: the workflow and rules in §7 "Prompt-to-export workflow". `install-hermes.sh` copies the skill to `~/.hermes/skills/productivity/print-inbox/` and prints the YAML block to add; it does not edit `config.yaml` itself.

- [ ] **Step 1: Write the failing test**

```python
def test_skill_front_matter_and_tools():  # name == "print-inbox"; description starts with "Use when";
                                          # body names every one of the nine tools; body contains "download_url"
```

- [ ] **Step 2: Run** → fails. **Step 3: Write `SKILL.md` and the script.** **Step 4: Run** → pass.
- [ ] **Step 5: Ask the owner** to approve the config change. Show the diff: the `mcp_servers.printinbox` block from §7 added to `~/.hermes/config.yaml` (default profile only).
- [ ] **Step 6: Apply.** Copy `config.yaml` to `config.yaml.bak-printinbox-<date>`; add the block; run `scripts/install-hermes.sh`; `hermes mcp list` shows `printinbox`; restart with `launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway`. Record `hermes prompt-size` before and after.
- [ ] **Step 7: Prompt test.** `hermes chat -q "Find the page I printed that mentions 7391 and give me a Word file of it"` → the reply contains a URL starting `http://` and containing `:8630/files/exports/`; `curl -sI <url>` → `200` and a Word content type; the file is listed on `/exports`. Repeat with "as a spreadsheet of the table" → an `.xlsx` whose first row is `Item, Qty, Price`.
- [ ] **Step 8: Commit** `feat(print-inbox): Hermes skill and install script`.

---

# Phase 5: Hardening

## Task 17: Operations, limits, load

**Files:**
- Modify: `print-inbox/src/printinbox/{cli,worker,pipeline}.py`, `api/routes_jobs.py`, `api/templates/status.html`
- Test: `print-inbox/tests/test_ops.py`, `tests/test_load.py` (marked `slow`)

**Interfaces:**
- Produces:
  - CLI `printinbox reindex` (rebuilds every table from `jobs/**/job.json` and the files beside it; captions are read back from `job.json`, embeddings are set to pending), `printinbox backup` (SQLite online backup to `backups/index-YYYYMMDD.sqlite`, keeps 14), `printinbox status`
  - `worker.run`: nightly backup at 03:30 local; pauses processing while free space under `data_dir` is below 2 GB
  - `pipeline`: a payload over `max_job_bytes` fails with a plain message and keeps the original; pages beyond `max_pages` get fallback text only and the job records it
  - Admin routes wired: `POST /api/v1/jobs/{id}/reprocess` (clears derived files and rows, status `received`), `POST /api/v1/jobs/{id}/recaption` (sets `skipped` and `failed` assets to pending), `DELETE /api/v1/jobs/{id}` (removes the job dir and all rows; exports stay)
  - `/status` shows every field of `inbox_status` plus worker heartbeat age and the per-OS "add this printer" steps

- [ ] **Step 1: Write the failing tests**

```python
def test_reindex_rebuilds_search():       # delete the DB; reindex over 3 job dirs -> same search hits and captions as before
def test_backup_is_readable_and_pruned(): # backup opens, jobs count matches; 15th backup removes the oldest
def test_restart_does_not_overwrite():    # Review Focus 3: hook run twice with IPP_JOB_ID=1 and the same spool name, then worker -> 2 ready jobs, 2 originals
def test_oversize_job_fails_clearly():    # error mentions the limit; original downloadable
def test_low_disk_pauses_worker():        # free space mocked to 1 GB -> no job claimed; /api/v1/status disk warning true
def test_delete_job_removes_everything_but_exports():
def test_reprocess_and_recaption():
@pytest.mark.slow
def test_300_page_job():                  # Review Focus 4: generated 300-page PDF -> "ready"; progress events for each 20-page window;
                                          # worker peak RSS < 3 GB; total time under 120 s + 30 s per page
@pytest.mark.slow
def test_five_jobs_at_once():             # 5 submits within one second -> 5 ready; no "database is locked" in the log
```

- [ ] **Step 2: Run** `uv run pytest -q -m "not slow"` then `-m slow` → fails. **Step 3: Implement.** **Step 4: Run** both → pass.
- [ ] **Step 5: Final gate.** Repeat the device matrix on the finished system: from each of the four OSes print the test page and one real mixed document; each appears on the portal with thumbnail, metadata and captions; each is found by a Hermes prompt; one Hermes export per format in Global Constraints downloads from another LAN device. Record the results in `docs/device-matrix.md`.
- [ ] **Step 6: Commit** `feat(print-inbox): operations, limits and load tests`.

---

## Roadmap at a glance

| Phase | Tasks | You can then |
|---|---|---|
| 0 Prove the front end | 1–2 | See all four OSes find and print to the printer; real payloads captured |
| 1 MVP | 3–9 | Print a PDF from Mac or iPhone, search its text, open it on the portal |
| 2 Raster and OCR | 10 | Print from Windows and Android and search the words |
| 3 Multimodal | 11–13 | See page thumbnails and figures, search by what a picture shows, search by meaning |
| 4 Hermes and exports | 14–16 | Ask Hermes for a document in any listed format and get a download link |
| 5 Hardening | 17 | Rebuild, back up, survive big and concurrent jobs |

Each phase ends in working software, so the phases can be run as separate plans in order.
