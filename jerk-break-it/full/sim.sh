#!/usr/bin/env bash
# sim.sh NAME TREE(jerk|old) SCRIPT.py [args]   environment is passed on to the launcher (CHAIN=.. SMOOTH_HZ=.. TOL=..)
# Runs the mill's real launcher and config in a private namespace (own /tmp, IPC, PIDs, network, mounts),
# with the hardware replaced by the stand-ins of layer_<tree>. Results land in runs/NAME.
# CFGSRC=dir    other config source (default: the repo clone)      PREP=script  run in the config copy before the launch
# LAUNCH=name   launcher, default launch-jerk.sh for jerk, launch-tpnext.sh for old
set -eu
C=@W@/full; N=$1; T=$2; S=$(readlink -f "$3"); shift 3
R=$C/runs/$N; rm -rf "$R"; mkdir -p "$R"
SRC=${CFGSRC:-@W@/config}
tar -C "$SRC" --exclude=.git --exclude=./logs --exclude=./release --exclude=./docs --exclude=./tools -cf - . | (mkdir "$R/cfg"; tar -C "$R/cfg" -xf -)
mkdir -p "$R/cfg/logs"
if [[ $T != old ]]; then L=${LAUNCH:-launch-jerk.sh}; else L=${LAUNCH:-launch-tpnext.sh}; fi
[[ -z "${PREP:-}" ]] || (cd "$R/cfg"; bash -c "$PREP")
unset DISPLAY
# recorder (stubs/simrec.c.in), loaded last; it only reads
cat > "$R/cfg/simrec.tcl" <<H
loadrt simrec file=$R/rec.bin cmds=$R/cmds.bin rows=${REC_ROWS:-1200000} maxcmds=${REC_CMDS:-200000}
if {![catch {::tp::passnumber} pass] && \$pass == 0} { return }
foreach line [split [hal show thread servo-thread] \n] {
    if {[regexp {^\s*(\d+)\s+motion-command-handler\s*$} \$line -> n]} { set h \$n }
}
addf simrec.pre servo-thread \$h
addf simrec.post servo-thread [expr {\$h + 2}]
addf simrec.write servo-thread
H
sed -i 's/^HALFILE = coolant\.hal$/&\nHALFILE = simrec.tcl/' "$R/cfg/ethercat_mill.ini"
export SIM_SCRIPT=$S SIM_ARGS="$*" SIM_RUN=$R SIM_TREE=$T
unshare --ipc --mount --net --pid --fork --mount-proc bash -c '
  set -eu
  T=$1; L=$2; C=@W@/full; TOP=/$(echo "$C" | cut -d/ -f2)
  # /root is mode 700 and rtapi_app must not run as uid 0: show uid 1000 a private view of it
  mkdir /run/simC 2>/dev/null || true; mount --bind $C /run/simC
  mkdir $SIM_RUN/tmp; mount --bind $SIM_RUN/tmp /tmp; mount -t tmpfs tmpfs /dev/shm; mkdir -p /dev/shm/ov/{u,w} /tmp/home
  mkdir -p /dev/shm/rt/{u,w}; mount -t overlay overlay -o lowerdir=$TOP,upperdir=/dev/shm/rt/u,workdir=/dev/shm/rt/w $TOP
  chmod 755 $TOP; mount --bind /run/simC $C
  mount -t overlay overlay -o lowerdir=$C/layer_$T:@W@/$T,upperdir=/dev/shm/ov/u,workdir=/dev/shm/ov/w @W@/$T
  @W@/bin/python3 - <<P
import socket,fcntl,struct
s=socket.socket(); fcntl.ioctl(s,0x8914,struct.pack("16sh","lo".encode(),0x49))
P
  export HOME=/tmp/home PATH=$C/hostbin:@W@/bin:$PATH
  export LINUXCNC_JERK_RIP=@W@/$T LINUXCNC_TPNEXT_RIP=@W@/$T LINUXCNC_TPNEXT_DEPS=/nonexistent
  export RTAPI_UID=0; unset DISPLAY
  cd $SIM_RUN/cfg
  A=+sys_nice,+ipc_lock,+dac_override,+dac_read_search,+fowner; exec setpriv --reuid 1000 --regid 1000 --clear-groups --inh-caps $A --ambient-caps $A @W@/bin/python3 $C/ptyrun.py timeout -k 10 ${SIM_TIMEOUT:-600} ./$L </dev/null
' _ "$T" "$L" >"$R/launch.log" 2>&1 || echo "launcher exit $?" >>"$R/launch.log"
cat "$R/out.txt" 2>/dev/null || { echo "NO RESULT"; tail -40 "$R/launch.log"; }
