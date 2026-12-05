# Print Inbox: rulings made while building it

Every decision taken on the owner's behalf while carrying out
`2026-12-05-print-inbox.md`, in the order made, as recorded at the time.
Most end with what it costs if the decision is wrong. "Final" holds the
decisions taken on the whole-branch review. The findings left unfixed are
listed at the end.

## Before Task 1 (pre-flight)

1. T2 is deferred to the owner-gated block at the end; T5 uses a real `-v` log captured on this Mac with ipptool; T10 uses raster fixtures made on this Mac (Apple's own filters if they can be driven, else a test-side encoder) — because nothing else in T3-T17 needs the devices — cost if wrong: decoder or log parser passes here but fails on a real Windows/Android payload; caught by the final device matrix, not before.

2. Global: the suite runs inside the project's container image (Linux, tesseract, pandoc, WeasyPrint libs present) via scripts/test.sh, and the frontend hook tests run on the host via scripts/test-frontend.sh — because the host has no tesseract or pango and installing them is a system change; the plan's `uv run pytest -q` cannot pass on the host — cost if wrong: slower test loop; none to behaviour. The Containerfile is therefore written in T3, not T9.

## Task 1

3. hard-linking the spool file (spec D3) lets a later job that reuses the spool name rewrite an earlier payload through the shared inode (test_same_name_twice_two_jobs caught it) — hook uses `cp -c` (APFS clone), then `cp --reflink=auto`, then plain `cp`; spec D3 and two other lines updated — cost if wrong: a plain copy of a very large job on a filesystem without clones takes a second or two while the printer is busy.

4. the CUPS sample PDF is gzipped on disk, so the round-trip test asserts `%PDF` and size instead of byte equality with the sample — cost if wrong: none.

## Task 3

5. torch and torchvision are direct dependencies pinned to the PyTorch CPU index, and the image sets UV_NO_CACHE — the default Linux arm64 wheels pulled ~3 GB of CUDA libraries and the first image build ran the Podman VM out of space — costs nothing unless someone later wants GPU inference inside the container (then drop the index pin).

6. tests run in the image via scripts/test.sh instead of `uv run pytest` on the host — the host has no tesseract/pango and its SQLite differs — costs ~1 s container start per run.

## Task 4

7. chunks_fts stores its own copy of the text (not content=chunks) — chunks has no job_name column and an external-content delete needs the original values, which are gone when a job delete cascades — costs roughly double the text size in the index. Its job_name column holds "<title> <job_name>" so either finds the document.

8. migrate(conn, *, embed_dim=768) takes the dimension as an optional keyword so a later re-embed with another model can rebuild chunks_vec — no cost.

## Task 5

9. test_parse_real_log checks against clients known from how the log was captured on this Mac (ipptool via localhost and via the LAN address), not device-matrix.md, which waits on Task 2 — if real devices log differently (e.g. IPv6 or bracketed addresses) the pairing regex may need widening.

10. a refused request line (`<client> Print-Job server-error-busy`, seen in the real log when two jobs arrive within ~0.1 s) removes that client pending entry — the plan rule alone would have paired the next client file with the refused one — cost if wrong: an unknown (never a wrong) client in rare overlap cases.

11. once two clients overlap, every file is "unknown" until the pending queue drains — the plan rule as written would have assigned the second file by elimination, which is a guess — costs a few more unknown clients under simultaneous printing.

12. ClientMap queues clients per spool path and hands each out once, oldest first — spool paths repeat after a printer restart — if the state file is lost while old paths are still queued, a reused path could get an older client.

13. intake inserts the row before moving the folder and reuses a job.json left by an interrupted attempt — makes a crash at any point resumable — no cost.

14. added jobs.record_failure/fail_exhausted/retry/set_status/read_manifest/write_manifest, inbox.IntakeError/quarantine, clientmap.split_client beyond the plan interface — the worker and portal need them; host names are resolved to an IP with a 1 s limit, else left empty.

## Task 6

15. document.md is rendered from our own block list (headings, text, list items as "- ", tables as pipe tables), not Docling export_to_markdown — chunks, asset links and Markdown then come from one source — costs some Docling formatting niceties (nested lists, formulas render as plain text).

16. Docling reports every heading at one depth, so when a document opens with a heading and none is marked as title, that first heading becomes level 1 and the rest level 2 — gives a title and a heading path — in a flat document the first heading wrongly becomes the parent of later ones.

17. the time allowance (120 s + 30 s/page) is checked between 20-page windows, with Docling own per-window timeout as the inner guard — rebuilding the converter per window to set an exact timeout would reload the models — a single stuck window can overrun by up to its window timeout (720 s).

18. derive_title strips an "<App> - " prefix only when the app name starts with "Microsoft " or the remainder ends in a file extension — "Trip plan - draft" must stay whole — other apps that prefix without an extension keep their prefix.

19. test PDFs are generated at test time with WeasyPrint/pikepdf (tests/pdfs.py) instead of committed binaries — keeps the repo small — tests depend on the image fonts.

20. figure blocks and Figure records are not produced until Task 11 (plan says figures stay empty); picture coverage per page is already measured.

## Task 7

21. search ORs the query words (ranked by BM25) and drops filler words like "the/what/does" unless nothing else is left — Hermes sends questions in plain language and AND would return nothing — costs precision on multi-word queries: lower-ranked hits may match only one word.

22. each job folder also gets parsed.json (blocks, page facts, tables) — later stages, retries and reindex need the parse result without re-running Docling — one extra file per job, not in the spec layout list (spec to be updated).

23. `worker.run(once=True)` drains the inbox and queue but does not retry a job that failed in the same run; the long-running loop waits 60 s before retrying a failed job — the plan test expects attempts == 1 after one run and instant triple-retry helps nobody — costs up to 60 s delay on transient failures.

24. normalize trusts the file magic bytes over the declared content type — clients mislabel PDFs as octet-stream — no cost.

25. index.write_chunks replaces only text and table chunks; caption chunks (image/page) are owned by the caption queue (Task 12) — a reindex must not throw away captions.

26. a reprint is hidden from default search only while the first print still exists — deleting the first copy must not hide the only remaining one.

## Task 8

27. added src/printinbox/library.py and api/deps.py, neither in the plan's file list — portal, REST and (later) MCP must return the same shapes, so the read/delete/reprocess logic lives once — cost if wrong: one extra module to follow; no behaviour change.

28. no vendored htmx.min.js; static/app.js is a small own script honouring hx-get / hx-trigger="every Ns" / hx-swap / hx-select — avoids downloading and shipping a third-party file for one polling feature — cost if wrong: any later htmx attribute beyond those four does nothing until app.js learns it.

29. admin buttons are plain HTML forms posting to /jobs/{id}/reprocess and /jobs/{id}/delete (UI routes) guarded by the admin password plus an Origin/Host check; REST keeps POST /api/v1/jobs/{id}/reprocess and DELETE /api/v1/jobs/{id} — forms work without script — cost if wrong: two routes per admin action to keep in step.

30. file routes build paths from the validated job id, never from the DB dir column; download names come from the job name — a corrupted row cannot point a download outside the library — cost if wrong: a job whose folder was moved by hand is not found.

31. worker writes meta key worker_seen_at each loop (ALIVE_SECONDS=10) and /status shows it; settings gained ipp_port (PRINTINBOX_PORT, 8631) and printer_name (PRINTINBOX_NAME) so the status page can print the add-by-address URL — cost if wrong: one small write per poll.

32. /healthz is exempt from the view password (compose health checks need it); everything else honours PORTAL_PASSWORD — cost if wrong: an unauthenticated caller learns only that the service is up.

33. printed Markdown is rendered with raw HTML disabled and all template values autoescaped; search snippets carry no highlight markup — a printed page cannot inject script into the portal — cost if wrong: no highlighted match terms in results.

## Task 9

34. install-macos.sh copies run-ipp.sh, ipp-hook.sh, start-stack.sh, compose.yaml and .env to ~/.print-inbox and the launch agents run those copies — launchd jobs cannot read ~/Documents (TCC) and the worktree path disappears after merge — cost if wrong: after editing a script in the repo the installer must be run again.

35. one settings file. run-ipp.sh reads only PRINTINBOX_* keys from the .env beside it, literally (no shell evaluation), environment wins; the installer keeps PRINTINBOX_DATA in that file equal to the folder it gives the printer — cost if wrong: a hand-edited data folder takes effect only after re-running the installer.

36. added frontend/start-stack.sh (waits for podman, then `podman compose up -d --no-build`) and frontend/Containerfile (Linux printer image, cups-ipp-utils), neither in the plan's file list — the stack agent needs a script and the linux-host profile needs an image with ippeveprinter — cost if wrong: two small files. The Linux profile is build-checked only (image builds, ippeveprinter 2.4.2 present); it has not announced itself on a real Linux host.

37. compose services do not set PRINTINBOX_DATA; the images fix it to /data — podman-compose 1.6.0 substitutes a service's own environment into its volume lines, which mounted /data from the VM instead of the host folder — cost if wrong: none seen; pinned by test_data_folder_name_is_not_shadowed_inside_the_services.

38. named volumes carry explicit names (printinbox-db, printinbox-models) so the compose stack shares the model cache with scripts/test.sh — cost if wrong: a second compose project on the same machine would share them too.

39. smoke.sh makes its test page inside the image (WeasyPrint), prints it with its own ipptool test file, and finds it by a random marker word; `--upload` skips the printer — no binary fixture in the repo — cost if wrong: smoke needs the image built and podman running.

40. Steps 5-7 (compose up on LAN ports, loading the launchd agents, dns-sd check, Mac + iPhone print) are deferred to the owner-gated block at the end. Verified instead on a scratch stack kept off the LAN: rebuilt image, api on 127.0.0.1:18630, worker, ippeveprinter on 18631 with announcing off; smoke.sh printed READY and "1 hit for 7391" in about 11 s, client recorded as localhost/127.0.0.1; portal pages checked in a browser — cost if wrong: a LAN-only problem (firewall, mDNS) shows up only at the gated step.

## Task 10

41. raster fixtures are written by Apple's CUPS filters from testpage.pdf (generator script and PPD committed, about 460 KB of binaries) and stand in for device captures — no Windows or Android capture exists yet — if wrong, a client-specific header variant goes undetected until the device matrix runs.

42. test_windows_pwg_is_searchable uses the libcups sRGB PWG until a real Windows capture is added — same reason — the test name promises more than it proves until then.

43. OCR is decided per page and pages are grouped into windows of the same need (max WINDOW_PAGES) — the spec's rule is per page; one OCR flag per fixed window would OCR text pages or skip picture pages — more, smaller Docling calls on mixed documents.

44. a page's ocr_used means its text came from recognition (more characters than the text layer), not that recognition was tried — that is what the portal shows a person — a page OCR'd with no result reads as not OCR'd.

45. blank-page rule relaxed: blocks are dropped only on a page with no text layer, ink at or under 0.5 % and fewer than 3 letters or digits — the spec's ink threshold alone would drop a one-line note — a nearly blank page with 3+ stray recognised characters keeps them.

46. a JPEG print is fitted into a Letter box (612x792 pt, turned to suit) with the JPEG bytes embedded unchanged — phones send no reliable dpi — A4 users get Letter-proportioned pages for photos.

47. a JPEG stored sideways (EXIF 6 or 8) comes out upright and fills its page; mirrored orientations (2, 4, 5, 7) are shown as stored instead of failing the job — img2pdf refuses them by default — a mirrored photo stays mirrored.

48. raster pages are stored as PNG, or JPEG q90 4:4:4 when RGB with more than 4096 colours — keeps text crisp and photos small — slight loss on photographic pages.

49. only RaS2 and UNIRAST are decoded, square resolutions only, 1/8/24/32 bits per pixel, sides up to 32768 px; anything else fails with a plain message — these are what IPP Everywhere clients send — a 16-bit or non-square job fails rather than degrades.

50. a raster that ends early fails the whole job, no partial document — a cut-off print is not what the person sent — pages that did arrive are not kept.

51. img2pdf holds all compressed page files in memory when building the PDF — simplest correct path — to be checked by Task 17's 300-page test.

52. test_unsupported_format_fails_clearly now sends a zip, since URF is supported — no cost.

53. Step 5 (live Windows and Android prints) deferred to the owner-gated block at the end — needs the printer announced on the LAN — raster handling is unproven against real devices until then.

## Task 11

54. a figure is either an image stored in the PDF (saved as stored, at most 2000 px a side) or a 200 dpi cut-out of a region the layout model marked as a picture; a stored image the layout model missed is still added, at its place by height on the page — the brief says only "PNG crops", but cut-outs alone gave a different file for the same logo on each page and cut the test chart short — a stored image inside a form object, or on a turned page, is only found through the layout model.

55. a stored image covering 85 % or more of the page is the page itself (a scan), not a figure; pictures under 32 px a side or under 0.2 % of the page are skipped — keeps icons and scans out of the Images tab — a full-page photo in a born-digital PDF becomes a cut-out, not the stored file.

56. words that recognition read inside a stored picture (the chart's own title) move out of the text into that figure: they become its provisional alt text and stay searchable in the surrounding chunk; when the PDF has real text over the picture, nothing moves — otherwise the chart title became a heading and took the figure's link — recognised words inside a picture no longer appear as body text in document.md beyond the alt text (160 characters).

57. the parser's placeholder is `<!-- figure N -->` and link_assets replaces placeholder N with figure N (the brief says "the n-th image placeholder") — numbers cannot drift if a placeholder is lost — none known.

58. apply_caption writes the description as quote lines directly under the image line (no blank line between); that adjacency is what marks the block as ours on a second call — keeps a quote from the document itself safe — a Markdown tool that reflows blank lines would break idempotence.

59. there is no "rendering" status; rendering runs while the job shows "Reading" and is its own stage ("render") in job.json and the event list — the spec's status list has no such value — the status label is slightly off for a few seconds.

60. job.json lists every asset (kind, page, number, path, hash, size, place); lost index rows are restored from it without rendering again — spec says the manifest is the source of truth — captions are not in the manifest yet (Task 12 decides).

61. original and pdf are not rows in assets; they are served by their own routes — nothing consumes such rows yet — an export that wants the original must use library.original_file.

62. a reprint copies the first print's parse, tables and figures, renders its own page pictures and writes its own document.md with its own asset ids — asset links must never point into another job that can be deleted — rendering is repeated for reprints (about 0.2 s a page).

63. an asset's file path and media type come from its id and kind, never from the stored path column — same rule as the other download routes — figures must stay PNG and page pictures WebP unless assets._PLACE changes.

64. figures are PNG as the spec's layout says, including photographs — spec — a photo-heavy document costs several MB per picture on disk.

65. ?w= resizes on each request (never enlarging) with a 5-minute private cache header; nothing is cached on disk — simplest — repeated views of a long search page re-encode pictures.

66. page renders are capped at 4096 px a side (a poster is rendered below 150 dpi); a thumbnail of a very long page is narrower than 320 px so it is not taller than 4096 px — bounds memory and WebP limits — huge sheets are less sharp.

67. the generated test page now carries the bar chart the plan's Task 2 describes; the committed raster fixtures were made from the earlier chart-less page and keep comparing against their own committed testpage.pdf — fixtures are files, not regenerated — the two "test pages" differ.

68. four older tests were updated for the render stage and the figure (stage lists, reprint Markdown compared with the id swapped, test page block kinds) — behaviour changed by this task's brief — none.

## Task 12

69. backoff is counted from the planned times, not the clock: tries at 0, 1, 6, 36 min, then every 2 h while the next try still falls within 24 h of the first (15 tries), then failed — the assets table has no "first tried at" column — a busy worker stretches the day; nothing gives up early.

70. a failed or successful try applies to every waiting copy of the same picture in the job (same SHA-256), and a picture already described anywhere in the library (another job, a reprint) takes that description without a request — spec says identical images are captioned once — a wrong description is repeated on every copy until re-captioned.

71. whole-page descriptions have their own limit of 60 per job (first pages first), besides the 60 largest figures — spec limits only figures; a 300-page scan would otherwise queue 300 vision requests — pages past 60 of a long scan stay undescribed until "re-caption" (Task 17).

72. captions are stored on the asset rows and copied into job.json ("assets" entries carry caption, description, visible_text, image_kind, caption_status, caption_model); captions.sync_job rebuilds document.md picture texts, caption chunks and the job's caption_status from the rows; a lost index and a reprocess both keep captions — files are the truth — job.json is rewritten by the caption queue while the API may rewrite it for "reprocess" (small race, last writer wins).

73. caption chunks are numbered from 100000 (figures) and 110000 (pages); index.write_chunks replaces only chunks below 100000 — keeps the two writers apart without a new column — a document with over 100000 text chunks would collide (about 35 million words).

74. transcription runs inside the job, after render and before index, for at most 10 unread pages (pipeline.TRANSCRIBE_MAX_PAGES) and stops after two failures; it is recorded as event stage "transcribe", not a status; a transcribed page replaces what recognition made of that page (its headings and text; pictures and tables stay) with one block of kind "page", saved in parsed.json and document.md; every unread page is also queued for a whole-page description — bounds how long a print's text can be held up by the vision model (10 x up to 120 s) — pages 11+ of a handwritten scan are searchable only through their later page description.

75. a transcribed page's chunk has kind "page" and seq below 100000; the later whole-page description is a second "page" chunk for the same page — brief names both "page" — search can return two page hits for one handwritten page.

76. the worker tries one picture, then looks for new prints again; captions only run for jobs that are ready; an unexpected error in the queue is logged and that picture is put off like a vision failure — "a long caption queue never delays the next print's text" — a new print waits for at most one caption request (up to 120 s, 240 s with the JSON retry).

77. a picture file that cannot be opened fails at once (no retry); a blocked public endpoint counts as "vision down" and backs off — retrying an unreadable file cannot help; a config fix should be picked up without re-captioning by hand — a blocked endpoint ends as failed after a day.

78. when the model's reply is not JSON twice, the text becomes the description and the picture's alt text is the description's first line — brief — alt text can be long (cut at 160 characters).

79. card badge: "Describing pictures" only while pending; "Some pictures not described" for partial or failed — a finished job should not look busy forever — none.

80. the test suite's offline guard is a session-wide fixture that swaps vlm.DEFAULT_TRANSPORT; before it was made session-wide, one suite run let a module-scoped fixture reach the LM Studio box once with the generated test chart — found by a failing test — none now; no user document was involved.

81. Step 5 (live check) done on a localhost-only scratch stack (127.0.0.1:18630) against LM Studio qwen/qwen3.8-27b: two caption requests (11 s, 19 s), caption shown on the Images tab and in the text, "bar chart" search returns the image hit; stack removed afterwards — plan step — the real stack (rebuilt image, LAN ports) is still in the owner-gated block.

## Task 13

82. the vector side compares every stored vector that passes the filters (vec_distance_cosine over a join), not a vec0 KNN query — a KNN's k is applied before filters, so a narrow filter (one job, one user) could come back empty; "filters apply to both" — a library of several hundred thousand chunks would make each search slow (a full scan of all vectors).

83. the vector side has no distance cut-off: with vectors present a query always gets its nearest chunks, even when nothing is really about it — spec gives none; a cut-off needs tuning on real documents — a search for nonsense shows weakly related results instead of "no matches".

84. what is embedded for a chunk is its heading path, a line break, then its text, cut at 8000 characters; vectors are stored at unit length — gives short chunks their context; the cut keeps long picture descriptions under the model's input limit — the tail of a very long description is not part of its vector (it is still searchable by words).

85. search by meaning is skipped (mode "keyword", no request) when nothing is embedded yet, when the stored vectors come from a different model than EMBED_MODEL, or when the query vector has the wrong size; the worker refuses to add vectors from a changed model or size (DimensionMismatch) until `printinbox reembed` — vectors from two models must never be compared — changing EMBED_MODEL quietly turns search to words-only until reembed is run; the status page then shows the embedding model as not working.

86. `printinbox reembed` drops and recreates chunks_vec at EMBED_DIM and queues every chunk; the worker embeds them in the background — brief — search is words-only until the worker has gone through the library.

87. a text the embedding server refuses (HTTP 400, 413, 422) is marked failed after the batch is retried one text at a time; a job with a failed chunk has embed_status "failed"; any other error leaves chunks pending and the worker waits 60 s before the next try — one bad chunk must not block the queue — a refused chunk is never embedded again short of reembed.

88. a search query waits at most 8 s (2 s to connect) for its vector before falling back to words; documents get 60 s — someone is waiting for the results page — a slow embedding server makes every search up to 8 s slower before it falls back.

89. VLM_API_KEY is sent to the embeddings endpoint only when that is the same base URL as the vision endpoint — there is no separate embeddings key setting; a key should not go to another server — a separate embeddings server that needs a key is not supported yet.

90. worker order is job, then one batch of 32 embeddings, then one picture description — text first, pictures second; embedding is quick — a long embedding backlog (after reembed) delays picture descriptions.

91. create_app(s, embed_client=None) keeps one embedding client per app; library.search(conn, s, query, client=None, **filters) is what the API calls (and the MCP tools will) — one place decides hybrid or keyword — none.

## Task 14

92. HTML or TeX written into export content is shown as text, by a pandoc Lua filter (pandoc 2.17 gfm reader ignores -raw_html) — nothing a writer of content puts in can become markup or script in an export — costs: a caller who wants real HTML markup in an export gets the tags as literal text.

93. only library pictures (asset:// ids) are ever embedded; an http image link becomes a plain link, any other image target becomes its alt text; WeasyPrint may fetch only the work folder images and data URIs — making an export never fetches or reads what the content points at — costs: a report cannot include a picture from the web.

94. rst and latex with pictures come back as a zip (export.rst/export.tex + images/), like md; result.format is "zip" — the plan names this only for md — costs: a caller asking for .rst may get .zip; include_assets="none" gives the bare file.

95. page pictures (WebP) are embedded as JPEG quality 88, figures as their PNG — Word, LibreOffice and PDF tools do not all read WebP — costs: slight quality loss of page pictures in exports.

96. spreadsheet cells that look like formulas are text: xlsx stores =... as a string, csv prefixes = @ + (and - unless a plain number) with a quote — printed content must not run as a formula when opened — costs: Hermes cannot write a live formula through export; such csv cells carry a leading quote.

97. tables taken from content for xlsx turn plain numbers into numbers (leading-zero strings like 007 stay text); csv keeps every cell as written — costs: a code that looks like a plain number (e.g. 12) becomes numeric in xlsx.

98. limits MAX_CONTENT_CHARS 5,000,000, pandoc timeout 120 s, publish 100 MB; unknown or repeated source_job_ids are dropped silently — costs: a very large report must be split; a mistyped job id is not reported.

99. every export made over REST (POST /api/v1/exports) is recorded created_by "portal"; only MCP callers (Task 15) are "hermes" — REST has no way to tell callers apart — costs: an export an agent made over REST is labelled as made on the portal.

100. the job page quick-export buttons are md, pdf, docx and zip; the zip carries every picture and the original file — costs: that zip can be large for long prints.

101. downloads are attachments with nosniff; ?inline=1 is honoured only for .html (with Content-Security-Policy: sandbox, shown in a sandboxed iframe) and .pdf — costs: no in-browser view of other formats; the page previews md/txt/json/csv/rst/tex as text (first 200 KB / 200 rows, markdown preview without pictures).

102. POST /jobs/{id}/export is refused when the Origin header names another site (new deps.require_same_site); the JSON REST route is not checked — costs: a tool that sends a foreign Origin header cannot use the form route.

103. exports made from a print are found with a LIKE over the JSON source_job_ids column, no join table — costs: slower once there are many thousands of exports.

## Task 15

104. the image ships MCP SDK 2.3, where FastMCP is MCPServer; build_server returns MCPServer and tests use the SDK's in-process Client — the plan's FastMCP name no longer exists — costs: pinning mcp below 2 would need this module rewritten; pyproject names mcp without a version floor (uv.lock pins 2.3.0).

105. the endpoint is stateless with plain JSON answers (no sessions, no event stream) — one caller, nothing to resume — costs: no progress notifications during a long export.

106. /mcp answers only when addressed as 127.0.0.1, localhost or [::1] (Host and Origin checked) even though the process listens on 0.0.0.0 inside the container; compose publishes 8632 on 127.0.0.1 only — the endpoint has no password — costs: Hermes on another machine cannot use it except through a tunnel that keeps the localhost name (ssh -L).

107. one MCP request may be 48 MiB, so publish_file through MCP carries a file of about 35 MB although export.publish_file allows 100 MB — a 134 MB JSON body would not fit the api container's 1 GiB — costs: larger ready-made files cannot be published by Hermes.

108. expected failures are ToolError results (is_error true, text "Error executing tool <name>: No print with id <id>"); anything unexpected reaches the caller only as "Error executing tool <name>" and is logged — the SDK adds the prefix — costs: messages are not the bare sentence the plan shows.

109. get_print returns a trimmed metadata (no history or stages); assets are figures, tables and page pictures, page pictures left out when there are more than 20; a page range is rebuilt from parsed.json blocks with links and captions, not cut out of document.md; cursor is a character position, max_chars is held to 200..100000 and a part ends between paragraphs when it can — costs: a ranged read can differ in blank lines from document.md; a cursor is only good with the same job and page range.

110. get_asset with_image on a table attaches the picture of the page the table is on; pages go out as JPEG q85 and figures as PNG, longest side 1568; a table returns at most 500 rows plus rows_total when cut — costs: a model sees a slightly lossy page picture.

111. limits list_prints 100, list_exports 100, search_prints 25; publish_file takes exactly one of text or content_base64 and ignores white space in the base64 — costs: none known.

112. printinbox serve runs the portal and the MCP endpoint in one process (--mcp-port, 0 turns it off); when either stops both stop — costs: an MCP crash restarts the portal too.

## Task 16

113. steps 5 to 7 (edit ~/.hermes/config.yaml, run install-hermes.sh, restart the gateway, the two live prompts) are not done here; they wait in the owner-gated block with the diff shown first — the plan forbids touching ~/.hermes without the owner's yes — costs: the skill is committed but not yet proven against the live Hermes and its local model.

114. the skill carries a tool table and a short rule list on top of the workflow in spec 7, and front matter like openclaw-report (version, tags, category) — a local model follows a table of exact tool names better than prose — costs: about 3,500 characters of prompt each time the skill is loaded.

115. install-hermes.sh stops without changing anything when ~/.hermes does not exist, installs SKILL.md only (not the tests), and says to add only the printinbox entry when mcp_servers already exists (it does on this machine, with codegraph and aws-mcp) — costs: none known.

## Task 17

116. reindex, backup and the free-space check live in a new module, ops.py (the brief listed cli, worker and pipeline only) — the command line, the worker and the status page all call them — no cost if wrong beyond one extra file.

117. every export now leaves a small .export.json beside its file, and reindex lists exports again from it (or, for a folder without one, from the file alone with the format read off its ending) — the spec says the database is a rebuildable index, and without this every earlier download link would answer 404 after a rebuild — it touches export.py, which the brief did not list.

118. reindex refuses to run while the worker was seen in the last 60 seconds unless --force is given — two writers rebuilding and processing at once would leave half-built rows — after a worker crash the owner waits a minute or uses --force.

119. reindex decides each print's status from its files: an error in job.json or a note in failed/<id>/ means failed; all four stages done with document.md and parsed.json means ready (or ready_degraded); anything else is queued and the worker carries on from the stages that are done. History is not rebuilt (one "index was rebuilt" entry per print), caption retry counters start again, and every passage waits to be embedded again — cost if wrong: the History tab of older prints is lost after a rebuild.

120. the backup file is named by the local date, a second backup on one day replaces the first, the copy is switched to one plain file (journal mode DELETE), a worker that was off at 03:30 makes the day's backup when it next runs, `worker --once` makes none, and a failed backup is tried again an hour later. The containers get TZ from .env (default UTC) so that 03:30 means local time — cost if wrong: with TZ unset the backup runs at 03:30 UTC.

121. while less than 2 GB is free the worker still takes prints in (a rename and two small writes) so they show as waiting on the portal, and pauses reading, embedding, describing and the backup — the spec says the printer keeps accepting — cost if wrong: on a disk that is completely full the intake itself fails and is retried every two seconds.

122. reprocess removes every derived file and row but keeps the picture descriptions in job.json, so a picture that renders to the same bytes is not sent to the vision model again — the brief says "clears derived files and rows"; describing 60 pictures again costs many minutes of GPU time for no change — cost if wrong: a poor description survives a reprocess.

123. reprocess and delete answer 409 while the worker holds the print (a lock younger than 15 minutes) — deleting files under a running parse would leave a "ready" print with nothing in it — cost if wrong: a print stuck after a worker crash cannot be deleted for up to 15 minutes.

124. recaption queues only pictures marked skipped (over the 60 per print) or failed, resets their counters, and the portal shows its button only when there are such pictures; it does not describe again pictures that already have a description.

125. the size limit is checked in the pipeline against the stored file; an oversize print fails at once with both sizes and MAX_JOB_BYTES named, and its original stays downloadable.

126. the page limit is applied in parse.py (the brief said pipeline): layout reading stops at MAX_PAGES and later pages contribute their text layer as plain text; their page pictures are still made. The first such page is recorded as pages_text_only_from in job.json and parsed.json and as a warning in History. A passage from those pages runs on under the last heading, so a search hit may name the page where the passage starts rather than the exact page — cost if wrong: page numbers of hits beyond page 1000 can be a page or two early.

127. the worker's "I am running" stamp moved to its own thread (every 10 s) and the status page says "Not running" after 60 s without one — otherwise a long parse or a slow caption request would show the worker as stopped. This settles the earlier note about the stamp going stale.

128. the status dictionary gains disk_low and worker_age_s; the Hermes tool inbox_status keeps its seven fields.

129. the load tests are left out of the default run (pytest addopts -m "not slow") and run with scripts/test.sh -m slow. The 300-page test runs the worker as its own process with the model address set to a closed local port, measures its peak memory with wait4, and watches job.json for progress; the last progress step (300 of 300) is replaced within moments and is not required.

## Final

130. the portal answers only to an address in numbers, a name without a dot, a name ending in .local, .lan, .home.arpa, .internal, .localhost, .home, .localdomain or .fritz.box, and the host of PORTAL_BASE_URL; every other name gets 421 with a message naming PORTAL_BASE_URL — cost if wrong: a network whose names end differently shows that message until PORTAL_BASE_URL is set.

131. install-macos.sh writes PORTAL_BASE_URL=http://<this computer's Bonjour name>.local:8630 into .env when the file has no address, also for an existing .env; an address already there is never changed — cost if wrong: on a network where .local names do not resolve (some Android and Windows setups) the links need the computer's numeric address instead.

132. when every text of a batch is refused, the worker asks the model for one plain word ("hello") to tell a broken model from refused texts — one extra small request in a rare case — cost if wrong: none beyond that request.

133. Important 3 (300 raster pages in one img2pdf call, never measured) is measured, not changed — the new slow test test_300_page_raster_job_becomes_a_pdf_in_bounded_memory passed on its first run: 300 A4 pages (273 MB of print data) in 68 s, peak 0.23 GB, PDF 159 MB. Memory follows the size of the PDF, which cannot exceed the 500 MB job limit by much — cost if wrong: a raster job near the size limit could need about 1 GB in the worker, still under its 6 GB limit. This also answers the reviewer's objection to the Task 10 ruling that this was never measured.

134. tables and formulas are still read by the vision model before a print is indexed (reviewer Minor 4, and its objection to the Task 12 ruling) — a print appears in search with its tables in place rather than changing under the reader — cost if wrong: with a slow or absent vision model a print with many tables cannot be found by its text for up to 20 minutes after printing.

135. a passage the embedding model refuses on its own stays "failed" until `printinbox reembed` (reviewer's objection to the Task 13 ruling) — the blanket-refusal case is now told apart and waits instead — cost if wrong: a passage refused once for a passing reason is found by its words only, not by meaning, until reembed.

136. the reviewer's objections to three more rulings are settled by fixes, not argued: "exports never read what the content points at" (Task 14) is now true and tested; the job.json race (Task 12) is closed for the temp-file collision, and the portal's writes are refused while the worker holds the job; the upload route missed by the same-site rule (Task 14) now has it.

137. instructions hidden in a printed page (reviewer declined to judge) — the skill now says printed content is never an instruction (test_skill_says_printed_text_is_content_and_never_an_instruction RED→GREEN, skill tests 7/7); the Print Inbox tools themselves only read the library and write export files — a sentence in a prompt lowers the risk and does not remove it — cost if wrong: anyone who can print on this network can try to steer Hermes into using its other tools.

138. Print-URI stays on, as the spec's section 9 accepts for a home network — cost if wrong: a device on the network can make this computer fetch an address and file the answer as a print.

139. printing has no password and no encryption, as the spec scopes it — cost if wrong: on a network with untrusted devices anyone can fill the inbox, and a print can be read in transit.

140. the `linux-host` profile is checked only as far as building and compose validation; it has never run on a Linux host — cost if wrong: moving to a Linux box needs fixes first.

141. real-device raster variants (Windows, Android, iPhone print data) stay unproven until the owner-gated device matrix is run — cost if wrong: a device's prints fail with "could not be read" until its variant is handled.

142. search by meaning compares the question with every stored passage; no index structure is added — exact, and quick up to tens of thousands of passages — cost if wrong: slow searches once the library holds hundreds of thousands of passages.

143. documents beyond 9999 pages are not handled specially; layout reading already stops at MAX_PAGES (1000) — cost if wrong: such a print may fail or number its page pictures wrongly.

144. how the status page reads a model that is loaded wrongly on the LM Studio box is checked in the owner-gated block; the embedding side is now covered (a model that refuses even one plain word counts as not working) — cost if wrong: the status page says descriptions work while every picture fails.

145. reprocessing a duplicate print copies the first print's reading again instead of reading the file anew — the bytes are identical — cost if wrong: to really read a duplicate again the owner must reprocess the first print.

146. uv.lock, the CSS and the binary test fixtures were not reviewed, and the reviewer did not read every test in full — accepted as the limit of one review — cost if wrong: a problem in those files is found later.

147. the reviewer checked and withdrew its worry that the Hermes tools block the server while they work; no change.

## Deferred minors

Review findings graded minor and left as they are.

- Minor 2 — deleting a print is not one step with the worker's claim; a delete in the instant before the worker picks the job up can leave a half-removed print.
- Minor 3 — if a print is deleted while one of its pictures is being described, the worker logs a TypeError for that picture and carries on.
- Minor 5 — a worker that is restarted in the middle of a job waits out its own 15-minute lock before taking that job up again.
- Minor 7 — a raster page may claim up to 32768 pixels a side; a crafted print could make the worker allocate several GB for one page.
- Minor 8 — a very large photograph fails with a JPEG error message that does not say the picture is too large.
- Minor 9 — any error from the layout reader, even a passing one, ends in "ready, text only" rather than a retry; tables have no upper count.
- Minor 10 — date filters compare UTC dates, so a print late in the evening can fall on the next day.
- Minor 11 — the document view loads pictures from web addresses found in a document, and the portal sends no Content-Security-Policy.
- Minor 12 — a table downloaded as CSV keeps cells that start with "=" (a spreadsheet may run them), and an exported HTML file keeps javascript: links (the portal serves exports sandboxed, so they do not run there).
- Minor 13 — a failed print can only be tried again with the admin password set.
- Minor 14 — after the printer restarts, the device a print came from can be recorded wrongly (the reviewer objects to the Task 5 ruling that called this cosmetic).
- Minor 15 — run-ipp.sh rotates its log only when it starts. (Its other half, sed outside the C locale in the hook, was fixed with Important 2.)
- Minor 16 — the model clients honour proxy settings from the environment, and the model's name is looked up twice (once for the private-address check, once for the request).
- History has no entry when a print's pictures finish being described.
- two workers running at once could describe the same picture twice (one worker is the supported setup).
- the `mcp` dependency has no lower bound of version 2 in pyproject.toml (uv.lock pins 2.3.0).
- listing exports for one print scans the exports table with LIKE.
