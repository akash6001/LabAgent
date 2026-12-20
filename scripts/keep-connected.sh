#!/usr/bin/env bash
# Default to a transient WSL bench. Persistent user startup is opt-in.
set -euo pipefail
cd "$(dirname "$0")/.."
unit=labagent-bench.service
config="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
file="$config/$unit"
link="$config/default.target.wants/$unit"
marker='# Managed by LabAgent scripts/keep-connected.sh'
if (( $# > 1 )); then
    echo 'Usage: bash scripts/keep-connected.sh [--install|--disable]' >&2
    exit 2
fi
case "${1:-}" in
  --install)
    umask 077
    if [[ -L "$file" || ( -e "$file" && ! -f "$file" ) ]] ||
        { [[ -f "$file" ]] && ! grep -Fxq "$marker" "$file"; }; then
        echo "Refusing to replace an unmanaged unit at $file" >&2
        exit 1
    fi
    if [[ -e "$link" && ! -L "$link" ]]; then
        echo "Expected a symlink at $link" >&2
        exit 1
    fi
    if [[ "$config" != /* || "$PWD" == *[$'\n\r']* || "$PWD" == *\\ ]]; then
        echo 'Expected an absolute configuration path and a single-line project directory.' >&2
        exit 1
    fi
    mkdir -p "$config/default.target.wants"
    tmp=$(mktemp "$config/.labagent-bench.XXXXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    cat > "$tmp" <<UNIT
$marker
[Unit]
Description=LabAgent local bench

[Service]
WorkingDirectory=${PWD//%/%%}
ExecStart=/usr/bin/bash scripts/console.sh
Restart=on-failure
RestartSec=5s
UMask=0077

[Install]
WantedBy=default.target
UNIT
    mv -fT -- "$tmp" "$file"
    trap - EXIT
    # An active systemd-run unit shadows this file. Never enable its /run path.
    ln -sfnT -- "$file" "$link"
    echo "Enabled $file for future WSL user sessions."
    ;;
  --disable)
    if [[ -L "$link" && "$(readlink -f -- "$link")" == "$(readlink -f -- "$file")" ]]; then
        unlink -- "$link"
    elif [[ -L "$link" || -e "$link" ]]; then
        echo "Unexpected startup entry at $link. Left unchanged." >&2
        exit 1
    fi
    echo 'Autostart disabled. Any running bench was left alone.'
    exit 0
    ;;
  '') ;;
  *) echo 'Usage: bash scripts/keep-connected.sh [--install|--disable]' >&2; exit 2 ;;
esac

# is-active reports the state and exits nonzero for inactive or missing units.
state=$(systemctl --user is-active "$unit") || [[ -n "$state" ]]
case "$state" in
  inactive|failed|unknown) ;;
  *)
    echo "Bench service is $state. No additional instance started."
    exit 0
    ;;
esac
if curl --noproxy '*' -s --max-time 2 http://127.0.0.1:8810/api/state >/dev/null; then
    echo 'Port 8810 is already in use. No second console was started.' >&2
    exit 1
fi
if [[ -f "$file" ]]; then
    if [[ -L "$file" ]] || ! grep -Fxq "$marker" "$file"; then
        echo "Refusing to start an unmanaged unit at $file" >&2
        exit 1
    fi
    systemctl --user daemon-reload
    exec systemctl --user start "$unit"
fi
exec systemd-run --user --collect --unit=labagent-bench --description="LabAgent local bench" \
  --property=Restart=on-failure --property=RestartSec=5 --working-directory="$PWD" \
  /usr/bin/bash "$PWD/scripts/console.sh"
