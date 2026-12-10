#!/bin/sh
# Installs the AI Print Knowledge Server skill for Hermes: copies SKILL.md into
# ~/.hermes/skills/productivity/ai-print-knowledge-server/ and prints what to add to
# ~/.hermes/config.yaml. It does not edit the configuration and does not
# restart anything; those two steps are done by hand.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
skill="$here/../skills/ai-print-knowledge-server/SKILL.md"
hermes="$HOME/.hermes"

if [ ! -d "$hermes" ]; then
    echo "Hermes is not set up for this user: $hermes does not exist. Nothing was changed." >&2
    exit 1
fi
if [ ! -f "$skill" ]; then
    echo "The skill file is missing: $skill" >&2
    exit 1
fi

target="$hermes/skills/productivity/ai-print-knowledge-server"
mkdir -p "$target"
cp "$skill" "$target/SKILL.md"
echo "Installed the skill: $target/SKILL.md"

cat <<'EOF'

Two steps are left, by hand:

1. Add this to ~/.hermes/config.yaml. If the file already has an
   "mcp_servers:" key, add only the "ai-print-knowledge-server:" entry under it.

mcp_servers:
  ai-print-knowledge-server:
    url: http://127.0.0.1:8632/mcp
    enabled: true

2. Restart the gateway, then check that the server is listed:

   launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway
   hermes mcp list
EOF
