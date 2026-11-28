#!/usr/bin/env bash
# Load the HAL files the way the tpnext launcher does, without the GUI or the
# motion task, to catch HAL errors before a real launch. Nothing is enabled and
# nothing moves: threads are not started, so the bus stays in PREOP.
#
#   scripts/hal_dryrun.sh
#
# Expected "errors": pins of iocontrol.0.* and halui.* do not exist, because
# those components only come with the full LinuxCNC task. Each HAL file stops
# at its first such pin, so lines after it in that file are not exercised.
# Any OTHER error is real. Run with LinuxCNC closed.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RIP="${LINUXCNC_TPNEXT_RIP:-$HOME/src/linuxcnc-tpnext}"
if pgrep -x rtapi_app >/dev/null; then echo "realtime is already running (LinuxCNC open?). Close it first." >&2; exit 2; fi
cd "$HERE"
set +u; source "$RIP/scripts/rip-environment" >/dev/null; set -u
export INI_FILE_NAME="$HERE/ethercat_mill.ini" CONFIG_DIR="$HERE" HALCMD=halcmd
export HALLIB_DIR="$RIP/lib/hallib" HALLIB_PATH=".:$RIP/lib/hallib" LINUXCNC_TCL_DIR="$RIP/tcl"
TPMOD=$(inivar -ini "$INI_FILE_NAME" -var TPMOD -sec TRAJ 2>/dev/null || echo tpmod)
HOMEMOD=$(inivar -ini "$INI_FILE_NAME" -var HOMEMOD -sec EMCMOT 2>/dev/null || echo homemod)
LOG="$(mktemp)"
trap 'halrun -U >/dev/null 2>&1; rm -f "$LOG"' EXIT
( realtime start && halcmd loadrt "$TPMOD" && halcmd loadrt "$HOMEMOD" \
  && timeout 100 haltcl -i "$INI_FILE_NAME" "$RIP/tcl/twopass.tcl" ) >"$LOG" 2>&1
REAL=$(grep -A1 "twopass: Error" "$LOG" | grep -vE "^--$|twopass: Error" | grep -vE "Pin '(iocontrol\.0|halui)\.[^']*' does not exist" || true)
grep -A1 "twopass: Error" "$LOG" | grep -vE "^--$" | sed 's/^/  /'
if [[ -n "$REAL" ]] || ! grep -q "twopass" "$LOG"; then
  echo "REAL HAL ERROR (or the load did not get as far as twopass):"; echo "$REAL"; tail -5 "$LOG"; exit 1
fi
echo "OK: only the expected iocontrol/halui pins are missing."
for j in 0 1 2 3; do
  echo "joint $j: request-custom-homing=$(halcmd getp joint.$j.request-custom-homing 2>&1) pos-scale=$(halcmd getp cia402.$j.pos-scale 2>&1)"
done
