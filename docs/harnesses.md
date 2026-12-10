# Connect an assistant

Each section below gives the install command, the config to add by hand, how
to check it, and how to restart. The installer never edits a harness config.
It copies the skill and prints what to add.

Run every command from the repository folder.

## How it connects

- Streamable HTTP at `http://127.0.0.1:8632/mcp`.
- Stateless. No password.
- Loopback only: the port is published on this computer alone.

The server has thirteen tools: `search_prints`, `list_prints`, `get_print`,
`get_asset`, `create_export`, `export_print`, `publish_file`, `list_exports`,
`inbox_status`, `update_print`, `list_tags`, `print_history` and `undo_change`.

The server sends its own instructions when the assistant connects. The skill
adds the procedure and the rules.

To use another endpoint, set `APKS_MCP_URL` when you run the installer. The
printed config then shows that address.

## Hermes

Install the skill:

```
scripts/install-skill.sh hermes
```

Add this to `~/.hermes/config.yaml`. If the file already has an
`mcp_servers:` key, add only the `ai-print-knowledge-server:` entry under it.

```
mcp_servers:
  ai-print-knowledge-server:
    url: http://127.0.0.1:8632/mcp
    enabled: true
```

Restart the gateway, then check that the server is listed:

```
launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway
hermes mcp list
```

## Claude Code

Install the skill:

```
scripts/install-skill.sh claude-code
```

Add the server:

```
claude mcp add --transport http --scope user ai-print-knowledge-server http://127.0.0.1:8632/mcp
```

Check that it is listed:

```
claude mcp list
```

Restart: start a new Claude Code session.

## Codex

Install the skill:

```
scripts/install-skill.sh codex
```

Add this to `~/.codex/config.toml`:

```
[mcp_servers.ai-print-knowledge-server]
url = "http://127.0.0.1:8632/mcp"
```

Check that the server is listed:

```
codex mcp list
```

Restart: start a new Codex session.

## OpenClaw

This is for OpenClaw on the same computer. For one on another machine, see
"A harness on another machine".

Install the skill:

```
scripts/install-skill.sh openclaw
```

Add the server:

```
openclaw mcp add ai-print-knowledge-server --url http://127.0.0.1:8632/mcp --transport streamable-http
```

Check that it answers:

```
openclaw mcp doctor ai-print-knowledge-server --probe
```

Restart: start a new OpenClaw session.

## Claude Desktop

Claude Desktop reaches the server through the `mcp-remote` bridge, so it needs
Node's `npx`. The custom connectors on claude.ai cannot reach a loopback
address, so they do not work here.

Make the skill zip:

```
scripts/install-skill.sh claude-desktop
```

It writes `ai-print-knowledge-server-skill.zip` in the folder you ran it from.

Add this under `"mcpServers"` in `claude_desktop_config.json`:

```
"ai-print-knowledge-server": {"command": "npx", "args": ["-y", "mcp-remote", "http://127.0.0.1:8632/mcp"]}
```

Upload the zip in Settings → Capabilities → Skills.

Check: the server appears in Claude Desktop's list of connected tools.
Restart: quit Claude Desktop and open it again.

## Any other MCP client

Give it the URL `http://127.0.0.1:8632/mcp` and the transport "streamable
HTTP".

If the client has no skills, paste the body of
`skills/ai-print-knowledge-server/SKILL.md` into its system prompt or rules
file.

## A harness on another machine

Open a reverse tunnel from this computer to the machine that runs the
assistant. Replace `<server>` with its address:

```
ssh -N -R 127.0.0.1:18632:127.0.0.1:8632 <server>
```

If you already keep a tunnel to that machine running (for example from a
launch agent), add the same `-R 127.0.0.1:18632:127.0.0.1:8632` to it.

Then, on that machine, run the installer with the tunnel's port:

```
APKS_MCP_URL=http://127.0.0.1:18632/mcp scripts/install-skill.sh <harness>
```

The config it prints points at the tunnel. Add it as in the sections above.

Know this before you do it:

- Use `127.0.0.1:<port>`, never the Mac's hostname. The server refuses any
  other Host, and `tests/test_mcp.py::test_http_endpoint_answers_on_this_machine_only`
  pins that refusal.
- That machine's agents can read and edit every print.
- `download_url` links point at `PORTAL_BASE_URL` on the home network. They do
  not open from outside it.

## Labels

Changes an assistant makes show in history and exports as "from the
assistant". To use a name instead, set `ASSISTANT_NAME`, for example
`ASSISTANT_NAME=Claude`.

- macOS: the installer keeps its own `.env`, and the running containers use
  that one. Edit `~/.ai-print-knowledge-server/.env` (or the folder you set
  with `APKS_INSTALL_DIR`), then run `frontend/install-macos.sh` again. It
  reloads both login services, and the stack service starts the containers with
  that file. Do not run `podman compose up -d` in the repository folder: it
  reads the repository's `.env`, which does not know your documents folder.
- Linux: edit `.env` beside `compose.yaml`, then run `podman compose up -d`.
