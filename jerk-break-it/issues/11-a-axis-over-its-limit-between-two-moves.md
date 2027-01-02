# A axis: 3 to 6 times its acceleration limit between two moves

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. From the upstream planner. The A axis is unplugged now, so nothing can happen today.

**Setup.** A move of A alone, followed by a move of A with hardly any X, Y or Z in it, `G64 P`.

**Expected.** At most 1200 deg/s².

**Actual.** Up to 7071 deg/s² for 150 ms and 1 % over the speed limit, in 4 of about 430 random paths with A. X, Y and Z stay within theirs.

**Where.** `src/emc/tpnext/tpn_run.c:857`, `followsAct()`: the second move is measured in mm along the path and may only take 0.9 mm/s² there, but it is entered while still speeding up, because a braking curve "carries" it. With that shortcut switched off the fault is gone.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 11
```

Wanted: at most 1. Seen: 3.412. The test:

```python
@fault('11', 'A axis (off on the mill now), A only move followed by a move with hardly any X Y Z: A acceleration over its limit, times', 'x', 1.1, ('jerk', 'fixed'))
def f11(b):
    import fuzz
    o = fuzz.parser().parse_args(f'{LIB[b]} --vary --type {TYPE[b]} --seed 1257 --kind amix'.split()); keep = []
    lim = fuzz.limits; fuzz.limits = lambda r, *a, **k: (keep.append(r), lim(r, *a, **k))[1]; fuzz.one((o, 1257, 'amix')); return float(np.abs(derivs(keep[0][:, 4:8])[1][:, 3]).max()) / 1200
```

**Possible fix.** None tested as good enough to ship. Switching the shortcut off cures it but costs time on short lines. Look at this again before the 4th axis goes back on.
