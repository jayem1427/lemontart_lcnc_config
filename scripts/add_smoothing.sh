#!/usr/bin/env bash
# Helper for launch-smooth.sh and launch-jerk.sh: make an INI copy load the vibration filter.
#   scripts/add_smoothing.sh INI_COPY LINUXCNC_BUILD FREQUENCY_HZ [SECOND_FREQUENCY_HZ]
set -euo pipefail
die() { echo "vibration filter: $*" >&2; exit 1; }
INI="$1"; RIP="$2"; HZ="$3"; HZ2="${4:-0}"
num() { [[ "$1" =~ ^[0-9]+(\.[0-9]+)?$ ]]; }
num "$HZ" && awk "BEGIN{exit !($HZ >= 16 && $HZ <= 200)}" || die "SMOOTH_HZ=$HZ: use a number from 16 to 200"
num "$HZ2" && awk "BEGIN{exit !($HZ2 == 0 || ($HZ2 >= 16 && $HZ2 <= 200))}" || die "SMOOTH_HZ2=$HZ2: use 0 or a number from 16 to 200"
[[ -f "$RIP/rtlib/cmdsmooth.so" ]] || die "not installed in $RIP. Run scripts/install-smoothing.sh first."
grep -q '^HALFILE = ethercat_mill\.hal$' "$INI" || die "HALFILE = ethercat_mill.hal not found in $INI"
sed -i 's/^HALFILE = ethercat_mill\.hal$/&\nHALFILE = cmd_smooth.tcl/' "$INI"
ALWAYS="${SMOOTH_ALWAYS:-0}"; [[ "$ALWAYS" =~ ^[01]$ ]] || die "SMOOTH_ALWAYS=$ALWAYS: use 0 or 1"
KEEP="${SMOOTH_KEEP:-0}"; [[ "$KEEP" =~ ^[01]$ ]] || die "SMOOTH_KEEP=$KEEP: use 0 or 1"
# A missing pin would stop LinuxCNC half way through the HAL files.
grep -q 'keep-path' "$RIP/rtlib/cmdsmooth.so" || die "the filter in $RIP is an older one. Run scripts/install-smoothing.sh again."
printf '\n[SMOOTH]\nFREQUENCY = %s\nFREQUENCY_2 = %s\nALWAYS = %s\nKEEP_PATH = %s\n' "$HZ" "$HZ2" "$ALWAYS" "$KEEP" >> "$INI"
