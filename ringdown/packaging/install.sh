#!/usr/bin/env bash
# Ringdown installer for Linux.
#
#   ringdown/packaging/install.sh              build and install for this user
#   ringdown/packaging/install.sh --sim-only   simulator only: no SOEM, no GPL code, no network
#   ringdown/packaging/install.sh --window     also install pywebview (app window instead of a browser tab)
#   ringdown/packaging/install.sh --steps      print the sudo steps again, change nothing
#   ringdown/packaging/install.sh --uninstall  remove what this script installed
#
# Everything goes under your home folder. The script never runs sudo: the few
# steps that need root are printed at the end for you to run yourself.
#
# Environment:
#   RINGDOWN_PREFIX   install folder (default ~/.local/lib/ringdown)
#   PYTHON            interpreter to build the venv from (default python3)
#   RINGDOWN_ALLOW_ROOT=1   allow running as root (containers, CI)
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
src=$(cd "$here/.." && pwd)
prefix=${RINGDOWN_PREFIX:-$HOME/.local/lib/ringdown}
venv=$prefix/venv
bindir=$HOME/.local/bin
appdir=${XDG_DATA_HOME:-$HOME/.local/share}/applications
icondir=${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps
python=${PYTHON:-python3}
min_cmake="3.28"

sim_only=0; window=0; action=install
for arg in "$@"; do
  case "$arg" in
    --sim-only) sim_only=1 ;;
    --window) window=1 ;;
    --steps) action=steps ;;
    --uninstall) action=uninstall ;;
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option $arg (try --help)" >&2; exit 2 ;;
  esac
done

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
die()  { printf '\ninstall.sh: %s\n' "$*" >&2; exit 1; }

version_ge() { # version_ge HAVE WANT
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]
}

pkg_hint() { # pkg_hint DEBIAN_PKGS FEDORA_PKGS ARCH_PKGS
  if command -v apt-get >/dev/null 2>&1; then echo "sudo apt install $1"
  elif command -v dnf >/dev/null 2>&1; then echo "sudo dnf install $2"
  elif command -v pacman >/dev/null 2>&1; then echo "sudo pacman -S $3"
  else echo "install: $1"; fi
}

