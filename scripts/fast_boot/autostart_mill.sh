#!/usr/bin/env bash
# Start the mill (LinuxCNC + Probe Basic) when the desktop starts.
# Run by ~/.config/autostart/lemontart-mill.desktop (scripts/install-fast-boot.sh,
# docs/SETUP.md#fast-boot-pin-login-autostart).
#
# Argument: the launcher in the config folder. launch-tpnext.sh (default) is the tpnext
# build, like the "EtherCAT Mill (tpnext / jerk)" icon; launch.sh is stock LinuxCNC 2.9.8.
#
# Turn it off: Settings > Session and Startup > Application Autostart > untick
# "LemonTart mill" (or scripts/install-fast-boot.sh revert). Output: ~/.cache/lemontart-mill-autostart.log
set -u
CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LAUNCHER="${1:-launch-tpnext.sh}"
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/lemontart-mill-autostart.log"
mkdir -p "$(dirname "$LOG")"
exec >"$LOG" 2>&1
echo "$(date '+%F %T') LemonTart autostart: $LAUNCHER"

if pgrep -x milltask >/dev/null || pgrep -x rtapi_app >/dev/null; then
  echo "LinuxCNC is already running; nothing to do."
  exit 0
fi
if [[ ! -x "$CONFIG/$LAUNCHER" ]]; then
  echo "No launcher $CONFIG/$LAUNCHER"
  exit 1
fi

# The EtherCAT master is loaded by ethercat.service during boot. A quick PIN login can beat
# it, and LinuxCNC can't find the drives without it, so wait for it (30 s at most).
for _ in $(seq 1 120); do
  systemctl is-active --quiet ethercat.service && break
  sleep 0.25
done
systemctl is-active --quiet ethercat.service || echo "ethercat.service is not active; starting anyway"

# Let the window manager come up first, so Probe Basic opens in front and maximized.
for _ in $(seq 1 40); do
  pgrep -u "$(id -u)" -x xfwm4 >/dev/null && break
  sleep 0.25
done

exec "$CONFIG/$LAUNCHER"
