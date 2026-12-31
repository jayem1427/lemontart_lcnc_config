#!/usr/bin/env bash
# Run LinuxCNC with this config on stock apt LinuxCNC 2.9 (Desktop "Launch_Mill").
# For the tpnext jerk-limited build use launch-tpnext.sh.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
# A branch switch can leave a tab folder with only __pycache__ in it, and
# Probe Basic will not start with one. Remove those first. REVERT: delete the next line.
"$HERE/scripts/clean_stale_tabs.sh" || true

# STOCK-COPY START (issue #68). ethercat_mill.ini and ethercat_mill.hal are written
# for the tpnext build, and stock 2.9 stops on two lines:
#   [TRAJ]TPMOD = tpnextmod             stock has no tpnextmod module
#   initf lcec.activate servo-thread    initf is not a halcmd command in 2.9
# So build stock copies next to the originals (same folder, so every relative path
# in the INI still works), with only those lines commented out, and start those.
# They are rebuilt on every launch and gitignored: edit the originals, never these.
# The other tpnext keys (PLANNER_TYPE, *_JERK) are ignored by stock.
# Drive homing on stock needs `scripts/install-drive-homing.sh stock` once.
# REVERT: delete from here to STOCK-COPY END and start "$HERE/ethercat_mill.ini".
INI="$HERE/ethercat_mill_stock.ini"
sed -e 's/^\([[:space:]]*TPMOD[[:space:]]*=.*\)$/# stock launch.sh: \1/' \
    -e 's/^\([[:space:]]*HALFILE[[:space:]]*=[[:space:]]*\)ethercat_mill\.hal[[:space:]]*$/\1ethercat_mill_stock.hal/' \
    "$HERE/ethercat_mill.ini" > "$INI"
sed -e 's/^\([[:space:]]*initf[[:space:]].*\)$/# stock launch.sh: \1/' \
    "$HERE/ethercat_mill.hal" > "$HERE/ethercat_mill_stock.hal"
if grep -q '^[[:space:]]*TPMOD' "$INI" || ! grep -q '^HALFILE = ethercat_mill_stock\.hal' "$INI"; then
  echo "launch.sh: could not make the stock INI copy (check [TRAJ]TPMOD and HALFILE = ethercat_mill.hal)" >&2
  exit 1
fi
# STOCK-COPY END

# START REVERT: NO 4TH AXIS (2026-12-29). With [FOURTH_AXIS] ENABLED = 0 this swaps in copies of
# the config without the A drive; with 1 it returns the same INI. docs/CONFIG_TOUR.md.
INI="$("$HERE/scripts/no_4th_axis.py" "$INI")"
# END REVERT: NO 4TH AXIS

exec env QT_QUICK_BACKEND=software linuxcnc "$INI"
