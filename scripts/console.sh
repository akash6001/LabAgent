#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/.tools/bin:$PATH"
export UV_PROJECT_ENVIRONMENT=.venv314
umask 077
if [ ! -x .venv314/bin/python ]; then
    uv sync --locked
fi
export PATH="$PWD/.tools/bin:$PWD/.venv314/bin:$PATH"
exec .venv314/bin/python -m uvicorn labagent.app:app --host 127.0.0.1 --port 8810 --no-access-log
