# AI Print Knowledge Server

A virtual network printer that AI assistants can read.

Print anything to it, from any device on your network. A vision model reads
each page. The text, tables and pictures are indexed for search by meaning.
Assistants such as Hermes, Claude Code, Codex, OpenClaw and Claude Desktop
search and read your prints over MCP. You browse and edit them in a web portal.

Formerly Print Inbox. The macOS installer and the installed services still
read settings named `PRINTINBOX_*`; `podman compose` run by hand reads only the
`APKS_*` names, so rename them in a `.env` you keep
(`sed -i.bak 's/^PRINTINBOX_/APKS_/' .env`). An existing
Print Inbox install does not upgrade by itself: see
[Upgrading from Print Inbox](#upgrading-from-print-inbox).

## What it looks like

1. **Add it like any printer.** It announces itself on the network; no driver to install.

   ![macOS Add Printer dialog listing AI Knowledge as a Bonjour printer](docs/img/01-add-printer.png)

2. **It sits beside your real printers.**

   ![macOS printer list with AI Knowledge idle beside a physical laser printer](docs/img/02-printer-listed.png)

3. **Print from any app.** Choose AI Knowledge as the destination.

   ![Browser print dialog with AI Knowledge chosen as the destination for a three-page schedule](docs/img/03-print-dialog.png)

4. **Browse and search in the portal.** Thumbnails, titles, who printed what, status and tags.

   ![Portal list of prints with thumbnails, titles, who printed them, status and tags](docs/img/04-portal-prints.png)

5. **Correct the details.** Title, who printed it, tags and notes.

   ![Edit details form with title, printed by, tags and notes](docs/img/05-edit-details.png)

6. **Rewrite with AI.** Give an instruction for a page; the model drafts new text for you to review.

   ![Rewrite with AI page showing an instruction being applied to page 1 of a print](docs/img/06-rewrite-with-ai.png)

## Requirements

- macOS or Linux.
- podman, with `podman compose`. If that runs `podman-compose`, version 1.1 or
  newer, and not 1.3.0: older ones do not know the `linux-host` profile, and
  1.3.0 passes settings you left unset to the containers as unreadable text.
- An OpenAI-compatible endpoint that serves a vision model and an embedding
  model. Set it with `VLM_BASE_URL` and `EMBED_BASE_URL` in `.env`. There is
  no default address. Without one, prints are still read and found by keyword,
  but pictures get no description and search by meaning is off.
- On Linux, for the printer: the Avahi daemon running on the host
  (`avahi-daemon`). The printer does not start without it.
- For `scripts/smoke.sh` without `--upload`: `ipptool` on the host. macOS has
  it; on Linux it comes with the CUPS tools (`cups-ipp-utils` or
  `cups-client`, depending on the distribution).

## Quick start

1. Copy the settings, then set `VLM_BASE_URL` in `.env` to where your models
   run. For a model server on this computer, such as Ollama or LM Studio, that
   is `http://host.containers.internal:<port>/v1`. On Linux the model server
   must then listen on more than `127.0.0.1` (for Ollama, `OLLAMA_HOST=0.0.0.0`).

   ```
   cp .env.example .env
   ```

2. Build and start the services:

   ```
   podman compose up -d --build
   ```

3. Start the printer, which has to run on the host to be seen on your network.

   - macOS:

     ```
     frontend/install-macos.sh
     ```

   - Linux:

     ```
     podman compose --profile linux-host up -d --build
     ```

4. Check that a test page is printed, read and found by search:

   ```
   scripts/smoke.sh
   ```

   It prints `READY` and the portal link when everything works. Use
   `scripts/smoke.sh --upload` to skip the printer and hand the page to the API.

On macOS, once the installer has run, the settings that count are in
`~/.ai-print-knowledge-server/.env`, not in the repository's `.env`. After
editing that file, run `frontend/install-macos.sh` again to apply it. Do not
run `podman compose up -d` in the repository folder to apply a change: it
reads the repository's `.env`.

Then add "AI Knowledge" as a network printer on any device. It is also
reachable by address: `ipp://<this computer>:8631/ipp/print`.

## Upgrading from Print Inbox

On macOS. The install folder, launch agents, volumes and printer name all
changed, so the installer will not run while the old launch agents exist. This
keeps your documents and index. It deletes nothing: the old folders and
volumes stay until you remove them yourself.

1. Build the new image: `podman build -t localhost/ai-print-knowledge-server:local -f Containerfile .`
2. Stop the old install and move its launch agents aside:

   ```
   launchctl bootout gui/$(id -u)/local.print-inbox-ipp
   launchctl bootout gui/$(id -u)/local.print-inbox-stack
   podman compose -f ~/.print-inbox/compose.yaml down
   mkdir -p ~/.print-inbox/launch-agents-off
   mv ~/Library/LaunchAgents/local.print-inbox-*.plist ~/.print-inbox/launch-agents-off/
   ```

3. Copy the settings, with the names changed:

   ```
   mkdir -p ~/.ai-print-knowledge-server
   sed 's/^PRINTINBOX_/APKS_/' ~/.print-inbox/.env > ~/.ai-print-knowledge-server/.env
   ```

   Keep your documents where they are. The copied `.env` already points
   `APKS_DATA` at the old folder (usually `~/PrintInbox`), and the index
   refers to the files in it, so there is nothing to move. If it has no
   `APKS_DATA` line, add one with that folder. Leaving it out would start an
   empty library in `~/AIPrintKnowledge`. If the old `.env` named the printer
   "Hermes Print Inbox", delete that line to get "AI Knowledge".
4. Copy the index. Do this only while the old stack is stopped (step 2), or
   the copy can miss recent writes.

   ```
   if podman volume exists ai-print-knowledge-server-db; then
     echo "ai-print-knowledge-server-db already exists: stop here"
   else
     podman volume create ai-print-knowledge-server-db
     podman run --rm -v printinbox-db:/from:ro -v ai-print-knowledge-server-db:/to localhost/ai-print-knowledge-server:local cp -a /from/. /to/
     podman volume exists ai-print-knowledge-server-models || podman volume create ai-print-knowledge-server-models
     podman run --rm -v printinbox-models:/from:ro -v ai-print-knowledge-server-models:/to localhost/ai-print-knowledge-server:local cp -a /from/. /to/
   fi
   ```

   If the first line says the volume already exists, stop and look at what is
   in it before you go on. Copying into it would mix two indexes.
5. Run the installer: `frontend/install-macos.sh`. It keeps the `.env` you
   copied.
6. Add the printer again on each device. Its name changed to "AI Knowledge",
   so the old printer entry no longer works.
7. If you use Hermes, run `scripts/install-skill.sh hermes`, replace the old
   `printinbox:` entry under `mcp_servers:` with the block it prints, and move
   `~/.hermes/skills/productivity/print-inbox` out of the skills folder so
   Hermes does not load two skills.

To go back, move the launch agents from `~/.print-inbox/launch-agents-off/`
into `~/Library/LaunchAgents/` and load them with `launchctl bootstrap`.

## Ports

| Port | What | Who can reach it |
| ---- | ---- | ---------------- |
| 8630 | Portal and REST API | The local network |
| 8631 | The printer (IPP) | The local network |
| 8632 | MCP endpoint for assistants (`/mcp`) | This computer only |

## Tests

- `scripts/test.sh` runs the suite inside the project image.
- `scripts/test-host.sh` runs the tests that need the host: the printer scripts
  and the skill.

## Connect an assistant

See [docs/harnesses.md](docs/harnesses.md) for Hermes, Claude Code, Codex,
OpenClaw, Claude Desktop, any other MCP client, and an assistant on another
machine.

## License

[MIT](LICENSE).
