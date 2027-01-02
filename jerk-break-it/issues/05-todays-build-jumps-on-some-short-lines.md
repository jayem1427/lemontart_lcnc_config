# Today's build (launch-tpnext.sh): the position can jump by up to 1.3 mm on rare short-line sequences

Commit: today's mill build `491ecb4e7b`, planner type 0. **The jerk build does not have it.** Simulation only.

**Setup.** Short lines (0.05 to 0.6 mm) with 4 decimals, `G64 P0.001`. Nobody touches anything.

**Expected.** At most 1471 mm/s².

**Actual.** In 5 of 4,000 random paths the axis moves far faster than the feed for a few milliseconds. The worst moved 1.30 mm in 3 ms at a feed of 100 mm/s, 376,000 mm/s². 0 of 12,000 on the jerk build.

It also turns round early on an exact there and back: X0, X300, X0 at F10200 in two G1 lines gets only to X243.75.

**Where.** `src/emc/tpnext/tpn_run.c:1785` and `:427` of that commit. Fixed in the planner by `d30ebd728`.

**Test.** Needs the test folder `jerk-break-it` (it loads the built motion modules and steps them 1 ms at a time):

```bash
cd jerk-break-it && bash run.sh faults      # line 5
```

Wanted: at most 1471. Seen: `3.761e+05` under "today", 1376 under "jerk". The test:

```python
@fault('5', 'four 40-line paths nobody touches, G64 P0.001: largest acceleration', 'mm/s2', 3000., ('today',))
def f5(b):
    def one(s):
        rng = np.random.default_rng(s); th = rng.uniform(0, 6.28); p = np.zeros(3); pts = []; fd = float(rng.choice([5, 20, 50, 100, 170])); lo = float(rng.choice([.001, .01, .05]))
        for _ in range(40): th += rng.normal() * .5; L = float(np.exp(rng.uniform(np.log(lo), np.log(.6)))); p = p + L * np.array([np.cos(th), np.sin(th), 0]); pts.append(np.round(p, 4))
        m = mill(b); m.g64(.001)
        for q in pts: m.line(q, fd)
        m.run(60000); return acc(m.rec())
    return max(iso(one, s) for s in (2339, 1, 2, 3))
```

**Possible fix.** Move to the jerk build. Its planner type 0 has neither fault, if you want the fix without jerk limiting.
