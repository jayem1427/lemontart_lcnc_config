# Camera probing

Put a part on the table, drag a box around it on the camera picture, and the
touch probe finds it and sets the work offset: X, Y, Z and rotation. It is the
same idea as Datron's camera-assisted probing.

**The camera only aims the probe. The probe does the measuring.** So the box
you draw can be several millimetres off and the result is still as good as any
other probed offset.

## Status (2026-11-28)

Branch `dev-camera-probing`. **Nothing here has run on the machine yet.**

| Piece | State |
|---|---|
| Camera maths, calibration (`camera_model.py`) | Written, 7 tests pass |
| Outline to probe moves, hits to work offset (`probe_plan.py`) | Written, 8 tests pass |
| Hit-by-hit runner with result checks (`cam_sequencer.py`) | Written, 11 tests pass against a simulated machine |
| Probe macros (`cam_probe_xy.ngc`, `cam_probe_z.ngc`) | Written, never run. Test in the air first (below) |
| CAMERA PROBE tab | Written. Logic tested on a fake Qt; **never drawn on a real screen** |
| Camera, mount, light | Not bought |

Run the tests any time (no machine needed, only numpy):

```bash
cd probe_basic/user_tabs/cam_probe && python3 tests/run_all.py
```

## What you need

- A USB webcam, 1080p, with **manual focus and manual exposure** (autofocus
  changes the picture scale and ruins the calibration).
- A rigid mount on the **Z axis head**, lens pointing straight down, somewhere
  beside the spindle. A ring light or LED strip next to it.
- `sudo apt install python3-opencv` (one time).
- The touch probe, T99, with a correct length and tip diameter in the tool table.

### Why on the head and not on the enclosure

You asked about fiducials, so here is the trade.

| | Camera on the head (built) | Camera fixed overhead |
|---|---|---|
| How the picture is tied to the machine | Camera offset from the spindle, measured once | Marks on the table (fiducials) |
| If the camera gets bumped | Recalibrate, 5 minutes | Recalibrate |
| Parallax on tall parts | Small: you bring the camera over the part | Large toward the edges of the table |
| Detail | High: about 0.1 mm per pixel at 150 mm | Low: the whole table in 1920 pixels is about 0.35 mm per pixel |
| Sees the whole table at once | No, you move to the part | Yes |
| Spindle and tool block the view | No | Yes, during probing |

A head camera needs no fiducials at all: the machine always knows where the
head is, so one number pair (camera to spindle) ties every pixel to the table.
The maths for a fixed camera with fiducials is also in `camera_model.py`
(`fit_fixed_camera`, tested), but the tab does not use it yet.

Lens distortion is ignored. That is fine because the probe search covers a few
millimetres of aiming error. Keep the part near the middle of the picture when
you draw and it does not matter at all.

## One-time setup

1. **Start LinuxCNC on this branch.** `ethercat_mill.hal` now loads motion
   with `num_aio=8`. Check: `halcmd show pin motion.analog-out-07` lists a pin.
2. **Calibrate the camera** (CALIBRATE page):
   1. Stick a small dot on something flat (a pen dot on tape works). Put a
      pointed tool or the probe tip on the dot. Press **MARK IS UNDER THE TOOL**.
   2. Raise Z until the dot is in focus. Jog X/Y so the dot is somewhere else in
      the picture and click it. Repeat at least 4 times, spread out: corners
      and middle. Do not move Z between these clicks.
   3. Raise Z at least 20 mm more and do the same again.
   4. **SOLVE AND SAVE**. Click the dot once more: the tab says how far the
      click lands from the real dot. Under 1 mm is good.
3. **SET TABLE**: load T99, tap the stylus once, jog over bare table, press SET TABLE. The probe
   comes down slowly, touches, and the tab stores the table height. The stylus
   tip is never sent closer than 0.3 mm to it afterwards.
4. **SET VIEW HEIGHT**: jog Z to where the picture is sharp and the head clears
   everything on the table, press it. MOVE HERE only works at or above this height.

Two heights are needed in step 2 because the scale of the picture changes
with distance. From the change the tab works out how far the lens is from the
table and which pixel is straight below the lens (the yellow cross). With
those it can correct for the part being taller or shorter than where you
calibrated.

## Using it

1. Load T99 and **tap the stylus with a finger**. That proves the probe input
   works; the tab will not probe without it (it lasts 10 minutes, every real
   hit renews it, a tool change cancels it). Bring the camera over the part
   (jog, or **MOVE HERE** and click).
2. **RECTANGLE**: drag a box around the part. **CIRCLE**: drag from the middle
   of a round part to its rim. The amber outline is what the probe will aim at.
3. Pick the work offset and the origin (centre or a corner).
4. **PROBE**. The probe touches the top once (that gives Z and the exact part
   height), then touches each side. Blue lines are the planned hits, red dots
   the real ones.
5. The green outline is the measured part. If it sits on the part, press
   **SET WORK OFFSET**. Nothing is written before you press it.

Options: **TOUCH TOP FOR Z** off skips the top touch and reuses the last
measured height. **SET Z** / **SET ROTATION** choose what goes into the offset.

A part does not have to be square to the machine. Sides 16 mm or longer get
two hits, so the rotation comes from up to four sides, weighted by length.

