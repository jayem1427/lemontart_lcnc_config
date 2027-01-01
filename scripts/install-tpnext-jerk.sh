#!/usr/bin/env bash
# Build the newer jerk-limited planner next to the one the mill runs now, for launch-jerk.sh.
#
#   scripts/install-tpnext-jerk.sh             # fetch, build, install drive homing, test
#
# The old build (~/src/linuxcnc-tpnext) and stock LinuxCNC are not touched. To undo all of it:
#   rm -rf ~/src/linuxcnc-tpnext-jerk
#
# What it builds:
#   - tpnext at a fixed commit (945d3c12b by grandixximo, 2026-12-11), from our own fork
#     github.com/jayem1427/linuxcnc, so it stays available if their branches change. It has the fix for
#     straight-back moves turning short (7239fe60e) and the faster planning.
#   - patches/tpnext-scurve-jog.patch: LinuxCNC's own fix for jogs that never end with jerk
#     limiting on (1c3b3949d).
#   - patches/tpnext-short-lines.patch: our fix for the smoothing of short CAM lines. It only does
#     something with CHAIN=30 ./launch-jerk.sh.
#   - lcec, cia402 and the patched cia402_homecomp, through scripts/install-drive-homing.sh,
#     then scripts/sim-test-drive-homing.sh. launch-jerk.sh refuses to start unless all passed.
#
# Run with LinuxCNC closed. No sudo; the last step it prints needs it.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMMIT=945d3c12b8770dc5429c3f3f2fd582dfb7e3d6af
URL="${LINUXCNC_JERK_URL:-https://github.com/jayem1427/linuxcnc}"
NEW="${LINUXCNC_JERK_RIP:-$HOME/src/linuxcnc-tpnext-jerk}"
OLD="${LINUXCNC_TPNEXT_RIP:-$HOME/src/linuxcnc-tpnext}"
DEPS="${LINUXCNC_TPNEXT_DEPS:-$HOME/src/deps-prefix}"
die() { echo "ERROR: $*" >&2; exit 1; }

if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then die "LinuxCNC is running. Close it first."; fi
[[ "$(readlink -m "$NEW")" != "$(readlink -m "$OLD")" ]] || die "the new build would overwrite $OLD"

mkdir -p "$(dirname "$NEW")"
FREE="$(df -Pk "$(dirname "$NEW")" | awk 'NR==2{print int($4/1024)}')"
(( FREE >= 1500 )) || [[ -e "$NEW/rtlib/tpnextmod.so" ]] || die "only $FREE MB free, the build needs about 1500"

echo "=== 1/5 source ==="
if [[ ! -d "$NEW/.git" ]]; then
  [[ ! -e "$NEW" ]] || die "$NEW exists and is not a git checkout"
  git clone --filter=blob:none --no-checkout "$URL" "$NEW"
fi
rm -f "$NEW/MILL_READY" "$NEW/SHORT_LINES"
[[ -z "$(git -C "$NEW" status --porcelain --untracked-files=no 2>/dev/null)" || ! -e "$NEW/src" ]] \
  || die "$NEW has local changes. Look at them (git -C $NEW status), then remove the folder and rerun."
git -C "$NEW" cat-file -e "$COMMIT^{commit}" 2>/dev/null || git -C "$NEW" fetch "$URL" "$COMMIT"
git -C "$NEW" checkout -q --force "$COMMIT"
git -C "$NEW" apply --index "$HERE/patches/tpnext-scurve-jog.patch"
git -C "$NEW" -c user.name=mill -c user.email=mill@localhost commit -qm "S-curve jogs land on the target and always end (LinuxCNC 1c3b3949d)"
git -C "$NEW" apply --index "$HERE/patches/tpnext-short-lines.patch"
git -C "$NEW" -c user.name=mill -c user.email=mill@localhost commit -qm "tpnext: chain a corner only where that is faster, and keep its own acceleration"

echo "=== 2/5 configure ==="
# Same options as the old build when it is there: it is known to work on this PC.
OPTS=(--with-realtime=uspace --disable-build-documentation)
if [[ -x "$OLD/src/config.status" ]]; then
  eval "OPTS=($("$OLD/src/config.status" --config))"
