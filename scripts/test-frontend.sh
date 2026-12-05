#!/bin/sh
# Host-side tests: the IPP hook and run script need the real ippeveprinter,
# which lives on the host, not in the container.
set -eu
cd "$(dirname "$0")/.."
exec uv run --no-project --python 3.12 --with pytest pytest tests/frontend -q "$@"
