(A comment for the open issue 111, "Corners are cut by 2.7 mm if LinuxCNC starts while the VFD has a fault". Post from the next line on.)

Tested again with the jerk build, and with a fix that works in simulation.

**`launch-jerk.sh` has it too.** 6 of 6 starts with a fault lost the tolerance, three on each build; no normal start did. A square corner at F3000 is cut inside by 4.27 mm, at F10000 by 7.96 mm. A helix pocket from the real programs had its recess wall 3.26 mm off.

**Where.** `custom.hal:115` pulses `halui.estop.activate`. `emcTaskAbort()` in `src/emc/task/emctask.cc` empties the queue (`emcTaskFlushForSynch()`) with the startup G64 still in it. What is left is `tp->tolerance = 0.0` from `src/emc/tpnext/tpnext.c:202`, which the planner reads as "no limit".

**Fix, tested in simulation:** `on_abort.ngc` runs at every stop and E-stop reset, so it can set the tolerance again. The corner then passes at 0.0098 mm instead of 4.2677.

```diff
--- a/ethercat_mill.ini
+++ b/ethercat_mill.ini
@@ -71,6 +71,8 @@
 # Interp default is still G49 when no G43 has been issued yet.
 # Mid-M600 dialog abort still G49s in abort_tool_change.ngc.
 # Revert: put G49 after G40. See docs/TOOL_CHANGE.md "Keep G43 on Stop".
+# Same number as in the G64 of RS274NGC_STARTUP_CODE. on_abort.ngc sets it again after every stop.
+CORNER_TOLERANCE = 0.001
 RS274NGC_STARTUP_CODE = F10 S300 G21 G17 G40 G54 G64 P0.001 G80 G90 G91.1 G94 G97 G98
 FEATURES = 30
 OWORD_NARGS = 1
--- a/launch-jerk.sh
+++ b/launch-jerk.sh
@@ -47,6 +47,7 @@
   -e "s/^([[:space:]]*PLANNER_TYPE[[:space:]]*=[[:space:]]*).*/\\11/" \
   -e "s/^([[:space:]]*(MAX|DEFAULT)(_LINEAR)?_JERK[[:space:]]*=[[:space:]]*).*/\\1$JERK.0/" \
   -e "/^RS274NGC_STARTUP_CODE/s/G64 P[0-9.]+( Q[0-9.]+)?/G64 P$TOL Q0/" \
+  -e "s/^(CORNER_TOLERANCE[[:space:]]*=[[:space:]]*).*/\\1$TOL/" \
   "$HERE/ethercat_mill.ini" > "$INI"
 grep -qE '^PLANNER_TYPE = 1$' "$INI" \
   && [[ "$(grep -cE "JERK[[:space:]]*=[[:space:]]*$JERK\.0$" "$INI")" == "$(grep -cE '^[^#]*JERK[[:space:]]*=' "$HERE/ethercat_mill.ini")" ]] \
--- a/probe_basic/subroutines/on_abort.ngc
+++ b/probe_basic/subroutines/on_abort.ngc
@@ -12,6 +12,12 @@
 G90 (Absolute Positioning)
 G94 (FIX 2026-12-31: leftover G93 makes later probe macros ignore their F)
 G40 (Cancel Cutter Radius Compensation)
+; Corner tolerance back to the launcher's value. This runs at every E-stop reset and STOP, so it also repairs
+; a startup G64 that got lost (an E-stop that arrives while LinuxCNC starts empties the queue it waits in).
+; Keep it after G40: LinuxCNC refuses G64 while cutter compensation is on.
+o<tol> if [EXISTS[#<_ini[rs274ngc]corner_tolerance>]]
+  G64 P#<_ini[rs274ngc]corner_tolerance> Q0
+o<tol> endif
 ; Do not G49 — that cancelled tool length and made G54 Z look like it moved.
 ; Restore G43 when a measured tool is still loaded. Mid-M600 dialog abort
 ; still issues G49 in abort_tool_change.ngc. Revert: replace the next line
```

Also let the post write `G64 P0.01 Q0` into every program. A plain `G64` with no P is not a fix: it means no limit.

**Not known:** whether the real drive still shows a fault code across a LinuxCNC start.
