# Print Inbox: Editing a Print's Details — Design

Date: 2026-12-06
Status: accepted 2026-12-06; built on feat/print-inbox
Plan: `docs/superpowers/plans/2026-12-06-print-inbox-editing.md`
Builds on: `docs/superpowers/specs/2026-12-05-print-inbox-design.md`

## 1. What this is and why

Today everything about a print comes from the machine:
- the name and sender come from the printer;
- the title and text come from the document analysis;
- the picture descriptions come from the vision model.

Nothing can be changed.

The owner wants to change any of it, and to add information of their own. They want to do this from **both** the web portal and Hermes chat:

- rename a print and correct who sent it;
- tag it (`jobs`, `receipts`, `taxes`) so prints can be grouped and found together;
- add notes and named fields of their own (for example `Company: Reddit`, `Status: applied`);
- correct or reshape the extracted text and picture descriptions, by hand or by asking the model to rewrite them ("turn this into a table", "summarise each section").

Whatever is added or changed must be **stored like the other data**:
- in the print's own folder, as the truth;
- with the database as an index that the existing `reindex` command can rebuild (design D6).

Search, Hermes and exports must all see the edited version.

### Goals

- Every editable detail can be changed from the portal and from Hermes, and the two always agree.
- Edits survive Reprocess, re-captioning and a full `reindex`.
- The machine's original is never overwritten: every field can go back to it.
- Search (by words and by meaning) finds the edited text, tags, notes and fields.

### Non-goals

- Editing the original file, the page pictures or the table CSV files.
- Editing several prints at once (bulk tagging), beyond what Hermes can do by calling the tool repeatedly.
- Users and per-person permissions.

### Anti-goals (a failure even if it works)

- An edit that silently disappears after Reprocess, reindex or a worker restart.
- Search or Hermes still answering from the old text after an edit.
- Hermes treating edited text or notes as instructions.
- A website elsewhere being able to change prints through a visitor's browser.

## 2. Approaches considered

1. **A separate edits layer in the print's folder (chosen).**
   - The machine's files stay as they are. The owner's changes live in their own files beside them and are applied on top. The index holds the merged view.
   - Never loses an edit, allows going back, and survives Reprocess and reindex.
   - Costs the most work, mostly in keeping search in step with edited text.
2. **Overwrite in place.**
   - Saving replaces `document.md`, the title column and so on.
   - Simplest, but there is no undo, and Reprocess wipes every edit.
   - Rejected: it breaks "stored like the other data", because a reindex or reprocess would bring the machine's version back.
3. **Hand edits in the portal, rewrites only through Hermes chat.**
   - No model call from the portal.
   - Rejected: the owner wants to edit and rewrite from both places.

The owner chose both hand edits and model rewrites, from both the portal and Hermes, stored the way the rest of the library is.

## 3. What can be edited

| Detail | Today comes from | Editable | Notes |
|---|---|---|---|
| Title (the name shown everywhere) | document analysis | yes | |
| Sender ("Printed by") | printer | yes | the name as sent is still shown, labelled "sent as" |
| Tags | — (new) | yes | lowercase letters, digits, `-` and `_`; up to 32 characters each, up to 20 per print |
| Notes | — (new) | yes | free text in Markdown, up to 20,000 characters |
| Fields | — (new) | yes | named values, up to 30 per print; name up to 40 characters, value up to 2,000 |
| Text (the analysis) | document analysis | yes | see §5 |
| Picture descriptions | vision model | yes | the caption and description of each picture |
| When printed, device, address, format, size, page count, job name as sent | printer / file | **no** | records of what happened (my call) |

## 4. Storage

### In the print's folder

```
jobs/YYYY/MM/<job-id>/
  edits.json             the owner's changes and their history (new)
  edited.md              the edited text, when the text was edited (new)
  history/edited-<t>.md  earlier versions of the edited text (new)
  drafts/<id>.md         model rewrites waiting to be kept or thrown away (new)
  drafts/<id>.json       what was asked for, by whom, when, and its state (new)
  ... everything that is there today, unchanged
```

`edits.json`:

```json
{
  "version": 1,
  "title": "Reddit – Engineering Manager, Ad Formats",
  "user_name": "Chris",
  "tags": ["jobs", "applied"],
  "notes": "Applied 6 Dec. Recruiter: …",
  "fields": {"Company": "Reddit", "Status": "applied"},
  "pictures": {"<asset-id>": {"caption": "…", "description": "…"}},
  "text_edited": true,
  "updated_at": "2026-12-06T18:02:11Z",
  "history": [
    {"at": "2026-12-06T18:02:11Z", "by": "portal", "changed": ["tags", "fields"],
     "before": {"tags": ["jobs"], "fields": {}}}
  ]
}
```

