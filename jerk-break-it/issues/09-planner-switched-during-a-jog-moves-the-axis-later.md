# Switching the planner off and on around a jog makes the axis move by itself

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. This one is in `patches/tpnext-scurve-jog.patch`, not in the planner from upstream.

**Setup.** `halcmd setp ini.traj_planner_type 0` while a jog speeds up, stop the jog, then set it back to 1 with the axis at rest.

**Expected.** Nothing moves.

**Actual.** The axis moves 0.22 mm by itself (from a 300 mm/s jog).

**Where.** `src/emc/motion/simple_tp.c`, `simple_tp_update_normal()`: the acceleration left by the jerk-limited planner is never cleared.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 9
```

Wanted: 0. Seen: 0.2186. The test:

```python
@fault('9', 'planner type 1 to 0 in a jog, back to 1 at rest: the axis then moves by itself', 'mm', .001, ('jerk', ))
def f9(b):
    if b == 'today': return 0.
    m = start(LIB[b], 1, at=[10, 0, 0]); jog(m, 0, 300.); m.cycle(30); m.L.b_type(0); m.cycle(50); stop(m, 0); m.cycle(1000); i = len(m.rec()); m.L.b_type(1); m.cycle(1000); x = m.rec()[i - 1:, 4]; return float(np.abs(x - x[0]).max())
```

**Possible fix.** Tested: clear `curr_acc` and `curr_jerk` there. In `patches/2-jog-and-mode-change.patch`, which also ends a jog that could hover within 1 nm of its target for ever at a few jerk settings (seen only in a test of that one file, at 15,000, 25,000 and 40,000 mm/s³).
