# CHAIN=30: a short hard stop when lines reach the planner late

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. The planner without the two patches has it as well, a little harder. Without `CHAIN` it did not happen once in 8,000 paths.

**Setup.** `CHAIN=30 ./launch-jerk.sh`, lines from a thousandth to half a millimetre, and a planner queue that is nearly empty: the first 50 ms of a program, or when LinuxCNC reads lines slower than the machine eats them.

**Expected.** At most 1471 mm/s².

**Actual.** A stop from 7 to 15 mm/s within 1 to 3 ms, 2 to 5 times the acceleration limit. 5 of about 26,000 paths.

**Where.** Two causes:
1. `src/emc/tpnext/tpn_plan.c:2015`, `chainJoin()`: the new blend covers half of the line the machine is already braking on and has lower limits. The check only asks whether its start can be reached, not whether the machine can still stop at the new end.
2. `src/emc/tpnext/tpn_run.c:857`, `followsAct()`: a braking curve kept from a move already passed is trusted after later moves brought tighter limits.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 6
```

Wanted: at most 1471. Seen: 2927 in line 6, 7253 in line 6b. The test:

```python
def short(b, seed, every):
    import fuzz
    o = fuzz.parser().parse_args(f'{LIB[b]} --chain {30 if b != "today" else 0} --type {TYPE[b]} --seed {seed} --kind short --tol 0.01 --feed 60 {every}'.split()); keep = []
    lim = fuzz.limits; fuzz.limits = lambda r, *a, **k: (keep.append(r), lim(r, *a, **k))[1]; fuzz.one((o, seed, 'short')); return acc(keep[0])
@fault('6', 'CHAIN=30, lines arriving 20 ms apart: a 0.002 mm line arrives while it brakes, largest acceleration', 'mm/s2', 1600., ('jerk',))
def f6(b): return short(b, 9052, '')
@fault('6b', 'CHAIN=30, lines arriving 3 ms apart at the start of a program: largest acceleration', 'mm/s2', 1600., ('jerk',))
def f6b(b): return short(b, 81616, '--every 3')
```

**Possible fix.** Tested: `patches/3-chain-stop.patch`, about 17,000 paths without a hard stop, and the time gained by `CHAIN=30` stays the same. Until then leave `CHAIN` off.
