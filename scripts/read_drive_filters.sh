#!/usr/bin/env bash
# Read-only: do the A6-EC drives have the vibration functions their sister model (AS760N) lists?
# Uses "ethercat upload" only, which never changes a drive. Run it while LinuxCNC is running.
#   scripts/read_drive_filters.sh          # drives 0 1 2
# "-" means the drive has no such parameter. Background: docs/SERVO_TUNING.md, "Drive filters".
# DO NOT write to these from here: every write is stored in the drive.
set -uo pipefail
rd() { local v; if v=$(ethercat upload -p "$1" -t uint16 "$2" "$3" 2>/dev/null); then echo "${v##* }"; else echo "-"; fi; }
printf '%-52s %8s %8s %8s\n' "parameter (name from the sister manual)" X Y Z
while read -r idx sub name; do
  printf '%-52s %8s %8s %8s\n' "$name" "$(rd 0 "$idx" "$sub")" "$(rd 1 "$idx" "$sub")" "$(rd 2 "$idx" "$sub")"
done <<'LIST'
0x2001 0x21 C01.20 command moving average A (0.1 ms)
0x2001 0x22 C01.21 command moving average B (0.1 ms)
0x2001 0x23 C01.22 command low-pass A
0x2001 0x24 C01.23 command low-pass B
0x2001 0x25 C01.24 position notch 1 frequency
0x2001 0x26 C01.25 position notch 1 width
0x2001 0x27 C01.26 position notch 1 depth
0x2001 0x28 C01.27 position notch 2 frequency
0x2001 0x29 C01.28 position notch 2 width
0x2001 0x2A C01.29 position notch 2 depth
0x2002 0x01 C02.00 model tracking switch
0x2002 0x02 C02.01 model tracking gain
0x2002 0x61 C02.60 disturbance observer switch
0x2002 0x69 C02.68 friction compensation
LIST
