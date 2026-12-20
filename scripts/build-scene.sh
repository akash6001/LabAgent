#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/.tools/bin:$PATH"
vite=.tools/rua/node_modules/.bin/vite
if [[ ! -x "$vite" ]]; then
    echo "Prepare the pinned RUA viewer dependencies under .tools/rua before building the scene." >&2
    exit 1
fi
"$vite" build --config "$PWD/scene/vite.config.mjs"
