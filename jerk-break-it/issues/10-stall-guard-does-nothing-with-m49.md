# The stall guard cannot stop the axes while M49 or M51 P0 is active

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. Today's build does the same. LinuxCNC master already has a fix (`1c12c937a`).

**Setup.** A program with `M49` or `M51 P0` (spindle override off). The stall guard trips.

**Expected.** `motion.feed-inhibit` stops the axes.

**Actual.** They go on at full feed. None of your programs or macros in the repo uses M49 or M51.

**Where.** `src/emc/motion/control.c:513`: `enables & feed_inhibit` tests the spindle override bit by accident.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 10
```

Wanted: 0. Seen: 14.95 mm in 300 ms. The test:

```python
@fault('10', 'stall guard (motion.feed-inhibit) while M49 or M51 P0 is on: still moves on in the next 300 ms', 'mm', .1, ('jerk', 'today'))
def f10(b):
    m = mill(b); m.g64(.01); m.L.b_ssen(0); m.line([100, 0, 0], 50.); m.cycle(500); m.pin('motion.feed-inhibit', 1); m.cycle(300); n = len(m.rec()); m.cycle(300); return float(np.ptp(m.rec()[n:, 4]))
```

**Possible fix.** Tested: `patches/4-feed-inhibit.patch`. Threading and tapping still run on, as before.
