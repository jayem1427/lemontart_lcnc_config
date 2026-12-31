#!/usr/bin/env bash
# Start the mill with JERK LIMITING ON, on the newer planner build that
# scripts/install-tpnext-jerk.sh puts in ~/src/linuxcnc-tpnext-jerk.
#
# Nothing else changes: launch-tpnext.sh still starts the old build with the normal INI
# (jerk limiting off). To go back, close LinuxCNC and start with launch-tpnext.sh.
#
# It writes ethercat_mill_jerk.ini from ethercat_mill.ini on every start, with only these
# lines changed. Edit the original, never the copy (gitignored).
#   [TRAJ]PLANNER_TYPE        = 1        jerk-limited
#   every MAX_*JERK / DEFAULT_*JERK = $JERK   mm/s^3
#   RS274NGC_STARTUP_CODE     G64 P$TOL  corner tolerance in mm for programs without a G64
# Try other values without editing anything:  JERK=60000 TOL=0.005 ./launch-jerk.sh
# How it was tested and what to check on the machine: docs/JERK_LIMITING.md
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JERK="${JERK:-100000}"
TOL="${TOL:-0.01}"
export LINUXCNC_TPNEXT_RIP="${LINUXCNC_JERK_RIP:-$HOME/src/linuxcnc-tpnext-jerk}"
die() { echo "launch-jerk.sh: $*" >&2; exit 1; }

[[ "$JERK" =~ ^[0-9]+$ ]] && (( 10#$JERK >= 10000 && 10#$JERK <= 200000 )) || die "JERK=$JERK: use a whole number from 10000 to 200000"
[[ "$TOL" =~ ^0?\.[0-9]+$ ]] && awk "BEGIN{exit !($TOL >= 0.001 && $TOL <= 0.05)}" || die "TOL=$TOL: use 0.001 to 0.05"
[[ -f "$LINUXCNC_TPNEXT_RIP/MILL_READY" ]] \
  || die "$LINUXCNC_TPNEXT_RIP is missing or did not pass its tests. Run scripts/install-tpnext-jerk.sh first."

INI="$HERE/ethercat_mill_jerk.ini"
sed -E \
  -e "s/^([[:space:]]*PLANNER_TYPE[[:space:]]*=[[:space:]]*).*/\\11/" \
  -e "s/^([[:space:]]*(MAX|DEFAULT)(_LINEAR)?_JERK[[:space:]]*=[[:space:]]*).*/\\1$JERK.0/" \
  -e "/^RS274NGC_STARTUP_CODE/s/G64 P[0-9.]+/G64 P$TOL/" \
  "$HERE/ethercat_mill.ini" > "$INI"
grep -qE '^PLANNER_TYPE = 1$' "$INI" \
  && [[ "$(grep -cE "JERK[[:space:]]*=[[:space:]]*$JERK\.0$" "$INI")" == "$(grep -cE '^[^#]*JERK[[:space:]]*=' "$HERE/ethercat_mill.ini")" ]] \
  && grep -qE "^RS274NGC_STARTUP_CODE.*G64 P$TOL " "$INI" \
  || die "could not make $INI from ethercat_mill.ini (was a planner line renamed?)"
export MILL_INI="$INI"
exec "$HERE/launch-tpnext.sh"
