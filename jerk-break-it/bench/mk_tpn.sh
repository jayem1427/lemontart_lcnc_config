#!/bin/bash
# mk_tpn.sh <tree> <src tpnext dir> <outdir> [extra gcc flags]: builds only tpnextmod.so from another copy of the planner source
T=$1; S=$2; O=$3; shift 3; mkdir -p $O; for m in trivkins homemod motmod; do [ -e $O/$m.so ] || ln -s $T/rtlib/$m.so $O/$m.so; done
W=$(mktemp -d); mkdir -p $W/emc; ln -s $T/src/emc/* $W/emc/ 2>/dev/null; rm $W/emc/tpnext; cp -r $S $W/emc/tpnext
gcc -O2 -g -std=gnu11 -fPIC -shared -fno-strict-aliasing -msse2 -DRTAPI -D__MODULE__ -D_GNU_SOURCE -w "$@" -I$T/include -I$T/src -I$T/src/emc -I$T/src/emc/nml_intf -I$T/src/emc/motion -I$T/src/emc/tp $W/emc/tpnext/*.c $T/src/libposemath/_posemath.c $T/src/libposemath/emcpose.c -o $O/tpnextmod.so -lm; r=$?; rm -rf $W; exit $r
