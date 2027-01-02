# Jerk limiting on the LemonTart mill: what broke and what held

2 January 2027. **Everything here is simulation.** Nothing touched the mill or its PC. The fixes in `patches/` here are files only: none is applied in this repo, in the LinuxCNC fork or on the mill.

Tested: the jerk build (`945d3c12b` + the two patches, same source as jayem1427/linuxcnc `7afa5fa5c`) with config `4876020`, next to today's build (`491ecb4e7b`, planner type 0). The launcher and patches in `dev-main` are unchanged since, and your mill log of 1 January shows the first run of the jerk build on the machine (jump test, 0 jumps, peak jerk 100,760).

## Faults, worst first

| # | What the machine does | Which build | Whose code | Fix |
|---|---|---|---|---|
| 1 | After a spindle drive fault while LinuxCNC starts, corners have no tolerance all session: 4.3 mm cut inside at F3000, 8 mm at F10000. The screen still shows P0.01 | both | LinuxCNC and your config | tested |
| 2 | MDI, Auto or joint mode while a jog still slows down: the speed doubles for 1 ms, then it stops dead | both | LinuxCNC | tested |
| 3 | Step pressed while it still slows down from Pause: stops dead at the end of the line | both, harder today | planner | tested |
| 4 | A jog command within a few ms after motion switched itself off: the motion process dies, the drives get no more positions | both | LinuxCNC | tested |
| 5 | On rare short-line sequences the position jumps, up to 1.3 mm in 3 ms. G1 there and back on one line turns round early (X300 reached 243.75) | **today's build only** | planner, fixed in the jerk build | use the jerk build |
| 6 | `CHAIN=30`: stops dead from 7 to 15 mm/s when lines arrive late, 5 of about 26,000 paths | jerk, only with CHAIN | planner | tested |
| 7 | A joint jog that arrives in MDI or Auto leaves "jog is active" on: no mode change until an abort in joint mode. Very rarely an axis then runs to its soft limit by itself | both | LinuxCNC | tested |
| 8 | Feed hold for a few ms in the last 50 ms before an exact stop: a tick, up to 18 times the jerk limit | both | planner | tested |
| 9 | Planner type switched to 0 in a jog and back at rest: the axis moves 0.22 mm by itself | jerk | **your jog patch** | tested |
| 10 | The stall guard cannot stop the axes while M49 or M51 P0 is on. Nothing in your repo uses them | both | LinuxCNC, fixed there since | tested |
| 11 | A axis 3 to 6 times over its acceleration limit between two moves. It is unplugged now | jerk | planner | none yet |
| 12 | `launch-jerk.sh` starts when an axis has lost its `MAX_JERK` line, and that axis jogs without jerk limiting | jerk | **your config** | described |

The full text for each is in `issues/` under the same number, and on GitHub: number 1 is a comment on issue 111, numbers 2 to 12 are issues 116 to 126 in that order (`issues/posted.md`). Where an issue names `patches/1` to `patches/4`, it means the files in this folder, `jerk-break-it/patches/`, not the repo's own `patches/`.

Only 9 and 12 come from your own changes. The short-lines patch added no fault: the planner does number 6 without it too, slightly harder.

## What to do before you cut with it

1. Put `patches/config-corner-tolerance-after-stop.patch` in the config, and have the Fusion post write `G64 P0.01 Q0` into every program. That ends number 1 on both builds.
2. Add `patches/1` to `4` to the jerk build. They apply on top of your two patches, end 2, 3, 4, 6, 7, 8, 9 and 10, and LinuxCNC's own 10 jog, motion and planner tests still pass.
3. Until then: wait half a second after a jog before MDI or Auto, don't press Step while it still slows down, leave `CHAIN` off, and type `G64 P0.01 Q0` after any start with a fault on the spindle drive.

## Would the first-start steps in JERK_LIMITING.md catch them?

| Fault | Caught? |
|---|---|
| 1 | No. No step looks at a corner. Add: after the start, run a square at F3000 and look at a corner, or let a program set G64 itself |
| 2 | Step 5 can trigger it and says "it switches at once", which reads as fine. Write: wait until the axis stands, then switch |
| 3 | Step 8 presses pause, resume and stop, not Step |
| 4 | No |
| 5 | Not needed, the jerk build doesn't have it |
| 6 | No, and the steps don't use CHAIN |
| 7 | Only by luck |
| 8 | You might feel it in step 8 |
| 9, 10, 11 | No |
| 12 | Step 2 reads the planner type, not each axis. Add: `halcmd show pin ini.*.max_jerk` |

