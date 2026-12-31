#!/usr/bin/env bash
# Copy the current desktop wallpaper to where the login screen reads it
# (/var/lib/lemontart-boot/login-wallpaper; the login screen runs as its own user and
# cannot read your home folder). Run at every login by
# ~/.config/autostart/lemontart-login-wallpaper.desktop (scripts/install-fast-boot.sh),
# so a new wallpaper shows on the next login screen. Prints the wallpaper it used.
#   --print   only print the wallpaper's path, copy nothing (the installer uses this)
set -u
DEST_DIR=/var/lib/lemontart-boot
DEST="$DEST_DIR/login-wallpaper"
PRINT_ONLY=0
[[ "${1:-}" == "--print" ]] && PRINT_ONLY=1
(( PRINT_ONLY )) || [[ -d "$DEST_DIR" && -w "$DEST_DIR" ]] || exit 0

# The wallpaper of the first monitor's first workspace, else any wallpaper XFCE knows.
img=""
mon=$(xrandr --listmonitors 2>/dev/null | awk 'NR == 2 {print $NF}')
if [[ -n "$mon" ]]; then
  img=$(xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$mon/workspace0/last-image" 2>/dev/null)
fi
if [[ -z "$img" || ! -f "$img" ]]; then
  img=$(xfconf-query -c xfce4-desktop -l -v 2>/dev/null | awk '$1 ~ /\/last-image$/ {print $2; exit}')
fi
[[ -n "$img" && -f "$img" ]] || exit 0
if (( PRINT_ONLY )); then
  echo "$img"
  exit 0
fi

if ! cmp -s "$img" "$DEST"; then
  cp -f "$img" "$DEST.tmp" && chmod 0644 "$DEST.tmp" && mv -f "$DEST.tmp" "$DEST"
fi
echo "$img"
