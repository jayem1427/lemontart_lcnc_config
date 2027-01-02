#!/usr/bin/env bash
# bash run.sh [faults|quick|long|own|full|mutate]   (default: faults quick own)
# Builds the jerk build, today's build and the jerk build with patches/1 to 4, then runs the tests. Everything is simulation:
# no LinuxCNC that is installed here is touched, nothing leaves this computer. Needs LinuxCNC's Debian build packages, git and
# python3 with numpy. First run about 10 minutes (three builds), later runs about 3.
#   WORK=dir   where the sources and builds go (default ~/jerk-break-it-work)      PYTHON=...   python for LinuxCNC's configure
#   faults  every fault of FINDINGS.md that the motion modules alone can show, on the three builds
#   quick   about 2 minutes of random paths, stops, jogs and mode changes           long   the same with 20 times the runs
#   own     LinuxCNC's own jog, motion and planner tests, on the jerk build and on the one with the fixes (as root only)
#   full    the drive fault at start, and MDI after a jog, through the whole LinuxCNC (as root only), see full/README.md
#   mutate  one small mistake at a time in the lines the two patches changed (30 to 40 minutes)
set -euo pipefail
H=$(cd "$(dirname "$0")" && pwd); W=${WORK:-$HOME/jerk-break-it-work}; mkdir -p "$W"; W=$(cd "$W" && pwd); export WORK=$W
REPO=${REPO:-https://github.com/jayem1427/linuxcnc}; JERK=7afa5fa5c; OLD=491ecb4e7b
[[ $# -gt 0 ]] || set -- faults quick own
say() { printf '\n=== %s\n' "$*"; }
if [[ ! -d $W/src.git ]]; then say "source"; git clone -q --bare "$REPO" "$W/src.git"; fi
build() { # name commit [patches]
  local n=$1 c=$2; shift 2
  [[ -e $W/$n/.built ]] && return
  say "build $n ($c${*:+ with the fixes}), log $W/$n.log"; rm -rf "${W:?}/$n"; git -C "$W/src.git" worktree prune; git -C "$W/src.git" worktree add -q --detach "$W/$n" "$c"
  for p in "$@"; do patch -d "$W/$n" -p1 -s < "$p"; done
  ( cd "$W/$n/src"; ./autogen.sh; ./configure --with-realtime=uspace --disable-build-documentation ${PYTHON:+PYTHON=$PYTHON} ${CCACHE:+CC="ccache gcc" CXX="ccache g++"}; make -j"$(nproc)" ) > "$W/$n.log" 2>&1 || { tail -20 "$W/$n.log"; exit 1; }
  touch "$W/$n/.built"
}
build jerk $JERK; build old $OLD; build fixed $JERK "$H"/patches/[1-4]-*.patch
B=$W/bench; mkdir -p "$B"; cp -r "$H"/bench/. "$B/"
for b in jerk old fixed; do [[ $B/libbench_$b.so -nt $B/bench.cc ]] || bash "$B/build.sh" "$W/$b" "$B/libbench_$b.so"; export RTLIB_${b^^}="$W/$b/rtlib"; done
mkdir -p "$W/bin"; ln -sfn "$(command -v "${PYTHON:-python3}")" "$W/bin/python3"
cd "$B"; rc=0
par() { # runs its arguments (one command each) side by side, prints what they say in order
  local i=0 t; t=$(mktemp -d); for c in "$@"; do bash -c "$c" > "$t/$i" 2>&1 & i=$((i + 1)); done; wait; for ((k = 0; k < i; k++)); do cut -c1-400 "$t/$k"; done; rm -rf "$t"; }
rnd() { # n: how many times the runs of quick
  local n=$1
  par "python3 fuzz.py jerk --vary --n $((60*n)) --seed 40000 --procs 1 --show 5" "python3 fuzz.py jerk --vary --chain 30 --n $((60*n)) --seed 41000 --procs 1 --show 5" \
      "python3 fuzz.py fixed --chain 30 --kind short --tol 0.01 --feed 60 --n $((1500*n)) --seed 20000 --procs 1 --show 5" "python3 stopfuzz.py fixed 1 $((150*n)) 1 | head -5"
  par "python3 jogfuzz.py jerk 1 teleop $((200*n)) 1 3" "python3 jogfuzz.py fixed 1 teleop $((200*n)) 1 3" "python3 modefuzz.py jerk 1 $((60*n)) 1 0 3" "python3 modefuzz.py fixed 1 $((60*n)) 1 0 3"; }
for what in "$@"; do case $what in
  faults) say "faults"; python3 faults.py || rc=1;;
  quick) say "random paths, stops, jogs, mode changes"; rnd 1;;
  long) say "random paths, stops, jogs, mode changes, long"; rnd 20;;
  own) say "LinuxCNC's own tests"; if [[ $(id -u) != 0 ]]; then echo "skipped: needs root for a private view of the files"; else
    for b in jerk fixed; do echo "$b:"
      par "bash nsrun.sh $W/$b tests/jog-speed-change tests/tp | grep Runtest:" "bash nsrun.sh $W/$b tests/motion | grep Runtest:"; done
    say "four faults on LinuxCNC's own simulated machine (wanted: jerk shows each, fixed shows none)"
    for b in jerk fixed; do par "echo $b, jog-then-mdi: \$(bash nsrun.sh $W/$b -- bash $H/lcnc-tests/run1.sh $W/$b jog-then-mdi 2>&1 | tail -1)" "echo $b, double-step: \$(bash nsrun.sh $W/$b -- bash $H/lcnc-tests/run1.sh $W/$b double-step 2>&1 | tail -1)" \
      "echo $b, joint-jog-in-mdi: \$(bash nsrun.sh $W/$b -- bash $H/lcnc-tests/run1.sh $W/$b joint-jog-in-mdi 2>&1 | tail -1)" "echo $b, jog-after-disable: \$(bash nsrun.sh $W/$b -- bash $H/lcnc-tests/run1.sh $W/$b jog-after-disable 2>&1 | tail -1)"; done; fi;;
  full) say "the whole LinuxCNC"; bash "$H/full/run.sh" || rc=1;;
  mutate) say "small mistakes, one at a time"; python3 mut.py mot; python3 mut.py plan;;
  *) echo "unknown: $what"; exit 2;; esac; done
exit $rc
