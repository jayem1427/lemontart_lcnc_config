#!/bin/bash
# san.sh <rtlib dir> cmd...: runs a python test with the checked modules
L=$1; shift
exec env RTLIB_JERK=$L ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 LD_PRELOAD="$(gcc -print-file-name=libasan.so) $(gcc -print-file-name=libubsan.so)" /usr/bin/env python3 "$@"
