# Roadmap: what is waiting for the machine

**Working branch: `dev-main` (2026-11-29).** Everything tested together:
jerk limiting, servo tuning, drive homing on X, Y and Z, MQL, VISE STOP, the
MORE tab with Teach Points, JOG UNSTICK, and torque limits (`0x6072` = 80 % on
every axis; [SERVO_TUNING.md](SERVO_TUNING.md#torque-limits)). It replaces
`dev-jerk-testing`, `dev-tab-hub`, `fix-jog-after-job`, `dev-teach-points` and
`dev-drive-homing`, which were all merged into it and deleted on 2026-11-29
(`dev-jerk-testing`'s last commit was `a42ca8c`). `main` is the 2026-11-18
state and has none of this.

The one feature branch left is `dev-camera-probing` (based on the old
`dev-jerk-testing`, so it lacks the torque limits, the MORE tab and JOG
UNSTICK; merge `dev-main` into it before testing).

## Machine tests for the 2026-12-31 review

None of these have run on the machine. Do them in this order: no motion first,
then air moves, then cutting. Keep a hand on the E-stop from section B on. In the
air means the tool is well above the table and part.

Jerk limiting (`launch-jerk.sh`) has its own list in
[JERK_LIMITING.md](JERK_LIMITING.md#next-mill-session). Its tests 1 to 3 need nothing
installed and can come first. Do the rest after this one.

The vibration filter (`launch-smooth.sh`) has [seven steps](JERK_LIMITING.md#vibration-filter). It
needs no new LinuxCNC build, so it can go before the jerk limiting build. While LinuxCNC runs, also
save the output of `scripts/read_drive_filters.sh` (it only reads).

### A. No motion

| What to do | What must happen | Issue |
|------------|------------------|-------|
| With LinuxCNC closed, pull. Check `linuxcnc.var` has a `4906` line | The line is there, value 0 | |
| `./launch.sh` (stock LinuxCNC; needs `install-drive-homing.sh stock` once), Machine On | It starts and jogs | #68 |
| Before REF ALL press PARK, then pendant Safe-Z | "Home X Y Z first", nothing moves | |
| MDI `o<laser_length> call` | "Laser not connected", nothing moves | #72 |
| `M3 S6000`, Servo Tuning APPLY. Then `M5` | APPLY is refused while the spindle is on | |
| Press a probe button with a rotated G54 (`G10 L2 P1 R1`), then in `G20`. Set `R0` and `G21` after | A message each time, no motion | |
| Laser stays unplugged: open the Laser tab (if unhidden) and press a measure button | Refused with the same message | #72 |

### B. Air moves, hand on the E-stop

| What to do | What must happen | Issue |
|------------|------------------|-------|
| Spindle at low rpm, close Probe Basic | The spindle stops | |
| Home. MDI `G53 G0 Z5` | Refused. Z stops 1 mm above zero once homed | #69 |
| Jog Z low with X in clear view, press pendant Safe-Z, then W-Home | Safe-Z: Z only goes to the top. W-Home: Z to the top, then work X0 Y0 | |
| In Manual, MQL APPLY, then jog. Then a Teach Points GO TO | The move completes, the mode returns to Manual, jog works | #78 |
| Measured tool loaded, Z jogged down, MDI `T<n> M600` with the same tool | Z goes to the top only, no probe | |
| M600 for another tool, press Stop during the seek, run it again, then once more | The second run measures again, the third skips | |
| Measure a known tool | Length within 0.05 mm of the old table value | |
| PROBE POSITION ONLY on, probe a boss, block or bore you have miked. No recalibration needed | Width within a few hundredths. About 0.14 mm too big (boss) or too small (bore) means `#3032` = 0.0343 has the wrong sign | #88 |
| Set `PARK_AFTER_HOME = 1` with room to move, restart, REF ALL. Set it back to 0 if unwanted | Z up, then XY to the job park, once | #83 |
| MDI `o<unload_spindle> call`, then run a short program | The signal log is named after the program | #85 |
| Air program with the spindle on, `halcmd setp stall-x-cmp.max 1` while X moves. Set `33` back | One X torque warning, the feed carries on | #79 |
| Run `scripts/stall_guard.py --selftest` and `--check`. In an air program with the spindle on, `halcmd setp stall-z-cmp.min 100`, press STOP during the slow lift. Set `-30` back | Z stays where STOP was pressed, no rapid, spindle off | |
| Servo tuning on X, then ABORT mid-stroke. Then Z: read the dialog first | X: nothing moves again, gains restored. Z: the dialog says DOWN | |
| Inertia on Z, or ONE-CLICK Z, only with 20 mm clear under the tool | Z never goes above `G53 Z0` | |

### C. Cutting and air cutting

| What to do | What must happen | Issue |
|------------|------------------|-------|
| One 2-tool test join in DJR Batch Post. Run it in air first | A `G90 G53 G0 Z0.` line follows the first `M600`, Z goes up before the first XY move | |
| Air cut with the spindle on. Unplug the RS485 cable, hand on the E-stop | In about 6 s the feed holds and at-speed goes false. **The spindle keeps turning**: stop it with the E-stop or the VFD | #67 |
| A real job | No false stall guard warning or stop | |

## Test order

| # | What | Where | Moves the machine? | Needs |
|---|------|-------|--------------------|-------|
| 1 | JOG UNSTICK: jog after a job without re-homing | `dev-main` | No (HAL logic only) | Nothing |
| 2 | MORE tab with Teach Points | `dev-main` | No | Nothing |
| 3 | Torque limits 80 % | `dev-main` | Yes: full-speed rapids in the air | Hand on the E-stop; see SERVO_TUNING.md |
| 4 | Park after job (issue #76): post setting + `park_after_job.ngc`, JOB PARK teach point ([CAM.md](CAM.md)) | `dev-main` | Yes: XY rapid at the end of a job | Reload the post in Fusion |
| 5 | Teach Points GO TO XY / GO TO Z and the H67 LEFT fixture; VISE ZERO wizard ([VISE_ZERO.md](VISE_ZERO.md)) | `dev-main` | Yes: rapids to taught spots, Z feeds, probing | T99, a 1-2-3 block; try GO TO buttons in the air first |
| 6 | Camera probe tab (overhead camera, fiducials, SIMULATE mode) + two guarded probe macros | `dev-camera-probing` | Yes, probe moves. SIMULATE moves nothing | Nothing for SIMULATE; T99 for the macro tests; the webcam on the enclosure, 9 marks and `python3-opencv` for the rest |
| 7 | WCS guard (issue #81): banner with the program's offsets and their values; flashing red for no offset / unset offset, steady red for a mismatch ([PROBE_BASIC_UI.md](PROBE_BASIC_UI.md#wcs-guard)) | merged into `dev-main` 2026-12-24 | **Mismatch banner passed 2026-12-24** (Jon loaded a program with the wrong WCS active) | Load a G54 program with G55 active (steady red, values shown), MDI `G54` (clears), load a program with no G5x (flashing red), tap to hide |

### How to try one, and how to back out

```bash
cd ~/linuxcnc/configs/ethercat_mill
git fetch && git checkout <branch>        # try it
scripts/hal_dryrun.sh                     # optional: HAL loads? (LinuxCNC closed)
./launch-tpnext.sh
git checkout dev-main                     # back out: nothing else to undo
```

The launchers now delete leftover tab folders after a branch switch
(`scripts/clean_stale_tabs.sh`), so switching back and forth does not stop
Probe Basic from starting.

When a branch passes: `git checkout dev-main && git merge <branch>`.

### 1. `fix-jog-after-job`

- Changes: one block in `custom.hal` (`REVERT: JOG UNSTICK`), a diagnostic
  script, docs.
- Before launching: `halcmd show pin motion.jog-stop` on the running tpnext
  build must list the pin. If it does not, LinuxCNC will not start on this
  branch: delete the JOG UNSTICK block and say so.
- Tests: five steps in [CONFIG_TOUR.md](CONFIG_TOUR.md#jog-unstick).
- Not proven: *how* the flag gets stuck. If the problem comes back, run
  `scripts/jog_stuck_check.sh` before touching anything and keep the output.

### 2. `dev-tab-hub`

- Changes: `user_tabs/shop_hub/` (tab title MORE), `hub_tabs/teach_points/`,
  docs. None of the existing tabs are touched.
- Look for: MORE appears in the tab bar; Teach Points opens inside it and is
  readable at the reduced height; values match what you know (setter position,
  spindle nose zero, work offsets); the active offset is green; REFRESH works.
- Known: the vise work offset `#5586` reads 0 in the repo's `linuxcnc.var`.
- Decide after seeing it: which other tabs, if any, move into MORE
  ([PROBE_BASIC_UI.md](PROBE_BASIC_UI.md#more-tabs-the-more-hub)).

### 3. `dev-camera-probing`

- Changes: `user_tabs/cam_probe/`, `cam_probe_xy.ngc`, `cam_probe_z.ngc`,
  `num_aio=8` in `ethercat_mill.hal`, docs.
- Test plan: steps 0 to 9 in `docs/CAMERA_PROBING.md`, on that branch.
  Step 0 is SIMULATE: the whole flow on the real screen with a pretend camera
  and machine, nothing moving. Steps 1 to 6 need no camera: they prove the
  macros in the air with a finger on the stylus. Steps 7 to 9 need the camera
  mounted and the marks on the table.
- 36 tests run off the machine (`python3 probe_basic/user_tabs/cam_probe/tests/run_all.py`).
- When the hub is in, this tab is a good candidate to live in MORE.

## Already on `dev-main`, still not run on the machine

| Feature | Check |
|---------|-------|
| Vise Stop tab and renders | [VISE_STOP.md](VISE_STOP.md) |
| MQL down to 0.1 Hz | [COOLANT.md](COOLANT.md): slow-rate section |
| Launchers clean leftover tab folders | Switch branch, launch: a line `clean_stale_tabs: removed ...` in the terminal, Probe Basic starts |
| ~~EtherCAT bus loss → E-stop (#65)~~ **passed 2026-12-07** | Cable pulled at the last drive with LinuxCNC up: E-stop. Coming back without a restart was not pursued (Jon: a real bus loss warrants a full restart). The Y drive kept a latched `0x8700` afterwards, now handled by `drive_faults.hal`. Not repeated at the first drive |
| Any VFD fault → E-stop (#67, part 1) | Spindle running, trip the VFD with any fault other than 64/92 (or the VFD's own stop/fault test): LinuxCNC E-stops. Start-up with a stale fault on the VFD E-stops once, by design |
| Stock launcher (#68) | `./launch.sh` (Desktop "Launch_Mill") reaches Machine On and jogs. Needs `scripts/install-drive-homing.sh stock` once. It could not start at all until 2026-12-31 |
| ~~M600 always probes from G53 Z0 (#66)~~ **closed 2026-12-08 without a machine test** (Jon re-measures every tool after loading it, so stored lengths are not relied on) | Not run: PROBE SPINDLE NOSE ZERO once (it goes up to Z0 first), then re-measure **every** tool, T99 included, and check one against a known length. A low Z taught with SET TOOL TOUCH OFF POS no longer changes the result |
| ~~Tool-change ABORT (#73)~~ **passed 2026-12-08** | ABORT pressed in the dialog while loading T3 from the tool panel: nothing moved toward the setter, the GUI stayed responsive, the machine stayed parked at the tool-load spot, enabled, with the M6 request released and T3 not loaded |
| Laser Setter LED (#70), atomic var writes (#71) | LED follows the beam with the tab open; `top` shows no `halcmd` processes with Probe Basic idle. CAPTURE / CALIBRATE and Vise Stop SAVE still update `linuxcnc.var` |
| Metrology macros keep `#3030` (#74) | Abort `probe_z_repeat_stats` mid-run: `#3030` unchanged |
| ~~Duty clamp (#75)~~ **passed 2026-12-07** | `M201 P10 Q150` commands 100 % (the macro clamps), and with FLOW OVERRIDE forced to 200 % `limit1.5` held the duty fraction at 1.0 (raw 2.0) |
| Stall guard (2026-12-21) | `scripts/stall_guard.py --selftest`, `--check` and `--replay` pass offline. It has never been loaded on the machine. In order: (1) `scripts/hal_dryrun.sh` with LinuxCNC closed; (2) LinuxCNC starts; (3) an air-cut program with the spindle on runs with no message; (4) `halcmd setp stall-z-cmp.min 100` during it shows the warning and adds a row to `logs/stall_guard.csv`, feed carries on; set it back to `-30`; (5) stop the program, `halcmd setp stall-hold.in-3 1`, repeat step 4: the feed stops with the spindle turning, STOP clears it; (6) a real job in warn only with no false warning, STOP was made the default on 2026-12-22 at Jon's request, before steps 2–6 were run, so step 3 and 4 now stop the feed instead of only warning. **Checks 3 (VFD) and 4 (X/Y torque) added 2026-12-31**, see [SPINDLE.md](SPINDLE.md#stall-guard). **Retract added 2026-12-22** (abort + lift Z to G53 Z0, `REVERT: STALL RETRACT`, offline tests in `--selftest`): in step 5 also check the job aborts, Z lifts 5 mm slowly then rapids to the top, X/Y stay put, the spindle stops, and the mode is Manual afterwards. Test it in air first: tool well above the part, spindle on at low rpm (the guard ignores moves with the spindle off), a slow G1 program, then `halcmd setp stall-z-cmp.min 100` trips it at once |
| Drive fault log + reset on E-stop reset (2026-12-07) | `scripts/drive_fault_log.py --selftest` passes; start-up blips were seen and are filtered; a manual pulse on `cia402.1.fault-reset` cleared a real `0x8700`. **Not yet seen end to end:** a real fault → row in `logs/drive_faults.csv` → E-stop reset clears it |

## Found and fixed while reviewing these branches

Each of these would have shown up on the machine as a confusing fault.

| Where | Problem | Fix |
|-------|---------|-----|
| Jog unstick | LinuxCNC only acts on `motion.jog-stop` while spindle override is enabled (its code tests that bit) | Documented; nothing here uses `M51 P0` |
| Jog unstick | `halui.mode.is-manual` lags a real switch to Manual, so a jog started at once could be cancelled | Delay raised from 0.5 s to 1 s |
| Teach Points | `linuxcnc.var` is only saved on a mode change, abort or exit, not when an MDI macro ends, so fresh values could show stale | REFRESH asks LinuxCNC to save first |
| Teach Points | Home row described switch homing after X and Y moved to index homing | Reads `DRIVE_HOME_ENABLE` and the park position from the INI |
| Camera probe | Stylus radius applied along the probing direction gives a cosine error on a rotated part | Fit the stylus centres, then take the radius off along the fitted side |
| Camera probe | A probe that never trips would be driven into the part | Finger tap on the stylus required before any job |
| Camera probe | A rotated work offset would turn relative probe moves | Macros turn the direction back by the active R; the tab checks every trip lies on its planned line |
| Camera probe | A stale result from the previous hit could be taken for the new one | Each hit has its own number, written to `M68 E7` only on a clean finish |
| All tabs | Leftover `__pycache__` folder after a branch switch stops Probe Basic | `scripts/clean_stale_tabs.sh`, run by both launchers |

## Still only plans

| Plan | State | Waiting on |
|------|-------|------------|
| Camera probing: bores and single edges, automatic outline, automatic fiducial finding, PARK button | Listed in CAMERA_PROBING.md, not started | Phase 1 working on the machine |
| MQL ml/h readout from frequency and duty | Formula needs two measured points | The P/Q settings of the 3 mL in 3 min 27 s run, and one more timed run at a different setting |
| Oscillation guard | Planned in OSCILLATION_GUARD.md | Separate work |

## Decided

- Camera: Logitech webcam fixed on top of the enclosure, so fiducials (2026-11-28).
- Thinnest vacuum-table stock is 1/8 in: edge probing works, no camera-only mode needed.
- MetalMusings/ecat issue: not posting.

## Questions only you can answer

1. Hub or no hub, once you have seen MORE on the real screen.
2. Where the nine fiducial marks go, and whether to make them permanent
   (spot-drilled dimples) or tape.
