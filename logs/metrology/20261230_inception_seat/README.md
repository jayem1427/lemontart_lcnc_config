# Inception vise: seat depth below the jaw top, 2026-12-30

**The seat (the face parts sit on) is 2.99 mm below the jaw top, not 3.4 mm.**
**Use 3.00 mm in CAM** (Jon, 2026-12-31): it is the step in the Fusion vise model and the probe is
within 0.01 of it. Stock bottom is **G55 Z-3.00** when Z0 is the jaw top.

Jon probed; the numbers come from the probe log and `linuxcnc.stat`. T99 (length
45.0422), Probe Basic's `probe_z_minus_wco`, all in one session on one homing.

## Readings

Machine mm. "Tip Z" = spindle Z at the slow touch minus the T99 length.

| Time | Surface | X | Y | Spindle Z, slow touch | Tip Z | Written to |
|---|---|---|---|---|---|---|
| 22:13:35 | Seat | 249.6300 | 193.0322 | -66.3194 | **-111.3616** | G54 Z |
| 22:15:07 | Jaw top | 249.6300 | 198.0322 | -63.3279 | **-108.3701** | G54 Z |
| 22:15:46 | Jaw top again | 249.6300 | 198.0320 | -63.3268 | **-108.3690** | G55 Z |

- **Depth: 2.991 mm** from the first jaw reading, **2.993 mm** from the second.
  The jaw top repeated to 1.1 um. The T99 length cancels out of the depth.
- 2.99 is within 0.01 mm of an even 3 mm. That it is a 3 mm step by design is a guess.
- The old 3.4 mm came in with commit 2661725 (2026-12-23). How it was measured is not recorded.

## Jaw top over time (G53 Z)

| Date | Z | How |
|---|---|---|
| 12-23 | -108.3711 | T3 tip touched on |
| 12-24 | -108.2843 | T99 (still in fixture INCEPTION, `#5598`) |
| 12-27 | -108.3007 | touch-off, G55 until today |
| 12-30 | -108.3690 | T99, G55 now |

Today is 0.068 mm below 12-27 and 0.085 mm below 12-24. **Cause not known:** a different
spot on the jaw, the jaw sitting differently, or a shift between sessions.

## Offsets after this session

| | X | Y | Z | What it is |
|---|---|---|---|---|
| G54 | 163.8680 | 117.1313 | -108.3701 | Inception, **not the H67 vise** (Jon is fine with this) |
| G55 | 163.8694 | 117.1315 | -108.3690 | X Y = bore centre of the 12-28 part, Z = jaw top today |
| INCEPTION `#5596-5598` | 223.4315 | 165.4948 | -108.2843 | Old 12-24 values, not updated |

`linuxcnc.var` with these values is not in this commit: LinuxCNC was running and the file
on the mill has other uncommitted changes. This table is the record.

## Effect on the CAM

**The LT base CAM was built on 3.5 mm, not 3.4** (Fusion doc "100watt a6 mount recessed CAM").
3.5 was a caliper reading from 2026-12-16. The vise model in Fusion has a 3.0 mm step; the
G55 origin was raised 0.5 mm by hand to get 3.5. The 3.4 was only ever in TEACH_POINTS.

### Thickness of the finished plate

OP2 cuts at a height above the jaw top, so thickness = cut Z + real seat depth. The signal log
confirms the floors ran at Z14.5 and Z12.5. Jon miked the finished plate:

| | OP2 cut Z | Intended (seat 3.5) | Predicted, seat 2.99 | Predicted, seat 3.06 | Miked |
|---|---|---|---|---|---|
| High tier | 14.5 | 18.00 | 17.49 | 17.56 | **17.65** |
| Low tier | 12.5 | 16.00 | 15.49 | 15.56 | **15.55** |

3.06 is today's seat (G53 -111.3616) against the 12-27 G55 Z (-108.3007) that the job ran with.
It is only as good as Z repeating between sessions.

- **The seat number explains the thin plate**: it predicts 0.44 to 0.51 mm thin, and the plate is
  0.35 (high) and 0.45 (low) thin.
- It does not explain the step, 2.10 instead of 2.00 mm. The seat shifts both tiers equally.

### Readings that disagree

| Reading | Seat below jaw top |
|---|---|
| This probe, one spot | 2.99 |
| Fusion vise model | 3.0 |
| From the miked plate (low / high tier) | 3.05 / 3.15 |
| Old TEACH_POINTS value | 3.4 |
| Calipers, 12-16 | 3.5 |
| LT base blank, 12-26 (19.9 thick, 16.28 above the jaws) | 3.62 |

The blank is not explained. A blank that is not fully down reads shallower, not deeper. The thin
flange left at the OP1/OP2 seam also fits about 3.6 better than 2.99. Probe the other end before
moving the CAM.

### B1-7 PROBE HOLE D9 (OP1)

`LT base OP1 bottom side up (G55 Inception).ngc` (run 12-27): only B1-7 goes below the seat, to
G55 Z-3.9 (confirmed in the signal log). With that day's G55 Z that is G53 Z-112.2007, **0.84 mm
below the seat probed today**. The other OP1 ops stop at Z0.5 or higher, and OP2 at Z2.7.

- Hole centre: G55 X-60.0 Y30.4 = G53 X163.4 Y175.1 (G55 was X223.4138 Y144.7089 for that run,
  not the INCEPTION fixture values). That is 20.5 mm in from the fixed jaw face, so probably not
  over the seat ledge. Nobody has checked for a mark.
- **Proposed: Z-3.50** (0.5 past the 3.00 seat). Raise the op's bottom height offset by 0.40 mm. Not changed in Fusion.

### Moving the CAM to 3.00 (not done yet)

Move **both** setup origins (heights in the Fusion model's Z):

| Setup | Origin Z now | Origin Z for 3.00 | Effect |
|---|---|---|---|
| OP1 bottom side up | 15.025 | 15.525 | every OP1 Z goes up 0.50; underside face at Z15.525 |
| OP2 top side up | 3.5 | 3.0 | every OP2 Z goes up 0.50; high tier Z15.00, low tier Z13.00 |

- Moving OP2 alone would put its top face at Z15.00, level with OP1's Z15.025 face: nothing left
  to clean up.
- Moving OP1 takes B1-7 to Z-3.40 by itself. Then lower its bottom offset by 0.10 for Z-3.50.
  **Don't also apply the +0.40.**

## To do

Cloud agent:

- [x] Anything in this repo still built on 3.4: nothing left except history notes (2026-12-31).
- [x] B1-7: Z-3.50 worked out and proposed, see above. Not reposted (2026-12-31).
- [ ] Check the other Inception setups in the same Fusion doc (A6 OP2A, OP2B) for the raised
      origin. They are not in this repo.

On the machine (Jon; nothing here is for an agent to run):

- [ ] Probe the seat and the jaw top at the other end of the vise. Only one spot each so far,
      5 mm apart in Y, so tilt and a chip under the probe are not ruled out.
- [ ] Look for a cut in the vise under the D9 probe hole.
- [ ] Once G55 X Y are right for the next part: INCEPTION row, SAVE FROM G5x.
- [ ] Re-probe G54 before the next H67 job.
