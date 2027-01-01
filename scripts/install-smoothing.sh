#!/usr/bin/env bash
# Build the vibration filter (components/cmdsmooth.comp) into the tpnext build(s) on this PC.
# No sudo. Run with LinuxCNC closed, and again after every rebuild of tpnext.
# To undo: delete rtlib/cmdsmooth.so in that build.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPS="${LINUXCNC_TPNEXT_DEPS:-$HOME/src/deps-prefix}"
if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then echo "LinuxCNC is running. Close it first." >&2; exit 1; fi
done=0
for RIP in "${LINUXCNC_TPNEXT_RIP:-$HOME/src/linuxcnc-tpnext}" "${LINUXCNC_JERK_RIP:-$HOME/src/linuxcnc-tpnext-jerk}"; do
  [[ -f "$RIP/scripts/rip-environment" ]] || continue
  W="$(mktemp -d)"; cp "$HERE/components/cmdsmooth.comp" "$W/"
  ( export LD_LIBRARY_PATH="$DEPS/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    set +u; source "$RIP/scripts/rip-environment" >/dev/null; cd "$W"
    halcompile --install cmdsmooth.comp >log 2>&1 ) || { cat "$W/log" >&2; echo "FAILED in $RIP" >&2; exit 1; }
  rm -rf "$W"; [[ -f "$RIP/rtlib/cmdsmooth.so" ]] || { echo "FAILED: no cmdsmooth.so in $RIP" >&2; exit 1; }
  echo "installed in $RIP"; done=1
done
(( done )) || { echo "no tpnext build found" >&2; exit 1; }
