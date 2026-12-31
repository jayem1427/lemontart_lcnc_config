#!/usr/bin/env bash
# Wait until a HAL pin exists (up to 20 s), for HAL files that need pins LinuxCNC's task makes
# a moment after it starts:  loadusr -w scripts/wait_hal_pin.sh ini.z.max_limit
for _ in $(seq 100); do
  halcmd getp "$1" >/dev/null 2>&1 && exit 0
  sleep 0.2
done
echo "wait_hal_pin.sh: HAL pin $1 never appeared" >&2
exit 1
