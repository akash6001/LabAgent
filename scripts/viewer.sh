#!/usr/bin/env bash
# Build once, then run the RUA example viewer on loopback.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
export PATH="$root/.tools/bin:$PATH"
checkout="$root/.tools/rua"
ref=e355e7e63ba29861c4d5cf6b7386dd0fd6083b11
if (( $# > 1 )) || [[ ${1:-} != "" && $1 != --check ]]; then
    echo 'Usage: bash scripts/viewer.sh [--check]' >&2
    exit 2
fi
for tool in node rua git python3; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
node -e 'const [major, minor] = process.versions.node.split(".").map(Number);
  if (major < 22 || (major === 22 && minor < 22)) throw new Error("Install Node.js 24")'
if [[ -f "$root/.tools/pnpm/bin/pnpm.mjs" ]]; then
    pm=(node "$root/.tools/pnpm/bin/pnpm.mjs")
else
    pm=(pnpm)
    command -v pnpm >/dev/null || { echo 'Missing pnpm 12.16.1' >&2; exit 1; }
fi
selection=$(python3 scripts/select_robot.py --check)
read -r origin robot <<<"$selection"
if [[ -e $checkout ]] && [[ $(git -C "$checkout" rev-parse HEAD) != "$ref" ]]; then
    echo "Expected RUA $ref. Existing checkout left untouched." >&2
    exit 1
fi
if [[ ${1:-} == --check ]]; then
    echo 'Viewer prerequisites and saved assignment verified. No viewer started.'
    exit
fi
if [[ ! -e $checkout ]]; then
    git init -q "$checkout"
    git -C "$checkout" fetch --depth=1 https://github.com/Hebbian-Robotics/rua.git "$ref"
    git -C "$checkout" checkout --detach "$ref"
fi
cd "$checkout"
if [[ ! -x node_modules/.bin/tsx || ! -f dist/viewer/index.html ]]; then
    (
        unset RUA_API_TOKEN OPENAI_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY
        "${pm[@]}" install --frozen-lockfile
        "${pm[@]}" build
    )
fi
bash "$root/scripts/build-scene.sh"
export AGENT_HOST=127.0.0.1
exec "${pm[@]}" start:viewer --api-url "$origin" --robot "$robot"