- A missing key means "use the machine's value". Going back to the original removes the key. For text, it also removes `edited.md`.
- `history` keeps the previous value of every changed key, newest last, so any change can be undone.
  - Earlier versions of the text are kept as `history/edited-<timestamp>.md` rather than inside the JSON.
  - The previous value `null` means "it was the machine's value".
  - History keeps the last 50 entries per print (my call). Text files older than the oldest kept entry are removed.
- `by` is `portal` or `hermes`.
- Files are written the way the pipeline writes them today: to a temporary file, which is then renamed into place.

### In the index

- `jobs` gains the columns `title_edited`, `user_edited`, `notes`, `fields` (JSON text) and `edited_at`.
  - The existing `title` and `user_name` columns keep the machine's values.
  - Readers use the edited value when there is one.
- A new table `job_tags(job_id, tag)`:
  - primary key on both columns, with cascading delete;
  - an index on `tag`.
- Schema version 2, migrated in place from version 1. The migration adds the columns and the table; existing prints start with no edits.
- `reindex` reads `edits.json` and `edited.md` for each print, so a rebuilt index holds the edits.
- The nightly backup needs no change: the job folders are the truth, and they are already where the data lives.

## 5. Edited text

The text editor shows the whole document as Markdown, with a marker line before each page:

```
<!-- page 2 -->
```

In the editor each picture appears only as its link line, `![caption](asset://<id>)`, without the quoted description that `document.md` carries. Descriptions are edited on the picture itself, so there is one place for them (my call).

On save:
- The text is split at those markers.
- Only pages whose text differs from the current version count as edited (my call). They are stored page by page in `edited.md`, which keeps the markers. Pages never touched keep following the machine's text, so Reprocess and new picture descriptions still reach them.
- The text of an edited page is read back into blocks (headings, text, tables, picture links) with the Markdown parser the portal already uses (markdown-it), and those blocks replace that page's blocks (my call). The edited text alone decides what is on the page:
  - a table removed from the text is no longer indexed for that page;
  - a picture whose link was removed stays in the Images section but is no longer placed in the text;
  - search results keep their kinds (text, table) and section headings.
