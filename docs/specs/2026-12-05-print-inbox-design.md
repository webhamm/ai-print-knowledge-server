# Print Inbox: IPP Virtual Printer → Hermes Knowledge Store — Design

Date: 2026-12-05
Status: proposed, awaiting review
Plan: `docs/superpowers/plans/2026-12-05-print-inbox.md`

## 1. What this is

A network printer called **Hermes Print Inbox**. Any phone or computer on the
LAN prints to it with the normal print dialog. Nothing comes out on paper.
Each print job is kept (original file, page images, figures, structured
Markdown, job metadata), indexed for search, and exposed to Hermes through MCP
tools. Hermes can search and read the printed documents, write a new document
from them in a requested format, and hand back a download link served by a
small LAN web portal.

Four parts, each replaceable on its own:

| Part | Runs | Job |
|---|---|---|
| IPP front end | natively on the host | Be a compliant IPP Everywhere / AirPrint printer; drop each job into `inbox/` |
| Worker | container | Turn an inbox item into PDF, Markdown, images, captions, chunks, index rows |
| API | container | LAN portal (port 8630), REST API, file downloads, and the Hermes MCP endpoint (port 8632, localhost only) |
| Hermes skill + MCP entry | `~/.hermes` | Teach Hermes when and how to use the tools |

## 2. Facts checked on this machine (2026-12-05)

These were measured, not assumed.

- macOS 27.2 ships `/usr/bin/ippeveprinter`, `ipptool`, `ippfind` and `dns-sd`.
- `ippeveprinter -c <command>` ran the command for a printed PDF and passed
  the spool file path as `argv[1]`. Environment received:
  `CONTENT_TYPE`, `IPP_JOB_ID`, `IPP_JOB_NAME`, `IPP_JOB_ORIGINATING_USER_NAME`,
  `IPP_JOB_UUID`, `IPP_DATE_TIME_AT_CREATION`, `IPP_DOCUMENT_FORMAT_SUPPLIED`.
- The client address is **not** in the environment. With `-v` it is in the
  stderr log: a line `<client> Print-Job …` followed by
  `Created job file "<path>" …`.
- With `-f application/pdf,image/urf,image/pwg-raster,image/jpeg` the printer
  reports `ipp-features-supported = ipp-everywhere`, those four formats, and a
  `urf-supported` value. It lists `Create-Job`, `Send-Document`, `Print-Job`,
  `Validate-Job`, `Get-Printer-Attributes`, and offers `ipp` and `ipps` URIs.
- IPP job ids restart at 1 each time `ippeveprinter` starts.
- The default DNS-SD subtype is `_print` only; `_universal` must be asked for
  with `-r _print,_universal`.
- macOS has no filter that turns PWG or Apple raster back into PDF
  (`cupsfilter` failed both ways without a printer definition).
- Docker is not installed. Podman 6.1.4 is installed with a running machine
  (4 CPUs, 8 GiB, applehv).
- Hermes v0.23.3 has **no document knowledge store**. Its memory is two short
  note files (2,200 and 1,375 characters); `hermes memory` plugs in an
  external memory provider, not a document index.
- LM Studio at `http://192.168.1.71:11434/v1` serves
  `qwen/qwen3.8-27b` (loaded, vision-capable, type `vlm`) and
  `text-embedding-nomic-embed-text-v1.5` (embeddings, loads on demand).
- Ports 8630, 8631 and 8632 are free on the Mac.

## 3. Decisions

### D1. IPP listener: `ippeveprinter`, not CUPS, not a hand-written server

| Option | Verdict | Why |
|---|---|---|
| **`ippeveprinter` + job hook** | **Chosen** | It is the PWG reference IPP Everywhere printer, the thing client vendors test against. It registers itself with Bonjour/Avahi, takes PDF, URF, PWG raster and JPEG, and runs a command per job. Already on the Mac. Verified above. |
| CUPS shared queue + custom backend | Rejected | Needs a PPD and a backend, a large config surface, and cupsd in a container cannot advertise over mDNS on macOS. Backends and PPDs are being removed in CUPS 3. Its one advantage (filters convert everything to PDF) we replace with a small decoder (D4). |
| PAPPL printer application (C) | Rejected for now | Production-grade, but a C project; too much for what is a file drop. Revisit only if `ippeveprinter` proves unstable. |
| Own Python/Node/Go IPP server | Rejected | We would have to re-implement about sixty printer attributes and each OS's quirks; high risk of "works on Mac, fails on Windows". |

`ippeveprinter` is sample-grade code. Two things contain that risk: launchd
restarts it if it exits, and the hook does almost nothing (D3), so the printer
is never busy for more than a few milliseconds per job.

