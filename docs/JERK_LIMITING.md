# Jerk limiting

Jerk limiting makes the axes ramp their acceleration up and down instead of
switching it on and off. The motion is softer on the frame. It is **off** when
you start with `launch-tpnext.sh`. `launch-jerk.sh` starts the mill with it
**on**, on a newer build of the same planner (tpnext).

**State (2026-12-31): simulation only. Nothing on this page has run on the
machine yet.** The numbers below come from a simulated machine with this mill's
limits (0.15 g) and its real posted files.

| Start with | Build | Jerk limiting | Corner tolerance |
|------------|-------|---------------|------------------|
| `launch-tpnext.sh` | `~/src/linuxcnc-tpnext` | Off | `G64 P0.001` |
| `launch-jerk.sh` | `~/src/linuxcnc-tpnext-jerk` | On, 100 000 mm/s³ | `G64 P0.01` |

To go back, close LinuxCNC and start with `launch-tpnext.sh`. Nothing else has
to be undone. Both use the same tool table, offsets and macros.

## Install

With LinuxCNC closed, in a terminal:

```bash
cd ~/linuxcnc/configs/ethercat_mill
scripts/install-tpnext-jerk.sh
cd ~/src/linuxcnc-tpnext-jerk/src && sudo make setuid
```

The script builds into its own folder, installs the drive homing modules there
and runs the seven homing simulations. `launch-jerk.sh` refuses to start until
all of them have passed. The build adds two fixes over the old one:

- a `G1` move followed by one straight back along the same line no longer turns
  short of its end point;
- a jog with jerk limiting on always ends. The old one could stay active for
  ever, which is a likely cause of "must re-home to jog after a job".

To remove it: `rm -rf ~/src/linuxcnc-tpnext-jerk`.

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
| 9 | Look at `halcmd getp motion-command-handler.tmax` after it | Well under 1 000 000 ns |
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
  before). In random test paths it reached 0.015 mm, because LinuxCNC also joins
  short lines before the planner sees them. `G64 P0.01 Q0` in a program keeps
  it at 0.010. For a finish pass that needs more, put `G64 P0.002` in front of it
  and `G64 P0.01` after. A `G64` stays active until the next one or a restart.
- **Probing** stops a little later after the trip: 0.20 mm instead of 0.12 at
  800 mm/min, 0.07 instead of 0.035 at 400, no change at 50. The measured
  position is the same.
- **Feed hold, pause and stall guard** stop in about the same distance in dense
  roughing (2 to 3 mm at F4572). On a long straight line at F10170 it is 11.4 mm
  instead of 10.3.
- Tapping the feed hold on and off within hundredths of a second can exceed the
  jerk limit for a moment. The motion is then no harder than with jerk
  limiting off.

## Settings

`launch-jerk.sh` writes `ethercat_mill_jerk.ini` from `ethercat_mill.ini` on every
start. Edit the original, never the copy. For one start with other values:

```bash
JERK=60000 TOL=0.005 ./launch-jerk.sh
```

Lower jerk is softer and slower. Changing it live, with LinuxCNC idle:

- **On/off:** `halcmd setp ini.traj_planner_type 0` (off) or `1` (on). `P0.01`
  stays active until a program or MDI sets another `G64`.
- **Value:** `ini.x.max_jerk`, `ini.y.max_jerk`, `ini.z.max_jerk`. In
  coordinated moves the joint pins (`ini.0.max_jerk` ...) and
  `ini.traj_max_jerk` changed nothing in the tests. Never set
  `ini.traj_max_jerk` to 0: that turns jerk limiting off, and putting the value
  back does not turn it on again.

## Line smoothing: built in, left off

This build can also join short CAM lines into one curve
(`[TRAJ]CHAIN_SMOOTH_ANGLE`, 0 = off). It stays off, because on this mill's files
it saved little and cost more:

- the adaptive roughing went from 56 to 55 s and from 59 to 58 s, and only the
  recess (21 to 14 s) and the bore (14 to 12 s) gained;
- the face finish went from 106 to 142 s, because a slow move also slows half of
  the line next to it;
- a feed hold in a fast curve took 14 to 16 mm to stop instead of 2 to 4;
- the path could be 0.016 mm off with `P0.01`.