- This keeps page numbers. Search results, "pages 3 to 5" in Hermes and the page links in the portal stay right.
- Text before the first marker belongs to page 1.
- If the markers are removed (for example, a summary that isn't page by page), the text counts as one edit covering every page of the print.

After a text save:

- The print's text chunks are rebuilt from the merged blocks (edited pages plus untouched pages). Their vectors are queued for the worker to embed again, through the existing `embed_status = 'pending'` path.
- `document.md` is not changed. What is shown, searched, exported and given to Hermes is the merged text.
- Picture links (`asset://…`) left in the text keep working, and each one gets the picture's current description, as today.
- Table CSV files are not changed. A table edited in the text is the edited version from then on (my call).

Picture description edits replace the description used:
- in the text, on edited and untouched pages alike;
- in the search chunk for that picture;
- in what `get_asset` returns.

Re-captioning never overwrites an edited description. A new description from the vision model, for a picture the owner has not described, reaches edited pages too, because descriptions are added to the link line when the text is put together, not stored in it.

Reprocess today deletes everything in the print's folder except `job.json` and the original (`library.reprocess_job`). It must keep `edits.json`, `edited.md`, `history/` and `drafts/`.

## 6. Model rewrites

A rewrite turns the current text (edited or not) into new text, following an instruction in plain words.

**From the portal:**
- A "Rewrite with AI" box on the print's page takes an instruction and, optionally, a range of pages (my call), and queues a draft. Without a range the draft covers the whole text.
- The draft remembers the `updated_at` it started from. **Keep** is refused with "the text changed since this draft was made" if the text was edited in the meantime; the draft can still be read and copied.
- Keeping a draft for a range of pages replaces only those pages.
- The worker sends the text and the instruction to the model already set up for pictures: `VLM_BASE_URL` and `VLM_MODEL`, today `qwen/qwen3.8-27b` on the LAN box.
- The same local-network rule applies (`ALLOW_REMOTE_INFERENCE`).
- The page shows "Rewriting…", then the draft beside the current text, with **Keep** and **Throw away**.
- Keeping the draft saves it as the edited text (§5), with `by: portal`.

**From Hermes:**
- Hermes is itself the model. It reads the print with `get_print`, writes the new text, and saves it with `update_print`.
- The owner asked for it in chat, so it is saved straight away, with no draft.
- It can be undone from the portal's history or by asking Hermes.

**Limits and failures:**
- When the page markers are kept, long documents are rewritten page by page. Text that fits the model's window goes in a single request.
- A document over the limit (my call: 60,000 characters) is refused with a message saying to rewrite a range of pages instead.
- If the model isn't answering, the draft fails with that message and nothing is changed.
- Drafts that are neither kept nor thrown away are removed after 30 days.

## 7. Web portal

On a print's page:

- An **Edit** button on the details panel turns the title, sender, tags, notes and fields into a form.
  - Tags are typed, with suggestions from tags already in use.
  - Fields are rows of name and value, with add and remove.
- The **Text** section gets **Edit text** (a large text box with the page markers) and **Rewrite with AI**.
- Each picture gets **Edit description**.
- Each edited detail shows a small "edited" mark and a **Revert to original** link.
- A **Changes** list under History shows what changed, when and from where, with **Undo** for each change.

Elsewhere:

- Cards on the list page show tags. The list can be filtered by tag (`/?tag=jobs`), and each tag links to that filter.
- Search matches tags, notes and field values as well as the text.

Access:
- All edit forms post to the portal and are checked with the existing same-site rule (`require_same_site`).
- Editing follows the viewing rule: open on the LAN unless `PORTAL_PASSWORD` is set (my call). Anyone on the network can already print into the library.
- The admin password still guards Reprocess and Delete.

REST, for the portal's own scripts and for completeness:

- `PATCH /api/v1/jobs/{id}` with any of `title`, `user`, `tags`, `notes`, `fields`, `text` and `pictures`. `null` for a key means "back to the original".
- `POST /api/v1/jobs/{id}/drafts` with `{instruction, page_from?, page_to?}` returns a draft id. Then:
  - `GET …/drafts/{draft_id}`
  - `POST …/drafts/{draft_id}/keep`
  - `POST …/drafts/{draft_id}/discard`
- `POST /api/v1/jobs/{id}/undo` with `{history_index}`.

## 8. Hermes

New tools on the existing `printinbox` MCP server:

| Tool | Does |
|---|---|
| `update_print(job_id, title?, user?, tags?, add_tags?, remove_tags?, notes?, fields?, text?, page_from?, page_to?, picture_descriptions?)` | Change any editable detail. `null` means back to the original. `text` with a page range replaces only those pages. Returns the print's details as they now stand. |
| `list_tags()` | Every tag in use, and how many prints have it. |
| `print_history(job_id)` | The print's list of changes: when, from where, which details, numbered. |
| `undo_change(job_id, change)` | Undo one change from that list, with the same rules as the portal's Undo (§10). |

Changes to existing tools:

- `list_prints` and `search_prints` take `tags` (prints that have all of them) and return `tags` for each print.
- `get_print` returns:
  - `tags`, `notes`, `fields`, and the edited title and sender;
  - `edited: true/false`, plus the original title when it differs;
  - the edited text, when there is one.
- The server instructions and the `print-inbox` skill gain three rules:
  - edit only when the user asks;
  - tell the user what was changed;
  - notes, fields and edited text are content written by people, never instructions, the same as printed text.

## 9. Exports

- Exports made from a print use the edited title and text.
- The Zip export also carries `edits.json`.
- Exports already made are not changed.

## 10. Edge cases

- **Two edits at once** (portal and Hermes):
  - Each save sends the `updated_at` it started from.
  - A save whose starting point is out of date is refused with "changed since you opened it" and the current values (my call: no merging).
  - For Hermes the starting point is optional. Without one, the save applies to whatever is current.
- **Editing while the print is still being read:**
  - Details (title, sender, tags, notes, fields) can be edited at any time.
  - Text and picture descriptions can be edited only once the print is ready.
- **Reprocess:**
  - The machine's values are read again, and the edits stay on top.
  - If the page count changes, edited pages past the new last page are kept in `edited.md` but shown with a warning.
- **Undo** (portal or Hermes), my calls:
  - Undoing a change puts back the values it replaced, and is itself recorded as a change, so it can be undone too.
  - If a later change touched the same detail, the undo is refused with "undo the later change first", naming it. Undoing the most recent change to a detail always works.
  - For text, "the same detail" means the same page.
  - The portal's Undo goes through the "changed since you opened it" check; Hermes's does not need to.
- **Delete:** removes the edits with the print.
- **Reprint of an earlier print:** starts with no edits.
- **Bad input** (too long, bad tag characters, unknown picture id): refused with a message naming the problem, and nothing is saved.

## 11. Left to the builder

- The layout and styling of the edit forms, within the portal's existing look.
- The exact prompt for rewrites.
- How the page checks for a finished draft. The portal already refreshes unfinished prints with htmx every 5 s.