### D2. The IPP front end runs on the host network, not in a container

On macOS a container cannot send multicast DNS, and published ports hide the
client's address behind the VM gateway. The brief requires discovery and
client IP, so on macOS the front end is a launchd agent running the system
`ippeveprinter`. On a Linux host the same front end runs in a container with
`network_mode: host` and the host's Avahi; that is a compose profile, not a
redesign. Everything behind the `inbox/` folder is identical on both.

### D3. Hand-off is a folder, and the hook is trivial

The hook clones the spool file (copy-on-write where the filesystem offers it, a plain copy otherwise; never a hard link, which a reused spool name could rewrite) into
`inbox/.tmp-<id>/`, writes `meta.json`, then renames the folder to
`inbox/<id>/`. A rename is atomic, so the worker never sees half a job.
Printing keeps working when the worker, the GPU box or the containers are
down; jobs wait in `inbox/`.

### D4. Raster jobs are decoded by our own code

PWG Raster (PWG 5102.4) and Apple Raster (URF) are small, stable formats:
a page header plus run-length-encoded lines. A streaming decoder in the worker
turns each page into an image and builds a PDF. Reasons: no native tool on
macOS, cups-filters binary names differ across distro versions, and a decoder
is fully testable against captured real jobs.

### D5. The "Hermes knowledge store" is this library, attached by MCP

Since Hermes has no document store, the store is ours: files on disk as the
source of truth, plus one SQLite index (full-text, vectors, asset manifest).
Hermes reaches it through an MCP server registered in `~/.hermes/config.yaml`
and a skill that teaches the workflow. The bundled optional skill `qmd`
(local Markdown search) was considered and rejected as the store: it indexes
Markdown only and has no asset manifest, job metadata or export registry.
The layout keeps every `document.md` as a plain file, so `qmd` or Obsidian can
still read the same folder.

### D6. Files are the truth; the database is a rebuildable index

