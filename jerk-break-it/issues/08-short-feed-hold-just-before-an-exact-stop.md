# A short feed hold just before an exact stop gives a jerk spike

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill.

**Setup.** Feed hold, pause or override 0 in the last 50 ms before a stop, released again after a few milliseconds.

**Expected.** At most 100,000 mm/s³.

**Actual.** Up to 18 times that and 1.18 times the acceleration limit, and it stops dead from up to 2.4 mm/s. A small tick, no lost position.

**Where.** `src/emc/tpnext/tpn_run.c:2107`, `finishStop()`: the planned last steps of a stop are played on after a hold that changed the speed in between.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 8
```

Wanted: at most 1. Seen: 8.5 here, 18 in the long scan. The test:

```python
@fault('8', 'feed hold of 1 to 40 ms just before an exact stop: largest jerk over 100000, times (today has no jerk limit)', 'x', 1.1, ('jerk', 'today'))
def f8(b):
    def go(k, d):
        m = mill(b); m.g64(.01); m.line([30, 0, 0], 50.); m.line([30, 20, 0], 50.); m.cycle(k); m.hold(1); m.cycle(d); m.hold(0); m.run(); return float(np.abs(derivs(m.rec()[max(0, k - 2):, 4:7])[2]).max()) / 1e5
    def n():
        m = mill(b); m.g64(.01); m.line([30, 0, 0], 50.); m.line([30, 20, 0], 50.); m.run(); return len(m.rec())
    N = iso(n); return max(iso(go, k, d) for k in range(N - 75, N - 8, 3) for d in (1, 4, 12, 40))
```

**Possible fix.** Tested: throw the planned steps away when a hold begins. In `patches/1-stop-and-step.patch`.