# ---------------------------------------------------------------- sudo steps
print_steps() {
  local py=$venv/bin/python3 n=1 caps="" groups_now
  groups_now=$(id -nG 2>/dev/null || true)
  say "Steps that need sudo (run them yourself; this script never does)"
  note "The simulator needs none of this. Real drives need the first one;"
  note "the others make the timing good. Details: docs/PERMISSIONS.md"
  echo

  if command -v getcap >/dev/null 2>&1 && [ -e "$py" ]; then caps=$(getcap "$py" 2>/dev/null || true); fi
  if [[ "$caps" == *cap_net_raw* ]]; then
    note "[done] raw-socket capability is on $py"
  else
    note "$n. Let Ringdown's own Python open the EtherCAT port (raw socket):"
    echo
    echo "       sudo setcap cap_net_raw+ep $py"
    echo
    note "   It is a private copy inside the install folder, not /usr/bin/python3."
    note "   Re-run this after any reinstall that recreates the venv."
    n=$((n + 1))
  fi

  if [[ " $groups_now " == *" realtime "* ]] && [ -e /etc/security/limits.d/99-ringdown.conf ]; then
    note "[done] real-time limits file installed and you are in the realtime group"
  else
    note "$n. Real-time priority and locked memory for the 1 ms loop:"
    echo
    echo "       sudo install -m 644 $here/99-ringdown.conf /etc/security/limits.d/"
    echo "       sudo groupadd -f realtime"
    echo "       sudo usermod -aG realtime $USER"
    echo
    note "   Then log out and back in."
    n=$((n + 1))
  fi

  if [ -e /etc/ethercat.conf ] || [ -e /dev/EtherCAT0 ] || command -v ethercat >/dev/null 2>&1; then
    local native=""
    native=$(lsmod 2>/dev/null | awk '$1 ~ /^ec_/ && $1 != "ec_master" && $1 != "ec_generic" {print $1; exit}')
    note "$n. Each time, before connecting to real drives: this PC has the IgH EtherCAT"
    note "   master (LinuxCNC). Only one master can own the port, so close LinuxCNC, then:"
    echo
    echo "       sudo systemctl stop ethercat"
    if [ -n "$native" ]; then
      local stock=${native#ec_}
      echo "       sudo rmmod $native ec_master     # native driver hides the port"
      echo "       sudo modprobe $stock"
    fi
    echo "       nmcli device set <port> managed no    # keep NetworkManager off the wire"
    echo
    if [ -n "$native" ]; then
      note "   Going back to LinuxCNC: sudo rmmod ${native#ec_} ; sudo systemctl start ethercat"
    else
      note "   Going back to LinuxCNC: sudo systemctl start ethercat"
    fi
    note "   (If the master uses a native driver such as ec_e1000e, see docs/PERMISSIONS.md.)"
  fi
  echo
}

# ---------------------------------------------------------------- uninstall
if [ "$action" = uninstall ]; then
  say "Removing Ringdown"
  if [ -L "$bindir/ringdown" ] && [[ "$(readlink "$bindir/ringdown")" == "$venv/"* ]]; then
    rm -f "$bindir/ringdown"; note "removed $bindir/ringdown"
  fi
  rm -f "$appdir/ringdown.desktop" "$icondir/ringdown.svg"
  if [ -d "$prefix" ] && [ -e "$prefix/.ringdown-install" ]; then
    rm -rf "$prefix"; note "removed $prefix"
  elif [ -d "$prefix" ]; then
    note "left $prefix alone: it was not created by this script"
  fi
  note "Your setup, backups and run history are kept in ~/.config/ringdown and"
  # shellcheck disable=SC2088
  note "~/.local/share/ringdown. Delete them by hand if you want them gone."
  note "Root-owned leftovers, if you installed them: /etc/security/limits.d/99-ringdown.conf"
  exit 0
fi

if [ "$action" = steps ]; then print_steps; exit 0; fi

# ---------------------------------------------------------------- checks
[ "$(uname -s)" = Linux ] || die "this script is for Linux. Windows: see docs/INSTALL.md."
[ "$(id -u)" -ne 0 ] || [ "${RINGDOWN_ALLOW_ROOT:-0}" = 1 ] || die "run this as your normal user, not root or sudo. (In a container: RINGDOWN_ALLOW_ROOT=1.)"

say "Checking what is needed"
missing_deb=(); missing_rpm=(); missing_arch=()
need() { missing_deb+=("$1"); missing_rpm+=("$2"); missing_arch+=("$3"); }

if ! command -v "$python" >/dev/null 2>&1; then
  need python3 python3 python
else
  pyver=$("$python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
  version_ge "$pyver" 3.10 || die "Python 3.10 or newer is needed; $python is $pyver. Set PYTHON=/path/to/newer/python3."
  note "python $pyver"
  "$python" -c 'import venv, ensurepip' >/dev/null 2>&1 || need python3-venv python3 python
fi
if command -v cc >/dev/null 2>&1 || command -v gcc >/dev/null 2>&1; then note "C compiler found"
else need build-essential "gcc make" base-devel; fi
command -v make >/dev/null 2>&1 || command -v ninja >/dev/null 2>&1 || need make make make
if [ "$sim_only" -eq 0 ] && ! command -v git >/dev/null 2>&1; then need git git git; fi

if [ "${#missing_deb[@]}" -gt 0 ]; then
  echo
  note "Missing packages. Install them, then run this script again:"
  echo
  echo "       $(pkg_hint "${missing_deb[*]}" "${missing_rpm[*]}" "${missing_arch[*]}")"
  echo
  exit 1
fi

# ---------------------------------------------------------------- venv
say "Python environment: $venv"
mkdir -p "$prefix"
: > "$prefix/.ringdown-install"
if [ -x "$venv/bin/python3" ] && "$venv/bin/python3" -c 'import sys' >/dev/null 2>&1; then
  note "keeping the existing one (so a capability already set on it survives)"
else
  rm -rf "$venv"
  # --copies: a real interpreter file. File capabilities do not work through a symlink.
  "$python" -m venv --copies "$venv"
  note "created"
fi
pip() { "$venv/bin/python3" -m pip --disable-pip-version-check -q "$@"; }
pip install --upgrade pip

# ---------------------------------------------------------------- cmake
cmake_bin=""
if command -v cmake >/dev/null 2>&1; then
  have=$(cmake --version | awk 'NR==1 {print $3}')
  if version_ge "$have" "$min_cmake"; then cmake_bin=$(command -v cmake); note "cmake $have"; fi
fi
if [ -z "$cmake_bin" ]; then
  note "system cmake is missing or older than $min_cmake: installing a private one into the venv"
  pip install "cmake>=$min_cmake"
  cmake_bin=$venv/bin/cmake
fi

# ---------------------------------------------------------------- core
say "Building the real-time core"
cmake_args=(-S "$src/core" -B "$prefix/build" -DCMAKE_BUILD_TYPE=RelWithDebInfo)
if [ "$sim_only" -eq 1 ]; then
  cmake_args+=(-DRINGDOWN_WITH_SOEM=OFF); note "simulator only (no SOEM)"
else
  cmake_args+=(-DRINGDOWN_WITH_SOEM=ON); note "with SOEM (downloaded from GitHub on the first build)"
fi
log=$prefix/build.log
if ! { "$cmake_bin" "${cmake_args[@]}" && "$cmake_bin" --build "$prefix/build" -j "$(nproc 2>/dev/null || echo 2)"; } >"$log" 2>&1; then
  tail -n 30 "$log" >&2
  die "the core did not build. Full log: $log
  No internet? Try: $0 --sim-only"
fi
note "built"
if ! (cd "$prefix/build" && "$(dirname "$cmake_bin")/ctest" --output-on-failure) >>"$log" 2>&1; then
  tail -n 30 "$log" >&2
  die "the core's self-test failed. Full log: $log"
fi
note "self-test passed (simulated drives)"

# ---------------------------------------------------------------- package
say "Installing the app"
extra=""; [ "$window" -eq 1 ] && extra="[window]"
had_build=0; [ -e "$src/build" ] && had_build=1
pip install "$src$extra"
[ "$had_build" -eq 1 ] || rm -rf "$src/build"      # setuptools scratch, keep the checkout clean
rm -rf "$src/ringdown.egg-info"
"$venv/bin/python3" - <<'PY'
from ringdown.bus import rt
bus = rt.RtBus()
print("  core %s, EtherCAT transport: %s" % (bus.version(), "yes" if bus.has_ethercat() else "no (simulator only)"))
PY

mkdir -p "$bindir"
ln -sfn "$venv/bin/ringdown" "$bindir/ringdown"
note "command: $bindir/ringdown"

mkdir -p "$appdir" "$icondir"
install -m 644 "$here/ringdown.svg" "$icondir/ringdown.svg"
# Without pywebview the UI opens in the browser and the server needs a visible
# home, so the menu entry runs in a terminal (Ctrl+C or close it to quit).
terminal=true; [ "$window" -eq 1 ] && terminal=false
cat > "$appdir/ringdown.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Ringdown
GenericName=Servo tuning
Comment=EtherCAT servo tuning for CiA402 drives
Exec=$venv/bin/ringdown
Icon=ringdown
Terminal=$terminal
Categories=Development;Engineering;Electronics;
Keywords=servo;ethercat;cia402;tuning;cnc;
DESKTOP
if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database "$appdir" >/dev/null 2>&1 || true; fi
note "menu entry: Ringdown"

# ---------------------------------------------------------------- done
say "Installed"
note "Try it now, nothing moves:      ringdown serve --sim"
note "Real drives:                    ringdown"
case ":$PATH:" in
  *":$bindir:"*) ;;
  *) note "($bindir is not on your PATH yet: open a new terminal, or run $bindir/ringdown)" ;;
esac
[ "$sim_only" -eq 1 ] && note "This is a simulator-only build. Re-run without --sim-only for real drives."
[ "$sim_only" -eq 1 ] || print_steps
