#!/usr/bin/env bash
# Run LinuxCNC with this config from any working directory.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
# A branch switch can leave a tab folder with only __pycache__ in it, and
# Probe Basic will not start with one. Remove those first. REVERT: delete the next line.
"$HERE/scripts/clean_stale_tabs.sh" || true
exec env QT_QUICK_BACKEND=software linuxcnc "$HERE/ethercat_mill.ini"
