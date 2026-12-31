#!/usr/bin/env bash
# LemonTart fast boot: a quicker, quieter start with the desktop wallpaper as the splash, PIN
# login, and Probe Basic at login (docs/SETUP.md#fast-boot-pin-login-autostart). Run it as
# yourself from a terminal on the mill's desktop, with LinuxCNC closed. It asks for sudo itself.
#
#   scripts/install-fast-boot.sh             install (asks for a PIN and your login password)
#   scripts/install-fast-boot.sh pin         change the PIN
#   scripts/install-fast-boot.sh wallpaper   after a new desktop wallpaper, or a change to the splash
#                                            or boot menu files here: refreshes the login screen,
#                                            splash, boot image and boot menu (about half a minute)
#   scripts/install-fast-boot.sh status      what is installed, and boot times
#   scripts/install-fast-boot.sh menu        restart into the boot menu (it shows for 30 s, no keys
#                                            needed). The desktop shortcut "Restart to boot menu"
#                                            runs this.
#   scripts/install-fast-boot.sh revert      put everything back the way it was. Also works from
#                                            the text console (Ctrl+Alt+F3) if the login screen fails.
#   scripts/install-fast-boot.sh dry-run DIR [install|pin|wallpaper|revert]
#                                            write every file under DIR instead and change nothing
#                                            else (the tests; dry-run-revert DIR = dry-run DIR revert)
#
# What install changes. Originals go to /var/backups/lemontart-fast-boot/ first; revert undoes it all.
#  1. GRUB: boot menu hidden with no wait (hold Esc for it), kernel messages kept off the
#     screen (loglevel=3), and a menu entry "LemonTart: boot image from before fast boot" that
#     starts the untouched old image. After a start that didn't finish the menu shows by itself
#     for 30 s: GRUB marks every start, and Debian's grub-common.service clears the mark once a
#     start gets that far (Debian's own GRUB scripts read that mark but never set it).
#  2. Boot image (initramfs): only this PC's drivers and CPU microcode (MODULES=dep) instead of
#     everything Debian ships (137 MB now). e1000e (the EtherCAT port) and i915 still load first.
#     Every new image is checked for the disk, file system, EtherCAT port and graphics drivers
#     (and the splash) before it is kept; if the check fails, the previous image goes back.
#  3. Splash: the desktop wallpaper with a thin yellow progress bar (plymouth theme "lemontart").
#  4. Login screen: wallpaper background, your user already picked, PIN only. The PIN works on
#     the login screen and nowhere else (sudo, ssh and the console keep the password); the
#     password still works on the login screen too. Tested with pamtester before it is kept.
#  5. Keyring (saved logins of Claude, Cursor, Antigravity) re-locked with the PIN, so it opens at
#     login without a popup. Revert checks your login password before it locks the keyring with it.
#  6. NumLock on at the login screen, so the keypad types digits (numlockx).
#  7. Off at boot: NetworkManager-wait-online (held boot ~1.8 s for the network) and ModemManager
#     (no modem here; it probes USB serial ports, and the VFD and MQL adapters are USB serial).
#  8. At login: Probe Basic starts (scripts/fast_boot/autostart_mill.sh), and the login screen's
#     wallpaper follows the desktop's. MILL_LAUNCHER=launch.sh picks stock LinuxCNC instead of tpnext.
# System files are swapped in whole (never half written). The output of update-initramfs,
# update-grub, apt and systemctl goes to ~/.cache/lemontart-fast-boot.log.
set -Eeuo pipefail
PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"     # modinfo, lsinitramfs, lightdm live here

CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FB="$CONFIG/scripts/fast_boot"
SELF=scripts/install-fast-boot.sh                # how messages name this script (from the config folder)
SELF_ANYWHERE="${CONFIG/#$HOME/\~}/$SELF"        # the same from any folder, e.g. the text console
KVER="$(uname -r)"
ME="$(id -un)"
LAUNCHER="${MILL_LAUNCHER:-launch-tpnext.sh}"

usage() { echo "usage: $SELF [install|pin|wallpaper|status|menu|revert]   (details: $SELF --help)" >&2; exit 2; }
MODE="${1:-install}"
DRY=0
ROOT=""                  # dry run: every system path is written under this folder instead
USER_HOME="$HOME"
case "$MODE" in
  install|pin|wallpaper|status|menu|revert) ;;
  dry-run|dry-run-revert)
    [[ $# -ge 2 && -d "$2" ]] || { echo "usage: $SELF dry-run DIR [install|pin|wallpaper|revert]" >&2; exit 2; }
    ROOT="$(cd "$2" && pwd)"
    [[ "$ROOT" != / ]] || { echo "$SELF: a dry run needs a scratch folder, not /" >&2; exit 2; }
    DRY=1
    USER_HOME="$ROOT/home"
    if [[ "$MODE" == dry-run-revert ]]; then MODE=revert; else MODE="${3:-install}"; fi
    case "$MODE" in install|pin|wallpaper|revert) ;; *) usage ;; esac ;;
  -h|--help|help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
  *) usage ;;
esac

