#!/bin/sh
# Usage: install-skill.sh <harness>
#
# Installs the AI Print Knowledge Server skill for one assistant and prints the
# MCP config to add by hand. It never edits a harness config file and never
# restarts anything.
#
# Harnesses: hermes, claude-code, codex, openclaw, claude-desktop
#
# Set APKS_MCP_URL to use another endpoint (default http://127.0.0.1:8632/mcp).
#
# Exit 0: installed. Exit 1: that harness is not set up for this user, nothing
# was changed. Exit 2: unknown or missing harness.

set -eu

K=ai-print-knowledge-server
URL=${APKS_MCP_URL:-http://127.0.0.1:8632/mcp}
here=$(cd "$(dirname "$0")" && pwd)
skill="$here/../skills/$K/SKILL.md"

usage() {
    echo "Usage: install-skill.sh <hermes|claude-code|codex|openclaw|claude-desktop>" >&2
}

case "${1:-}" in
    -h|--help)
        sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
        exit 0
        ;;
    hermes)         need="$HOME/.hermes";   dest="$HOME/.hermes/skills/productivity/$K" ;;
    claude-code)    need="$HOME/.claude";   dest="$HOME/.claude/skills/$K" ;;
    codex)          need="$HOME/.codex";    dest="$HOME/.agents/skills/$K" ;;
    openclaw)       need="$HOME/.openclaw"; dest="$HOME/.openclaw/skills/$K" ;;
    claude-desktop) need="";                dest="" ;;
    *)
        usage
        exit 2
        ;;
esac

if [ -n "$need" ] && [ ! -d "$need" ]; then
    echo "$1 is not set up for this user: $need does not exist. Nothing was changed." >&2
    exit 1
fi
if [ ! -f "$skill" ]; then
    echo "The skill file is missing: $skill" >&2
    exit 1
fi

if [ "$1" = claude-desktop ] && ! command -v zip >/dev/null 2>&1; then
    echo "claude-desktop needs the zip program, and it is not installed. Nothing was changed." >&2
    exit 1
fi

if [ "$1" = claude-desktop ]; then
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    mkdir "$tmp/$K"
    cp "$skill" "$tmp/$K/SKILL.md"
    out="$PWD/$K-skill.zip"
    rm -f "$out"
    (cd "$tmp" && zip -qrD "$K-skill.zip" "$K")
    mv "$tmp/$K-skill.zip" "$out"
    echo "Wrote the skill: $out"
else
    mkdir -p "$dest"
    cp "$skill" "$dest/SKILL.md"
    echo "Installed the skill: $dest/SKILL.md"
fi

echo
case "$1" in
    hermes)
        cat <<EOF
Two steps are left, by hand:

1. Add this to ~/.hermes/config.yaml. If the file already has an
   "mcp_servers:" key, add only the "$K:" entry under it.

mcp_servers:
  $K:
    url: $URL
    enabled: true

2. Restart the gateway, then check that the server is listed:

   launchctl kickstart -k gui/\$(id -u)/ai.hermes.gateway
   hermes mcp list
EOF
        ;;
    claude-code)
        cat <<EOF
Two steps are left, by hand:

1. Add the server:

   claude mcp add --transport http --scope user $K $URL

2. Check that it is listed:

   claude mcp list
EOF
        ;;
    codex)
        cat <<EOF
Two steps are left, by hand:

1. Add this to ~/.codex/config.toml:

[mcp_servers.$K]
url = "$URL"

2. Check that the server is listed:

   codex mcp list
EOF
        ;;
    openclaw)
        cat <<EOF
Two steps are left, by hand:

1. Add the server:

   openclaw mcp add $K --url $URL --transport streamable-http

2. Check that it answers:

   openclaw mcp doctor $K --probe
EOF
        ;;
    claude-desktop)
        cat <<EOF
Two steps are left, by hand:

1. Add this under "mcpServers" in claude_desktop_config.json:

"$K": {"command": "npx", "args": ["-y", "mcp-remote", "$URL"]}

2. Upload the zip in Settings → Capabilities → Skills.
EOF
        ;;
esac
