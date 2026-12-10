#!/bin/sh
# Host-side tests: the IPP hook and run script need the real ippeveprinter,
# which lives on the host, not in the container. The skill tests run here
# too, since the skill ships in this repo.
set -eu
cd "$(dirname "$0")/.."
exec uv run --no-project --python 3.12 --with pytest pytest tests/frontend skills -q "$@"
