#!/usr/bin/env bash
# build_layer.sh jerk|old : compile the stand-ins and cmdsmooth into ~/work/C/layer_<tree>, which sim.sh
# lays over the untouched tree (overlayfs in a private mount namespace).
set -eu
T=$1; C=@W@/full; L=$C/layer_$T; CFG=${CFG:-@W@/config}
rm -rf $L; mkdir -p $L/rtlib $L/bin
export PATH=@W@/bin:$PATH
set +u; source @W@/$T/scripts/rip-environment >/dev/null; set -u
export PATH=@W@/bin:$PATH
B=$(mktemp -d); cd $B
cp $C/stubs/*.c .; python3 $C/stubs/gen_homecomp.py @W@/$T > cia402_homecomp.comp
sed "s#@@T@@#@W@/$T#g" $C/stubs/simrec.c.in > simrec.c; cp $CFG/components/cmdsmooth.comp .
export EXTRA_CFLAGS="-I@W@/$T/src -I@W@/$T/src/emc -I@W@/$T/src/emc/nml_intf -I@W@/$T/src/emc/motion"; for f in lcec.c cia402.c simrec.c cia402_homecomp.comp cmdsmooth.comp; do halcompile --compile $f >$f.log 2>&1 || { tail -30 $f.log; exit 1; }; done
cp *.so $L/rtlib/; cp $C/stubs/bin/* $L/bin/
echo sim > $L/MILL_READY; echo sim > $L/SHORT_LINES
ls $L/rtlib