Steps 1 to 4, 6, 7 and 9 work as written, as far as simulation can show.

## What was tested

- **Random paths**: about 34,000 on the jerk build (lines, arcs, helixes, zigzags, lines down to 0.001 mm, mixed feeds, tolerances 0.001 to 0.2 mm). Without `CHAIN` X, Y and Z never went over a speed or acceleration limit. With it, number 6. The path stayed within G64 P, and every move ended where it should.
- **Stops**: 91,753 feed holds, about 59,000 aborts and E-stops, about 8,000 probe trips, at every moment of a move. It always stopped, never started again by itself, and the reported position was always the real one.
- **Jogs**: 5,100 random sessions by key, button and handwheel, and 788 million ms of the jog planner alone with random limits. Limits and soft limits held. The faults are at the change of mode (2, 4, 7, 9).
- **Real programs**: helix and bore from your files start to end on both builds, pocket side on the jerk build. Limits held, path within 0.0098 mm. Helix 682 s with jerk limiting, 691 s today. Bore 605 s against 635 s.
- **The vibration filter** switched on and off in programs: no step in position.
- **Memory checks** (address and undefined-behaviour checkers on motion and planner): several million cycles of paths, stops, jogs and mode changes, no error. A planted one was found.
- **Would the tests notice a mistake?** I put 187 small mistakes into the jog code your patch changed, one at a time. LinuxCNC's own jog test caught 99. Of the 88 it missed, my bench noticed 26; the other 62 mostly change nothing you could see. The one to care about: with jerk limiting on and off swapped, that test still passes, because it never checks the jerk. No existing test turns `CHAIN` on at all; of 58 mistakes there my bench noticed 50.
- **LinuxCNC's own tests**: 10 of 10 pass on the jerk build and on the one with the fixes.

## Smaller things, no issue text

- Jerk goes up to 2.5 times the limit for 1 to 5 ms below about 1 mm/s, on lines of a few thousandths. Nothing you could feel.
- Next to tiny arcs, with a large tolerance and a very low feed (F60, P0.05 to P0.2), the feed runs up to 2.2 times too fast for a tenth of a second. Not seen at P0.01 and F1200.
- Dense lines run slower than today with `Q0`: 0.05 mm lines at F1118 instead of F2161. Your log shows the same (block 8 of the jump test at half speed).
- Stops inside tight curves are longer than they need to be: 30 mm at F10200 on arcs where 9 mm would do. With `CHAIN=30` 14.8 mm against 2.5 mm without, at the same feed.
- A G64 from M203 or a program stays after the program ends, so the next program without its own G64 runs with it (one helix took 753 s instead of 687).
- With both filters at 18 and 40 Hz kept on, the axis is 2.75 mm behind when M5 runs and 11 mm at F10000.
- `SMOOTH_HZ` stops at load while the 4th axis is switched off. Your mill notes already list it.

## What simulation cannot show

The real drives and how they stop when positions end, EtherCAT timing, the drive homing module, Probe Basic and the pendant program, the T99 trip, the installer and `make setuid`, and whether the spindle drive really holds a fault code across a LinuxCNC start (number 1 depends on it).

## Run it again

```bash
bash run.sh            # builds all three, shows the faults, random tests, LinuxCNC's own tests. 15 minutes the first time, 5 after that
bash run.sh full       # as root: number 1 and 2 through the whole LinuxCNC of the mill
bash run.sh long       # 20 times the random tests
bash run.sh mutate     # the small mistakes, about an hour
```

It needs LinuxCNC's Debian build packages and numpy, and it downloads the two builds from your fork. It works in `~/jerk-break-it-work` and touches no installed LinuxCNC. In `run.sh faults` a `*` means the fault is there.

`bench/` the test bench, `lcnc-tests/` four tests for LinuxCNC's own simulated machine, `full/` the whole mill in simulation, `patches/` the fixes.
