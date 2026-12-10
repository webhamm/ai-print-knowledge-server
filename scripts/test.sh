#!/bin/sh
# Runs the test suite inside the project image, where tesseract, pandoc and
# the WeasyPrint libraries exist. The source tree is mounted, so no rebuild is
# needed after editing code; rebuild only when pyproject.toml or uv.lock change:
#
#   scripts/test.sh --build        rebuild the image, then run the suite
#   scripts/test.sh tests/test_db.py -k wal
set -eu
cd "$(dirname "$0")/.."

# Its own tag, so a test build never replaces the image the running stack uses.
# The model cache volume is shared: it only holds downloaded models.
image=ai-print-knowledge-server:test
if [ "${1:-}" = "--build" ]; then
    shift
    podman build -q -t "$image" -f Containerfile . >/dev/null
fi

exec podman run --rm \
    -v "$PWD":/app \
    -v ai-print-knowledge-server-models:/models \
    -e APKS_DATA=/tmp/ai-print-knowledge-server-data \
    -e APKS_DB=/tmp/ai-print-knowledge-server-db/index.sqlite \
    -w /app "$image" \
    python -m pytest -q -p no:cacheprovider --ignore=tests/frontend "$@"
