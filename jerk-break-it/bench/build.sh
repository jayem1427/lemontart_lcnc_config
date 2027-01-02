#!/bin/bash
# build.sh <linuxcnc tree> <out.so> : compiles the bench against one built LinuxCNC tree
W=$1; D=""; grep -q chainAngle $W/src/emc/motion/motion.h && D=-DHAVE_CHAIN
g++ -O2 -g -std=gnu++20 -fPIC -shared -DULAPI -D_GNU_SOURCE $D -fpermissive -w -I$W/src -I$W/include -I$W/src/emc -I$W/src/emc/nml_intf -I$W/src/emc/motion "$(dirname "$0")/bench.cc" -o $2 -ldl