## Thin parts on the vacuum table

The stylus ball has to get below the top edge. With the 2 mm ball that means
the part top must be about **1.5 mm above the table** (0.3 mm margin + 1 mm ball
radius + 0.2 mm). Thinner than that and the tab refuses with "part is too thin
to probe on its edge" after the Z touch, before any side move.

For sheet thinner than that the options are: a smaller stylus, fences on the
vacuum table that are probed instead, or a camera-only offset (click two
corners; about 0.2 mm accurate). Camera-only is not built yet.

## Safety rules built in

| Rule | How |
|---|---|
| Probe must be T99 with a length and diameter | Checked by the tab and again in each macro (`#5400` vs `#3014`) |
| Machine homed, on, idle; probe not already tripped | Checked before every job |
| A dead probe (unplugged, wrong input) must not be driven into the part | The tab has to see the probe input switch on with T99 loaded (finger tap) within the last 10 minutes |
| No move down or toward the part without the probe watching | Both macros use `G38.3` for every descent and every approach. Rapids only go **up**, or sideways at travel height |
| Travel height never above machine Z0 | Clamped in the tab, refused in the macro |
| Stylus tip never below the taught table height + 0.3 mm | Clamped in the tab; the Z touch only searches down to that height |
| Start points and end points inside the soft limits | Checked for the whole plan before the first move |
| A rotated work offset must not turn the probe direction | Macros work in machine coordinates and turn the direction back by the active offset's R |
| No motion in `on_abort.ngc` | Unchanged. On a failed hit the macro retracts first, then aborts |
| The work offset is never written automatically | Separate SET WORK OFFSET press |

After every hit the tab believes the result only if all three are true: the
macro wrote that hit's own number to `M68 E7` (it only does so at the end of a
clean hit), LinuxCNC says the probe tripped, and the trip point lies within
0.3 mm of the planned line and at the planned height. Anything else stops the
job with nothing set.

Travel between hits is 15 mm above the measured part top (TRAVEL ABOVE TOP).
**Clamps or fixtures taller than that, inside the box you drew, are your job to
raise it for.**

## Test plan on the machine

Do these in order. Each one is safe if the one before passed.

1. LinuxCNC starts; `halcmd show pin motion.analog-out-07` exists. The other
   tabs still load.
2. **Z macro in the air.** T99 loaded, nothing under the probe, MDI:
   `o<cam_probe_z> call [100] [100] [-60] [0] [400] [50] [1] [5]`
   The head goes to X100 Y100 and comes down slowly. Touch the stylus by hand:
   it stops, re-touches slowly, retracts to Z0. `halcmd getp
   motion.analog-out-07` reads 5.
3. Same call, do not touch it: it stops at nose Z -60, retracts, and shows
   "no contact going down". analog-out-07 reads 0.
4. **XY macro in the air.**
   `o<cam_probe_xy> call [100] [100] [1] [0] [16] [-60] [-40] [400] [50] [1] [6]`
   It comes down to -60, then creeps toward **+X**. Touch it: back off, slow
   touch, retract to -40. Do it again without touching: "no contact".
5. **Rotated offset.** `G10 L2 P9 R30`, `G59.3`, repeat step 4. It must still
   creep toward machine +X. Then `G10 L2 P9 R0` and `G54`. (G59.3 so the vise
   offset in G55 is left alone.)
6. Wrong tool: load any other tool, repeat step 2: "the touch probe is not in
   the spindle", no motion.
7. Camera: picture shows on the tab, FREEZE works, the tab stays responsive.
8. Calibrate, check under 1 mm. Press SET TABLE without tapping the stylus:
   it must refuse. Tap, SET TABLE, SET VIEW HEIGHT.
9. A 1-2-3 block or any square block on the table: draw, PROBE, compare the
   size it reports with a caliper and the offset with Probe Basic's own
   rectangle boss routine. Then the same block turned about 10 degrees.

## Files

| File | What |
|---|---|
| `probe_basic/user_tabs/cam_probe/` | The tab and its modules (list at the top of `cam_probe.py`) |
| `probe_basic/subroutines/cam_probe_xy.ngc`, `cam_probe_z.ngc` | The only motion |
| `probe_basic/cam_probe.json` | Settings and the calibration. Written by the tab. Commit it if you want it to follow the repo |
| `ethercat_mill.hal` | `num_aio=8` (marked `REVERT: CAMERA PROBE`) |

Settings that are in the json but not on the tab: `fast_feed` 400, `z_fast_feed`
900, `slow_feed` 50, `backoff` 1.0, `hit_timeout_s` 120, `camera_device` 0
(a number or a `/dev/v4l/by-id/...` path).

## Not built yet

- Camera-only offset for thin sheet (click corners, no probing).
- Inside features (bores, pockets) and single edges.
- Finding the outline automatically (OpenCV edge detection) so one click is enough.
- A fixed overhead camera with fiducials in the tab (the maths is there).
- Lens distortion correction.

## Turning it off

Delete `probe_basic/user_tabs/cam_probe/` and set `num_aio=7` back in
`ethercat_mill.hal`, or just switch branch. After a branch switch remove the
leftover folder if only `__pycache__` is in it (see PROBE_BASIC_UI.md).
