#!/bin/sh
# Runs the test suite inside the project image, where tesseract, pandoc and
# the WeasyPrint libraries exist. The source tree is mounted, so no rebuild is
# needed after editing code; rebuild only when pyproject.toml or uv.lock change:
#
#   scripts/test.sh --build        rebuild the image, then run the suite
#   scripts/test.sh tests/test_db.py -k wal
set -eu
cd "$(dirname "$0")/.."

image=printinbox:local
if [ "${1:-}" = "--build" ]; then
    shift
    podman build -q -t "$image" -f Containerfile . >/dev/null
fi

exec podman run --rm \
    -v "$PWD":/app \
    -v printinbox-models:/models \
    -e PRINTINBOX_DATA=/tmp/printinbox-data \
    -e PRINTINBOX_DB=/tmp/printinbox-db/index.sqlite \
    -w /app "$image" \
    python -m pytest -q -p no:cacheprovider --ignore=tests/frontend "$@"
