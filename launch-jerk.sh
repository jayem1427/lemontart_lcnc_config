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
#   X and Y MAX_ACCELERATION  = $ACC_XY  mm/s^2, only when ACC_XY is given (Z and A keep theirs)
#   RS274NGC_STARTUP_CODE     G64 P$TOL Q0  corner tolerance in mm for programs without a G64.
#     Q0: LinuxCNC no longer joins short lines before the planner sees them, which doubled it
# Try other values without editing anything:  JERK=60000 ACC_XY=2450 TOL=0.005 ./launch-jerk.sh
# Smooth short CAM lines into curves:  CHAIN=30 ./launch-jerk.sh   (30 = up to 30 degrees per corner)
# Add the vibration filter:  SMOOTH_HZ=40 ./launch-jerk.sh   (see launch-smooth.sh)
# How it was tested and what to check on the machine: docs/JERK_LIMITING.md
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JERK="${JERK:-100000}"
TOL="${TOL:-0.01}"
ACC_XY="${ACC_XY:-}"
CHAIN="${CHAIN:-0}"
export LINUXCNC_TPNEXT_RIP="${LINUXCNC_JERK_RIP:-$HOME/src/linuxcnc-tpnext-jerk}"
die() { echo "launch-jerk.sh: $*" >&2; exit 1; }

[[ "$JERK" =~ ^[0-9]+$ ]] && (( 10#$JERK >= 10000 && 10#$JERK <= 200000 )) || die "JERK=$JERK: use a whole number from 10000 to 200000"
[[ -z "$ACC_XY" ]] || { [[ "$ACC_XY" =~ ^[0-9]+$ ]] && (( 10#$ACC_XY >= 500 && 10#$ACC_XY <= 4000 )); } \
  || die "ACC_XY=$ACC_XY: use a whole number from 500 to 4000 (1471 = 0.15 g, 2450 = 0.25 g)"
[[ "$CHAIN" =~ ^[0-9]+$ ]] && (( 10#$CHAIN <= 45 )) || die "CHAIN=$CHAIN: use 0 (off) to 45 degrees"
[[ "$TOL" =~ ^0?\.[0-9]+$ ]] && awk "BEGIN{exit !($TOL >= 0.001 && $TOL <= 0.05)}" || die "TOL=$TOL: use 0.001 to 0.05"
[[ -f "$LINUXCNC_TPNEXT_RIP/MILL_READY" ]] \
  || die "$LINUXCNC_TPNEXT_RIP is missing or did not pass its tests. Run scripts/install-tpnext-jerk.sh first."
# Without these rights LinuxCNC starts anyway, but without realtime: the drives would get their
# positions late and unevenly. launch-tpnext.sh only warns, which nobody sees without a terminal.
APP="$LINUXCNC_TPNEXT_RIP/bin/rtapi_app"
[[ -u "$APP" ]] || PATH="$PATH:/usr/sbin:/sbin" getcap "$APP" 2>/dev/null | grep -q cap_sys_rawio \
  || die "$APP may not run in realtime yet. Run once: cd $LINUXCNC_TPNEXT_RIP/src && sudo make setuid"
# LinuxCNC would offer to close the running one, in the middle of whatever it is doing.
if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then
  die "LinuxCNC is already running. Close it first."
fi

INI="$HERE/ethercat_mill_jerk.ini"
sed -E \
  -e "s/^([[:space:]]*PLANNER_TYPE[[:space:]]*=[[:space:]]*).*/\\11/" \
  -e "s/^([[:space:]]*(MAX|DEFAULT)(_LINEAR)?_JERK[[:space:]]*=[[:space:]]*).*/\\1$JERK.0/" \
  -e "/^RS274NGC_STARTUP_CODE/s/G64 P[0-9.]+( Q[0-9.]+)?/G64 P$TOL Q0/" \
  "$HERE/ethercat_mill.ini" > "$INI"
grep -qE '^PLANNER_TYPE = 1$' "$INI" \
  && [[ "$(grep -cE "JERK[[:space:]]*=[[:space:]]*$JERK\.0$" "$INI")" == "$(grep -cE '^[^#]*JERK[[:space:]]*=' "$HERE/ethercat_mill.ini")" ]] \
  && grep -qE "^RS274NGC_STARTUP_CODE.*G64 P$TOL Q0( |$)" "$INI" \
  || die "could not make $INI from ethercat_mill.ini (was a planner line renamed?)"
if [[ -n "$ACC_XY" ]]; then
  # X/Y axis and joint, and the [TRAJ] limits that would otherwise cap them. Z keeps its own.
  awk -v a="$ACC_XY.0" '
    /^\[/ { sec=$1 }
    (sec=="[AXIS_X]"||sec=="[AXIS_Y]"||sec=="[JOINT_0]"||sec=="[JOINT_1]") && /^MAX_ACCELERATION[ \t]*=/ { $0="MAX_ACCELERATION = " a; n++ }
    sec=="[TRAJ]" && /^(MAX|DEFAULT)_LINEAR_ACCELERATION[ \t]*=/ { sub(/=.*/, "= " a); n++ }
    { print }
    END { exit n==6 ? 0 : 1 }' "$INI" > "$INI.tmp" || die "could not set ACC_XY in $INI"
  mv "$INI.tmp" "$INI"
fi
if (( 10#$CHAIN > 0 )); then
  [[ -f "$LINUXCNC_TPNEXT_RIP/SHORT_LINES" ]] || die "CHAIN needs the short-lines patch. Run scripts/install-tpnext-jerk.sh again."
  grep -qE '^CHAIN_SMOOTH' "$INI" && die "CHAIN_SMOOTH_ANGLE is already set in ethercat_mill.ini"
  sed -i "s/^PLANNER_TYPE = 1\$/&\nCHAIN_SMOOTH_ANGLE = $((10#$CHAIN))/" "$INI"
fi
[[ -z "${SMOOTH_HZ:-}" ]] || "$HERE/scripts/add_smoothing.sh" "$INI" "$LINUXCNC_TPNEXT_RIP" "$SMOOTH_HZ" "${SMOOTH_HZ2:-0}"
export MILL_INI="$INI"
exec "$HERE/launch-tpnext.sh"
