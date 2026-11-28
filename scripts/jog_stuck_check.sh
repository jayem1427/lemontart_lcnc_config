#!/bin/bash
# Run this when the machine won't jog after a job, BEFORE homing or pressing
# anything. It shows which jog flag is stuck and what mode LinuxCNC is in.
# On the tpnext build, first:  source ~/src/linuxcnc-tpnext/scripts/rip-environment
echo "== mode (expect is-manual FALSE when stuck)"
halcmd show pin halui.mode | grep -E "is-(auto|manual|mdi|joint|teleop)"
echo "== program"
halcmd show pin halui.program | grep -E "is-(idle|running|paused)"
echo "== jog flags (any TRUE here outside Manual is the bug)"
halcmd show pin motion.jog-is-active | tail -n +3
halcmd show pin | grep -E "(joint\.[0-9]|axis\.[xyza])\.(wheel|kb)-jog-active"
echo "== unstick logic (absent = fix not loaded)"
halcmd show pin jog-unstick 2>/dev/null | tail -n +3
halcmd show pin motion.jog-stop | tail -n +3
echo "== motion"
halcmd show pin motion.in-position | tail -n +3
halcmd show pin motion.coord-mode motion.teleop-mode 2>/dev/null | grep -E "coord|teleop"
