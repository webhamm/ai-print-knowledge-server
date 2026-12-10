#!/bin/sh
# Brings the AI Print Knowledge Server containers up. Run once at login by launchd
# (local.ai-print-knowledge-server-stack) from the installed copy, beside compose.yaml and .env.
#
#   APKS_PODMAN   podman program (default: podman)
set -eu

here=$(cd "$(dirname "$0")" && pwd)
podman=${APKS_PODMAN:-podman}
cd "$here"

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
