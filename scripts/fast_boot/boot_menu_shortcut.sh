#!/bin/bash
# LemonTart fast boot: what the desktop shortcut "Restart to boot menu" runs (in a terminal).
# It runs scripts/install-fast-boot.sh menu, which asks first, then restarts the PC so the boot
# menu shows by itself for 30 s. The window stays open if it stops, so the reason can be read.
here="$(cd "$(dirname "$0")" && pwd)"
"$here/../install-fast-boot.sh" menu
code=$?
if (( code != 0 )); then
  echo
  read -rp "Press Enter to close this window." _
fi
exit "$code"
