#!/usr/bin/env bash
# Start the mill on the normal tpnext build with the VIBRATION FILTER ready.
# It works only between M203 P1 and M203 P0 in a program (roughing), because it makes small
# bores small. SMOOTH_ALWAYS=1 keeps it on all the time, for testing by hand.
# Once before the first start: scripts/install-smoothing.sh
#
#   ./launch-smooth.sh                  # 40 Hz, corner tolerance 0.003 mm
#   SMOOTH_HZ=55 ./launch-smooth.sh     # the frequency you measured
#   SMOOTH_ALWAYS=1 ./launch-smooth.sh  # on all the time
#   SMOOTH_KEEP=1 ./launch-smooth.sh    # the version that keeps bores to size
#   SMOOTH_HZ=40 SMOOTH_HZ2=70 TOL=0.005 ./launch-smooth.sh
#
# Q0 in the startup G64: LinuxCNC no longer joins short lines before the planner sees them, which
# could double the tolerance.
#
# Writes ethercat_mill_smooth.ini from ethercat_mill.ini on every start (gitignored: edit the
# original). To go back, close LinuxCNC and start with launch-tpnext.sh.
# Explanation and machine tests: docs/JERK_LIMITING.md, "Vibration filter".
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOL="${TOL:-0.003}"
export LINUXCNC_TPNEXT_RIP="${LINUXCNC_TPNEXT_RIP:-$HOME/src/linuxcnc-tpnext}"
die() { echo "launch-smooth.sh: $*" >&2; exit 1; }
[[ "$TOL" =~ ^0?\.[0-9]+$ ]] && awk "BEGIN{exit !($TOL >= 0.001 && $TOL <= 0.05)}" || die "TOL=$TOL: use 0.001 to 0.05"
if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then die "LinuxCNC is already running. Close it first."; fi
INI="$HERE/ethercat_mill_smooth.ini"
sed -E "/^RS274NGC_STARTUP_CODE/s/G64 P[0-9.]+( Q[0-9.]+)?/G64 P$TOL Q0/" "$HERE/ethercat_mill.ini" > "$INI"
grep -qE "^RS274NGC_STARTUP_CODE.*G64 P$TOL Q0( |$)" "$INI" || die "could not set G64 P$TOL in $INI"
"$HERE/scripts/add_smoothing.sh" "$INI" "$LINUXCNC_TPNEXT_RIP" "${SMOOTH_HZ:-40}" "${SMOOTH_HZ2:-0}"
export MILL_INI="$INI"
exec "$HERE/launch-tpnext.sh"
