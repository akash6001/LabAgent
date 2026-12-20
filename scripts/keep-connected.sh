#!/usr/bin/env bash
# A transient WSL user service. Nothing is enabled at boot.
set -euo pipefail
cd "$(dirname "$0")/.."
if systemctl --user is-active --quiet labagent-bench; then
    systemctl --user status labagent-bench --no-pager
    exit 0
fi
if curl -sf --max-time 2 http://127.0.0.1:8810/api/state >/dev/null; then
    echo 'A console is already running on port 8810. Leave it running or stop it while idle first.' >&2
    exit 1
fi
exec systemd-run --user --collect --unit=labagent-bench --description="LabAgent local bench" \
  --property=Restart=on-failure --property=RestartSec=5 --working-directory="$PWD" \
  /usr/bin/bash "$PWD/scripts/console.sh"
