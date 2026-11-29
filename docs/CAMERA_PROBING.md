# Camera probing

Put a part on the table, mark its outline on the camera picture, and the touch
probe finds it and sets the work offset: X, Y, Z and rotation. It is the same
idea as Datron's camera-assisted probing.

**The camera only aims the probe. The probe does the measuring.** So the
outline you draw can be several millimetres off and the result is still as
good as any other probed offset.

![Simulated calibration, probing and result](images/camera_probe_sim.png)

The picture above is the tab's own simulation: nine fiducial marks clicked,
four part corners clicked, eight probe hits, and the measured outline.

## Status (2026-11-28)

Branch `dev-camera-probing`. **Nothing here has run on the machine yet.**

| Piece | State |
|---|---|
| Camera maths: fiducial calibration, lens term, parallax (`camera_model.py`) | Written, 11 tests pass |
| Outline to probe moves, hits to work offset (`probe_plan.py`) | Written, 8 tests pass |
| Hit-by-hit runner with result checks (`cam_sequencer.py`) | Written, 11 tests pass |
| Simulation: pretend camera, table, part and machine (`cam_sim.py`) | Written, used by the tests |
| Probe macros (`cam_probe_xy.ngc`, `cam_probe_z.ngc`) | Written, never run. Test in the air first (below) |
| CAMERA PROBE tab | Written. Logic tested on a fake Qt, 4 flow tests; **never drawn on a real screen** |
| Camera on the enclosure | Not mounted |

Run the tests any time (no machine needed, only numpy):

```bash
cd probe_basic/user_tabs/cam_probe && python3 tests/run_all.py
```

## Try it first: SIMULATE

The **SIMULATE** button swaps in a pretend camera looking down at a pretend
table with nine marks and one part, and a pretend machine. **Nothing moves and
nothing is saved.** While it is on, the tab is not connected to LinuxCNC at
all, so it works with the machine off or in E-stop. The picture says
`SIMULATION - NOTHING MOVES` across the top.

Use it to learn the whole flow before the camera is fitted:

1. Press SIMULATE, go to CALIBRATE.
2. Press **TOOL IS ON A MARK** nine times. The pretend operator jogs to the
   next mark each time and then moves the head out of the picture.
3. Click the nine marks in the same order (bottom-left first, row by row).
   SOLVE AND SAVE, then click any mark to check.
4. PROBE page: SET TABLE, click the four corners of the part, PROBE.
5. Compare the result with the truth: the part is 150 x 90 mm at X190 Y140,
   turned 7 degrees, 12.7 mm thick.
6. Try doing it wrong: click the marks out of order, click a corner inside the
   part, drag a square box round the tilted part. Each one stops with a message
   and nothing set.

Press SIMULATE again to go back to the real machine and camera; your real
calibration and settings come back untouched.

## What you need

- The Logitech webcam fixed to the top of the enclosure, looking down at the
  table. It does not have to be level or centred. It must not move afterwards.
- **Autofocus and auto-exposure off.** Autofocus changes the picture scale and
  ruins the calibration. `v4l2-ctl -d /dev/video0 --list-ctrls` shows the
  control names for your model; the usual ones are
  `v4l2-ctl -d /dev/video0 -c focus_automatic_continuous=0 -c focus_absolute=0`.
  It resets when the camera is unplugged, so it wants to go in a startup script
  once the names are known.
- `sudo apt install python3-opencv` (one time).
- The touch probe, T99, with a correct length and tip diameter in the tool table.
- Nine small marks on the table (fiducials). See below.

### What an overhead camera can and cannot do

| | |
|---|---|
| Picture scale | About 0.55 mm per pixel at 1080p from 760 mm up. A careful click is good to about 1 mm |
| Aiming error after calibration | About 1 mm typical, 2 mm worst, with nine marks and 1-pixel clicks (simulated, 200 runs). With only four marks and an uncorrected lens: up to 5 mm |
| Probe search | Starts 8 mm outside the outline, searches 8 mm past it. So the aim has room to spare |
| The head hides what is under it | Park the head out of the way before you click. During probing you will see it over the part |
| Tall parts lean away from the camera in the picture | Corrected, using the camera position and the measured part height. That is one reason the top is touched first |

## The fiducials

A fiducial is any small mark on the table whose machine position is known.
Here you tell the machine where each one is by touching it with a tool tip.

- **How many:** nine, roughly 3 x 3, spread to the edges of what the camera
  sees. Four is the minimum; seven or more also corrects the lens's barrel
  distortion, which matters at the edges of a wide webcam picture.
- **What:** anything you can put a point on and see from above. A pen dot
  inside a drawn circle on tape works. Better, because they are permanent:
  spot-drill a shallow dimple at each place in the table or spoilboard and
  colour it. Then the mark *is* a known position and re-calibrating after the
  camera gets bumped is only the clicking.
- **Where in Z:** all on the table surface (the tab refuses marks more than
  3 mm apart in height).

## One-time setup

1. **Start LinuxCNC on this branch.** `ethercat_mill.hal` loads motion with
   `num_aio=8`. Check: `halcmd show pin motion.analog-out-07` lists a pin.
