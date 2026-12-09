#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../src"

requirements="$(mktemp)"
trap 'rm -f -- "$requirements"' EXIT

uv export --locked --no-dev --no-emit-project --format requirements-txt \
    --output-file "$requirements" --quiet
uv venv --python 3.15 --allow-existing .venv
uv pip sync --python .venv/bin/python --require-hashes --only-binary :all: \
    "$requirements"
