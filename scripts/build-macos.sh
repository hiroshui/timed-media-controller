#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' 'Build the macOS executable on macOS.' >&2
    exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'Install uv on the build Mac with brew install uv.' >&2
    exit 1
fi

build_dir=$(mktemp -d "${TMPDIR:-/tmp}/timed-media-build.XXXXXX")
trap 'rm -rf "$build_dir"' EXIT
uv export --locked --no-dev --no-emit-project --output-file "$build_dir/requirements.txt" >/dev/null
uv venv "$build_dir/venv"
python="$build_dir/venv/bin/python"
uv pip install --python "$python" -r "$build_dir/requirements.txt" 'pyinstaller>=6.12,<7'
name="timed-media-controller-$(uname -m)"
"$python" -m PyInstaller --noconfirm --onefile --name "$name" \
    --paths "$PWD/src" --add-data "$PWD/src/timed_media/static:timed_media/static" \
    --workpath "$build_dir/work" --specpath "$build_dir" --distpath "$PWD/dist" \
    "$PWD/src/timed_media/__main__.py"
printf '\n%s\n' "Executable: $PWD/dist/$name"
