#!/bin/bash
# nsrun.sh <built tree> test...      LinuxCNC's own tests in a private view of the files, so that the tree stays as built
# nsrun.sh <built tree> -- command    any command in that view
T=$(readlink -f "$1"); shift
exec unshare --ipc --mount --net --pid --fork --mount-proc bash -c '
T=$1; shift; python3 -c "
import socket,fcntl,struct
s=socket.socket(); fcntl.ioctl(s,0x8914,struct.pack(\"16sh\",b\"lo\",0x49))"
B=/$(echo "$T" | cut -d/ -f2)   # the first folder of the path, often closed to other users
mount -t tmpfs tmpfs /dev/shm; [ -z "$MOT" ] || cp "$MOT" /dev/shm/mot.so || exit 9
mkdir -p /dev/shm/rt/{u,w}; mount -t overlay overlay -o lowerdir=$B,upperdir=/dev/shm/rt/u,workdir=/dev/shm/rt/w $B; chmod 755 $B
[[ $B == /tmp ]] || { mount -t tmpfs tmpfs /tmp; chmod 1777 /tmp; }; mkdir -p /tmp/home; chown 1000 /tmp/home
export HOME=/tmp/home RTAPI_UID=1000 PATH=${WORK:-/nonexistent}/bin:$PATH
[ -z "$MOT" ] || cp /dev/shm/mot.so $T/rtlib/motmod.so
cd $T; . scripts/rip-environment >/dev/null
if [[ $1 == -- ]]; then shift; exec "$@"; fi
for t in "$@"; do scripts/runtests $T/$t; done' _ "$T" "$@"
