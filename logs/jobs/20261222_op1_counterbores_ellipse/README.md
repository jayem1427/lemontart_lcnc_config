# OP1-9 D10 counterbores come out elliptical, 2026-12-22

> **Found 2026-12-23: the Y axis has massive mechanical play. The table can be
> pushed back and forth in Y by hand.** That's the most likely cause of the oval
> holes here and on the OP2 D5 holes. It also explains the OP2 part measuring
> **X 60.09 / Y 60.90** (should be 60 × 60), a chamfer that bit too deep on the
> faces along X and too light along Y, and a dial indicator on the table that
> moved, then stalled, then moved again while the Y motor turned (encoder +1.2 mm,
> indicator about 0.002"). The motor encoders can't see play after the motor, so
> the logs below show perfect motion. Earlier "backlash ruled out" (12-22) was a
> check that didn't catch this. The part-flex idea below is now second at best.
> **Cause found and fixed 2026-12-23: the bolts holding the Y axis to the ball-nut
> housing were loose.** Jon tightened them. After that, zero, 30 mm back, 30 mm
> forward returned to 0.00 on the indicator. Y also needed much more torque than X all along (it hits the 80 %
> limit on rapids, X about 55 %), which points to binding as well as play.

**Measured on the part: about 10 × 8.4 mm**, an ellipse whose axes don't line
up with X and Y. They should be round, Ø10. Same part as
[../20261221_op1_pocket_side_chip_weld](../20261221_op1_pocket_side_chip_weld/README.md),
still in the H67 vise (G54, Z0 = jaw top).

## The cut (from `OP1 pocket side helix model.ngc`, OP1-9)

- T3: 1/4" (6.35 mm) 3-flute flat endmill, measured length 23.726.
- **S12231**, **F1864** (programmed at the tool centre), MQL at 1.1 Hz / 10.2 %.
- Helix of tool-centre radius 1.825 mm (hole Ø10) from Z15.7 down to Z8.7,
  0.5 mm per half turn, so **1.0 mm per turn**. Then clean-up circles at Z8.7.
- The cutter is 63 % of the hole diameter, so it's nearly a full slot.
- **Chip load: 0.051 mm/tooth at the tool centre, but 0.139 mm/tooth at the
  wall** (×2.74: on a small inside circle the cutting edge travels 5/1.825
  times further than the centre point the feed is programmed for).

Holes: 1 = X+23.57 Y−23.57, 2 = X−23.57 Y−23.57, 3 = X−23.57 Y+23.57, 4 = X+23.57 Y+23.57.

## What the machine actually did (motor encoders, 100 Hz logs)

The tool-centre path is round to within 0.02 mm on every hole. The commanded
span is 3.650 in both axes.

| Hole | Run (log) | Path span X / Y (mm) | Spindle A max (idle 1.7) | Torque max X / Y / Z % | Drive ferr max X / Y (mm) |
|---|---|---|---|---|---|
| 1 | 202125 | 3.651 / 3.670 | 3.60 | 20 / 31 / 49 | 0.004 / 0.033 |
| 2 | 202125 | 3.652 / 3.672 | 3.62 | 24 / 29 / 32 | 0.004 / 0.035 |
| 3 | 202125 (stopped at the bottom) | 3.653 / 3.671 | 3.90 | 22 / 31 / 15 | 0.003 / 0.036 |
| 3 again | 203252 (restart from hole 3) | 3.652 / 3.668 | 1.73 (air, already cut) | 18 / 31 / 44 | 0.003 / 0.045 |
| 4 | 203252 | 3.653 / 3.669 | 3.29 | 19 / 33 / 34 | 0.004 / 0.033 |

No stall-guard trips. Y runs about 0.02 mm long (Y is tuned softer than X),
which is about 1/80 of the error measured on the part.

## So where do 1.6 mm come from?

The axes put the tool centre where it was told. A 10 × 8.4 hole means the
cutting edge was up to about 0.8 mm away from where the path put it, in a
direction that isn't X or Y. ~~Ruled out: backlash~~ **Wrong, see the top: Y has large play (found 2026-12-23).** Possible causes, not yet checked:

- **The part flexing locally during the cut (most likely; fits the measured shape).** Each hole was cut
  once, so a part that had shifted *before* would only move the hole, not
  make it oval. The shape has to come from something moving *during* the helix.
  The holes are at the corners: hole wall at ±28.57, part face at ±30.0 (outside
  finish path ±33.175 minus the 3.175 tool radius), so **only about 1.4 mm of wall**
  is left between each hole and the outside, on both the X and the Y side, and the
  vise grips the X faces, not the corners. That thin corner springs away from
  the cutter, so the hole is cut small on those sides.
  **Checked 2026-12-22: on all four holes the long (10 mm) axis points to the part
  corner.** That diagonal is the stiff direction (about 4 mm of material to a
  sharp corner at one end, the solid middle of the part at the other), and it
  reads exactly the nominal Ø10. The hole is small where the 1.4 mm side walls are.
  Still to measure: each hole straight across in X and in Y (through the thin walls),
  expected near 8.4.
  Fix in CAM: cut the counterbores before the outside is taken down (thick
  walls while cutting), add a light spring pass at full depth, and lower the helix
  feed and pitch.
- **Cutter deflection.** The load is aggressive (chip load ×2.74 at the wall,
  nearly a full slot, 1 mm/turn), but spindle current only reached 3.3–3.9 A,
  about 2 A over idle. It's hard to see that bending a 1/4" endmill 0.8 mm
  unless the stickout is long.
- **The cutter itself**: chipped or worn after the chip welds, runout, or
  pulling out of the holder.
- **How the hole was measured**: unfinished walls or burrs at the top, or the
  helix entry mark.

Next time: lower the feed for small inside circles (Fusion: feed reduction on
arcs, or program at the wall), and use a smaller helix pitch.

## Field notes (Jon, 2026-12-23), for the next version of this part

- **T2, the 3.1 mm "chinesium" drill, only has 15 mm sticking out below the
  holder.** OP1-10 drills to Z−0.731, starting from the counterbore floors at
  Z8.7, so the holder ends up close to the part. Check the holder clearance in
  Fusion, or set a longer stickout before re-measuring T2.
- **The motor seat needs to be 1 mm wider**: 0.5 mm off each wall.
- **Drill a starting hole in each of the four counterbores** before the helix,
  so the endmill doesn't have to ramp into solid material.

## Field notes (Jon, 2026-12-24): OP2 threads

- **OP2-7 M4x0.7 thread (T17, 3 mm single-tooth thread mill) came out just a
  smidge too tight.** The bolt goes through after cleaning the thread and
  running a test bolt through it. Program: `jam to the rescue.ngc`, restarted
  from T17 (`jam to the rescue - from T17 thread mill.ngc`).
- The log shows it isn't the machine: the drives tracked all three thread
  helixes within about 0.02 mm, and the path ran about 0.01 mm *big*, which
  would loosen the thread, not tighten it. Suspect the cutter's real size (T17's
  2.4 mm diameter is the catalogue value, not measured), thread-mill deflection,
  or the pitch-diameter setting. Next time: +0.02–0.05 mm on the thread
  diameter offset in Fusion, or a spring pass.
- Y torque peaked at 48 % this run (80 % before the ball-nut bolts were
  tightened), but acceleration was also cut to 0.15 g in between.

## Files

- G-code: `OP1 pocket side helix model.ngc` (full post) and the two restart
  files that ran, `- OP1-4 from helix 2.ngc` and `- OP1-9 from hole 3.ngc`.
- Logs in `logs/signals/`: `20261222_201655`, `_201750`, `_202125` (helix 2 to
  hole 3) and `_203252` (hole 3 to the end), `.csv.gz` + `.summary.txt`.
