#!/usr/bin/env bash
# Run the cia402_homecomp simulation tests against the modules that are INSTALLED in the tpnext
# RIP (the exact cia402_homecomp.so and cia402.so the machine will load), without EtherCAT and
# without moving anything. Use it after every scripts/install-drive-homing.sh run and before
# turning DRIVE_HOME_ENABLE on.
#
#   scripts/sim-test-drive-homing.sh            # all tests
#   scripts/sim-test-drive-homing.sh mill       # just one (test sequence peer flags absolute recovery mill)
#
# Tests: the five upstream ones, plus two added for this mill (patches/cia402_homecomp-recovery-
# tests.patch): "recovery" (feedback disturbance on waiting / aborted joints) and "mill" (Z on a
# switch first, then X and Y on their drives; E-stop, machine OFF and timeout mid-home).
#
# LinuxCNC must be closed: the sim is a real LinuxCNC instance. The simulator's virtual drive
# (cia402_drive.so) is installed for the run and removed again, pass or fail.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RIP="${LINUXCNC_TPNEXT_RIP:-$HOME/src/linuxcnc-tpnext}"
DEPS="${LINUXCNC_TPNEXT_DEPS:-$HOME/src/deps-prefix}"
HC_DIR="${HC_DIR:-$HOME/src/cia402_homecomp}"
HOMECOMP_COMMIT=b13bf72221ba38dfee9e299e8b64587caa29cec2
TESTS=("$@"); [[ ${#TESTS[@]} -eq 0 ]] && TESTS=(test sequence peer flags absolute recovery mill)
if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then
  echo "LinuxCNC is running. Close it first." >&2; exit 2
fi
[[ -d "$HC_DIR/.git" ]] || { echo "$HC_DIR missing: run scripts/install-drive-homing.sh tpnext first" >&2; exit 2; }
WORK="$(mktemp -d)"
cleanup() { rm -f "$RIP/rtlib/cia402_drive.so"; rm -rf "$WORK"; }
trap cleanup EXIT
git -C "$HC_DIR" archive "$HOMECOMP_COMMIT" | tar -x -C "$WORK"
( cd "$WORK" && patch -p1 -s < "$HERE/patches/cia402_homecomp-recovery-while-enabled.patch" \
             && patch -p1 -s < "$HERE/patches/cia402_homecomp-recovery-tests.patch" ) || { echo "patches did not apply" >&2; exit 2; }
chmod +x "$WORK"/tests/sim/*.py
export LD_LIBRARY_PATH="${DEPS}/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
set +u; source "$RIP/scripts/rip-environment" >/dev/null; set -u
# A fresh build is not setuid yet ("sudo make setuid" comes after this test). With an rtprio limit
# for the user (this PC: 90, /etc/security/limits.d/99-djr_a6_autotune.conf) newer rtapi_app finds
# that SCHED_FIFO works, chooses realtime, and the servo thread is then refused:
# "rtapi_task_start(): Operation not permitted". Without the limit it falls back to non-realtime,
# which is all the simulation needs.
if [[ ! -u "$RIP/bin/rtapi_app" ]] && ! PATH="$PATH:/usr/sbin:/sbin" getcap "$RIP/bin/rtapi_app" 2>/dev/null | grep -q cap_sys; then
  ulimit -r 0
fi
echo "installed modules under test:"; ( cd "$RIP/rtlib" && md5sum cia402_homecomp.so cia402.so )
mkdir -p "$WORK/drv" && cp "$WORK/tests/sim/cia402_drive.comp" "$WORK/drv/"
halcompile --install "$WORK/drv/cia402_drive.comp" >"$WORK/drv.log" 2>&1 || { cat "$WORK/drv.log"; exit 2; }
cd "$WORK/tests/sim"; unset DISPLAY
fail=0
for t in "${TESTS[@]}"; do
  if [[ $t == peer ]] && grep -q 'double home_search_dist' "$RIP/src/emc/motion/homing.h"; then export CIA402_TEST_RETURN=1; else unset CIA402_TEST_RETURN; fi
  timeout 300 linuxcnc -r "$t.ini" >"$WORK/$t.log" 2>&1; rc=$?
  if [[ $rc -eq 0 ]]; then echo "PASS  $t: $(grep -E '^success' "$WORK/$t.log" | tail -1)"
  else fail=1; echo "FAIL  $t (exit $rc)"; grep -E '^FAIL|failure\(s\)|rror' "$WORK/$t.log" | head -12 | sed 's/^/      /'; fi
  sleep 2
done
[[ $fail -eq 0 ]] && echo "ALL PASSED on the installed modules" || echo "FAILURES: do not enable drive homing"
exit $fail
