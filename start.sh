#!/bin/sh
set -eu
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'uv is required. Install it with brew install uv, then rerun ./start.sh.' >&2
    exit 1
fi

# Prefer the existing environment and cache so subsequent starts work offline.
if ! uv sync --locked --no-dev --inexact --offline --quiet; then
    uv sync --locked --no-dev --inexact
fi
exec uv run --no-sync python -m timed_media.app "$@"