BACKUP=/var/backups/lemontart-fast-boot
STATE_DIR=/var/lib/lemontart-boot
PIN_CHECK=/usr/local/libexec/lemontart-pin-check
PIN_FILE=/etc/lemontart/login-pin
GREETER_SETUP=/usr/local/libexec/lemontart-greeter-setup
GREETER_CONF=/etc/lightdm/lightdm-gtk-greeter.conf
GREETER_THEME=/usr/share/themes/LemonTart-Login
SEAT_CONF=/etc/lightdm/lightdm.conf.d/50-lemontart.conf
PAM_LIGHTDM=/etc/pam.d/lightdm
THEME_DIR=/usr/share/plymouth/themes/lemontart
PLYMOUTH_CONF=/etc/plymouth/plymouthd.conf
INITRAMFS_CONF=/etc/initramfs-tools/conf.d/lemontart-fast-boot
INITRAMFS_MODULES=/etc/initramfs-tools/modules
GRUB_DROPIN=/etc/default/grub.d/90-lemontart-fast-boot.cfg
GRUB_FALLBACK=/etc/grub.d/42_lemontart_fallback
FALLBACK_TITLE="LemonTart: boot image from before fast boot"
INITRD=/boot/initrd.img-$KVER
INITRD_BACKUP=$INITRD.pre-fast-boot      # the image from before the first install (the fallback entry boots it)
INITRD_PREV=$INITRD.lemontart-prev       # the working image, kept while a new one is built and checked
KEYRING_MARK=$BACKUP/keyring-on-pin      # there when the keyring was re-locked with the PIN
SERVICES_OFF=(NetworkManager-wait-online.service ModemManager.service)
AUTOSTART="$USER_HOME/.config/autostart"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"     # the desktop folder, for the boot menu shortcut
[[ "$DESKTOP_DIR" == "$HOME"/* ]] || DESKTOP_DIR="$HOME/Desktop"
DESKTOP_DIR="$USER_HOME${DESKTOP_DIR#"$HOME"}"
MENU_SHORTCUT="$DESKTOP_DIR/lemontart-boot-menu.desktop"
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/lemontart-fast-boot.log"
PAM_NAME="LEMONTART PIN LOGIN"
MOD_NAME="LEMONTART FAST BOOT"
MARK=0                                   # 1 when the boot menu shows by itself after a failed start

PAM_BLOCK='# START LEMONTART PIN LOGIN (scripts/install-fast-boot.sh; undo: scripts/install-fast-boot.sh revert)
# common-auth with the PIN tried first. The PIN works here, on the login screen, and nowhere else.
auth	[success=2 default=ignore]	pam_exec.so quiet expose_authtok /usr/local/libexec/lemontart-pin-check
auth	[success=1 default=ignore]	pam_unix.so nullok try_first_pass
auth	requisite			pam_deny.so
auth	required			pam_permit.so
# END LEMONTART PIN LOGIN (replaces: @include common-auth)'

MODULES_BLOCK="# START LEMONTART FAST BOOT (scripts/install-fast-boot.sh; undo: scripts/install-fast-boot.sh revert)
# The boot image holds only this PC's drivers now (MODULES=dep). These two still load first, as before:
#   e1000e  stock driver of the EtherCAT port; ethercatctl swaps it for ec_e1000e at boot
#   i915    graphics, so the boot splash shows straight away
e1000e
i915
# END LEMONTART FAST BOOT"

# ---------------------------------------------------------------- output
if [[ -t 1 ]]; then B=$'\e[1m' DIM=$'\e[2m' GRN=$'\e[32m' YEL=$'\e[33m' RED=$'\e[31m' N=$'\e[0m'
else B="" DIM="" GRN="" YEL="" RED="" N=""; fi
STAGE="getting ready"    # the step that is running, for the message if it stops
CHANGED=0                # 1 once the first system change is under way
title()   { printf '%s%s%s\n' "$B" "$*" "$N"; }
part()    { STAGE="$2"; printf '\n%s%s  %s%s\n' "$B" "$1" "$2" "$N"; }      # part 1/5 "Login screen"
say()     { printf '  %s\n' "$*"; }
ok()      { printf '  %s✓%s %s\n' "$GRN" "$N" "$*"; }
note()    { printf '  %s!%s %s\n' "$YEL" "$N" "$*"; }
working() { printf '  %s… %s%s\n' "$DIM" "$*" "$N"; }
die()     { printf '\n%sStopped:%s %s\n' "$RED" "$N" "$*" >&2; exit 1; }
join()    { local out; printf -v out '%s, ' "$@"; printf '%s' "${out%, }"; }
next_step() {                                        # what to do after a stop
  local again="$SELF"
  local undo="$SELF revert"
  if (( DRY )); then again+=" dry-run $ROOT"; undo="$SELF dry-run $ROOT revert"; fi
  [[ "$MODE" == install ]] || again+=" $MODE"
  if (( ! CHANGED )); then echo "Nothing was changed."
  elif [[ "$MODE" == revert ]]; then echo "Run it again to finish: $again"
  else echo "Run it again to finish ($again), or undo it all ($undo)."; fi
}
on_error() {                                         # on_error LINE
  (( BASH_SUBSHELL == 0 )) || return 0               # report once, from the main shell
  printf '\n%sStopped:%s something went wrong in "%s" (line %s).\n' "$RED" "$N" "$STAGE" "$1" >&2
  if (( CHANGED )); then printf '  Your password still works and the PC still starts.\n' >&2; fi
  if (( ! DRY )); then printf '  Details: %s\n' "${LOG/#$HOME/\~}" >&2; fi
  printf '  %s\n' "$(next_step)" >&2
}
trap 'on_error $LINENO' ERR
trap 'trap - ERR; printf "\n" >&2; die "interrupted. $(next_step)"' INT
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ---------------------------------------------------------------- system files (plain files under ROOT in a dry run)
p() { printf '%s%s' "$ROOT" "$1"; }                  # a system path
as_root() { if (( DRY )); then "$@"; else sudo "$@"; fi; }
sys_cmd() {                                          # commands a dry run only lists; their output goes to the log
  if (( DRY )); then printf '  %s[dry run] skipped: %s%s\n' "$DIM" "$*" "$N"; return 0; fi
  printf '\n$ %s\n' "$*" >>"$LOG"
  sudo "$@" >>"$LOG" 2>&1
}
start_log() {
  (( DRY )) && return 0
  mkdir -p "${LOG%/*}"
  printf '\n==== %s  %s %s\n' "$(date '+%F %T')" "$SELF" "$MODE" >>"$LOG"
}
exists() { as_root test -e "$(p "$1")"; }
here() { [[ -e "$(p "$1")" ]]; }                     # the same without sudo, for paths anyone can see
temp_for() { local d; d="$(p "$1")"; printf '%s/.%s.lemontart-new' "${d%/*}" "${d##*/}"; }
put_file() {                                         # put_file SRC DEST MODE: DEST is swapped in whole
  local tmp; tmp="$(temp_for "$2")"
  as_root install -D -m "$3" "$1" "$tmp"
  as_root sync "$tmp"
  as_root mv -f "$tmp" "$(p "$2")"
}
put_text() { cat >"$WORK/text"; put_file "$WORK/text" "$1" "$2"; }       # put_text DEST MODE < content
copy_sys() {                                         # copy_sys SRC DEST: DEST becomes an exact copy of SRC, swapped in whole
  local tmp; tmp="$(temp_for "$2")"
  as_root mkdir -p "${tmp%/*}"
  as_root cp -a "$(p "$1")" "$tmp"
  as_root sync "$tmp"
  as_root mv -f "$tmp" "$(p "$2")"
}
put_dir() {                                          # put_dir SRC DEST: DEST becomes a copy of folder SRC, readable by all
  local tmp; tmp="$(temp_for "$2")"
  as_root rm -rf "$tmp"
  as_root mkdir -p "$tmp"
  as_root cp -r "$1/." "$tmp/"
  as_root chmod -R a+rX,go-w "$tmp"
  as_root rm -rf "$(p "$2")"
  as_root mv "$tmp" "$(p "$2")"
}
backup_once() {                                      # keep the original from before the FIRST install (or a note that there was none)
  local copy="$BACKUP$1"
  if exists "$copy" || exists "$copy.absent"; then return 0; fi
  if exists "$1"; then copy_sys "$1" "$copy"
  else as_root mkdir -p "$(p "${copy%/*}")"; as_root touch "$(p "$copy.absent")"; fi
}
restore_or_remove() {                                # the original back, or gone if there was none; left alone if never backed up
  if exists "$BACKUP$1"; then copy_sys "$BACKUP$1" "$1"
  elif exists "$BACKUP$1.absent"; then as_root rm -f "$(p "$1")"; fi
}
# strip_block FILE NAME [LINE]: FILE without our "# START NAME" ... "# END NAME" block (LINE in its
# place). Status 1 if the markers don't pair up: then the output must not be used.
strip_block() {
  NAME="$2" LINE="${3-}" awk '
    index($0, "# START " ENVIRON["NAME"]) == 1 { if (skip) bad = 1; skip = 1; if (ENVIRON["LINE"] != "") print ENVIRON["LINE"]; next }
    index($0, "# END " ENVIRON["NAME"]) == 1   { if (!skip) bad = 1; skip = 0; next }
    !skip { print }
    END { exit (bad || skip) }' "$1"
}
mb() { local s; s="$(stat -c %s "$(p "$1")" 2>/dev/null)" || { echo "?"; return 0; }; echo "$(( (s + 524288) / 1048576 )) MB"; }
keyring() { python3 -I "$FB/keyring_rekey.py" "$@"; }
has_keyring() { (( ! DRY )) && keyring --exists >/dev/null 2>&1; }
rekey() { printf '%s\n%s\n' "$1" "$2" | keyring >/dev/null 2>>"$LOG"; }    # rekey OLD NEW
pin_login_on() { grep -q "$PAM_NAME" "$(p "$PAM_LIGHTDM")" 2>/dev/null; }
splash_on() { here "$THEME_DIR/lemontart.plymouth" && grep -q '^Theme=lemontart' "$(p "$PLYMOUTH_CONF")" 2>/dev/null; }

# ---------------------------------------------------------------- checks and questions
preflight() {                                        # preflight [desktop] [boot]
  local need_desktop=0 need_boot=0 tool w need have
  for w in "$@"; do case "$w" in desktop) need_desktop=1 ;; boot) need_boot=1 ;; esac; done
  (( EUID != 0 )) || die "Run it as yourself, not with sudo. It asks for sudo when it needs it."
  (( DRY )) && return 0
  if pgrep -x rtapi_app >/dev/null || pgrep -x milltask >/dev/null; then
    die "LinuxCNC is running. Close it first, then run this again."
  fi
  { : </dev/tty; } 2>/dev/null || die "Run it from a terminal: it asks questions, and sudo asks for your password."
  if (( need_desktop )) && [[ -z "${DISPLAY:-}" ]]; then
    die "Run it from a terminal on the mill's desktop: it reads that session's wallpaper and keyring."
  fi
  for tool in sudo python3 modinfo; do command -v "$tool" >/dev/null || die "$tool is missing."; done
  (( need_desktop )) && { command -v xfconf-query >/dev/null || die "xfconf-query is missing."; }
  (( need_boot )) || return 0
  for tool in update-initramfs update-grub lsinitramfs plymouth-set-default-theme; do
    command -v "$tool" >/dev/null || die "$tool is missing."
  done
  [[ -f "$(p "$INITRD")" ]] || die "There's no boot image for the running kernel ($INITRD)."
  need="$(stat -c %s "$(p "$INITRD")")"
  if [[ -f "$(p "$INITRD_BACKUP")" ]] && (( $(stat -c %s "$(p "$INITRD_BACKUP")") > need )); then need="$(stat -c %s "$(p "$INITRD_BACKUP")")"; fi
  need=$(( need * 3 / 1048576 + 100 ))               # a safety copy, the new image, and room to spare
  have=$(( $(df -P -k "$(p /boot)" | awk 'NR == 2 {print $4}') / 1024 ))
  (( have >= need )) || die "Only $have MB free for boot images in /boot; it needs about $need MB."
}

ask_pin() {                                          # ask_pin VAR "prompt"
  local a b
  while true; do
    read -rsp "  $2: " a </dev/tty; echo
    if [[ ! "$a" =~ ^[0-9]{4,12}$ ]]; then note "4 to 12 digits, please."; continue; fi
    read -rsp "  Same PIN again: " b </dev/tty; echo
    [[ "$a" == "$b" ]] && break
    note "Those didn't match. Once more."
  done
  printf -v "$1" '%s' "$a"
}

ask_keyring_secret() {                               # ask_keyring_secret VAR "prompt" [skip-empty]: 0 once it opens the keyring
  local secret tries
  for tries in 1 2 3; do
    read -rsp "  $2: " secret </dev/tty; echo
    if [[ -z "$secret" && "${3:-}" == skip-empty ]]; then return 1; fi
    if printf '%s\n' "$secret" | keyring --verify >/dev/null 2>&1; then printf -v "$1" '%s' "$secret"; return 0; fi
    if (( tries < 3 )); then note "That doesn't open the keyring. Try again."; fi
  done
  return 1
}

# The login password is checked before the keyring is locked with it, or a typo would lock it.
# pamtester runs as you against the "sudo" PAM service: on Debian 13 its auth part is only
# common-auth, so pam_unix checks your own password (through unix_chkpwd) and nothing else runs:
# no PIN, no keyring module (lightdm and xfce4-screensaver would unlock the keyring too, and
# login adds a 3 s delay). Without pamtester it asks twice instead.
ask_login_password() {                               # ask_login_password VAR: 0 once it is checked
  local pw again tries
  for tries in 1 2 3; do
    read -rsp "  Login password: " pw </dev/tty; echo
    if command -v pamtester >/dev/null; then
      if printf '%s\n' "$pw" | pamtester sudo "$ME" authenticate >/dev/null 2>&1; then printf -v "$1" '%s' "$pw"; return 0; fi
      if (( tries < 3 )); then note "That's not your login password. Try again."; fi
    else
      read -rsp "  Same again: " again </dev/tty; echo
      if [[ -n "$pw" && "$pw" == "$again" ]]; then printf -v "$1" '%s' "$pw"; return 0; fi
      if (( tries < 3 )); then note "Those didn't match. Once more."; fi
    fi
  done
  return 1
}

wrong_pin_for() { if [[ "$1" == "0000" ]]; then echo 1111; else echo 0000; fi; }

# ---------------------------------------------------------------- 4-6: PIN, login screen, keyring
install_packages() {
  local want=()
  command -v numlockx >/dev/null || want+=(numlockx)
  command -v pamtester >/dev/null || want+=(pamtester)
  (( ${#want[@]} )) || return 0
  if sys_cmd env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}" ||
     { sys_cmd apt-get update && sys_cmd env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}"; }; then
    return 0
  fi
  note "couldn't install $(join "${want[@]}") (offline?)"
}

install_pin() {
  put_file "$FB/lemontart-pin-check" "$PIN_CHECK" 0755
  as_root install -d -m 0700 "$(p /etc/lemontart)"
  printf '%s' "$PIN" | as_root "$(p "$PIN_CHECK")" --pin-file "$(p "$PIN_FILE")" --set "$ME"
}

pam_original() {                                     # pam_original OUT: /etc/pam.d/lightdm as it was before us
  local f; f="$(p "$PAM_LIGHTDM")"
  if ! grep -q "$PAM_NAME" "$f"; then cat "$f" >"$1"
  elif strip_block "$f" "$PAM_NAME" "@include common-auth" >"$1"; then :
  elif exists "$BACKUP$PAM_LIGHTDM"; then as_root cat "$(p "$BACKUP$PAM_LIGHTDM")" >"$1"
  else return 1; fi
}

install_pam() {                                      # the PIN-first block in place of "@include common-auth" (replaces an older block)
  backup_once "$PAM_LIGHTDM"
  pam_original "$WORK/pam.orig" || die "$PAM_LIGHTDM has a damaged LemonTart block and no backup. Not touching it."
  grep -qx '@include common-auth' "$WORK/pam.orig" || die "$PAM_LIGHTDM has no '@include common-auth' line. Not touching it."
  BLOCK="$PAM_BLOCK" awk '!done && $0 == "@include common-auth" { print ENVIRON["BLOCK"]; done = 1; next } { print }' \
    "$WORK/pam.orig" >"$WORK/pam.new"
  cmp -s "$WORK/pam.new" "$(p "$PAM_LIGHTDM")" || put_file "$WORK/pam.new" "$PAM_LIGHTDM" 0644
  ok "login screen takes the PIN; your password still works there too"
}

remove_pam() {                                       # 0 = password only now
  pin_login_on || return 0
  if strip_block "$(p "$PAM_LIGHTDM")" "$PAM_NAME" "@include common-auth" >"$WORK/pam"; then
    put_file "$WORK/pam" "$PAM_LIGHTDM" 0644
  elif exists "$BACKUP$PAM_LIGHTDM"; then
    copy_sys "$BACKUP$PAM_LIGHTDM" "$PAM_LIGHTDM"
  else
    note "the PIN block in $PAM_LIGHTDM looks damaged, so it was left as it is (your password still works)"
  fi
}

verify_pam() {                                       # the real lightdm PAM stack, run by root like LightDM does
  (( DRY )) && return 0
  if ! command -v pamtester >/dev/null; then note "PIN login not tested (no pamtester)"; return 0; fi
  local wrong; wrong="$(wrong_pin_for "$PIN")"
  if printf '%s\n' "$PIN" | sudo pamtester lightdm "$ME" authenticate >/dev/null 2>&1 &&
     ! printf '%s\n' "$wrong" | sudo pamtester lightdm "$ME" authenticate >/dev/null 2>&1; then
    ok "tested: the PIN opens it, a wrong PIN doesn't"
    return 0
  fi
  remove_pam
  die "The PIN login test failed, so PIN login was switched off again: your password logs you in as before. Undo the rest with: $SELF revert"
}

keyring_to_pin() {                                   # after the PIN login test: the keyring follows the PIN
  [[ -n "${KEYRING_OLD:-}" ]] || return 0
  if [[ "$KEYRING_OLD" == "$PIN" ]] || rekey "$KEYRING_OLD" "$PIN"; then
    as_root mkdir -p "$(p "$BACKUP")"
    as_root touch "$(p "$KEYRING_MARK")"
    ok "keyring (saved logins) opens with the PIN"
  else
    note "keyring not changed: it asks for its old password once after each login"
  fi
}

install_login_screen() {
  local img cfg bits=()
  backup_once "$GREETER_CONF"
  put_file "$FB/greeter/lemontart-greeter-setup" "$GREETER_SETUP" 0755   # before the seat file that runs it:
  put_file "$FB/greeter/50-lemontart.conf" "$SEAT_CONF" 0644             # LightDM won't start a greeter whose setup script fails
  put_file "$FB/greeter/lightdm-gtk-greeter.conf" "$GREETER_CONF" 0644
  if [[ -d "$FB/greeter/theme" ]]; then put_dir "$FB/greeter/theme" "$GREETER_THEME"; fi   # optional GTK theme for the login box
  as_root install -d -m 0755 "$(p "$STATE_DIR")"
  if (( DRY )); then ok "login screen files written"; return 0; fi
  sudo chown "$ME:$ME" "$(p "$STATE_DIR")"                # sync_login_wallpaper.sh copies the wallpaper there at each login
  img="$("$FB/sync_login_wallpaper.sh" 2>/dev/null || true)"
  if [[ -n "$img" ]]; then bits+=("your wallpaper behind it"); else note "no desktop wallpaper found: the login screen stays plain"; fi
  cfg="$(lightdm --show-config 2>/dev/null || true)"
  if grep -q 'greeter-hide-users=false' <<<"$cfg"; then bits+=("your name already picked")
  else note "LightDM didn't take $SEAT_CONF: you may have to pick your name once"; fi
  if command -v numlockx >/dev/null; then bits+=("NumLock on"); fi
  if (( ${#bits[@]} )); then ok "$(join "${bits[@]}")"; fi
}

# ---------------------------------------------------------------- 3: splash
splash_png() {                                       # splash_png OUT: the wallpaper cut to the screen; status 1 = none found (dark grey written)
  local src size
  src="$("$FB/sync_login_wallpaper.sh" --print 2>/dev/null || true)"
  size="$(xrandr --current 2>/dev/null | awk '/\*/ {print $1; exit}' || true)"
  [[ "$size" =~ ^[0-9]+x[0-9]+$ ]] || size=1920x1080
  python3 -I - "$src" "$1" "$size" <<'EOF'
import os, struct, sys, zlib
src, out, size = sys.argv[1:4]
w, h = (int(v) for v in size.split("x"))

def grey_png(path):
    """A 1x1 dark grey PNG, written without an image library."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(b"\x00\x2a\x2a\x2a")) + chunk(b"IEND", b""))

try:
    if not src or not os.path.isfile(src):
        raise FileNotFoundError(src)
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    pb = GdkPixbuf.Pixbuf.new_from_file(src)
    scale = max(w / pb.get_width(), h / pb.get_height())
    sw, sh = max(w, round(pb.get_width() * scale)), max(h, round(pb.get_height() * scale))
    pb = pb.scale_simple(sw, sh, GdkPixbuf.InterpType.HYPER)
    pb.new_subpixbuf((sw - w) // 2, (sh - h) // 2, w, h).savev(out, "png", ["compression"], ["9"])
except Exception:
    grey_png(out)
    sys.exit(1)
EOF
}

install_splash() {
  local f
  [[ -f "$FB/plymouth/lemontart.plymouth" ]] || die "scripts/fast_boot/plymouth/lemontart.plymouth is missing."
  as_root install -d -m 0755 "$(p "$THEME_DIR")"
  as_root find "$(p "$THEME_DIR")" -maxdepth 1 -name '*.png' -delete      # no stale images from an older theme
  for f in "$FB"/plymouth/*.plymouth "$FB"/plymouth/*.script "$FB"/plymouth/*.png; do
    if [[ -f "$f" ]]; then put_file "$f" "$THEME_DIR/${f##*/}" 0644; fi
  done
  splash_png "$WORK/wallpaper.png" || note "no desktop wallpaper found: the splash is plain dark grey"
  put_file "$WORK/wallpaper.png" "$THEME_DIR/wallpaper.png" 0644
  backup_once "$PLYMOUTH_CONF"
  if (( DRY )); then printf '[Daemon]\nTheme=lemontart\n' | put_text "$PLYMOUTH_CONF" 0644
  else sys_cmd plymouth-set-default-theme lemontart; fi
  ok "your wallpaper with a thin progress bar"
}

# ---------------------------------------------------------------- 2: boot image
image_ok() {                                         # image_ok WANT_SPLASH: the boot image has what this PC needs to start
  local list m f miss=()
  list="$(as_root lsinitramfs "$(p "$INITRD")" 2>/dev/null || true)"
  for m in ahci sd_mod ext4 e1000e i915; do
    f="$(modinfo -k "$KVER" -F filename "$m" 2>/dev/null || true)"
    [[ "$f" == /* ]] || continue                     # built into the kernel: nothing to look for
    f="${f##*/}"; [[ "$f" == *.ko ]] || f="${f%.*}"  # ahci.ko.xz -> ahci.ko
    grep -qF "/$f" <<<"$list" || miss+=("$m")
  done
  if [[ "$1" == 1 ]]; then                           # the whole splash, so a half-copied theme fails too
    for f in lemontart.plymouth lemontart.script bar-fill-m.png wallpaper.png; do
      grep -qF "plymouth/themes/lemontart/$f" <<<"$list" || miss+=("splash/$f")
    done
  fi
  MISSING="$(join "${miss[@]}")"
  (( ! ${#miss[@]} ))
}

# rebuild_image WANT_SPLASH: 0 = a new boot image, built and checked. 1 = it failed and the image
# from just before is back in place (FAIL_WHY says why).
rebuild_image() {
  if (( DRY )); then sys_cmd update-initramfs -u -k "$KVER"; return 0; fi
  copy_sys "$INITRD" "$INITRD_PREV"
  working "building the boot image (about half a minute)"
  if ! sys_cmd update-initramfs -u -k "$KVER"; then FAIL_WHY="couldn't be built"
  elif ! image_ok "$1"; then FAIL_WHY="was missing $MISSING"
  else as_root rm -f "$(p "$INITRD_PREV")"; return 0; fi
  as_root mv -f "$(p "$INITRD_PREV")" "$(p "$INITRD")"
  return 1
}

boot_config_on() {
  local f; f="$(p "$INITRAMFS_MODULES")"
  backup_once "$INITRAMFS_MODULES"
  if ! grep -q "$MOD_NAME" "$f" 2>/dev/null; then
    { if [[ -f "$f" ]]; then sed -e '$a\' "$f"; fi; printf '%s\n' "$MODULES_BLOCK"; } >"$WORK/modules"
    put_file "$WORK/modules" "$INITRAMFS_MODULES" 0644
  fi
  printf '%s\n' "# LemonTart fast boot (scripts/install-fast-boot.sh): only this PC's drivers in the boot image." \
    "MODULES=dep" | put_text "$INITRAMFS_CONF" 0644
}

boot_config_off() {
  local f; f="$(p "$INITRAMFS_MODULES")"
  if grep -q "$MOD_NAME" "$f" 2>/dev/null; then
    if strip_block "$f" "$MOD_NAME" >"$WORK/modules"; then put_file "$WORK/modules" "$INITRAMFS_MODULES" 0644
    elif exists "$BACKUP$INITRAMFS_MODULES"; then copy_sys "$BACKUP$INITRAMFS_MODULES" "$INITRAMFS_MODULES"
    else note "the LemonTart block in $INITRAMFS_MODULES looks damaged, so it was left as it is"; fi
  fi
  as_root rm -f "$(p "$INITRAMFS_CONF")"
}

install_boot_image() {
  boot_config_on
  exists "$INITRD_BACKUP" || copy_sys "$INITRD" "$INITRD_BACKUP"
  if rebuild_image 1; then
    if (( DRY )); then ok "boot image settings written"
    else ok "$(mb "$INITRD_BACKUP") → $(mb "$INITRD"), checked"; fi
    return 0
  fi
  boot_config_off
  die "The new boot image $FAIL_WHY, so the old one is back and the PC starts as before. Details: ${LOG/#$HOME/\~}
  Undo the rest with: $SELF revert"
}

# ---------------------------------------------------------------- 1: GRUB
grub_has() { sudo grep -qF -- "$1" "$(p /boot/grub/grub.cfg)"; }

fallback_script() {                                  # fallback_script MARK: the /etc/grub.d generator; update-grub runs it
  cat <<EOF
#!/bin/sh
# LemonTart fast boot (scripts/install-fast-boot.sh; undo: scripts/install-fast-boot.sh revert).
# update-grub runs this. It adds a boot menu entry "$FALLBACK_TITLE"
# that starts the untouched boot image from before the install, with the same kernel options as
# the normal entry, in case the new image ever fails.
EOF
  if [[ "$1" == 1 ]]; then cat <<'EOF'
# It also marks every start (recordfail=1 in /boot/grub/grubenv). Debian's grub-common.service
# clears the mark once a start gets that far, so after a start that didn't finish the menu shows
# by itself for 30 s. Debian's own 00_header reads the mark but never sets it (quick_boot=0).
EOF
  fi
  cat <<EOF
set -e
. "\$pkgdatadir/grub-mkconfig_lib"
KERNEL=/boot/vmlinuz-$KVER
INITRD=$INITRD_BACKUP
if [ "x\$GRUB_DISABLE_LINUX_UUID" != xtrue ] && [ -n "\$GRUB_DEVICE_UUID" ]; then ROOT_DEV="UUID=\$GRUB_DEVICE_UUID"; else ROOT_DEV="\$GRUB_DEVICE"; fi
if [ -f "\$KERNEL" ] && [ -f "\$INITRD" ]; then
  echo "Found LemonTart fallback boot image: \$INITRD" >&2
  echo "menuentry '$FALLBACK_TITLE' --class debian --class gnu-linux --class os {"
  prepare_grub_to_access_device "\$GRUB_DEVICE_BOOT" | sed 's/^/\t/'
  echo "	linux \$(make_system_path_relative_to_its_root "\$KERNEL") root=\$ROOT_DEV ro \$GRUB_CMDLINE_LINUX \$GRUB_CMDLINE_LINUX_DEFAULT"
  echo "	initrd \$(make_system_path_relative_to_its_root "\$INITRD")"
  echo "}"
fi
EOF
  cat <<'EOF'
# Debian's entries print "Loading Linux ..." and "Loading initial ramdisk ...". Black on black
# hides them on a normal start; after a start that didn't finish (recordfail) they show.
# The menu has its own colours (menu_color_*), so it stays readable either way.
cat <<'GRUB'
if [ "${recordfail}" != 1 ]; then
  set color_normal=black/black
fi
GRUB
EOF
  if [[ "$1" == 1 ]]; then cat <<'EOF'
cat <<'GRUB'
if [ -n "${have_grubenv}" ]; then
  if [ -z "${boot_once}" ]; then
    set recordfail=1
    save_env recordfail
  fi
fi
GRUB
EOF
  fi
}

install_grub() {
  # The mark only goes in when grub-common.service is there to clear it, or every start would show the menu.
  if (( DRY )) || systemctl is-enabled --quiet grub-common.service 2>/dev/null; then MARK=1; fi
  put_text "$GRUB_DROPIN" 0644 <<'EOF'
# LemonTart fast boot (scripts/install-fast-boot.sh; undo: scripts/install-fast-boot.sh revert).
# Boot menu hidden with no wait: hold Esc while it powers on to see it. After a start that
# didn't finish it shows by itself for 30 s (see /etc/grub.d/42_lemontart_fallback).
GRUB_TIMEOUT=0
GRUB_TIMEOUT_STYLE=hidden
# No Debian theme picture behind GRUB: set but empty makes 05_debian_theme skip it, so the
# screen stays black until the splash fades in. The menu keeps its colours.
GRUB_BACKGROUND=""
# loglevel=3: kernel messages stay off the splash (they still reach the journal).
# noresume: don't look for a hibernation image on swap at every start (this PC never hibernates).
GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT loglevel=3 noresume"
EOF
  fallback_script "$MARK" | put_text "$GRUB_FALLBACK" 0755
  if (( DRY )); then sys_cmd update-grub; ok "boot menu settings written"; return 0; fi
  if sys_cmd update-grub && grub_has 'timeout_style=hidden' && grub_has 'loglevel=3'; then
    ok "hidden, no wait: hold Esc while it powers on to see it"
    if grub_has "$FALLBACK_TITLE"; then ok "extra entry: $FALLBACK_TITLE"
    else note "the entry \"$FALLBACK_TITLE\" didn't make it into the menu"; fi
    return 0
  fi
  as_root rm -f "$(p "$GRUB_DROPIN")" "$(p "$GRUB_FALLBACK")"
  sys_cmd update-grub || true
  die "update-grub didn't take the new boot menu, so it was taken back out (the menu is as before). Details: ${LOG/#$HOME/\~}
  Undo the rest with: $SELF revert"
}

# ---------------------------------------------------------------- 7-8: services, autostart
install_services() {
  local s on=()
  for s in "${SERVICES_OFF[@]}"; do
    if (( DRY )) || systemctl is-enabled --quiet "$s" 2>/dev/null; then on+=("$s"); fi
  done
  exists "$BACKUP/services-were-enabled" || printf '%s\n' "${on[@]}" | put_text "$BACKUP/services-were-enabled" 0644
  if (( ! ${#on[@]} )); then ok "already off at boot: $(join "${SERVICES_OFF[@]%.service}")"; return 0; fi
  if sys_cmd systemctl disable "${on[@]}"; then ok "off at boot: $(join "${on[@]%.service}")"
  else note "couldn't switch off $(join "${on[@]%.service}")"; fi
}

install_menu_shortcut() {                            # desktop launcher for: $SELF menu
  mkdir -p "$DESKTOP_DIR"
  cat >"$MENU_SHORTCUT" <<EOF
[Desktop Entry]
Type=Application
Name=Restart to boot menu
Comment=Restarts the PC into the boot menu, shown for 30 s (scripts/install-fast-boot.sh menu)
Exec=$FB/boot_menu_shortcut.sh
Icon=system-reboot
Terminal=true
EOF
  chmod 0755 "$MENU_SHORTCUT"
  if (( ! DRY )) && command -v gio >/dev/null; then      # XFCE runs a desktop launcher only once it is trusted
    gio set "$MENU_SHORTCUT" metadata::xfce-exe-checksum "$(sha256sum "$MENU_SHORTCUT" | cut -d' ' -f1)" 2>/dev/null || true
  fi
  ok "desktop shortcut: Restart to boot menu"
}

install_autostart() {
  mkdir -p "$AUTOSTART"
  cat >"$AUTOSTART/lemontart-mill.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=LemonTart mill
Comment=Starts LinuxCNC and Probe Basic at login (scripts/install-fast-boot.sh)
Exec=$FB/autostart_mill.sh $LAUNCHER
Icon=/usr/share/icons/hicolor/scalable/apps/linuxcnc-logo.svg
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
  cat >"$AUTOSTART/lemontart-login-wallpaper.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=LemonTart login wallpaper
Comment=Gives the login screen the desktop wallpaper (scripts/install-fast-boot.sh)
Exec=$FB/sync_login_wallpaper.sh
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
  ok "Probe Basic starts at login ($LAUNCHER)"
  install_menu_shortcut
}

seed_dry_run() {                                     # copy the real files a dry run edits, as they were before
  local f src                                        # any real install (its saved originals, if there are any)
  for f in "$PAM_LIGHTDM" "$INITRAMFS_MODULES" "$GREETER_CONF" "$PLYMOUTH_CONF" /etc/default/grub; do
    src="$f"; if [[ -e "$BACKUP$f" ]]; then src="$BACKUP$f"; fi
    if [[ -e "$src" && ! -e "$(p "$f")" ]]; then install -D -m 0644 "$src" "$(p "$f")"; fi
  done
  mkdir -p "$(p /boot)"
  [[ -e "$(p "$INITRD")" ]] || printf 'stand-in boot image\n' >"$(p "$INITRD")"
}

save_boot_time() {
  (( DRY )) && return 0
  exists "$BACKUP/boot-time-before" && return 0
  systemd-analyze 2>/dev/null | head -1 | put_text "$BACKUP/boot-time-before" 0644 || true
}

anything_installed() {                               # any trace of an install, finished or not
  local f
  for f in "$BACKUP" "$PIN_CHECK" /etc/lemontart "$SEAT_CONF" "$GREETER_SETUP" "$GREETER_THEME" "$STATE_DIR" \
           "$THEME_DIR" "$INITRAMFS_CONF" "$GRUB_DROPIN" "$GRUB_FALLBACK" "$INITRD_BACKUP"; do
    if here "$f"; then return 0; fi
  done
  if pin_login_on || grep -q "$MOD_NAME" "$(p "$INITRAMFS_MODULES")" 2>/dev/null; then return 0; fi
  [[ -e "$AUTOSTART/lemontart-mill.desktop" || -e "$AUTOSTART/lemontart-login-wallpaper.desktop" ]]
}

# ---------------------------------------------------------------- modes
do_install() {
  preflight desktop boot
  if (( ! DRY )); then [[ -x "$CONFIG/$LAUNCHER" ]] || die "There's no launcher $CONFIG/$LAUNCHER (MILL_LAUNCHER)."; fi
  start_log
  title "LemonTart fast boot"
  say "A quicker, quieter start with your wallpaper, PIN login, and Probe Basic at login."
  say "It takes about a minute. Undo any time: $SELF revert"
  KEYRING_OLD=""
  if (( DRY )); then
    PIN=1234
  else
    echo
    ask_pin PIN "New PIN for the login screen (4-12 digits)"
    if has_keyring; then
      if here "$KEYRING_MARK"; then
        ask_keyring_secret KEYRING_OLD "Current PIN (it opens your saved logins)" ||
          note "keyring stays as it is: it asks for its password once after each login"
      else
        say "Your saved logins (Claude, Cursor, Antigravity) switch to the PIN too, so no popup at login."
        ask_keyring_secret KEYRING_OLD "Login password" ||
          note "keyring stays on your password: it asks for it once after each login"
      fi
    fi
    sudo -v
  fi
  CHANGED=1
  if (( DRY )); then seed_dry_run; fi

  part 1/5 "Login screen"
  save_boot_time
  install_packages
  install_pin
  install_pam
  verify_pam
  keyring_to_pin
  install_login_screen
  part 2/5 "Splash"
  install_splash
  part 3/5 "Boot image"
  install_boot_image
  part 4/5 "Boot menu"
  install_grub
  part 5/5 "Start-up"
  install_services
  install_autostart

  if (( DRY )); then printf '\n'; title "Dry run done: the files are under $ROOT"; return 0; fi
  sync
  printf '\n'
  title "Done. Restart to try it:  sudo reboot"
  say "• Log in with your PIN. Probe Basic opens by itself."
  if (( MARK )); then say "• Boot menu: hold Esc at power-on (it shows by itself after a failed start)."
  else say "• Boot menu: hold Esc at power-on."; fi
  say "  \"$FALLBACK_TITLE\" starts the old way."
  say "• New desktop wallpaper: $SELF wallpaper"
  say "• New PIN: $SELF pin"
  say "• Undo it all, also from the text console (Ctrl+Alt+F3):"
  say "  $SELF_ANYWHERE revert"
}

do_pin() {
  preflight
  pin_login_on || die "PIN login isn't installed. Install it with: $SELF"
  start_log
  title "Change the PIN"
  KEYRING_OLD=""
  if (( DRY )); then
    PIN=5678
  else
    if has_keyring; then
      if here "$KEYRING_MARK"; then ask_keyring_secret KEYRING_OLD "Current PIN (it opens your saved logins)" || note "keyring stays as it is"
      else ask_keyring_secret KEYRING_OLD "Login password (for your saved logins)" || note "keyring stays as it is"; fi
    fi
    ask_pin PIN "New PIN (4-12 digits)"
    sudo -v
  fi
  CHANGED=1
  STAGE="Change the PIN"
  install_pin
  ok "new PIN saved"
  verify_pam
  keyring_to_pin
  if (( ! DRY )); then sync; fi
  printf '\n'
  title "New PIN set. It works from the next login."
}

do_wallpaper() {
  local img
  preflight desktop boot
  splash_on || die "The LemonTart splash isn't installed, so there's nothing to update. Install it with: $SELF"
  start_log
  title "New wallpaper"
  img="$("$FB/sync_login_wallpaper.sh" --print 2>/dev/null || true)"
  [[ -n "$img" ]] || die "No desktop wallpaper found (Desktop settings > Background). Nothing was changed."
  if (( ! DRY )); then sudo -v; fi
  CHANGED=1
  STAGE="New wallpaper"
  as_root install -d -m 0755 "$(p "$STATE_DIR")"     # the login screen's copy, kept by you (see install_login_screen)
  if (( DRY )); then ok "login screen: ${img##*/}"   # a dry run copies nothing
  else
    sudo chown "$ME:$ME" "$(p "$STATE_DIR")"
    if [[ -n "$("$FB/sync_login_wallpaper.sh" 2>/dev/null || true)" ]]; then ok "login screen: ${img##*/}"
    else note "the login screen didn't take it (it reads $STATE_DIR/login-wallpaper)"; fi
  fi
  # The whole splash theme from the repo (script, images, wallpaper), not just the wallpaper,
  # so a change to the splash or the boot menu settings lands too. PIN and keyring stay as they are.
  install_splash
  if ! rebuild_image 1; then
    die "The new boot image $FAIL_WHY, so the old one is back (the splash stays as it was). Details: ${LOG/#$HOME/\~}"
  fi
  ok "splash: ${img##*/}, boot image rebuilt and checked"
  install_grub
  install_menu_shortcut
  if (( ! DRY )); then sync; fi
  printf '\n'
  title "Done. The splash shows it from the next start."
}

do_revert() {
  local key_pin="" key_pw="" rebuild=0 s b on=()
  preflight boot
  if ! anything_installed; then title "LemonTart fast boot isn't installed: nothing to undo."; return 0; fi
  start_log
  title "Undo LemonTart fast boot"
  if has_keyring && here "$KEYRING_MARK"; then        # the keyring was re-locked with the PIN: back to the password
    echo
    say "Your saved logins (keyring) go back to your login password."
    if ask_keyring_secret key_pin "PIN (Enter to skip)" skip-empty &&
       ask_login_password key_pw; then :
    else
      key_pin="" key_pw=""
      note "keyring stays on the PIN: it asks for the PIN once after each login"
    fi
  fi
  if (( ! DRY )); then sudo -v; fi
  CHANGED=1

  part 1/4 "Login screen"
  remove_pam
  if [[ -n "$key_pin" && -n "$key_pw" ]]; then
    if rekey "$key_pin" "$key_pw"; then as_root rm -f "$(p "$KEYRING_MARK")"; ok "keyring opens with your login password again"
    else note "keyring not changed: it still opens with the PIN"; fi
  fi
  as_root rm -f "$(p "$PIN_CHECK")" "$(p "$PIN_FILE")"
  as_root rmdir "$(p /etc/lemontart)" 2>/dev/null || true
  as_root rm -f "$(p "$SEAT_CONF")"                  # first the seat file, then the setup script it runs
  as_root rm -f "$(p "$GREETER_SETUP")"
  restore_or_remove "$GREETER_CONF"
  as_root rm -rf "$(p "$GREETER_THEME")" "$(p "$STATE_DIR")"
  ok "login screen back to Debian's: password only"

  part 2/4 "Splash and boot image"
  restore_or_remove "$PLYMOUTH_CONF"
  as_root rm -rf "$(p "$THEME_DIR")"
  if here "$INITRD_BACKUP" || here "$INITRAMFS_CONF" || grep -q "$MOD_NAME" "$(p "$INITRAMFS_MODULES")" 2>/dev/null; then rebuild=1; fi
  boot_config_off
  if (( ! rebuild )); then
    ok "splash back to Debian's (the boot image needs no change)"
  elif rebuild_image 0; then
    if (( DRY )); then ok "splash and boot image settings back to Debian's"
    else ok "splash and boot image back to Debian's ($(mb "$INITRD")), checked"; fi
  elif exists "$INITRD_BACKUP"; then                 # the new one failed: the image from before the install is just as good
    as_root mv -f "$(p "$INITRD_BACKUP")" "$(p "$INITRD")"
    ok "splash and boot image back to Debian's (the copy from before fast boot)"
  else
    note "the boot image $FAIL_WHY: the current one still works. Details: ${LOG/#$HOME/\~}"
  fi

  part 3/4 "Boot menu"
  as_root rm -f "$(p "$GRUB_DROPIN")" "$(p "$GRUB_FALLBACK")"
  sys_cmd update-grub || die "update-grub failed. Details: ${LOG/#$HOME/\~}
  Run it again to finish: $SELF revert"
  ok "boot menu back as it was"
  as_root rm -f "$(p "$INITRD_BACKUP")"              # nothing points at it any more
  for b in "$(p /boot)"/initrd.img-*.pre-fast-boot; do   # left by an install on an older kernel: that image goes back
    [[ -f "$b" ]] || continue
    if [[ -f "${b%.pre-fast-boot}" ]]; then as_root mv -f "$b" "${b%.pre-fast-boot}"; else as_root rm -f "$b"; fi
  done

  part 4/4 "Start-up"
  if here "$BACKUP/services-were-enabled"; then
    while IFS= read -r s; do if [[ -n "$s" ]]; then on+=("$s"); fi; done <"$(p "$BACKUP/services-were-enabled")"
  fi
  for s in "${on[@]}"; do
    sys_cmd systemctl enable "$s" || note "couldn't switch ${s%.service} back on"
  done
  if (( ${#on[@]} )); then ok "on at boot again: $(join "${on[@]%.service}")"; fi
  rm -f "$AUTOSTART/lemontart-mill.desktop" "$AUTOSTART/lemontart-login-wallpaper.desktop" "$MENU_SHORTCUT"
  ok "Probe Basic no longer starts at login"

  as_root rm -rf "$(p "$BACKUP")"
  as_root rm -f "$(p /boot)"/initrd.img-*.lemontart-prev "$(p /boot)"/.initrd.img-*.lemontart-new
  if (( DRY )); then printf '\n'; title "Dry run undone under $ROOT"; return 0; fi
  sync
  printf '\n'
  title "Undone. Restart to start the old way:  sudo reboot"
}

do_status() {
  local s off=() launcher before now theme
  if anything_installed; then title "LemonTart fast boot: installed"; else title "LemonTart fast boot: not installed"; fi
  row "PIN login" "$(if pin_login_on; then echo on; else echo off; fi)"
  theme="$(plymouth-set-default-theme 2>/dev/null || true)"
  row "Splash" "${theme:-?}"
  if here "$INITRD_BACKUP"; then row "Boot image" "$(mb "$INITRD")   (before: $(mb "$INITRD_BACKUP"))"
  else row "Boot image" "$(mb "$INITRD")"; fi
  if here "$GRUB_DROPIN"; then row "Boot menu" "hidden (hold Esc at power-on)"; else row "Boot menu" "shown"; fi
  for s in "${SERVICES_OFF[@]}"; do systemctl is-enabled --quiet "$s" 2>/dev/null || off+=("${s%.service}"); done
  row "Off at boot" "$(if (( ${#off[@]} )); then join "${off[@]}"; else echo -; fi)"
  if [[ -e "$AUTOSTART/lemontart-mill.desktop" ]]; then
    launcher="$(sed -n 's/^Exec=.* //p' "$AUTOSTART/lemontart-mill.desktop")"
    row "At login" "Probe Basic starts (${launcher:-?})"
  else row "At login" "-"; fi
  before="$(sed -n 's/.*= *//p' "$(p "$BACKUP/boot-time-before")" 2>/dev/null || true)"
  now="$(systemd-analyze 2>/dev/null | head -1 | sed -n 's/.*= *//p' || true)"
  row "Boot time" "${before:+before $before, }now ${now:--}"
}
row() { printf '  %-12s %s\n' "$1" "$2"; }

do_menu() {                                          # restart so GRUB shows its menu by itself, once
  local a
  preflight
  [[ -f "$GRUB_FALLBACK" ]] || die "Fast boot isn't installed, so the boot menu isn't hidden: it already shows at every start."
  command -v grub-editenv >/dev/null || die "grub-editenv is missing."
  title "Restart to the boot menu"
  say "The PC restarts now, and the boot menu shows by itself for 30 s (arrow keys, then Enter)."
  say "If you don't pick anything, it starts as usual. The start after that is normal again."
  read -rp "Restart now? [y/N] " a </dev/tty || a=""
  [[ "$a" == [yY]* ]] || { say "Nothing changed."; exit 0; }
  # The same mark GRUB leaves on every start and grub-common.service clears once a start gets far
  # enough (see 42_lemontart_fallback): with it set, GRUB shows the menu for 30 s.
  sudo grub-editenv /boot/grub/grubenv set recordfail=1 || die "Couldn't set the boot menu mark. Nothing changed."
  sudo grub-editenv /boot/grub/grubenv list | grep -qx 'recordfail=1' || die "The boot menu mark didn't stick. Nothing changed."
  sync
  sudo systemctl reboot
}

case "$MODE" in
  install) do_install ;;
  pin) do_pin ;;
  wallpaper) do_wallpaper ;;
  revert) do_revert ;;
  status) do_status ;;
  menu) do_menu ;;
esac
