# Jerk limiting

Jerk limiting makes the axes ramp their acceleration up and down instead of
switching it on and off. The motion is softer on the frame. It is **off** when
you start with `launch-tpnext.sh`. `launch-jerk.sh` starts the mill with it
**on**, on a newer build of the same planner (tpnext).

**State (2027-01-01): it runs on the machine, in the air, and does what the
simulation said. That it shakes the frame less is not shown yet.** See
[What the mill has shown](#what-the-mill-has-shown). Not run yet: `CHAIN`, the vibration filter,
`ACC_XY`, a cut with the new build. Numbers below come from a simulated machine with this mill's
limits (0.15 g) and its real posted files unless they say otherwise.

| Start with | Build | Jerk limiting | Corner tolerance |
|------------|-------|---------------|------------------|
| `launch-tpnext.sh` | `~/src/linuxcnc-tpnext` | Off | `G64 P0.001` |
| `launch-jerk.sh` | `~/src/linuxcnc-tpnext-jerk` | On, 100 000 mm/s³ | `G64 P0.01 Q0` |
| `launch-smooth.sh` | `~/src/linuxcnc-tpnext` | Off, [vibration filter](#vibration-filter) on | `G64 P0.003 Q0` |
| `CHAIN=30 SMOOTH_HZ=40 ./launch-jerk.sh` | `~/src/linuxcnc-tpnext-jerk` | On, with [short-line smoothing](#short-line-smoothing) and the filter | `G64 P0.01 Q0` |

To go back, close LinuxCNC and start with `launch-tpnext.sh`. Nothing else has
to be undone. Both use the same tool table, offsets and macros.

Going to the machine? Start at [Next mill session](#next-mill-session): the tests
in order, and what each answer decides.

## What the mill has shown

`jump_test.ngc`, 2027-01-01, in the air ([session](../logs/jobs/20270101_mill_session/README.md)):

- **The simulation can be trusted for time, speed and jerk of the command.** All 18 block times of the two
  builds agree with the mill to 0.1 s, the speed swings inside block 8 to 0.1 mm/s, the highest jerk to 1 %.
- **Jerk is held:** 100 760 mm/s³ at most, against 526 780 on the old planner. An older recording shows the
  old planner's own jerk limiting held too: 32 000 with the limit at 30 000 (2026-11-28, and the Nov 25 cuts ran on it).
- **The motors do not notice a difference on round paths.** Same speed, old planner or jerk limited: torque
  ripple 3.3 to 3.7 % in X and 2.1 to 2.6 % in Y either way. That program never asked for hard corners, so it cannot show
  the benefit. Only the starts of the line blocks changed: highest Y following error 5.8 µm instead of 6.9.
  `scripts/jerk_starts_ab.py` compares all starts and stops of two `*_jumps.npz` recordings at 1 kHz.
- **Short lines cost speed, by a rule:** on a curve of radius R cut into lines of length L,
  the planner without `CHAIN` reaches `(jerk x L x R / 9.1)^(1/3)` mm/s. 1 mm lines on R30: 69 mm/s, whatever
  F says. The speed also swings by about 12 % along every line. Arcs (G2/G3) cost nothing.

## The gaps to an industrial control

Jerk control is there for two things in a part: no ripples after corners, and no time lost on the
way. The gaps, by what they would do for a part (2027-01-01):

| # | What an industrial control has | Here | How to close it |
|---|---|---|---|
| 1 | **It is set up from measurements of the machine.** Frame frequency first, then jerk and filters | Nothing measured. 40 Hz is a guess | Mill test 6, a ruler is enough. An accelerometer (about $10) on the table and the spindle would be better |
| 2 | **A filter after the planner** that keeps the frame from ringing (Heidenhain, Siemens, Fanuc, [Beckhoff](https://infosys.beckhoff.com/content/1033/tf5200_axis_filter/224262539.html)) | Built, roughing and finishing versions: [Vibration filter](#vibration-filter) | Mill tests 6b and 8b |
| 3 | **Short CAM lines run as one curve** ([Cycle 32](https://www.heidenhain.us/addl-materials/enews-pro/pdf/KLARTEXT_61_Cycle_32.pdf), CYCLE832) | Built: [Short-line smoothing](#short-line-smoothing). The OP1-4 recess goes from 109 to 84 s | Mill test 7b |
| 4 | **Tolerance per operation** | Built: `M203` and `G64 P… Q0` from the post | Mill test 8 |
| 5 | **Friction and reversal correction** in the drive, for round circles | Measured at the motors on the 60 mm circle at F5000: 1.8 µm in X and 4.5 µm in Y at the reversals, gone in about 40 ms. Play in screws or nuts does not show there. Our drives may have it | `scripts/read_drive_filters.sh`, then a cut D20 circle. Lumps at the four axis reversals mean it is worth doing |
| 6 | **Positions arrive on time, every millisecond** | Solved 2027-01-01: frames more than 0.3 ms late were missed by the drives. `sync0Shift` 600000, 0 jumps since | Keep an eye on frames over 0.6 ms late |
| 7 | **Correction of frame flex** ([Heidenhain CTC](https://www.heidenhain.us/wp-content/uploads/2022/08/DynamicPrecision.pdf), they claim up to 80 % less error) | Tried in simulation, dropped | Only with an accelerometer and a measured frame |
| 8 | **Screw and squareness maps** | LinuxCNC can correct screws (`COMP_FILE`), not used | Only if a 100 mm part measures wrong the same way each time |

Tuning that follows table position or load (Heidenhain PAC, LAC) is for big machines. Our load hardly
changes.

## Install

With LinuxCNC closed, in a terminal:

```bash
cd ~/linuxcnc/configs/ethercat_mill
scripts/install-tpnext-jerk.sh
cd ~/src/linuxcnc-tpnext-jerk/src && sudo make setuid
```

The script builds into its own folder, installs the drive homing modules there
and runs the seven homing simulations. `launch-jerk.sh` refuses to start until
all of them have passed, until `sudo make setuid` is done (without it there is no
realtime), and while another LinuxCNC is running. Start it from a terminal: that
is where it says why. The build needs about 1.5 GB of disk. Do not put
`LINUXCNC_TPNEXT_RIP` in your shell profile, or `launch-tpnext.sh` would start the
new build too.

The build adds three fixes over the old one:

- a `G1` move followed by one straight back along the same line no longer turns
  short of its end point;
- a jog with jerk limiting on always ends. The old one could stay active for
  ever, which is a likely cause of "must re-home to jog after a job";
- short-line smoothing works without slowing other moves. It is off unless you ask for it.

To remove it: `rm -rf ~/src/linuxcnc-tpnext-jerk`.

The source comes from our fork, [jayem1427/linuxcnc](https://github.com/jayem1427/linuxcnc), at one
exact commit. Its branch `lemontart-tpnext` holds the same source with our changes as commits, and
`lemontart-next` has them on newer planner code. How to sync with others:
[FORK.md](https://github.com/jayem1427/linuxcnc/blob/lemontart-next/FORK.md).

## First start on the machine

Hand on the E-stop. Stop at the first line that does not match, and go back to
`launch-tpnext.sh`.

| # | What to do | What must happen |
|---|------------|------------------|
| 1 | `./launch-jerk.sh`, drives still off | Probe Basic starts, no HAL error, E-stop resets |
| 2 | In a second terminal: `source ~/src/linuxcnc-tpnext-jerk/scripts/rip-environment`, then `halcmd getp ini.traj_planner_type` | `1` |
| 3 | Machine On, listen. Jog each axis a few mm, slowly, before any homing | No vibration. Each jog stops by itself |
| 4 | REF ALL with room on every axis | Same as always |
| 5 | Handwheel jogs with quick direction changes, then switch to MDI | It switches at once |
| 6 | MDI in the air: `G91 G1 X50 F3000`, `X-50`, then `F10000`. Same on Y, 20 mm on Z. End with `G90` | Smooth, returns to the same position |
| 7 | T99 trip by hand during a slow probe move in the air, then one toolsetter measurement of a known tool | Stops on the trip. Length within 0.02 mm of the table |
| 8 | A roughing program in the air. Press pause, resume and stop on the way | Stops and carries on along the path |
| 9 | `python3 scripts/jump_capture.py` in the second terminal during that program, Ctrl+C at the end | No late cycles to speak of, see [Command jumps](#command-jumps) |
| 10 | Then a cut in scrap | |

## What to expect

Times from `OP1 pocket side helix model.ngc` (first 1 500 lines of the long
operations):

| Operation | Off, P0.001 | On, P0.01 |
|-----------|-------------|-----------|
| OP1-1 adaptive top | 61 s | 56 s |
| OP1-2 adaptive outside | 64 s | 59 s |
| OP1-3 face finish | 103 s | 106 s |
| OP1-4 recess rough | 19 s | 21 s |
| OP1-5 bore rough | 15 s | 14 s |
| OP1-9 counterbores | 24 s | 25 s |
| Finishes, bore finish, chamfer | same | same |

The time comes back from the wider corner tolerance, not from jerk limiting. With
jerk limiting on and `P0.001`, roughing takes about twice as long.

- **Corners:** the path passes programmed points by up to 0.010 mm (0.001 mm
  before). That only holds with `Q0`. A plain `G64 P0.01` also lets LinuxCNC join
  short lines before the planner sees them, and the path can then be off by up to twice `P`. Both
  launchers and `M203` set `Q0`. In your own programs write `G64 P0.01 Q0` too. For a finish pass that needs more, put `G64 P0.002` in front of it
  and `G64 P0.01` after. A `G64` stays active until the next one or a restart.
- **Rapids are never blended into cuts.** Simulated on both builds: a `G0` followed by a `G1` stops
  in between, also when both run in the same line.
- **Probing** stops a little later after the trip: 0.20 mm instead of 0.12 at
  800 mm/min, 0.07 instead of 0.035 at 400, no change at 50. The measured
  position is the same.
- **Feed hold, pause and stall guard** stop in about the same distance in dense
  roughing (2 to 3 mm at F4572). On a long straight line at F10170 it is 11.4 mm
  instead of 10.3.
- **After `M5` the next feed or probe move waits** until the spindle reads stopped
  (at-speed at 0 rpm, plus 0.5 s). Rapids don't wait. LinuxCNC does this since
  June 2026, so the old build may do it too. If the VFD link is down it waits for
  ever, without a message: nobody knows then if the spindle has stopped.
- **The 3D preview** needed a fix for this build (`shop_hub/preview_tools.py`).
  Without it, programs with `M600` or `G43` show no path. It is on by itself and
  leaves the old build alone.
- Tapping the feed hold on and off within hundredths of a second can exceed the
  jerk limit for a moment. The motion is then no harder than with jerk
  limiting off.

## Settings

`launch-jerk.sh` writes `ethercat_mill_jerk.ini` from `ethercat_mill.ini` on every
start. Edit the original, never the copy. For one start with other values:

```bash
JERK=60000 TOL=0.005 ./launch-jerk.sh     # ACC_XY=2450 sets X/Y acceleration
```

Lower jerk is softer and slower. Changing it live, with LinuxCNC idle:

- **On/off:** `halcmd setp ini.traj_planner_type 0` (off) or `1` (on). `P0.01`
  stays active until a program or MDI sets another `G64`.
- **Value:** `ini.x.max_jerk`, `ini.y.max_jerk`, `ini.z.max_jerk`. In
  coordinated moves the joint pins (`ini.0.max_jerk` ...) and
  `ini.traj_max_jerk` changed nothing in the tests. Never set
  `ini.traj_max_jerk` to 0: that turns jerk limiting off, and putting the value
  back does not turn it on again.

## Choosing acceleration and jerk

| | X and Y | Z |
|---|---|---|
| First start | 1471 mm/s² (0.15 g), 100 000 mm/s³ | same |
| Optional, for shorter rapids | 2450 mm/s² (0.25 g), 100 000 mm/s³ | stays at 1471, 100 000 |
| If it knocks or leaves ripples | same acceleration, 60 000 mm/s³ | 60 000 |

```bash
ACC_XY=2450 ./launch-jerk.sh            # the second row
ACC_XY=2450 JERK=60000 ./launch-jerk.sh # the third row
```

Keep the same values on X and Y so arcs feed evenly.

**What the logs say about torque** (Dec 27 and 28 jobs, 80 % drive limit; a fit of
torque against speed and acceleration during fast moves):

| | X | Y | Z |
|---|---|---|---|
| Per 0.1 g | about 4 % | about 7 % | 2 to 4 %, poor fit |
| Friction at full rapid | 20 to 25 % | about 35 % | 42 % going up, 18 % going down |
| Full rapid at 0.25 g | about 35 % | about 50 % | not planned |
| Highest seen at 0.15 g | 81 % (see [command jumps](#command-jumps)) | 67 % (same) | 64 %. The 81 % was a command jump |

Z peaks at 64 % in rapids, 16 points under its limit. X and Y have more room.

**What it does to cutting time** (simulated: parts of the top adaptive, face finish,
recess and counterbores, together; jerk limiting off takes 95 s):

| Acceleration / jerk | Time |
|---|---|
| 0.15 g / 70 000 | 100 s |
| 0.15 g / 100 000 | 97 s |
| 0.20 g / 100 000 | 96 s |
| 0.25 g / 150 000 | 92 s |
| 0.30 g / 150 000 | 92 s |
| 0.30 g / 200 000 | 90 s |

Those are parts of the file with the densest lines. **The whole file** (all 12
operations, every line, without tool changes, 2027-01-01) is closer together:

| Settings | Time |
|---|---|
| Today: off, 0.15 g, P0.001 | 596 s |
| On, 0.15 g / 100 000, P0.01 | 580 s |
| On, 0.25 g / 100 000, P0.01 | 579 s |

The last two rows are from before `Q0`. With it, jerk limiting takes 589 s.

No limit was broken and nothing stalled in any of the 36 runs.

Acceleration hardly changes cutting time, because the short moves never reach
it. It does shorten rapids (200 mm: 0.63 s instead of 0.76) and the stop from
F10170 (about 8 mm instead of 11). Going from 100 000 to 200 000 jerk saves
about 7 %, so there is little reason to run harsher than the frame likes.

**How much the frame would shake** (simulated, 2027-01-01): the tool tip on a
spring that rings at one frequency, driven by the real toolpaths. Shake in µm,
only exceeded 0.1 % of the time. OP1-1 top adaptive / OP1-4 recess:

| Frame rings at | Off, P0.001 (today) | Off, P0.01 | On, 60 000, 0.25 g | On, 100 000, 0.15 g | On, 100 000, 0.25 g | On, 200 000, 0.30 g |
|---|---|---|---|---|---|---|
| 30 Hz | 392 / 98 | 104 / 122 | 49 / 30 | 63 / 58 | 73 / 56 | 116 / 86 |
| 40 Hz | 124 / 71 | 79 / 80 | 26 / 16 | 37 / 23 | 35 / 23 | 65 / 45 |
| 50 Hz | 49 / 49 | 60 / 39 | 12 / 13 | 25 / 17 | 25 / 17 | 35 / 25 |
| 63 Hz | 26 / 89 | 39 / 27 | 4 / 8 | 8 / 10 | 8 / 10 | 24 / 16 |
| 80 Hz | 16 / 33 | 18 / 18 | 2 / 3 | 4 / 5 | 4 / 5 | 9 / 10 |

- Jerk limiting pays for itself here: 2 to 10 times less shake than today.
- 0.25 g shakes no more than 0.15 g at the same jerk. Jerk is the knob for
  shake, acceleration is the knob for rapids.
- If the frame rings below about 40 Hz, 60 000 is the better value and costs a few
  percent of roughing time.

One spring per axis with 3 % damping is a guess at the real frame. Trust the
comparison between columns, not the µm.

**What the frame likes is not known yet.** The encoders sit on the motors and do
not show the frame shaking. To find out, cut the walls of a square in scrap with
a light finish pass at F3000 and look just after the corners for evenly spaced
ripples. Frequency = feed in mm/s ÷ ripple spacing in mm: at F3000, ripples
1 mm apart are 50 Hz. Then as a rule of thumb (from the notes of the tp3
planner, for about 10 µm of shake):

| Ripple frequency | Jerk |
|---|---|
| 40 Hz | 25 000 |
| 50 Hz | 50 000 |
| 63 Hz | 100 000 |
| 80 Hz | 200 000 |

No visible ripples at 100 000: leave it there.

## Vibration filter

Simulation only so far. This is what industrial controls do after the path planner (Fanuc
"acceleration after interpolation", Siemens and Heidenhain axis jerk filters): every position
sent to the drives is the average of the last few milliseconds. If that time is one period of the
frame's vibration, the motion no longer excites it.

```bash
scripts/install-smoothing.sh       # once, LinuxCNC closed, no sudo
./launch-smooth.sh                 # the build you use today + filter at 40 Hz + G64 P0.003
SMOOTH_HZ=55 ./launch-smooth.sh    # the frequency you measured
```

**It only works where the program asks for it**, because it makes small bores small:

| Code | What it does |
|---|---|
| `M203 P1 Q0.003` | Filter on, corner tolerance 0.003 mm. Before roughing |
| `M203 P0 Q0.001` | Filter off, corner tolerance 0.001 mm. Before finishing |

`Q` may be left out. Each waits 0.3 to 0.6 s with the axes still, so put it above the part. The end of
the program, a stop and an E-stop turn the filter off too, and it never comes on by itself: not
when you start from a line after the `M203 P1` either. With the other launchers `M203` only sets `Q`.

The Fusion post writes both for you with **Vibration filter in roughing (M203)** ticked (off by
default): on for operations that leave stock, off for all others, tool changes and measuring.
`[rough]` or `[finish]` in an operation's comment overrides it. Not tried with DJR Batch Post yet.

`SMOOTH_ALWAYS=1 ./launch-smooth.sh` keeps it on all the time, for testing by hand.

**For finishing there is `SMOOTH_KEEP=1`**, a version that keeps bores to size. It is for testing with
`SMOOTH_ALWAYS=1`; `M203` still turns it off for finishing. The difference, simulated at 40 Hz with
jerk limiting and F3000:

| | No filter | Normal | `SMOOTH_KEEP=1` |
|---|---|---|---|
| D6 bore, diameter | right | 0.044 mm small | under 0.001 mm small |
| 20 mm square, corners | 0 | 4 µm | 7 µm |
| End of a straight move at full acceleration | exact | exact | 8 µm too far, then back |
| Shake at 40 Hz, OP1-1 / OP1-4 | 37 / 27 µm | 3 / 3 µm | 5 / 4 µm |
| Delay | 0 | 12 ms | 25 ms |

The 8 µm grow with the acceleration and get much worse at low frequencies: 31 µm at 20 Hz.

To go back, start with `launch-tpnext.sh`. The other launchers don't load any of it.
`SMOOTH_HZ=55 ./launch-jerk.sh` adds the filter to jerk limiting.

**Why try it first:** it needs no new planner build, and in simulation it shakes less than jerk
limiting in less time. Same model as the table above (shake in µm, OP1-1 / OP1-4; the filter
column is the worst case with the frequency guessed up to 25 % wrong):

| | Time of these parts | Frame at 35 Hz | Frame at 55 Hz |
|---|---|---|---|
| Today (off, P0.001) | 25.5 / 18.9 s | 213 / 83 | 39 / 52 |
| Jerk 100 000, P0.01 | 24.2 / 20.7 s | 47 / 34 | 19 / 17 |
| **Filter, P0.003** | **23.1 / 13.9 s** | **55 / 16** | **10 / 5** |
| Filter + jerk 100 000, P0.01 | 24.2 / 20.7 s | 12 / 8 | 5 / 4 |
| **The same + `CHAIN=30`** | **24.1 / 13.3 s** | **12 / 8** | **4 / 3** |

The whole OP1 pocket side file moves for 532 s with the filter at P0.003 (514 s at P0.005), 589 s with
jerk limiting (558 s with `CHAIN=30`) and 596 s today.

**What it costs**

- **It leaves the programmed path, and `G64 P` does not limit that.** An arc of radius R at speed v
  comes out smaller by v²T²/(24 R), and sharp corners are rounded, also under `G61`. Simulated at
  40 Hz, largest distance from the programmed path:

  | | Today (P0.001) | Jerk 100 000, P0.001 | Filter, P0.003 |
  |---|---|---|---|
  | 20 mm square, F3000 | 1 µm | 0 | 17 µm |
  | Same with `G61` exact stop | 0 | 0 | 14 µm |
  | D20 bore, F3000 | 1 µm | 1 µm | 13 µm, diameter 0.013 mm small |
  | D6 bore, F3000 | under 1 µm | under 1 µm | 25 µm, **diameter 0.044 mm small** |
  | D6 bore, F1000 | under 1 µm | under 1 µm | 6 µm, diameter 0.005 mm small |

  That is why finishing runs without it.
- Everything arrives half a period later (12 ms at 40 Hz). Probing runs on 0.17 mm further after the
  trip at 800 mm/min, 0.01 mm at 50. The measured position is the same.
- The following error LinuxCNC shows includes that delay (about 2 mm at F10170). The drives' own
  0.5 mm window does not see it.

**When it is off by itself:** while the machine is off, and for an axis that is homing. It switches
on only after all axes have stood still for 0.2 s, so nothing jumps. E-stop cuts the drives as fast
as before. For servo tuning start with another launcher. `halcmd getp cmdsmooth.0.active` shows if it is working.

**Tested:** random tests of the component (`components/test_cmdsmooth.py`: 16 million cycles of enable, home, on/off and frequency
changes, plus 20 000 drive homings with another axis still being jogged), the seven homing
simulations with the filter in place, and this whole config with simulated drives, with an E-stop in
mid move. Files: `cmd_smooth.tcl`, `components/cmdsmooth.comp`.

**First start on the machine**, hand on the E-stop:

| # | What to do | What must happen |
|---|---|---|
| 1 | `SMOOTH_ALWAYS=1 ./launch-smooth.sh`, machine on, wait a second | No sound. `halcmd getp cmdsmooth.0.active` says `TRUE` |
| 2 | Jog each axis slowly, then REF ALL | Same as always |
| 3 | `G91 G1 X50 F3000`, `X-50`, then F10000, same on Y, 20 mm on Z, `G90` | Softer starts and stops, same end position |
| 4 | Trip T99 by hand in a slow probe move, then measure a known tool | Length as in the table, within 0.02 mm |
| 5 | Square in scrap, light finish at F3000, filter off and then on (`halcmd setp smooth-latch.in-4 0`, then `1`, axes still) | Smaller ripples after the corners |
| 6 | A D6 bore and a 20 mm square, finished at F1000 and F3000 with the filter on and off, measured | Filter on at F3000: the bore about 0.044 mm smaller than with it off. Same size: the frame hides it |
| 7 | Restart without `SMOOTH_ALWAYS`. A program in the air with `M203 P1`, some moves, `M203 P0`, some moves | `cmdsmooth.0.active` is `TRUE` only in the first part |

**Looked at and dropped** (2027-01-01):

| Idea | Why not |
|---|---|
| Flex compensation (steer against the bending frame) | Best accuracy on paper, but shakes more than doing nothing when the frequency is a bit off. Needs measured frame data first |
| Turning CAM lines into arcs | Saved 0 to 3 % with jerk limiting off. With it on only the recess gained (19 to 25 %) |
| Rough / semi / finish presets for jerk | Works, but the gentle presets cost up to 37 % in roughing and a program that ends early leaves them active. Corner tolerance and filter per operation do most of it, and that is what `M203` does now |
| Feed follows spindle load | The load comes over Modbus, too slow to react to a tooth or a corner. The stall guard already covers the emergency |
| Spindle speed variation | Our speeds are far above where it helps |

## Short-line smoothing

Curves from Fusion arrive as hundreds of short lines. With jerk limiting on, the planner slows down at
every one of them, because each corner gets its own tiny curve. `CHAIN=30` joins lines that turn less
than 30 degrees into one curve that stays within `G64 P`:

```bash
CHAIN=30 ./launch-jerk.sh
```

It is off without `CHAIN`. The planner had this already, but it also slowed moves next to a slow one.
Our fix (`patches/tpnext-short-lines.patch`) uses the curve only where it is faster. Simulated at
100 000 mm/s³ and `P0.01 Q0` (the middle column without `Q0`):

| | Off | Before the fix | `CHAIN=30` |
|---|---|---|---|
| OP1-4 recess | 109 s | 81 s | 84 s |
| OP1-3 face finish | 106 s | 142 s | 106 s |
| OP1-1 adaptive | 113 s | 109 s | 110 s |
| Whole OP1 pocket side file | 589 s | | **558 s** |

- The path stayed within `P` with `Q0`, also at 150 % feed override, with override changes, feed holds
  and single step.
- **A feed hold stops later**, because the curves run faster: 5.1 mm at most in the recess instead of 2.3, and
  8 mm at 150 % override. The stall guard stops through the same feed hold.

## Command jumps

The signal logs show moments where the drives' following error jumps 14 to 55 µm
for one or two samples, along the direction of travel. The Dec 28 log (OP2) has 67.
X torque hits 60 to 81 % there and is back to normal 10 ms later.

What is known (all logs, checked 2027-01-01):

- The size is about 0.3 to 1.2 ms of travel at the speed of that moment, in X and Y
  together. They do not sit at corners. So the drives get a position late or
  early; the path itself is fine.
- They follow the number of program lines per second, in the Nov 25 logs (jerk
  limiting on) as well as in December (off):

| Program lines per second | Jumps per minute of motion |
|---|---|
| under 30 | 0.6 |
| 30 to 60 | 4 |
| 60 to 100 | 7 |
| 100 to 150 | 13 |
| 150 to 250 | 5 |

- The logger takes one sample per 10 ms, so the real number is higher.

**Cause found on 2027-01-01:** the PC sent a frame more than 0.3 ms late, the drives missed it and repeated the
last position for 1 ms. The size is the speed times 1 ms. With `sync0Shift` 600000 there were none in two recorded
runs ([session](../logs/jobs/20270101_mill_session/README.md)). What was thought before that:

The cause was not known then. This page used to blame the old planner for
running over its cycle. That did not hold up: rebuilt from October sources, it
never took longer than 0.54 ms of its 1 ms cycle in simulation (0.27 with jerk
limiting off, as on Dec 28), its commands had no steps, and the new build was no
faster. That was on another PC, without drives and screen, so it is a strong hint
and not proof. So **do not count on the new build to
remove the jumps.** What is left: the servo thread waking late, the EtherCAT frame
or clock, or the load of Probe Basic and the program reader on the PC.

One case was caught at full rate in November (a late frame on the old network
driver, see [SETUP.md](SETUP.md#ethercat-driver-and-timing)) and looked the same.

`scripts/jump_capture.py` records every servo cycle and sorts each jump:

| It says | Cause | Then |
|---|---|---|
| late cycle | The servo thread woke up late or ran long | Realtime tuning of the PC ([SETUP.md](SETUP.md)). The planner build does not matter unless the new build shows fewer |
| command step | The planner's command has a step | A planner bug. Keep the files, use the other build |
| on time, after a repeated reading | The frame was sent on time and reached the drive late | Network card, driver, cable |
| dc resync | The EtherCAT clock correction jumped a whole cycle | lcec clock settings |
| on time, no repeated reading | The drive or the load | Look at torque and gains |

It only reads. Two more signals per cycle are needed for it (`custom.hal`,
`CYCLE TIMING CAPTURE`), on both builds and on stock. `jump_test.ngc` is the same
circle in the air, cut into ever shorter lines. LinuxCNC joins very short lines
before it plans them, so the report shows fewer lines per second than the program
has; the program reader still has to get through all of them.

## Next mill session

In this order. Each test says what its answer decides, so stop where an answer
changes the plan. Hand on the E-stop for everything that moves. Tests 1 to 3 run
on the setup you use today and need nothing installed.

**Before you start:** pull, run `python3 scripts/jump_test_gcode.py`, then
install the new build while the machine is idle ([Install](#install)).

| # | Test | What it decides |
|---|------|-----------------|
| 1 | **Where do the jumps come from?** `launch-tpnext.sh`, home, Z up, 60 mm free in X and 30 each way in Y. Terminal: source the rip-environment, `python3 scripts/jump_capture.py --blocks --tag old`. Run `jump_test.ngc` (about 3.5 minutes, XY only, no spindle), then Ctrl+C. | More jumps in the blocks with more lines: it is the PC or the program load, and the box name says which part. None at all: test 2 |
| 2 | **Same, with the signal logger off, then on.** And record five minutes of a real dense roughing program in the air | Jumps only with the logger on: the logger causes them. Only in the real program: compare its lines per second with the blocks |
| 3 | **Wider corners without jerk limiting.** Same roughing program in the air twice: as it is, then after MDI `G64 P0.01` (the posted files set no `G64`, so it stays). Time both, listen | This is the rival of jerk limiting: fastest of all, nothing to install, but it still kicks the frame. If it sounds fine, jerk limiting has to win on finish, not on time |
| 4 | **First start of the new build**, the ten steps [above](#first-start-on-the-machine) | Anything odd: back to `launch-tpnext.sh` |
| 5 | **Test 1 again on the new build**, `--tag new` | Fewer jumps than in test 1: the old planner had a part in it after all. Same: fix the PC side, the build is not the reason to switch |
| 6 | **What does the frame ring at?** Scrap, light finish pass around a square at F3000 and again at F6000. Jerk off (`halcmd setp ini.traj_planner_type 0`), then on (`1`) one step deeper. Measure the spacing of ripples after the corners | Frequency = mm/s ÷ spacing. The same Hz at both feeds is the frame; the same spacing is the toolpath or the drives. Look the frequency up [above](#choosing-acceleration-and-jerk) and set `JERK` |
| 6b | **Vibration filter.** Start with `launch-smooth.sh` and the frequency from test 6, its [seven steps](#vibration-filter), then the same square | Ripples gone and a real part is good: you may not need jerk limiting at all, and you keep the build you have |
| 7 | **Can you see the difference?** Same square with `JERK=100000` and `JERK=60000` | No difference: keep 100 000. Ripples only at 100 000: use 60 000 |
| 7b | **Short lines.** The OP1-4 recess in the air, `./launch-jerk.sh` and then `CHAIN=30 ./launch-jerk.sh`. Time both, press feed hold a few times | About 20 % faster and no rougher: use `CHAIN=30` from here on. Same time: leave it off |
| 8 | **A real part** on the values found, next to one cut the old way | Time, corners, walls. Expected from simulation: all 12 operations of the OP1 pocket side file move for 9 min 56 s today 9 min 49 s with jerk limiting and 9 min 18 s with `CHAIN=30` too (tool changes not counted). So judge it by the surface |
| 8b | **Does it cut to size?** A D6 bore and a 20 mm square, finish pass at F1000 and at F3000, four times: `launch-tpnext.sh`, `TOL=0.001 ./launch-jerk.sh`, `SMOOTH_ALWAYS=1 ./launch-smooth.sh`, and the last one again with `SMOOTH_KEEP=1` in front. Same tool and stock. Measure bore, square and corners | Expected: jerk limiting matches today. The filter makes the F3000 bore 0.044 mm smaller, and with `SMOOTH_KEEP=1` not. If that one also has the smallest ripples, finishing can use the filter too. If jerk limiting is off too, something else than the path is the cause |
| 9 | **Stops.** In the air at F5000: pause, feed hold, spindle stop, program stop, E-stop, and jogging right after | Jogs work at once, no message you don't know |
| 10 | **0.25 g, only if you have time left.** `ACC_XY=2450 ./launch-jerk.sh`, 200 mm rapids in X, then Y, with `jump_capture.py` running | Saves 1 second on that whole file, only long rapids get shorter. Highest torque should be near 35 % in X and 50 % in Y. Over 65 %, or a knock: stay at 0.15 g |

**Write down for each:** the launcher, `JERK`, `ACC_XY`, the program, and the name
of the capture file. Push `logs/clunk/*_jumps.txt` and `*_events.csv.gz`
afterwards (`scripts/push.sh`); they are small.

**My bets, so you can prove them wrong:** jumps grow with lines per second in test
1 and are "late cycle" or "after a repeated reading"; the new build does not change
them; the frame rings between 30 and 80 Hz; 0.25 g is harmless and not worth much; the ripples get
visibly smaller with jerk limiting on, and you can't tell 60 000 from 100 000
unless the frame rings below 50 Hz.
