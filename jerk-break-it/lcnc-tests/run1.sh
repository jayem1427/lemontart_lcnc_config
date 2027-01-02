#!/bin/bash
# run1.sh <built LinuxCNC tree> <test>: runs one of these tests in LinuxCNC's own simulation machine (that of tests/jog-speed-change)
T=$(readlink -f "$1"); N=$2; H=$(cd "$(dirname "$0")" && pwd); D=$(mktemp -d); cp "$T"/tests/jog-speed-change/{sim.hal,test.ini,tool.tbl} "$D"; cp "$H/$N/test-ui.py" "$D"; chmod +x "$D/test-ui.py"; cd "$D"
# TYPE=0: without jerk limiting
if [[ ${TYPE:-1} == 1 ]]; then
  sed -i -e 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 1\nMAX_LINEAR_JERK = 100000/' -e 's/^MAX_ACCELERATION = .*$/&\nMAX_JERK = 100000/' test.ini
else sed -i 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 0/' test.ini; fi
. "$T/scripts/rip-environment" > /dev/null; timeout 60 linuxcnc -r test.ini > log 2>&1; rc=$?
[[ -z $SHOWLOG ]] || { cat log; exit; }
grep -E "largest|3 s after|realtime process|tries|Traceback|Error" log || tail -${LINES_OF_LOG:-5} log; exit $rc
