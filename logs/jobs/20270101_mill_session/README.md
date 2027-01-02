# Mill session 2027-01-01: pull, new build, jump test 1

For the cloud agent. Jon is sending the videos of the jump test separately. Everything here
was done on the mill PC by the local agent; what Jon saw and heard is marked as his.

## 1. Jump test 1 (`docs/JERK_LIMITING.md`, "Next mill session")

**Result: every jump is a late EtherCAT frame from the PC, and the jumps are what Jon hears as
clunks.** The command is smooth. The starts themselves are quiet.

Files: `logs/clunk/20270101_214016_old_jumps.txt` (the recorder's report),
`..._old_jumps_events.csv.gz` (cycles around each jump), signal log
`logs/signals/20270101_213700_jump_test.ngc.*`. The full recording (`.npz`) is on the mill PC.

Setup:

| | |
|---|---|
| Launcher | `launch-tpnext.sh`, old build `~/src/linuxcnc-tpnext` (`491ecb4e7b`), repo at `2deca89` |
| Config | `ethercat_mill_no4th.ini`: 4th axis off, cable in (`ENABLED = 0`, `CABLE = 1`) |
| Planner | `PLANNER_TYPE = 0`, 1471 mm/s2, startup `G64 P0.001`; the program sets `G64 P0.01` |
| Program | `jump_test.ngc` as written by `scripts/jump_test_gcode.py`, started at G53 X136.12 Y129.92 Z0, no tool (T0) |
| Recorder | `jump_capture.py --blocks --tag old`, started 21 s before Cycle Start |
| Signal logger | **on** (it wrote a log for this run), so this is not the "logger off" half of test 2 |
| Also running | Probe Basic, Claude desktop, and the local agent: a 2 Hz `linuxcnc.stat` poll for the whole run and two one-off status reads (about 93 s and 178 s into the recording) |
| Y gains | changed by djr_a6_autotune on 2026-12-30 (speed 114.5 Hz, position 250 rad/s, was 37.5 / 90) |
| PC | booted 9 minutes before the run ended |

For the videos: recording second 0 is about **21:36:40** local time (the report was saved at
21:40:16 after 215.9 s). Block n starts at 21:36:40 plus its start second below.

What Jon heard, in his words, with where the program was when the local agent looked:

- "heard some clunking at the start of this iteration, smooth now": about 9 s into block 4.
- "pretty much all of these are now clunking at the start. might be mechanical": blocks 5 to 7.
- "this one is especially bad": block 8 (F10000).

From the recorder's report:

- 28 jumps over 8 um, **all in the box "late cycle"**, none "command step", "dc resync" or "on time".
  17 of them came after a repeated reading.
- Wake time is fine (max 59.7 us off). **Send time is not: 3653 cycles more than 100 us off, max 419 us.**
- Largest command step 1.46 um per cycle, which is the 0.15 g acceleration. The planner is not stepping.
- Jumps grow with lines per second: 0 in both arc blocks, 45 per minute in block 8.
- **Torque reached the 80 % limit on X and Y** (81 % read).

Worked out from the full recording by the local agent (first 0.4 s of each block against the rest):

| Block | Start s | What | Max torque X / Y %, first 0.4 s | Max ferr X / Y um, first 0.4 s | Rest of block: torque X / Y | Rest: ferr X / Y | Jumps, s after block start |
|---|---|---|---|---|---|---|---|
| 1 | 20.3 | F5000 arcs | 21 / 27 | 1 / 5 | 24 / 25 | 2 / 5 | none |
| 2 | 41.7 | F5000, 2 mm lines | 19 / 31 | 1 / 7 | 23 / 25 | 2 / 6 | none |
| 3 | 63.2 | F5000, 1 mm | 21 / 80 | 1 / 45 | 76 / 80 | 72 / 65 | 0.04, 0.41, 0.79, 0.94 |
| 4 | 84.6 | F5000, 0.5 mm | 19 / 33 | 1 / 7 | 73 / 80 | 68 / 46 | 0.82 |
| 5 | 106.0 | F5000, 0.25 mm | 21 / 81 | 2 / 38 | 22 / 25 | 2 / 6 | 0.02 |
| 6 | 127.4 | F2500, 0.5 mm | 67 / 80 | 18 / 39 | 69 / 78 | 22 / 35 | 0.20, 0.43 |
| 7 | 146.5 | F2500, 0.25 mm | 67 / 80 | 17 / 39 | 21 / 22 | 1 / 6 | 0.20 |
| 8 | 165.7 | F10000, 1 mm | 81 / 80 | 115 / 76 | 81 / 81 | 129 / 127 | 19 jumps, 10 of them in the first 2 s, the last at 11.1 s |
| 9 | 192.0 | F5000 arcs | 21 / 28 | 1 / 6 | 23 / 26 | 2 / 5 | none |

What this says:

- **The start is not the clunk.** Blocks 1, 2 and 9 start the same way (from a 1 s dwell, same
  acceleration, first move in +Y) with 27 to 31 % torque and 5 to 7 um following error.
- **It is not the Y mechanics**, at least not as the trigger: the same start is clean when no
  frame is late. Every start that Jon heard has a late frame in its first 0.4 s (block 4: at 0.82 s),
  and a late frame gives a 40 to 130 um jump and a torque spike to the drive's 80 % limit. That
  spike is the knock. Whether something also rattles mechanically when it is hit that hard is
  not checked.
- **The late frames cluster in the first second of a block of short lines**, which is when the
  interpreter refills an empty queue after the dwell. Blocks with no short lines have none.
- Y shows the jump more than X at the starts because the first moves are in +Y.
- Not checked: whether the agent's 2 Hz status poll or the signal logger add to the late sends
  (test 2 is the logger on/off comparison), and what in the servo cycle runs between wake and send.

Questions for the cloud agent:

1. What runs between the cycle's wake and the frame send, and grows with lines per second?
   Wake is on time, send is late.
2. Is 80 % torque on a single late frame acceptable, or should the drive interpolate / the
   following-error window or torque limit be looked at again with the stiffer Y gains?
3. Does the new build (`launch-jerk.sh`) change the send timing at all? That is test 5.

Not done: tests 2 and 3, section A and B of the ROADMAP machine tests, and pressing the
software E-stop switch (its input reads closed, nobody has seen it trip since the cable went back in).

## 1b. Runs 2 to 4: the jumps are late frames, fixed by `sync0Shift`; first jerk-limited run

Same program, same start point (G53 X136.12 Y129.92 Z0), recorder `scripts/jump_capture.py --blocks`.
Graphs of all of this: https://claude.ai/artifact/CpFAFd8qNYgSh7GQm88j7G (private to Jon).

| Run | Build, planner | `sync0Shift` | Jumps | Highest torque X / Y | Frames over 300 µs late (moving) | Latest frame | Recording |
|---|---|---|---|---|---|---|---|
| 1 | old tpnext, `PLANNER_TYPE = 0` | 300000 | 28 | 81 % / 81 % | 74 | 422 µs | `logs/clunk/20270101_214016_old_jumps*` |
| 2 | same, no status polling | 300000 | 31 | 81 % / 81 % | 68 | 419 µs | `logs/clunk/20270101_215244_old_logger_off_jumps*` |
| 3 (first try) | same | **600000** | none seen | 24 % / 38 % | not recorded | not recorded | only `logs/signals/20270101_221234_jump_test.ngc.*` (100 Hz) |
| 3 (repeat, after run 4) | same | 600000 | **0** | 25 % / 36 % | 54 | 398 µs | `logs/clunk/20270101_224308_old_shift600_jumps*` |
| 4 | **new jerk build**, `launch-jerk.sh` defaults (JERK 100000, TOL 0.01) | 600000 | **0** | 23 % / 32 % | 24 | 345 µs | `logs/clunk/20270101_222723_jerk100k_jumps*` |

"Late" here is not the report's "off time". It is how much later than usual the frame left inside
its cycle: the running sum of `send_ns - wake_ns`, minus its 2 s running median.

**Cause of the jumps (runs 1 and 2).**
- Every jump follows, by 3 cycles, a frame that left 314 to 422 µs late. The jump is speed × 1 ms:
  the drive took no new position that cycle and repeated the old one.
- Frames under about 300 µs late had no effect (several hundred of 200 to 300 µs in each run).
- 300 µs is `sync0Shift`: the drives take their target that long after the cycle starts.
- Run 2 was meant to have the signal logger off. It was still on (it re-arms after each program),
  so "does the logger cause the long cycles" is **still open**. Run 2 did remove my 2 Hz status
  polling, and that made no difference.
- In the worst cycle of run 2 the servo thread took 552 µs: motion-command-handler 205,
  motion-controller 205, lcec.read-all 84, lcec.write-all 81 (each its own maximum, not
  necessarily the same cycle). Usual total is about 40 µs.

**Fix (`ca9eed9`): `sync0Shift` 300000 → 600000 on all four drives**, marked
`REVERT: SYNC0 SHIFT` in `ethercat-conf.xml`. `refClockSyncCycles="-1"` (M2R) is untouched.
`ethercat config -v` shows SYNC0 shift 600000 on all four. First enable was staged by Jon: no hum,
jog and home normal.
- Run 3: Jon heard no clunk ("sounds clean"). LinuxCNC was closed before the 7-minute recorder
  finished, so there is no per-cycle recording. The 100 Hz signal log has no sample of drive
  following error over 8 µm (run 2's log has 101) and torque never passed 38 %.
- The repeat of run 3 is the proof with only the deadline changed: same build, same planner,
  same speeds per block as runs 1 and 2. 54 frames left more than 300 µs late while moving, the
  latest 398 µs, and none was followed by a jump (worst following-error step 1.8 µm). Servo
  thread worst 495 µs (motion-command-handler 216, motion-controller 180).
- Run 4 agrees: 24 frames left more than 300 µs late while moving, the latest
  345 µs, and none was followed by a jump (worst following-error step 1.4 µm).
- What this costs: every position takes effect 0.3 ms later, the same on all axes.
- What it does not fix: the long cycles themselves. A frame more than about 600 µs late would
  still be missed. Run 4 worst: servo thread 457 µs, motion-command-handler 154,
  motion-controller 129.

**Run 4, jerk limiting.** Jon ran `sudo make setuid` on `~/src/linuxcnc-tpnext-jerk`; first time
this build moved the machine. Started with `launch-jerk.sh` (4th axis bypass picked up:
`ethercat_mill_jerk_no4th.ini`).
- Commanded jerk, per axis, third difference of the 1 ms position command: peak 526,780 mm/s³
  on the old planner (99.9th percentile 370,143), peak 100,760 on the new one (99.9th 95,929).
  The limit was 100,000.
- Peak commanded acceleration is the same (1456 and 1469 mm/s², 0.15 g).
- Cost, average speed per block:

  | Block | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
  |---|---|---|---|---|---|---|---|---|---|
  | Old planner (mm/s) | 83 | 83 | 83 | 83 | 83 | 42 | 42 | 134 | 83 |
  | Jerk limited (mm/s) | 83 | 74 | 69 | 79 | 79 | 42 | 42 | 69 | 83 |

  Block 8 took 49.1 s instead of 25.3 s. Arcs (1, 9) and the slow blocks (6, 7) are unchanged.
- Runs 3 and 4 differ only in build and planner: the zero jumps belong to the deadline (run 3),
  the lower jerk and lower speed to the planner (run 4).

**Not done yet.**
- A run with LOG NEXT PROGRAM really off.
- Why some cycles take ten times the usual time.
- Jon has not yet pressed the software E-stop switch since the A cable went back in.

## 1c. The long cycles: one every 75 servo cycles, only while moving (cause: Probe Basic's redraw)

> **Added later by the cloud agent.** It is Probe Basic's 75 ms screen refresh. The step below that
> ruled out a user-space timer is wrong: 1000.8 us is the *median* wake time, and the clock correction
> flips each cycle between about 999.2 and 1001.0 us. Matched against the signal log's clock the
> cycle is 999.991 us, so 75 ms is 75.001 cycles. The signal logger runs on the screen thread, and its
> samples show that thread stuck for about 7 to 17 ms at each late frame (run 1: 83 % of 970 stalls have a
> late frame within 6 ms, 0 % half a period away). Test and settings: docs/PROBE_BASIC_UI.md, "Screen load".

Worked out from the four per-cycle recordings after the runs. Nothing was changed for this.
Every cycle more than 100 µs late, all four runs: `logs/clunk/20270101_long_cycles.csv.gz`
(columns: run, cycle, t_s, late_us, wake_off_us, speed_mm_s, line, line_changed_within_3_cycles,
moving). The full recordings (`*_jumps.npz`) stay on the mill PC (git-ignored, 7 MB each).

**What the data says.**
- **It is not the operating system.** The thread wakes on time (worst 52 to 60 µs off in every
  run). The frame is sent late because the servo cycle itself ran long.
- **Only while moving.** Late frames over 200 µs: run 1 734 moving / 1 idle, run 2 740 / 0,
  run 3 513 / 0, run 4 580 / 0. Runs 2 to 4 each include more than 200 s of idle, machine on.
- **Exactly periodic: every 75th servo cycle.** Every late frame over 200 µs sits at the same
  cycle count modulo 75 (peak at 35 in run 1, 71 in run 3, 22 in run 4, plus or minus 2; the
  offset differs per LinuxCNC start). Gaps between events are 75, 150, 225, 300 ms.
- **At that phase, a long cycle is the normal case.** While moving, the cycle at that phase is
  more than 100 µs late 61 to 78 % of the time (median 117 to 165 µs late). All other phases:
  1.5 %. While idle the same phase has median 0.
- Because it is locked to the servo cycle count for 7 minutes, it is counted in the realtime
  thread (a user-space timer would drift against the 1000.8 µs cycle).
- **Both builds have it** (old tpnext runs 1 to 3, new jerk build run 4), planner type 0 and 1.
- It grows with program lines per second, but arcs have it too. Run 3, events over 200 µs per
  second: arcs 0.7 and 1.4; 28 lines/s 2.0 and 3.1; 41 to 83 lines/s 2.2 to 3.3; 133 lines/s 6.2.
- Per-function worst times (`.tmax`, not per cycle): motion-command-handler about 200 µs and
  motion-controller about 200 µs in the old build, lcec.read-all and write-all about 80 and 70.
  Usual whole thread: 40 µs.

**Not known.** Which function takes the time in that cycle. The recorder has only the wake and
send times, not a time per function. Nothing in this config is set to 75 ms or 75 cycles
(searched the INI, HAL files and scripts).

**What would find it** (all motion-only, no cutting; block 8 of `jump_test.ngc` alone is enough):
1. Record each function's `.time` pin per cycle (`motion-command-handler.time`,
   `motion-controller.time`, `lcec.read-all.time`, `lcec.write-all.time`, and the rest of the
   servo thread) on the `sampler.1` channel of CYCLE TIMING CAPTURE. That names the function.
2. Then look in that function's source for a divider of 75, or for work that runs once per N
   cycles while a move is active (both source trees are on the PC: `~/src/linuxcnc-tpnext`,
   `~/src/linuxcnc-tpnext-jerk`).
3. Cheap checks on the way: the same run with LOG NEXT PROGRAM really off; with Probe Basic's
   status polling as the only client; on stock 2.9.8 (`launch.sh`) to see if tpnext brings it.

PC, for reference: i5-6500T, 4 cores, no hyperthreading, `isolcpus=3 intel_idle.max_cstate=0
processor.max_cstate=0`, governor performance, servo thread FIFO 98 on CPU 3, `ec_e1000e`.

## 2. Pull and merge

- `86c85be` -> merge `93eb1e9` (brings `4876020`, and the 2026-12-31 safety fixes from `d50067e`
  for the first time on this PC). No value in `linuxcnc.var` or `tool.tbl` changed; `4906` and
  `4907` added.
- The mill runs with the 4th axis motor unplugged. That work was local only until now, so four
  files conflicted; both sides were kept:
  - `launch-tpnext.sh`: the bypass now runs on `${MILL_INI:-ethercat_mill.ini}`, so it also
    applies to `launch-jerk.sh` and `launch-smooth.sh`.
  - `.gitignore`, `docs/CONFIG_TOUR.md`, `shop_hub.py` (home prompt and park after home).
- `scripts/no_4th_axis.py` now also handles `custom_stock.hal`; `launch.sh` stopped without it.
- **Not fixed, not tested:** `cmd_smooth.tcl` wires axis 3 (`unlinkp cia402.3.pos-cmd`,
  `a-amp-enable`, `cmdsmooth.0.*-3`). With the bypass on, the A lines are commented out of the
  HAL copy, so `launch-smooth.sh` and `SMOOTH_HZ` will probably stop at HAL load. Make it skip
  axis 3 when `[FOURTH_AXIS] ENABLED = 0`.
- Run on the machine so far: only `launch-tpnext.sh` (started, homed, ran this test).
  `launch.sh`, `launch-jerk.sh` and `launch-smooth.sh` were only checked for which config they pick.

## 3. `scripts/install-tpnext-jerk.sh`: four runs

It failed three times before it passed. All three are things the old build has fixed by hand
and never recorded; the fixes are in the scripts now.

| Run | Stopped at | Cause | Fix |
|---|---|---|---|
| 1 | 3/5, compiling `hal/utils/halsh.c`: `tclDecls.h: No such file` | No tcl8.6-dev on this PC. Headers are only in `$DEPS/usr/include/tcl8.6`; the old build's `Makefile.inc` has that `-I` added by hand, which `config.status --config` does not show | `790f709`: `CPATH` also has `$DEPS/usr/include/tcl8.6` |
| 2 | 3/5, linking: `libnml` undefined `xdr_*`; `_togl.so` `cannot find -lXmu` | `rpc/rpc.h` is found through `CPPFLAGS`, so configure skips its pkg-config branch and leaves `LIBTIRPC_LIBS` empty (old `Makefile.inc`: `-ltirpc` by hand). No `libXmu.so` here: `$DEPS` has a dangling link | `02544a4`: sets `LIBTIRPC_LIBS` after configure; links `mill-devlibs/libXmu.so` to the system `libXmu.so.6` |
| 3 | 5/5, all 7 simulations: `rtapi_task_start(): Operation not permitted` | The simulation runs before `sudo make setuid`. The user has rtprio 90 (`/etc/security/limits.d/99-djr_a6_autotune.conf`), so the newer rtapi_app's SCHED_FIFO probe succeeds, it chooses realtime, and the servo thread is refused | `2deca89`: `sim-test-drive-homing.sh` runs `ulimit -r 0` when rtapi_app is not setuid or setcap |
| 4 | passed | 7 of 7 simulations, `MILL_READY` = `eccc021da3` | |

- The old `Makefile.inc` also has `-Wl,-rpath` entries for `$DEPS` and its own `lib`. The new
  build does not need them: rtapi_app, milltask, halcmd, tpnextmod.so and libnml find every
  library without `LD_LIBRARY_PATH`. `02544a4` makes the script stop if rtapi_app would miss one.
- Worth adding: a preflight that test-compiles `<tcl.h>` and test-links `-ltirpc -lXmu` before
  the long build. `~/src/linuxcnc-tpnext-build-env.sh` on the PC is what the old build was made with.
- `sudo make setuid` was done on the new build later the same day (section 1b, run 4).
- `scripts/install-smoothing.sh`: `cmdsmooth.so` installed in both builds. Nothing loads it yet.
- Old build `~/src/linuxcnc-tpnext`: `grandixximo/linuxcnc` at `491ecb4e7b`, no tracked changes.
  Untracked: `ENABLE_HARDWARE_ACCESS.sh`, `include/`, `share/linuxcnc-ethercat/`, `src/include`
  (a link), a libtirpc-dev `.deb`. A copy of all of it is in `~/mill-backup-20270101-020211` on the PC.
