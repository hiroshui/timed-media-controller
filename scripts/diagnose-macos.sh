#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' 'Spotify diagnostics require macOS.' >&2
    exit 1
fi
if [ ! -x /usr/bin/osascript ]; then
    printf '%s\n' 'Could not find /usr/bin/osascript.' >&2
    exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'Install uv with brew install uv before running diagnostics.' >&2
    exit 1
fi
if [ ! -x .venv/bin/python ]; then
    printf '%s\n' 'Run uv sync --locked first to prepare the Python environment.' >&2
    exit 1
fi
uv run --no-sync python --version
printf '%s\n' 'Reading Spotify status through macOS Automation…'
exec uv run --no-sync python -m timed_media.cli --status
