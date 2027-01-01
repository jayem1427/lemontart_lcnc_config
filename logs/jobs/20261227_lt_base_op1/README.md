# LT base OP1 (bottom side up), 2026-12-27

`LT base OP1 bottom side up (G55 Inception).ngc` (DJR Batch Post 1.4.0), G55 =
Inception vise. Ran 21:55 to 22:28, about 33 minutes including 4 tool changes.

| Op | Tool | S |
|---|---|---|
| B1-1 Face underside | T3 1/4" 3FL flat | 24000 |
| B1-2 Outside rough | T3 | 24000 |
| B1-3 Outside finish | T3 | 24000 |
| B1-4 Starter holes D3.1 | T2 3.1 drill | 9702 |
| B1-5 M6 counterbores D11 x 6.5 | T3 | 12231 |
| B1-6 M8 clearance D9 meets cbore | T3 | 12231 |
| B1-7 Probe hole D9 thru | T3 | 12231 |
| B1-8 Underside edge chamfer 0.5 | T9 6 mm spot drill | 18000 |

## Notes from Jon

- **The facing pass could be a lot faster** (worked out below).
- **The counterbores weren't chamfered**, though they could have been: T9 was
  already in the spindle for B1-8. Add a chamfer on the counterbore edges to B1-8
  next time.
- **G54 warning at the end.** The job starts in G55, but at the end LinuxCNC is
  in G54 and the WCS guard showed "PROGRAM SWITCHES TO G55". Cause: M2/M30
  always reset LinuxCNC to G54. Fixed the same night: the guard ignores that G54
  after the program has run (commit e69c8aa).
- **MQL keeps spraying through tool changes.** Jon likes that: it shows whether
  the nozzle still points at the new tool. It's now a switch, `#5599` / MQL tab
  STOP IN TOOL CHANGE, off by default (commit e69c8aa).

## Facing pass (B1-1): about 2/3 of it is air

From the G-code: 41 passes, all cutting in one direction, stepover 2.485 mm
(39 % of the 6.35 mm cutter), one depth at Z15.025, 151 mm long. Each pass:

| Move | Length | Feed | Time |
|---|---|---|---|
| Plunge Z21.28 to Z15.66 (above the stock) | 5.6 mm | F203.2 | 1.66 s |
| Lead arc, cut, lead arc | 152.6 mm | F3733 | 2.45 s |
| Up to Z21.28 | 5.6 mm | F3733 | 0.09 s |
| Back across to the start, at **feed**, not rapid | 151 mm | F3733 | 2.43 s |

That's about 6.6 s per pass and **4.5 minutes** in all, of which only 1.7
minutes is cutting. The slow plunge alone is 68 s.

Ideas for Fusion. **None of these come from the optimizer.**
- Passes **both ways** (zigzag): no return trip, which saves about 100 s.
- **Lower the retract height** and raise the plunge feed: the whole plunge is in
  air. That saves about 60 s.
- A **wider stepover** (about 70 %, 4.4 mm) would take 23 passes instead of 41.
  Check the finish it leaves.

All three together: about 1 minute instead of 4.5.

## Tool lengths (probe log)

`probe_log.csv` is the new probe logger's first file (`scripts/probe_log.py`,
started by hand for this job). All 8 touches are M600 on the toolsetter at
G53 X275.231 Y240.451, a fast touch then a slow one. The `macro` column there is
from before the logger told setter touches apart from probe touches: ignore it.

| Time | Tool (by op order) | Fast touch Z | Slow touch Z | Fast − slow |
|---|---|---|---|---|
| 21:48 | T3 | −79.6871 | **−79.6746** | 12.5 µm |
| 22:06 | T2 | −84.3075 | −84.2894 | 18.1 µm |
| 22:08 | T3 again | −79.6868 | **−79.6722** | 14.6 µm |
| 22:28 | T9 | −84.7583 | −84.7377 | 20.6 µm |

- **T3 measured twice, 20 minutes apart: 2.4 µm apart** (slow touch).
- The setter stays put to 0.2 µm in X and Y across all touches.
- The fast touch overshoots the slow one by 12 to 21 µm. That's expected; only
  the slow touch is used.
- At 22:28 LinuxCNC went from G55 to G54: that's the M30 reset noted above.

## Probing before the job

Earlier that evening: rectangle-boss probes on G55 at different probe-screen
feeds (fast 200 / traverse 800: 2 of 4 attempts missed; fast 400 / traverse
1500 and 3000: one run each), then a Z touch-off on the Inception jaw top.
**The individual results weren't recorded** (Probe Basic keeps no history),
which is why the probe logger was written. The Z touch-off read G55 Z −108.3007
against −108.2843 on 12-24: 16.5 µm lower, cause not checked.

## For OP2 (CAM)

Measured by Jon after OP1: **the top of the hat is 15.2 mm above the top of
the Inception vise jaw**, i.e. G55 Z+15.2 with Z0 on the jaw top as in OP1.
Set the OP2 stock top / model top from this.
