# Is helical following error worth fixing? (2026-12-24)

**Short answer, from the motor encoders: not yet.** On every circular move
logged since 11-25 (1266 arc windows over 8 jobs: helix ramps, bores,
counterbores, thread milling), the actual X/Y path sits on the commanded circle
to within a few microns on average. Typical effect on a hole:

- **Diameter: about +4 to +14 µm** (the actual circle runs slightly *big*,
  median radial error +2 to +7 µm).
- **Ellipse (2-theta component): under about 6 µm** on the recent runs, up to 24 µm on
  the November Reducer job (older Y gains).
- **Within-window spread** (max − min radial error over 0.3 s, 95th percentile):
  15–35 µm on the recent runs. This includes logging and quantisation noise and
  single-sample spikes, so it's an upper bound on roundness.

The part errors that started this (OP1 counterbores 10 × 8.4 mm, OP2 part
Y 60.90 vs X 60.09) were 50–100× bigger. Those came from **mechanical play in Y**
(the ball-nut housing bolts, found and fixed 2026-12-23). The encoders can't see
that. Servo tracking only matters once you need holes better than about ±0.01–0.02 mm.

## Method

`scripts/helix_tracking.py` (re-run: `python3 scripts/helix_tracking.py --all --csv out.csv`).
It finds circles from the log itself, no G-code needed:

1. Take 0.3 s windows (30 samples at 100 Hz) where the tool moves (≥ 30 mm/min)
   with the spindle on.
2. **Commanded** X/Y = motor position feedback + the drive's own following error
   (`x_pos + x_ferr_drive`). Fit a circle to it and keep the window if the fit
   residual is under 3 µm, the radius is 0.3–60 mm, and at least 90° is swept.
3. Compare the **actual** (encoder) points against that circle: mean radial
   error (`dr_mean`, + = bigger), spread (`dr_pp`), and the 2-theta component
   (`ell`, an ellipse from one axis lagging the other) with its angle (`ell_deg`).
4. Centripetal acceleration `acc` = v²/R relates the error to feed and radius.

Every window is in `arc_windows.csv` (one row each: log, time, centre G53,
radius, feed, acc, sweep, dr_mean, dr_pp, ell, ell_deg, peak drive ferr X/Y).

## Results per job

| Log | Arcs | Median R mm | Median dr µm | dr_pp p95 µm | ell p95 µm | Peak Y drive ferr µm |
|---|---|---|---|---|---|---|
| 20261125_030312 Reducer H67 | 126 | 0.79 | +10.5 | 51.2 | 23.8 | 57 |
| 20261221_232121 OP1-2 from line 2000 (endmill died) | 14 | 13.17 | +3.1 | 55.7 | 12.8 | 49 |
| 20261222_201750 OP1-4 helix 2 | 49 | 3.08 | +4.2 | 27.9 | 6.1 | 33 |
| 20261222_202125 OP1-4 helix 2 → counterbores | 103 | 3.01 | +4.8 | 34.4 | 11.2 | 46 |
| 20261222_203252 OP1-9 from hole 3 | 33 | 1.82 | +6.5 | 31.0 | 10.0 | 33 |
| 20261222_234634 run_me | 354 | 1.62 | +3.4 | 21.8 | 6.4 | 23 |
| 20261224_173620 jam to the rescue (OP2 T10) | 115 | 1.00 | +2.0 | 15.3 | 4.4 | 15 |
| 20261224_174619 jam to the rescue, T17 threads | 472 | 0.70 | +2.1 | 14.5 | 4.3 | 17 |

## By centripetal acceleration

| v²/R (mm/s²) | Windows | dr median µm | dr p95 µm | dr_pp p95 µm | ell p95 µm |
|---|---|---|---|---|---|
| 0–50 | 587 | +2.1 | +2.5 | 14.6 | 4.3 |
| 50–200 | 126 | +10.5 | +15.5 | 51.2 | 23.8 |
| 200–500 | 457 | +3.5 | +4.7 | 25.2 | 6.4 |
| 500–1500 | 95 | +6.5 | +7.8 | 37.2 | 11.7 |
| ≥ 1500 | 1 | +21.7 | | | |

Linear fit over all windows: radial error ≈ **0.0085 µm per mm/s² × v²/R + 2.2 µm**.
The 50–200 bin is almost entirely the November Reducer job (older gains, Y play
present), so it sits off the trend. Recent runs alone rise gently with v²/R.

## Things a detective should look at

- **The error is positive (circle too big).** A plain lagging servo makes
  circles *smaller*. Bigger points to overshoot at the quadrant reversals
  (Y in particular, tuned at 37.5 Hz vs X at 150 Hz), or velocity feedforward
  above 100 %. Look at `ell_deg` and where in the circle `dr` peaks.
- **Y vs X:** peak Y drive following error is 15–57 µm; X stays under about 5 µm on the
  same moves. Matching Y's gains to X's is the obvious lever if this ever matters.
- **Before vs after the Y fix (12-23):** only the two 12-24 logs are after it.
  Compare them with the 12-22 runs at similar R and feed.
- **Limits of this data:** motor encoders only (no table-side scale), 100 Hz
  logging (a 0.7 mm thread-mill circle at 300 mm/min is about 90 samples per turn),
  and the commanded path is reconstructed from feedback + drive ferr, not taken
  from LinuxCNC's command directly.

## Files

- `arc_windows.csv`: every arc window, 1266 rows.
- Source logs (`logs/signals/*.csv.gz`, the ones above), plus `.summary.txt`.
- Script: `scripts/helix_tracking.py`.
- Related: [../20261222_op1_counterbores_ellipse/README.md](../20261222_op1_counterbores_ellipse/README.md)
  (the oval holes and the Y play) and the 12-24 thread field note there.
