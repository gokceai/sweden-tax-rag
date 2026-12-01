#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
python="${SFS_PYTHON:-$PWD/.venv/bin/python}"
if ! command -v "$python" >/dev/null; then
    echo "Create the .venv and install requirements.txt first. See README.md." >&2
    exit 1
fi

export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
exec "$python" -m src.pipelines.vector_ingest.sfs_release "$@"
