# Vise zero (VISE ZERO tab)

Its own Probe Basic tab (`probe_basic/user_tabs/vise_zero/`), next to VISE
STOP. To move it into the MORE tab instead:
`git mv probe_basic/user_tabs/vise_zero probe_basic/hub_tabs/vise_zero`.

A guided probing routine that finds X0 Y0 Z0 of the self-centering vise on
the zero-point plate and saves it as the fixture **LEFT 52MM PLATE, H67 JAWS
ALONG Y** (`#5590 #5591 #5592`, machine mm; see [TEACH_POINTS.md](TEACH_POINTS.md)).
Do it once per plate position; afterwards Teach Points → H67 LEFT → **SET G5x**
puts that zero into any work offset.

**Status (2026-11-29): written, not yet run on the machine.** The pictures are
in `probe_basic/user_tabs/vise_zero/images/` (list and what each shows:
`meta.json` there). They are rendered by `tools/vise_render/make_zero_images.py`
from the meshes in `tools/vise_render/meshes/`. The plate in them is a plain
stand-in slab, not the real 52 mm plate, and the yellow ring on the vise screw
is drawn in so the half turn is visible on a vise that looks the same from
both ends. Each step shows its pictures in turn (step 2: `clamp_block`, then
`probe_a`), and while a block probe runs the picture steps through the four
touches (`block_<side>_a` or `_b`, every 1.5 s; a guide, not live).

## Why the vise gets turned

Z0 is the top of the jaws. X0 Y0 should be the center of the vise's location
on the plate, but you can't probe that directly, and a block is never clamped
exactly in the middle. So the block is probed twice, with the vise turned half
a turn on the plate in between and the block left clamped. Whatever distance
the block sits from the middle points the opposite way after the turn, so the
**mean of the two centers is the true center**. Half the difference is how far
off the block was; the page shows it as a check.

## Steps

Needs: machine homed, touch probe (T99) loaded, a 1-2-3 block. The big button
does the step shown in green.

| # | You do | Button | Result |
|---|--------|--------|--------|
| 1 | Empty vise on the plate. Jog the probe over the top of a jaw, about 5 mm above it (it searches 15 mm) | PROBE JAW TOP | Z0 |
| 2 | Clamp the block, long side along the jaws, and torque the vise to spec. Jog the probe over the middle of the block, closer than the probe screen's MAX Z (5 mm today) | PROBE BLOCK | first center |
| 3 | Lift the vise, turn it 180°, seat it. Don't touch the block. Jog over the middle of the block again | PROBE BLOCK AGAIN | second center |
| 4 | Check the numbers | SAVE TO FIXTURE (asks first) | `#5590–5592` |

**START OVER** clears the probed values (it asks). It never touches the saved
fixture. The probed values survive leaving the page and a restart.

Set the two **BLOCK** fields first: across the jaws (X) and along them (Y).
The defaults, 25.4 and 76.2, are a 1-2-3 block standing on its 2 in side, as in
the pictures. They only tell the probe how far to step out before going
down, plus a 2 mm margin.

## What moves

- Step 1 is `o<vise_zero_jaw_z>`: a G38 touch straight down (F300, then F40),
  then 5 mm up.
- Steps 2 and 3 are `o<vise_zero_block>`, which runs Probe Basic's own
  `probe_ridge_x` and `probe_ridge_y` in measure-only mode, with the travels
  and feeds from the probe screen (`#3015–#3024`). It probes the top, steps
  out past each side of the block, drops about 3 mm below the top and touches
  the side.
- **The block must stand at least about 4 mm above the jaws**, because the X
  sides are probed just above them. If it doesn't, put it on parallels.
- No work offset is changed by any step. The ridge macros cancel G92.
- The block probe refuses if the active work offset is rotated, because the
  result would be wrong. Clear it with `G10 L2 P0 R0`.
- The page puts the probe screen's `#3028 #3029 #3030` back after each probe,
  also after an abort. After an E-stop it waits until the machine is on and
  still, then puts them back, also after a GUI restart (the pending values are
  in `~/.cache/lemontart_vise_zero_restore.json`). It never switches the mode
  out of Auto to do it.
- SAVE TO FIXTURE and START OVER check again after their dialog.

Results travel through `#4901` (jaw Z) and `#4902–#4905` (the two centers) in
`linuxcnc.var`.

## If something goes wrong

| Message | Meaning |
|---------|---------|
| BLOCKED: LOAD THE TOUCH PROBE (T99) | Only T99 routes the probe input |
| PROBE DID NOT FINISH | The macro aborted: read LinuxCNC's message (no contact, wrong tool, G20). Jog back and press the button again |
| THAT IS A LOT: CHECK THE VISE SEATED BOTH TIMES | The two centers differ by more than 1 mm (block more than 0.5 mm off the middle). Fine if you really clamped it off-center; otherwise a chip under the vise or it didn't seat |

In X the vise centers the block itself, so the X difference between the two
passes is the vise's own centering error relative to the plate location. The
saved X0 is the mean; if that difference is large, the vise is only on X0 to
within half of it in either orientation.
