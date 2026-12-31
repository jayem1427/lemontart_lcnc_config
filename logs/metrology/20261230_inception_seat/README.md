# Inception vise: seat depth below the jaw top, 2026-12-30

**The seat (the face parts sit on) is 2.99 mm below the jaw top, not 3.4 mm.**
Stock bottom in CAM is **G55 Z-2.99** when Z0 is the jaw top.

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

- Through cuts set from Z-3.4 go 0.41 mm deeper past the part than intended.
- `LT base OP1 bottom side up (G55 Inception).ngc` (run 12-27): only **B1-7 PROBE HOLE D9**
  goes below the seat. It goes to G55 Z-3.9 at X-60.2 Y29.3. With that day's G55 Z that is
  G53 Z-112.2007, **0.84 mm below the seat probed today**. Whether there is vise under that
  hole is not known: nobody has checked for a mark.
- The other OP1 ops stop at Z0.5 or higher, above the jaw top.

## To do

Cloud agent:

- [ ] Use Z-2.99 for the stock bottom of Inception setups in this WCS, and find anything else still built
      on 3.4 (Fusion setups and posted NC are not in this repo; ask Jon for them).
- [ ] For B1-7, 0.5 mm of breakthrough past the real seat plane is Z-3.49 instead of Z-3.9.
      Propose it to Jon, don't repost without asking.

On the machine (Jon; nothing here is for an agent to run):

- [ ] Probe the seat and the jaw top at the other end of the vise. Only one spot each so far,
      5 mm apart in Y, so tilt and a chip under the probe are not ruled out.
- [ ] Look for a cut in the vise under the D9 probe hole.
- [ ] Once G55 X Y are right for the next part: INCEPTION row, SAVE FROM G5x.
- [ ] Re-probe G54 before the next H67 job.