2. **Calibrate** (CALIBRATE page):
   1. Put a pointed tool, or the probe tip, on mark 1. Press **TOOL IS ON A
      MARK**. Repeat for every mark. The tool needs a length in the tool table.
   2. Jog the head out of the picture.
   3. Click the marks in the picture **in the same order** you touched them.
      The tab shows which one is next. UNDO takes back the last click.
   4. Measure from the lens to the table with a tape and enter it. 10 mm
      either way is fine.
   5. **SOLVE AND SAVE**. Click any mark again: the tab says how far the click
      lands from the real mark. Under 2 mm is good.
3. **SET TABLE**: load T99, tap the stylus once, jog over bare table, press SET TABLE. The probe
   comes down slowly, touches, and the tab stores the table height. The stylus
   tip is never sent closer than 0.3 mm to it afterwards.
4. **SET SAFE HEIGHT**: jog Z to where the head clears everything on the
   table, press it. MOVE HERE only works at or above this height.

If two marks are clicked in the wrong order, or one was touched in the wrong
place, the marks cannot fit one flat table and the tab says "marks disagree".
Nothing is saved.

The tape height is used instead of working the height out from the picture
because, with a camera that is nearly level, a one-pixel click error moves the
worked-out height by 10 %. The point straight below the lens *is* worked out
from the picture when the camera is tilted 3 degrees or more; otherwise the
middle of the picture is used.

## Using it

1. Load T99 and **tap the stylus with a finger**. That proves the probe input
   works; the tab will not probe without it (it lasts 10 minutes, every real
   hit renews it, a tool change cancels it).
2. Park the head out of the picture. FREEZE holds the picture if you want.
3. Mark the part:
   - **RECTANGLE, part at an angle:** click its four corners, any order.
   - **RECTANGLE, part square to the machine:** drag a box round it.
   - **CIRCLE:** drag from the middle of a round part to its rim.

   A dragged box cannot hug a part that sits at an angle: on a 150 mm part,
   7 degrees leaves the box up to 18 mm from the edge and the probe finds
   nothing. Click the corners instead.
4. Pick the work offset and the origin (centre or a corner).
5. **PROBE**. The probe touches the top once (that gives Z and the exact part
   height), then touches each side. Blue lines are the planned hits, red dots
   the real ones.
6. The green outline is the measured part. If it sits on the part, press
   **SET WORK OFFSET**. Nothing is written before you press it.

Options: **TOUCH TOP FOR Z** off skips the top touch and reuses the last
measured height. **SET Z** / **SET ROTATION** choose what goes into the offset.
**MOVE HERE** puts the spindle over the point you click (X and Y only, from
the safe height).

Sides 16 mm or longer get two hits, so the rotation comes from up to four
sides, weighted by length.

## Thin parts on the vacuum table

The stylus ball has to get below the top edge. With the 2 mm ball that means
the part top must be about **1.5 mm above the table** (0.3 mm margin + 1 mm ball
radius + 0.2 mm). Thinner than that and the tab refuses with "part is too thin
to probe on its edge" after the Z touch, before any side move.

Your thinnest stock, 1/8 in (3.2 mm), is fine.

For sheet thinner than 1.5 mm the options are a smaller stylus or fences on
the vacuum table that are probed instead. A camera-only offset is not worth
building with an overhead camera: it would only be good to about 1 mm.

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

0. **SIMULATE** on the real screen: does the tab fit, do clicks land where you
   click, does the whole practice flow work. No machine involved.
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
   Focus does not hunt when the head moves through the picture.
8. Calibrate with the fiducials, check under 2 mm. Press SET TABLE without
   tapping the stylus: it must refuse. Tap, SET TABLE, SET SAFE HEIGHT.
9. A 1-2-3 block or any square block on the table: click its corners, PROBE,
   compare the size it reports with a caliper and the offset with Probe
   Basic's own rectangle boss routine. Then the same block turned about 10
   degrees, and once near a corner of the table.

## Files

| File | What |
|---|---|
| `probe_basic/user_tabs/cam_probe/` | The tab and its modules (list at the top of `cam_probe.py`) |
| `probe_basic/subroutines/cam_probe_xy.ngc`, `cam_probe_z.ngc` | The only motion |
| `probe_basic/cam_probe.json` | Settings and the calibration. Written by the tab. Commit it if you want it to follow the repo |
| `ethercat_mill.hal` | `num_aio=8` (marked `REVERT: CAMERA PROBE`) |

Settings that are in the json but not on the tab: `fast_feed` 400, `z_fast_feed`
900, `slow_feed` 50, `backoff` 1.0, `hit_timeout_s` 120, `camera_device` 0
(a number or a `/dev/v4l/by-id/...` path; use the by-id path if another video
device is ever plugged in).

## Not built yet

- Inside features (bores, pockets) and single edges.
- Finding the outline automatically (OpenCV edge detection) so one click is enough.
- Finding the fiducials automatically, so re-calibrating is one press.
- A PARK button that moves the head out of the picture.
- A head-mounted camera. The maths for one is still in `camera_model.py`
  (`fit_head_camera`, tested) but the tab no longer uses it.

## Turning it off

Delete `probe_basic/user_tabs/cam_probe/` and set `num_aio=7` back in
`ethercat_mill.hal`, or just switch branch. After a branch switch remove the
leftover folder if only `__pycache__` is in it (see PROBE_BASIC_UI.md).
