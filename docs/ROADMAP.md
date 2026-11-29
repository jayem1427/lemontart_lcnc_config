# Roadmap: branches waiting for the machine

**`dev-main` (2026-11-29): everything together, for testing as one machine.**
It is `dev-jerk-testing` (jerk limiting, servo tuning, drive homing on X and
Y, MQL, VISE STOP, everything done on the machine so far) + `dev-tab-hub` (the
MORE tab with Teach Points) + `fix-jog-after-job` (JOG UNSTICK) + torque limits
(`0x6072` = 80 % on every axis; [SERVO_TUNING.md](SERVO_TUNING.md#torque-limits)).
Not included: `dev-camera-probing`. `dev-teach-points` and `dev-drive-homing`
are covered by the above and were deleted.

What has been built but not yet run on the mill, in the order to test it, and
what is still only a plan. Written 2026-11-28. Update it when a branch is
merged or dropped.

Every branch below already contains the current `dev-jerk-testing` (drive
homing, MQL flow override), so each one is a complete config you can launch.

## Test order

| # | Branch | What it is | Moves the machine? | Needs |
|---|--------|------------|--------------------|-------|
| 1 | `fix-jog-after-job` | Clears the stuck jog flag so you can jog after a job without re-homing | No (HAL logic only) | Nothing |
| 2 | `dev-tab-hub` | MORE tab that holds extra tabs; Teach Points is its first page | No | Nothing |
| 3 | `dev-camera-probing` | Camera probe tab (overhead camera, fiducials, SIMULATE mode) + two guarded probe macros | Yes, probe moves. SIMULATE moves nothing | Nothing for SIMULATE; T99 for the macro tests; the webcam on the enclosure, 9 marks and `python3-opencv` for the rest |

`dev-teach-points` is the Teach Points tab on its own, as a top-level tab. Use
it instead of #2 if you do not want the hub. Do not merge both: they put the
same tab in two places.

Smallest and safest first. Each can be merged without the others.

### How to try one, and how to back out

```bash
cd ~/linuxcnc/configs/ethercat_mill
git fetch && git checkout <branch>        # try it
scripts/hal_dryrun.sh                     # optional: HAL loads? (LinuxCNC closed)
./launch-tpnext.sh
git checkout dev-jerk-testing             # back out: nothing else to undo
```

The launchers now delete leftover tab folders after a branch switch
(`scripts/clean_stale_tabs.sh`), so switching back and forth does not stop
Probe Basic from starting.

When a branch passes: `git checkout dev-jerk-testing && git merge <branch>`.

### 1. `fix-jog-after-job`

- Changes: one block in `custom.hal` (`REVERT: JOG UNSTICK`), a diagnostic
  script, docs.
- Before launching: `halcmd show pin motion.jog-stop` on the running tpnext
  build must list the pin. If it does not, LinuxCNC will not start on this
  branch: stay on `dev-jerk-testing` and say so.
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
- Test plan: steps 0 to 9 in [CAMERA_PROBING.md](CAMERA_PROBING.md#test-plan-on-the-machine).
  Step 0 is SIMULATE: the whole flow on the real screen with a pretend camera
  and machine, nothing moving. Steps 1 to 6 need no camera: they prove the
  macros in the air with a finger on the stylus. Steps 7 to 9 need the camera
  mounted and the marks on the table.
- 36 tests run off the machine (`python3 probe_basic/user_tabs/cam_probe/tests/run_all.py`).
- When the hub is in, this tab is a good candidate to live in MORE.

## Already on `dev-jerk-testing`, still not run on the machine

| Feature | Check |
|---------|-------|
| Vise Stop tab and renders | [VISE_STOP.md](VISE_STOP.md) |
| MQL down to 0.1 Hz | [COOLANT.md](COOLANT.md): slow-rate section |
| Launchers clean leftover tab folders | Switch branch, launch: a line `clean_stale_tabs: removed ...` in the terminal, Probe Basic starts |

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
