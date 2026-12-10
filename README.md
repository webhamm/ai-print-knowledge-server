# AI Print Knowledge Server

A virtual network printer that AI assistants can read.

Print anything to it, from any device on your network. A vision model reads
each page. The text, tables and pictures are indexed for search by meaning.
Assistants such as Hermes, Claude Code, Codex, OpenClaw and Claude Desktop
search and read your prints over MCP. You browse and edit them in a web portal.

Formerly Print Inbox; settings named `PRINTINBOX_*` still work.

## Requirements

- macOS or Linux.
- podman, with `podman compose`.
- An OpenAI-compatible endpoint that serves a vision model and an embedding
  model. Set it with `VLM_BASE_URL` and `EMBED_BASE_URL` in `.env`.

## Quick start

1. Copy the settings and edit what you need (the model endpoint first):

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

Then add "AI Knowledge" as a network printer on any device. It is also
reachable by address: `ipp://<this computer>:8631/ipp/print`.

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