Every job folder holds a complete `job.json` manifest. `printinbox reindex`
rebuilds the whole database from the job folders. The database lives on a
named volume (inside the VM's own filesystem) because SQLite's WAL mode is
unsafe on the macOS-to-VM shared mount; a nightly `.backup` copy goes to the
host folder.

### D7. Text first, pictures second

A job becomes searchable as soon as text is parsed. Image captions and
embeddings are separate, retryable stages that fill in afterwards. A slow or
absent GPU box delays captions; it never blocks a print.

### D8. Vision and embeddings over the OpenAI-compatible API

`/v1/chat/completions` with image input and `/v1/embeddings`. LM Studio,
Ollama (`/v1`) and hosted providers all speak it, so the provider is three
environment variables. Default: the already-loaded `qwen/qwen3.8-27b` for
vision (no second model competing for VRAM) and
`text-embedding-nomic-embed-text-v1.5` for embeddings.

## 4. Architecture and data flow

```mermaid
flowchart LR
  subgraph C["Clients (no software installed)"]
    W[Windows 10/11]
    M[macOS]
    I[iOS / iPadOS]
    A[Android]
  end

  subgraph H["Host, native (launchd)"]
    B["Bonjour / Avahi<br/>_ipp._tcp + _print,_universal"]
    P["ippeveprinter :8631<br/>ipp://HOST.local:8631/ipp/print"]
    K["ipp-hook.sh<br/>(link file, write meta.json, rename)"]
  end

  subgraph D["~/PrintInbox (host disk)"]
    IN[inbox/]
    J[jobs/YYYY/MM/ID/]
    EX[exports/]
    LG[logs/ippeveprinter.log]
  end

  subgraph S["Podman containers"]
    WK["worker<br/>normalize → parse → render →<br/>chunk → index → caption → embed"]
    API["api<br/>portal + REST + files :8630 (LAN)<br/>MCP :8632 (127.0.0.1)"]
    DB[("index.sqlite<br/>FTS5 + sqlite-vec<br/>named volume")]
  end

  G["GPU box (LM Studio)<br/>vision + embeddings"]
  HG["Hermes gateway<br/>skill: print-inbox"]
  U["LAN browser"]

  W & M & I & A -. "mDNS discovery" .-> B
  W & M & I & A -- "IPP: PDF / URF / PWG / JPEG" --> P
  P --> K --> IN
  P -. "-v log (client address)" .-> LG
  IN --> WK
  LG -.-> WK
  WK --> J
  WK <--> DB
  WK -- "images, text" --> G
  API <--> DB
  API --> J
  API <--> EX
  HG -- "MCP tools" --> API
  U -- "browse, download" --> API
```

Life of one print job:

1. **Discover.** The client finds `Hermes Print Inbox` by mDNS and reads its
   capabilities with `Get-Printer-Attributes`.
2. **Submit.** The client sends PDF if it can, otherwise URF (Apple), PWG
   raster (Windows, Android) or JPEG (photos).
3. **Hand off.** `ippeveprinter` writes the spool file and runs the hook; the
   hook creates `inbox/<id>/{payload.<ext>, meta.json}`. The client is told
   the job succeeded.
4. **Intake.** The worker (polling every 2 s) claims the folder, moves it to
   `jobs/YYYY/MM/<id>/`, looks up the client address in the log, inserts the
   `jobs` row with status `received`.
5. **Normalize.** PDF passes through. URF, PWG and JPEG become `document.pdf`.
6. **Parse.** Docling produces structured Markdown, tables, figure crops and
   a lossless `docling.json`. OCR runs where a page has no text layer.
7. **Render.** Every page becomes a 150 dpi WebP plus a 320 px thumbnail.
8. **Chunk and index.** Markdown is split along headings; chunks go into
   FTS5. Status becomes `ready`: the job is searchable by text.
9. **Caption.** Figures and picture-heavy pages go to the vision model; the
   caption, description and visible text are stored and indexed as their own
   chunks.
10. **Embed.** Chunks get vectors; hybrid search switches on for them.
11. **Use.** Hermes searches, reads, writes an export; the portal lists the
    job and serves the export link.

## 5. Technology stack and container topology

| Layer | Choice | Notes |
|---|---|---|
| IPP + mDNS | system `ippeveprinter` (macOS); `cups-ipp-utils` + host Avahi (Linux) | Host network in both cases |
| Language | Python 3.12 (in the container) | One package, `printinbox` |
| Layout-aware parsing | Docling | Markdown, tables, figure crops, reading order |
| OCR | Tesseract through Docling's Tesseract CLI option | `OCR_LANGS=eng` by default |
| Fallback text | `pypdfium2` | Used when Docling fails or times out; also renders pages |
| Raster decode | own module + NumPy + Pillow + `img2pdf` | D4 |
| Index | SQLite: FTS5 + `sqlite-vec` | One file; WAL; rebuildable |
| Vision / embeddings | OpenAI-compatible HTTP via `httpx` | D8 |
| API + portal | FastAPI, Jinja2 templates, HTMX | No JavaScript build step |
| MCP | official Python MCP SDK (FastMCP), streamable HTTP | Same process as the API, separate port |
| Export | Pandoc (docx, html, odt, epub, rtf…), WeasyPrint (PDF), `openpyxl` (xlsx), stdlib (csv, json, zip) | |
| Containers | Podman + compose file | Works unchanged with Docker |

Dependency versions are pinned by a committed `uv.lock`; nothing floats.

### Containers

One image, two services:

| Service | Command | Ports | Mounts | Limits |
|---|---|---|---|---|
| `worker` | `printinbox worker` | none | `${PRINTINBOX_DATA}:/data`, `printinbox-db:/var/lib/printinbox`, `printinbox-models:/models` | 6 GiB, 4 CPUs |
| `api` | `printinbox serve` | `0.0.0.0:8630:8630`, `127.0.0.1:8632:8632` | `${PRINTINBOX_DATA}:/data`, `printinbox-db:/var/lib/printinbox` | 1 GiB |

- `printinbox-db` (named volume): `index.sqlite`. Both services run in the
  same VM kernel, so WAL locking works.
- `printinbox-models` (named volume): Docling model cache, so a rebuild does
  not download models again.
- `${PRINTINBOX_DATA}` (bind mount, default `~/PrintInbox`): everything a
  person may want to see or back up.
- Linux profile `linux-host` adds a third service `ipp` with
  `network_mode: host`, the host's `/run/avahi-daemon/socket` and D-Bus socket
  mounted, running the same `run-ipp.sh`.

### Host services on macOS (launchd)

| Label | Runs | Purpose |
|---|---|---|
| `local.print-inbox-ipp` | `frontend/run-ipp.sh` | Rotates the log, then `exec`s `ippeveprinter` |
| `local.print-inbox-stack` | `podman machine start` then `podman compose up -d` | Brings the containers up at login |

`ippeveprinter` flags (decided):

```
ippeveprinter --no-web-forms -v \
  -p 8631 -r _print,_universal \
  -f application/pdf,image/urf,image/pwg-raster,image/jpeg \
  -s 10,10 -M Hermes -m "Print Inbox" -l "Home network" \
  -d "$PRINTINBOX_DATA/spool" -c "$REPO/print-inbox/frontend/ipp-hook.sh" \
  "Hermes Print Inbox"
```

No `-2`: the printer is one-sided, so clients never send rotated back sides.
`-s 10,10` reports colour. No `-k`: the hook clones the file, then
`ippeveprinter` removes its own spool copy.

### Inference hooks

| Setting | Default | Meaning |
|---|---|---|
| `VLM_BASE_URL` | `http://192.168.1.71:11434/v1` | Vision endpoint |
| `VLM_MODEL` | `qwen/qwen3.8-27b` | Must accept image input |
| `VLM_API_KEY` | empty | Sent as bearer token when set |
| `EMBED_BASE_URL` | same as `VLM_BASE_URL` | Embeddings endpoint |
| `EMBED_MODEL` | `text-embedding-nomic-embed-text-v1.5` | 768 dimensions |
| `ALLOW_REMOTE_INFERENCE` | `0` | When `0`, the worker refuses a base URL that is not a private or loopback address. Printed documents do not leave the LAN by accident. |

Docling and Tesseract run on CPU in the worker container (the Podman VM has
no GPU). Expect a few seconds per page. The GPU box does vision and
embeddings only, one request at a time, because the same model also serves
the game bots.

## 6. Storage and metadata

### Directory layout (`$PRINTINBOX_DATA`, default `~/PrintInbox`)

```
spool/                       ippeveprinter's own working folder
inbox/<id>/                  hand-off: payload.<ext>, meta.json
jobs/2026/12/<id>/
  job.json                   manifest: metadata, stages, assets (source of truth)
  original.<pdf|urf|pwg|jpg> exactly what the client sent
  document.pdf               normalized PDF (a hard link to original.pdf when the client sent PDF)
  document.md                structured Markdown with asset:// links
  docling.json               lossless parse result
  parsed.json                the blocks the Markdown and the search passages are made from
  pages/p0001.webp …         150 dpi page renders
  thumbs/p0001.webp …        320 px wide
  figures/f0001.png …        embedded figures and picture regions
  tables/t0001.csv …         each table as CSV
exports/<export_id>/<filename>   plus .export.json: title, format, source jobs, what was asked
failed/<id>/                 jobs that failed three times, with error.txt
backups/index-YYYYMMDD.sqlite
logs/ippeveprinter.log, worker.log
```

`<id>` is made by the hook as `YYYYMMDDTHHMMSSZ-<8 random hex>` (for example `20261205T153326Z-9f2c41aa`). It sorts by time and does not collide, so
restarting the printer (IPP ids back to 1) or printing two files with the
same name cannot overwrite anything.

### `meta.json` (written by the hook)

```json
{
  "id": "20261205T153326Z-9f2c41aa",
  "received_at": "2026-12-05T15:33:26Z",
  "ipp_job_id": 1,
  "ipp_job_uuid": "urn:uuid:…",
  "job_name": "Untitled",
  "user_name": "christopherhamm",
  "content_type": "application/pdf",
  "spool_path": "/Users/…/PrintInbox/spool/1-untitled.pdf",
  "payload": "payload.pdf",
  "size_bytes": 10705
}
```

`client_host` and `client_ip` are added by the worker from the log (section
9, "Client address").

### Database (`index.sqlite`)

```
jobs(
  id TEXT PRIMARY KEY,            -- time-sortable id from the hook
  ipp_job_id INTEGER, ipp_job_uuid TEXT,
  job_name TEXT, title TEXT,      -- raw name from the client; title derived from content
  user_name TEXT, client_host TEXT, client_ip TEXT,
  received_at TEXT,               -- ISO 8601 UTC
  source_format TEXT,             -- application/pdf | image/urf | image/pwg-raster | image/jpeg
  source_sha256 TEXT, size_bytes INTEGER, page_count INTEGER,
  status TEXT,                    -- received|normalizing|parsing|indexing|ready|ready_degraded|failed
  caption_status TEXT,            -- none|pending|partial|done|failed
  embed_status TEXT,              -- pending|partial|done
  parse_engine TEXT,              -- docling | pdfium-fallback
  ocr_used INTEGER, duplicate_of TEXT,
  attempts INTEGER, locked_by TEXT, locked_at TEXT, error TEXT,
  dir TEXT,                       -- jobs/2026/12/<id>
  created_at TEXT, updated_at TEXT)

assets(
  id TEXT PRIMARY KEY,            -- <job_id>-<kind letter><seq>, e.g. 20261205T153326Z-9f2c41aa-f0003
  job_id TEXT REFERENCES jobs, kind TEXT,   -- original|pdf|page|thumb|figure|table
  page_no INTEGER, seq INTEGER,
  path TEXT,                      -- relative to the job dir
  mime TEXT, sha256 TEXT, width INTEGER, height INTEGER,
  bbox TEXT,                      -- JSON [l,t,r,b] in page fractions, figures and tables
  caption TEXT, description TEXT, visible_text TEXT, image_kind TEXT,
  caption_status TEXT,            -- none|pending|done|failed|skipped
  caption_model TEXT, caption_attempts INTEGER, caption_next_at TEXT, caption_error TEXT)

chunks(
  id INTEGER PRIMARY KEY, job_id TEXT REFERENCES jobs, seq INTEGER,
  kind TEXT,                      -- text|table|image|page
  page_start INTEGER, page_end INTEGER, heading_path TEXT,
  content TEXT, asset_id TEXT,    -- set when the chunk *is* an image or table
  embed_status TEXT)              -- pending|done

chunk_assets(chunk_id INTEGER, asset_id TEXT, PRIMARY KEY(chunk_id, asset_id))

chunks_fts   USING fts5(content, heading_path, job_name,
                        content='chunks', content_rowid='id',
                        tokenize='porter unicode61')
chunks_vec   USING vec0(chunk_id INTEGER PRIMARY KEY, embedding FLOAT[768])

exports(
  id TEXT PRIMARY KEY, created_at TEXT, title TEXT, format TEXT,
  filename TEXT, path TEXT, size_bytes INTEGER, sha256 TEXT,
  source_job_ids TEXT,            -- JSON array
  request TEXT,                   -- what was asked for, free text
  created_by TEXT)                -- hermes | portal

events(id INTEGER PRIMARY KEY, job_id TEXT, at TEXT, stage TEXT, level TEXT, message TEXT)
meta(key TEXT PRIMARY KEY, value TEXT)   -- schema_version, embed_model, embed_dim
```

### How images are tied to text

1. In `document.md`, each figure is written where it appears in reading order
   as `![<caption>](asset://<asset_id>)`, followed by a quoted block holding
   the description once the caption exists.
2. A text chunk that contains such a link gets a `chunk_assets` row for it.
3. Each captioned figure, table and picture-heavy page also gets **its own
   chunk** (`kind` `image`, `table` or `page`, `asset_id` set) whose content is
   caption + description + visible text. A search for something only visible
   in a picture finds that chunk and returns the asset with it.
4. Every search hit returns the assets linked to its chunk: id, caption and a
   portal URL.
5. On export, `asset://<id>` links are resolved through the `assets` table to
   real files and embedded (PDF, DOCX, HTML) or copied into `images/` with the
   links rewritten (zip, Markdown bundle).

### Search

Keyword: FTS5 BM25, top 50. Vector: `sqlite-vec` nearest 50 on the query
embedding. The two lists are merged by reciprocal rank fusion (k = 60).
Filters (dates, user, job ids, kinds) apply to both. If the embeddings
endpoint is down, search answers from keywords alone and says so
(`"mode": "keyword"`). Duplicate jobs (`duplicate_of` set) are collapsed
unless asked for.

Chunking: split on headings; target 350 tokens, hard limit 500 (estimated at
four characters per token). A table stays whole up to 1,500 tokens; beyond
that it is split by rows with the header row repeated. Embedding input is
prefixed `search_document: ` and queries `search_query: `, as the nomic model
expects.

## 7. Hermes interface

### Registration

Add to `~/.hermes/config.yaml` (default profile only), then restart the
gateway:

```yaml
mcp_servers:
  printinbox:
    url: http://127.0.0.1:8632/mcp
    enabled: true
```

The skill lives in this repo at `skills/print-inbox/SKILL.md` and is installed
by copying it to `~/.hermes/skills/productivity/print-inbox/`, the same way as
`openclaw-report`.

### Tools

All tools return JSON. Every URL is absolute and starts with
`PORTAL_BASE_URL` (default `http://<host>.local:8630`; the installer writes
this computer's network name into `.env`). The portal answers only when the
name in the request is an address in numbers, a name without a dot, a name
with a local ending such as `.local`, or the host of `PORTAL_BASE_URL`; any
other name gets 421, so a website cannot reach the portal under a name of
its own.

Times are stored in UTC. The tools give them on the clock set by `TZ`, as
`2026-12-06 00:34 EST`, because Hermes repeats a time as it is given; and
`date_from` and `date_to`, here and in the REST API, are days on that clock.
The macOS installer sets `TZ` from the computer when the settings have none.

| Tool | Parameters | Returns |
|---|---|---|
| `search_prints` | `query: str`, `limit: int = 8` (max 25), `kinds: list["text","table","image","page"] \| None`, `date_from: str \| None`, `date_to: str \| None` (ISO dates), `user: str \| None`, `job_ids: list[str] \| None`, `include_duplicates: bool = false` | `{mode: "hybrid"\|"keyword", results: [{chunk_id, job_id, job_name, title, printed_at, user, page, kind, heading, snippet, score, assets: [{asset_id, kind, caption, url}]}]}` |
| `list_prints` | `limit: int = 20`, `offset: int = 0`, `name_contains: str \| None`, `user: str \| None`, `date_from`, `date_to`, `status: str \| None` | `{total, jobs: [{job_id, job_name, title, user, client_host, printed_at, pages, status, caption_status, portal_url}]}` |
| `get_print` | `job_id: str`, `page_from: int \| None`, `page_to: int \| None`, `max_chars: int = 20000`, `cursor: str \| None` | `{metadata, markdown, assets: [{asset_id, kind, page, caption, url}], next_cursor}`. `asset://` links are kept in the Markdown so they can be reused in an export. |
| `get_asset` | `asset_id: str`, `with_image: bool = false` | `{asset_id, job_id, kind, page, caption, description, visible_text, url}`; for a table also `{columns, rows}`; with `with_image` an MCP image block (longest side at most 1568 px) is attached so a vision model can look at the original |
| `create_export` | `format: str`, `title: str`, `content: str \| None` (Markdown), `sheets: list[{name, columns, rows}] \| None`, `data: object \| None`, `source_job_ids: list[str] = []`, `include_assets: "none"\|"referenced"\|"all" = "referenced"`, `include_originals: bool = false`, `filename: str \| None`, `request: str \| None` | `{export_id, filename, format, size_bytes, download_url, portal_url}` |
| `export_print` | `job_id: str`, `format: str`, `include_assets: "none"\|"referenced"\|"all" = "referenced"`, `include_originals: bool = false` | same as `create_export`. Converts a whole stored document without the model retyping it. |
| `publish_file` | `filename: str`, `text: str \| None`, `content_base64: str \| None`, `title: str`, `source_job_ids: list[str] = []` | same as `create_export`. For a file Hermes produced by its own means. |
| `list_exports` | `limit: int = 20` | `{exports: [{export_id, title, format, filename, created_at, size_bytes, download_url}]}` |
| `inbox_status` | none | `{queue_depth, processing, failed, last_job_at, vision_ok, embeddings_ok, disk_free_gb}` |

### Export formats

| `format` | Input used | Engine |
|---|---|---|
| `md` | `content` | written as is; with assets it becomes a zip (`export.md` + `images/`) |
| `html` | `content` | Pandoc, standalone, images embedded |
| `pdf` | `content` | Pandoc to HTML, then WeasyPrint with a print stylesheet |
| `docx` | `content` | Pandoc, images embedded |
| `txt` | `content` | Pandoc plain writer |
| `csv` | `sheets` (first sheet), or the first table found in `content` | stdlib `csv`, UTF-8 with BOM so Excel opens it correctly |
| `xlsx` | `sheets`, or every table found in `content` (one sheet each) | `openpyxl` |
| `json` | `data`, or `{title, content, sources}` when `data` is absent | stdlib |
| `zip` | `content` + assets + optional originals | `export.md`, `images/`, `originals/`, `manifest.json` |
| `odt`, `epub`, `rtf`, `rst`, `latex`, `pptx` | `content` | Pandoc writer of the same name |
| anything else | n/a | Rejected with an error listing the formats above; Hermes can still produce the file itself and call `publish_file` |

That last row is how "any requested format" holds: a fixed set done well, the
Pandoc writers for the long tail, and `publish_file` for everything else.

### Prompt-to-export workflow

> "Make me a Word summary of the insurance letters I printed this week, with
> the charts."

1. The skill matches (printed documents, a target format).
2. `search_prints(query="insurance", date_from="2026-11-29")` → hits with job
   ids, pages and linked chart assets.
3. `get_print(job_id=…)` for the two or three relevant jobs;
   `get_asset(asset_id=…)` where a chart's description matters.
4. Hermes writes the summary in Markdown, citing each source as
   *job name, date, page*, and placing charts with
   `![caption](asset://<asset_id>)`.
5. `create_export(format="docx", title="Insurance letters summary",
   content=<markdown>, source_job_ids=[…], request=<the user's words>)`.
6. The tool returns
   `download_url = http://<host>.local:8630/files/exports/<export_id>/insurance-letters-summary.docx`.
7. Hermes replies with a two-line summary and that URL. The same file appears
   on the portal's Exports page.

Skill rules: search before answering; cite job name, date and page; use
`export_print` when the user wants a whole document converted; pass tables as
`sheets` for `csv` and `xlsx`; give the `download_url` exactly as returned;
never paste base64 into the chat.

## 8. Web portal and API

Port 8630, bound to all interfaces. Server-rendered pages; HTMX polls every
5 s while any visible job is unfinished.

### Pages

| Path | Shows |
|---|---|
| `/` | Print history: thumbnail, title, raw job name, user, client, time, page count, status and caption badges. Search box (same hybrid search), filters by user, date and status. |
| `/jobs/{job_id}` | Metadata; stage timeline from `events`; tabs **Pages** (render gallery), **Text** (rendered Markdown), **Images** (figures with caption, description, visible text), **Original** (inline PDF and download). Buttons: quick export (md, pdf, docx, zip); with admin password: reprocess, re-caption, delete. |
| `/search?q=` | Hits grouped by job, with snippets and image hits shown as thumbnails. |
| `/exports` | Every export: title, format, time, size, source jobs, what was asked, download button. |
| `/exports/{export_id}` | Details and an inline preview for md, html, json, csv and pdf. |
| `/status` | Queue depth, worker heartbeat, vision and embeddings health, disk space, and "how to add this printer" steps for each OS. |

### REST (`/api/v1`)

| Method and path | Purpose |
|---|---|
| `GET /jobs?q=&user=&status=&date_from=&date_to=&limit=&offset=` | List jobs |
| `GET /jobs/{id}` | Metadata, stages, counts |
| `GET /jobs/{id}/markdown` | `document.md` (`?resolve=1` rewrites `asset://` to URLs) |
| `GET /jobs/{id}/assets?kind=` | Asset list |
| `GET /jobs/{id}/chunks` | Chunks with page spans |
| `POST /jobs` (multipart file) | Upload a file through the same inbox; for testing without a printer |
| `POST /jobs/{id}/reprocess` · `POST /jobs/{id}/recaption` · `DELETE /jobs/{id}` | Admin only |
| `GET /search?q=&limit=&kinds=&…` | Same result shape as `search_prints` |
| `GET /exports` · `GET /exports/{id}` | List, details |
| `POST /exports` | Same body as `create_export` |
| `DELETE /exports/{id}` | Admin only |
| `GET /status` | Same shape as `inbox_status` |
| `GET /healthz` | `200 ok` |

### Files

| Path | Serves |
|---|---|
| `/files/jobs/{id}/original` | The file as the client sent it |
| `/files/jobs/{id}/document.pdf` | Normalized PDF |
| `/files/assets/{asset_id}` | Page render, figure, or table CSV; `?w=320` returns a resized image |
| `/files/exports/{export_id}/{filename}` | Export, sent as an attachment |

File routes accept ids only and look the path up in the database; no path
from the URL ever reaches the filesystem.

### Access

- Viewing and downloading are open on the LAN by default
  (`PORTAL_PASSWORD` empty). Setting it puts HTTP Basic auth on everything.
- Admin actions (reprocess, re-caption, delete) are disabled unless
  `PORTAL_ADMIN_PASSWORD` is set.
- The MCP endpoint is published on `127.0.0.1` only.
- The printer itself accepts jobs from anyone on the LAN, like a real
  printer.

## 9. Pipeline rules and edge cases

### Client behaviour and mitigations

Rows marked *expected* come from how these clients normally behave and are
confirmed in the plan's device-matrix task before anything else is built.

| Client | Behaviour | Handling |
|---|---|---|
| iOS / iPadOS | Shows only printers with the `_universal` subtype and a `URF` TXT key; uses `Create-Job` + `Send-Document`; *expected* to send PDF when offered, URF otherwise, JPEG from Photos; job names are often generic ("Document") | `-r _print,_universal` and `image/urf` in `-f`; all three formats handled; `title` is taken from the document's first heading, `job_name` is kept raw |
| macOS | Adds the printer as AirPrint; *expected* to send PDF or URF | Same as iOS |
| Windows 10 / 11 | Uses the Microsoft IPP Class Driver; *expected* to send PWG raster, so the job has no text layer; discovery works only on a "Private" network profile; job names look like `Microsoft Word - report.docx` | PWG decoder + OCR; the status page shows the manual address `http://<host>.local:8631/ipp/print` for "add by address"; app prefixes are stripped when deriving `title` |
| Android | Default Print Service finds `_ipp._tcp`; *expected* to send PDF when offered, PWG raster otherwise | Both handled |
| Any | Queries the printer before sending; gives up if it does not answer | The front end has no dependency on the containers; launchd keeps it alive |
| Any | Laptop host asleep or off the LAN → printer vanishes | Stated limit of hosting on the MacBook; see Open decisions |

### Client address

`ippeveprinter` does not pass the client address to the hook. The worker
reads `logs/ippeveprinter.log` from its last offset and pairs each
`Created job file "<path>"` line with the nearest preceding
`<client> Print-Job` or `<client> Send-Document` line. The pairing key is the
spool path from `meta.json`. If two clients submit within the same instant
the pairing can be ambiguous; then `client_host` is left empty rather than
guessed. A name is resolved to an IP when it can be.

### OCR and vision fallbacks

| Trigger | Action |
|---|---|
| Source is URF, PWG or JPEG | OCR every page |
| PDF page has a text layer under 40 characters and is not blank (ink over 0.5 % of the page) | OCR that page |
| After OCR a non-blank page (ink over 2 %) still has under 40 characters | Ask the vision model to transcribe the page to Markdown; mark the page chunk `source: vlm` |
| Figure at least 96 × 96 px and at least 1.5 % of the page | Caption it. Identical images (same SHA-256, e.g. a logo on every page) are captioned once |
| Picture regions cover at least 35 % of a page, or the page needed the transcription fallback | Caption the whole page as well |
| More than 60 captionable figures in one job | Caption the 60 largest; mark the rest `skipped`; "re-caption" on the portal does the rest |
| Vision endpoint errors or takes over 120 s | Retry after 1 min, 5 min, 30 min, then every 2 h for 24 h; then `failed`. The job stays `ready` throughout |
| Docling raises, or exceeds 120 s + 30 s per page | Fall back to `pypdfium2` text per page; status `ready_degraded`, `parse_engine = pdfium-fallback` |
| Encrypted or unreadable PDF | Status `failed` with a plain message; the original is kept and downloadable |

The caption request asks for JSON:
`{caption, description, visible_text, kind}` where `kind` is one of
`photo, chart, diagram, table, screenshot, handwriting, other`. Images are
sent as JPEG, longest side at most 1568 px.

### Large jobs

- The hook clones instead of copying on APFS and reflink filesystems, so a
  500 MB job costs almost nothing at print time.
- The raster decoder works a band of rows at a time and halves 600 dpi input
  to 300 dpi as it goes; one page is never fully expanded in memory.
- Docling runs in windows of 20 pages; the portal shows "page 40 of 312".
- Limits: `MAX_JOB_BYTES = 500 MB`, `MAX_PAGES = 1000`. Pages beyond the limit
  get `pypdfium2` text only, and the job says so.
- When free disk falls below 2 GB the worker pauses and the status page
  shows a warning; the printer keeps accepting.

### Concurrency and locking

- Intake: atomic rename into `inbox/`; the worker ignores `.tmp-*`.
- Claim: one `UPDATE jobs SET locked_by=?, locked_at=? WHERE id=? AND
  (locked_by IS NULL OR locked_at < now − 15 min)`; a job is worked by one
  process at a time. The lock is refreshed every 30 s.
- Parsing runs one job at a time (CPU-bound). Captioning and embedding are
  separate loops, one request at a time each, so a long caption queue never
  delays the next print's text.
- Every stage writes to a temporary name and renames; `job.json` is replaced
  atomically. A stage that already produced its output is skipped on retry.
- After a crash, stale locks are re-claimed. Three failed attempts move the
  job to `failed/` with `error.txt`; the portal offers "retry".
- SQLite: WAL, `busy_timeout = 5000`. The worker is the main writer; the API
  writes only exports and admin actions.

### Other cases

- **Same document printed twice:** a new job each time; `duplicate_of` points
  to the first; parsed output is reused, not recomputed; search collapses
  duplicates.
- **Blank or banner pages:** no chunks.
- **Hostile job names** (slashes, control characters, very long): never used
  in a path; stored only as text.
- **`Print-URI`:** `ippeveprinter` lists it. A client could make the host
  fetch a URL. Accepted on a home LAN; noted here so it is a known choice.

## 10. Open decisions for the owner

1. **Host.** v1 runs on the MacBook, so the printer disappears when the Mac
   sleeps or leaves the house. Recommended: start on the Mac (Hermes is here);
   move the same stack to an always-on Linux box later with the `linux-host`
   profile if the gaps annoy.
2. **Portal viewing password.** Default is open on the LAN. Set
   `PORTAL_PASSWORD` if housemates or guests share the network.
3. **Podman compose provider.** `podman compose` needs `podman-compose` or
   `docker-compose` installed (a Homebrew install). Needs a yes before the
   containers task.
4. **Which Hermes profiles get the tools.** Default: the `default` profile
   only; the game-bot profiles stay unchanged.

## 11. Not in scope for v1

Multiple printers or per-user queues; printing back to paper; authentication
on the IPP side; TLS certificates other than `ippeveprinter`'s self-signed
one; a native desktop or mobile app.
