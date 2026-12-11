#!/bin/sh
# Brings the AI Print Knowledge Server containers up. Run once at login by launchd
# (local.ai-print-knowledge-server-stack) from the installed copy, beside compose.yaml and .env.
#
#   APKS_PODMAN   podman program (default: podman)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
podman=${APKS_PODMAN:-podman}
cd "$here"

if ! command -v "$podman" >/dev/null 2>&1; then
    echo "start-stack: $podman was not found (PATH is $PATH). Run frontend/install-macos.sh from the repository again: it records where podman is." >&2
    exit 1
fi

# compose.yaml reads only the APKS_ names. A settings file kept from Print Inbox
# has PRINTINBOX_ names: hand each one over under its new name, unless the new
# name is set here or in the file. (The installer writes the new names into
# the file as well; this covers a file edited since.)
if [ -f "$here/.env" ]; then
    for key in DATA PORT NAME; do
        eval "current=\${APKS_$key:-}"
        [ -z "$current" ] || continue
        grep -q "^APKS_$key=." "$here/.env" && continue
        value=$(sed -n "s/^PRINTINBOX_$key=//p" "$here/.env" | tail -1 | sed "s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/")
        [ -n "$value" ] || continue
        export "APKS_$key=$value"
    done
fi

# Right after login the VM may still be off. Starting one that already runs
# fails, which is fine.
"$podman" machine start >/dev/null 2>&1 || true

tries=0
until "$podman" info >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 30 ]; then
        echo "start-stack: podman did not answer after two minutes" >&2
        exit 1
    fi
    sleep 4
done

# --no-build: the image is built from the repository, never from here.
exec "$podman" compose -f "$here/compose.yaml" up -d --no-build