fi
echo "options: ${OPTS[*]}"
LOG="$NEW/mill-build.log"
export PATH="$DEPS/usr/bin:$PATH"
export LD_LIBRARY_PATH="$DEPS/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export LIBRARY_PATH="$DEPS/usr/lib/x86_64-linux-gnu${LIBRARY_PATH:+:$LIBRARY_PATH}"
# tcl.h in $DEPS is a link into tcl8.6/ and includes "tclDecls.h" from there. The old build has
# -I.../tcl8.6 added by hand in its Makefile.inc (config.status does not know it), so add it here.
export CPATH="$DEPS/usr/include:$DEPS/usr/include/tcl8.6${CPATH:+:$CPATH}"
cd "$NEW/src"
{ ./autogen.sh && ./configure "${OPTS[@]}"; } >"$LOG" 2>&1 \
  || { tail -15 "$LOG"; die "configure failed. It usually names a missing package. Full log: $LOG"; }
# Two more things the old build has fixed by hand, which configure does not redo (2027-01-01):
#  - rpc/rpc.h is found through CPPFLAGS, so configure never asks pkg-config for libtirpc and
#    leaves LIBTIRPC_LIBS empty. libnml then links without it (undefined reference to xdr_*).
#  - AXIS' _togl links -lXmu. This PC has libXmu.so.6 but no libXmu.so ($DEPS has a dangling link).
if [[ -f "$DEPS/usr/include/tirpc/rpc/rpc.h" ]] && grep -q '^LIBTIRPC_LIBS=[[:space:]]*$' Makefile.inc; then
  sed -i -e 's|^LIBTIRPC_LIBS=.*|LIBTIRPC_LIBS=-ltirpc|' \
         -e "s|^LIBTIRPC_CFLAGS=.*|LIBTIRPC_CFLAGS=-I$DEPS/usr/include/tirpc|" Makefile.inc
fi
if ! echo 'int main(void){return 0;}' | gcc -x c - -o /dev/null -lXmu 2>/dev/null; then
  XMU=/usr/lib/x86_64-linux-gnu/libXmu.so.6
  [[ -e "$XMU" ]] || die "libXmu.so.6 not found (package libxmu6)"
  mkdir -p "$NEW/mill-devlibs"
  ln -sfn "$XMU" "$NEW/mill-devlibs/libXmu.so"
  export LIBRARY_PATH="$NEW/mill-devlibs:$LIBRARY_PATH"
fi

echo "=== 3/5 build (several minutes) ==="
make -j"$(nproc)" >>"$LOG" 2>&1 || { grep -iE 'error' "$LOG" | tail -15 || true; die "build failed. Full log: $LOG"; }
[[ -e "$NEW/rtlib/tpnextmod.so" && -x "$NEW/bin/milltask" ]] || die "the build finished without tpnextmod.so or milltask"
# After "sudo make setuid" rtapi_app ignores LD_LIBRARY_PATH: every library must be found without it.
if env -u LD_LIBRARY_PATH ldd "$NEW/bin/rtapi_app" | grep -q 'not found'; then
  env -u LD_LIBRARY_PATH ldd "$NEW/bin/rtapi_app" | grep 'not found' >&2
  die "rtapi_app would not find these libraries once it is setuid"
fi

echo "=== 4/5 drive homing modules ==="
LINUXCNC_TPNEXT_RIP="$NEW" LINUXCNC_TPNEXT_DEPS="$DEPS" "$HERE/scripts/install-drive-homing.sh" tpnext

echo "=== 5/5 homing simulation ==="
LINUXCNC_TPNEXT_RIP="$NEW" LINUXCNC_TPNEXT_DEPS="$DEPS" "$HERE/scripts/sim-test-drive-homing.sh" \
  || die "the homing simulation failed, so launch-jerk.sh will not start this build. Send the output above."
git -C "$NEW" rev-parse HEAD > "$NEW/MILL_READY"
cp "$NEW/MILL_READY" "$NEW/SHORT_LINES"   # launch-jerk.sh: this build has the short-lines patch

echo
echo "Built and tested: $NEW"
echo "One step left, in your own terminal (realtime and EtherCAT access):"
echo "  cd $NEW/src && sudo make setuid"
echo "Then follow docs/JERK_LIMITING.md, \"First start on the machine\"."
