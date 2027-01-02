#!/bin/bash
# mk_san.sh <tree> <outdir>: motmod.so and tpnextmod.so with the address and undefined-behaviour checkers built in
T=$1; O=$2; S=$T/src; mkdir -p $O/obj; for m in trivkins homemod; do ln -sf $T/rtlib/$m.so $O/; done
F="-O1 -g -fwrapv -fPIC -DRTAPI -DUSPACE -D_GNU_SOURCE -Drealtime -D__MODULE__ -I$S/include -I$T/include -I$S -I$S/emc -w -fno-fast-math -fsanitize=address,undefined -fno-omit-frame-pointer"
files=$(sed -n 's/^motmod-objs += \(.*\)\.o.*/\1/p; s/^motmod-objs := \(.*\)\.o.*/\1/p' $S/Makefile)
for f in $files; do [ -e $S/$f.c ] && echo $f; done | xargs -P4 -I{} sh -c "gcc -c $F \$1 $S/{}.c -o $O/obj/\$(echo {} | tr / _).o" _
gcc -shared -Wl,-Bsymbolic -fsanitize=address,undefined $O/obj/*.o -o $O/motmod.so -lm
bash $(dirname $0)/mk_tpn.sh $T $S/emc/tpnext $O -DUSPACE -fsanitize=address,undefined -fno-omit-frame-pointer -O1
