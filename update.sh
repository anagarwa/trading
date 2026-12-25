#!/usr/bin/env bash
# Pull the latest code and restart both services.  Usage: bash ~/trading/update.sh
set -euo pipefail
cd "$(dirname "$0")"
{   # braces: bash reads the whole block first, so pulling a new update.sh is safe
    git pull --ff-only
    sudo systemctl restart trading trading-dashboard
    sleep 5
    git log --oneline | head -1
    failed=0
    for s in trading trading-dashboard; do
        state=$(systemctl is-active "$s" || true)
        echo "$s: $state"
        [ "$state" = active ] || { failed=1; echo "Check: journalctl -u $s -n 20 --no-pager"; }
    done
    exit $failed
}
