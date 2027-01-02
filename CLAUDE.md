# CLAUDE.md — Lemontart EtherCAT mill (LinuxCNC + Probe Basic)

Working notes for AI agents, distilled from ~60 Cursor chats (May–Nov 2026). It
covers how Jon likes to work, the safety rules that were learned the hard way,
and the machine facts that keep getting re-derived. The full narrative and
postmortems are in [docs/CURSOR_HISTORY.md](docs/CURSOR_HISTORY.md). The raw
transcripts are local only, in `.cursor-history/` (gitignored). Docs index:
[docs/README.md](docs/README.md).

The docs are one topic per page (SETUP, HARDWARE, CONFIG_TOUR, TOOL_CHANGE,
SPINDLE, COOLANT, MODBUS, SERVO_TUNING, …). When you change behaviour, update
the page that owns that topic rather than adding a new doc, and add symptoms
you hit to `docs/TROUBLESHOOTING.md`. Write for someone copying this setup to
their own machine: plain language, short sections, real values from the config.

## Working with Jon

- **Do it, test it, report in one line.** Keep the talk short. If something
  won't work, say so plainly instead of handing over several things to try. Don't
  take credit for things he did himself.
- **Read before you ask.** Pin maps, DB15 pinouts and wiring tables are in
  `README.md`, `docs/`, and the HAL comments. He gets annoyed when you ask
  for something that's already documented.
- **"Figure out why" means investigate only.** Change files only when he says
  to apply, fix, implement, or do it. One agent edited files when it was only
  asked to diagnose, guessed wrong, and was told to revert. After that, the
  rule is to diagnose first.
- **Don't move or rename his files** (macros, G-code, docs) unless he asks.
- **Restore before you reinvent.** If he says "this worked a few days ago",
  look in git history and restore that logic. Don't design a new approach.
- **Rollbacks are normal.** He often says "roll back to last night" or "revert
  to the last stable commit". Do it with git, say which commit you landed on,
  and don't force-push unless he asks. **Never check out `main`**, or any commit
  older than 2026-12-07, on this machine: the home switches have been rewired and
  moved since.
- **Make features easy to switch off.** Mark them with clear `REVERT:` / START–END
  comment blocks.
- **Keep the UI quiet.** No chatty `(DEBUG, …)` popups during normal runs. Keep
  only the failure messages.
- **Git:** commit messages describe what changed. Don't open PRs ("just commit
  to the branch"). Push only when he asks, which he does often. **Push with
  `scripts/push.sh`**: it commits the new job logs first (and moves profane-named
  ones to `logs/.held_back/`), then pushes. Document changes
  in `README.md` / `docs/` as part of the same change ("document it well").
- He'll name the model or agent he's talking to (opus, grok, fable, composer,
  codex). That's just how he talks and doesn't mean anything for the work.
- `sudo` needs his password. Give him the exact command for his own terminal and
  don't try to get around the prompt.

## Hard safety rules (each one came from a real incident)

1. **Never command a guessed rapid near the toolsetter or laser.** If a position
   (`#5181–5183`, beam XY) is unset, stay at `G53 Z0` and probe down with
   G38. One invented setter-Z rapid crashed into the plate, and a mirrored-start
   `G0` hit the laser body.
2. **Never send a probe target above `G53 Z0`.** Z soft max is above home,
   so an unclamped target drives Z into the hard stop.
3. **Seeks must be closed-loop.** Use G38 so motion stops on the signal.
   An open-loop `G1` step-seek that ignored the beam had to be E-stopped.
4. **Never use `HOME_ABSOLUTE_ENCODER = 1` to get a "no-motion REF".** It caused
   a Y runaway. For home-in-place, set SEARCH, LATCH and FINAL velocities and
   `HOME_OFFSET` all to 0.
5. **No motion in `on_abort.ngc`.** E-stop runs it while motion is disabled
   ("need to be enabled…"). Park moves belong in the tool-change ABORT button path.
6. **Drive gains (C00/C01 SDOs) don't go in `ethercat-conf.xml`.** They
   overwrite bench tuning every time LinuxCNC starts, and Jon lost work to this
   twice. The only exceptions he approved are `0x2001:0x11 = 3` (speed
   observer), the 6065/6066 fault windows, and the 6072 torque limits (2026-11-29,
   branch `dev-main`: 80 % on every axis).
7. **DC clock mode is M2R (`refClockSyncCycles="-1"`).** R2M made the whole
   machine vibrate violently on enable.
8. **Before any `net`/`setp` change, check who already owns the pin or signal**
   (`grep -n` across every HAL file). See the HAL skill.

## Stack and paths

| Item | Value |
|---|---|
| Config repo | `/home/jon/linuxcnc/configs/ethercat_mill` → GitHub `jayem1427/lemontart_lcnc_config` (older Cursor paths say `~/Desktop/ethercat_mill`) |
| Branches | **Work on `dev-main`** (2026-11-29): it merged `dev-jerk-testing`, `dev-tab-hub`, `fix-jog-after-job`, `dev-teach-points` and `dev-drive-homing`, which were then deleted (`dev-jerk-testing` ended at `a42ca8c`). `main` is the 2026-11-18 state. Feature branch waiting for a machine test: `dev-camera-probing` (merge `dev-main` into it first). `dev-no-limit-switches` is a local WIP snapshot. Old work is in `archive/*` tags. **Never check out `main`** or anything before 2026-12-07 on this machine. Status: `docs/ROADMAP.md` |
| LinuxCNC | stock apt **2.9.8** (`launch.sh`, Desktop "Launch_Mill") **and** experimental **tpnext-ma** run-in-place build at `~/src/linuxcnc-tpnext` (`launch-tpnext.sh`, Desktop "EtherCAT Mill (tpnext / jerk)") |
| OS / RT | Debian, PREEMPT_RT kernel 6.12.x-rt |
| UI | Probe Basic 0.6.6 / QtPyVCP 5.1.0 (Debian pkg). Log: `~/qtpyvcp.log` |
| EtherCAT | IgH master 1.6.8 + linuxcnc-ethercat **v1.41.0** built from source in `~/linuxcnc-ethercat` (`dev-drive-homing` needs a newer lcec, see `docs/DRIVE_HOMING.md`). **Native `ec_e1000e` driver** on the onboard I219-LM since 2026-11-28 (was `generic`; backup `/etc/ethercat.conf.bak-generic`). Switch drivers with stop → rmmod → edit → start, never `restart`. CPU governor `performance` via `cpu-performance.service`. Details: `docs/SETUP.md#ethercat-driver-and-timing` |
| Scripts vs tpnext | With the tpnext build running, any terminal `halcmd` / `import linuxcnc` needs `source ~/src/linuxcnc-tpnext/scripts/rip-environment` first (else "HAL version code mismatch", stat all zeros) |
| Drives | 4× StepperOnline **A6-EC** (CiA402 CSP, `6060=8`), firmware `AS715N_sAxis_V0.10`, 17-bit encoders. **Every SDO write is stored to drive EEPROM** (C13.10 `0x2013:11` = 1 on all four): APPLY/one-click persist across power cycles; undo = LOAD backup preset + APPLY |
| Spindle | H100 VFD over Modbus (`h100.mb2hal`), max 24 000 RPM. Own **CH340** USB-RS485 adapter, 38400 8N1 slave 1 |
| Coolant | Microject PWM MQL board over Modbus (`microject.mb2hal`, `coolant.hal`). Own **FTDI** adapter, 19200 8E1 slave 8. Both `.mb2hal` files use `/dev/serial/by-id/` paths |
| Pendant | XHC WHB04B-6 wireless (`xhc-whb04b-6.hal`, `-HsfB`) |
| G-code folder | `PROGRAM_PREFIX = /home/jon/linuxcnc/nc_files` (outside the repo, synced to "workShopPC" via Syncthing). The repo's `nc_files/` is **not** what LinuxCNC opens |
| CAM post | Fusion `post-processor/linuxcnc-djr.cps` (emits `T<n> M600`, G94 header) |

## Machine facts

- **Joints:** 0=X, 1=Y, 2=Z, 3=A (A is mechanically unconnected, homes in place).
  EtherCAT slave N drives joint N.
- **A motor unplugged since 2026-12-29:** `[FOURTH_AXIS] ENABLED = 0` in `ethercat_mill.ini`. The
  launchers start generated `*_no4th` copies (`scripts/no_4th_axis.py`); edit the originals.
  Since 2026-12-30 the A drive's EtherCAT cable is back in and `CABLE = 1`: the drive is on the bus
  for its inputs only, so the software E-stop switch works (never enabled; its encoder alarm is
  normal). With `CABLE = 0` (cable out) **the switch is dead.** Back to normal: `ENABLED = 1`.
  [docs/CONFIG_TOUR.md](docs/CONFIG_TOUR.md#running-without-the-4th-axis)
- **SCALE:** XYZ `13107.2` counts/mm (131072 counts/rev ÷ 10 mm ballscrew), A
  `364.0889` counts/°. 1 count ≈ 76 nm, and 0.1 mm = 1311 counts. lcec's `cia402`
  component scales it (`cia402.N.pos-scale` = `[JOINT_N]SCALE`).
- **Limits:** X −254…370, Y −254…308, Z −203.2…400 (raised from 3.048 so you can
  jog unhomed; once Z is homed its top limit is 1 mm, #69). Velocity XY 500 mm/s (30 m/min), Z 166.7 mm/s.
- **Accel/jerk (tpnext branch):** 1471 mm/s² (0.15 g) on XYZ since 2026-12-23 (was 6865 = 0.7 g). **Jerk limiting is off by default since
  2026-12-22** (`PLANNER_TYPE = 0`, trapezoidal; Jon's choice). The jerk values stay set,
  30 000 mm/s³ on all axes, for when it's switched back to 1. Keep X and Y jerk equal so arcs feed evenly. On the
  tpnext build these are live pins (`ini.traj_planner_type`,
  `ini.<x|y|z>.max_jerk`); change them with `halcmd setp` and no relaunch. `ini.N.max_jerk` and
  `ini.traj_max_jerk` don't change coordinated moves, and setting the latter to 0 switches jerk limiting off for good.
  **`launch-jerk.sh`** (2026-12-31, simulation only so far) starts with jerk limiting on, 100 000 mm/s³ and
  `G64 P0.01 Q0` (without Q0 the interpreter merges short lines and the error can be 2×P), on a separate build in `~/src/linuxcnc-tpnext-jerk`. See `docs/JERK_LIMITING.md`
  ("Next mill session" is the ordered test list). That build's interpreter asks previews for tools by number:
  `shop_hub/preview_tools.py` adapts QtPyVCP. `sampler.1` + `cap-wake`/`cap-send` (`custom.hal`) belong to
  `scripts/jump_capture.py`; `sampler.0` stays the tuner's. Both are on the one `loadrt sampler` line.
  **`launch-smooth.sh`** (2027-01-01, simulation only) runs the normal tpnext build with `cmdsmooth`, a moving
  average between `joint.N.motor-pos-cmd` and `cia402.N.pos-cmd` (`cmd_smooth.tcl`, `components/cmdsmooth.comp`,
  `scripts/install-smoothing.sh`). With it `cia402.N.pos-cmd` is on `<axis>-pos-smooth-cmd`; homing, tuner and
  recorder keep the raw `<axis>-pos-float-cmd`. It filters only between `M203 P1` and `M203 P0` (`m203.ngc`,
  `motion.digital-out-03`, `smooth-latch`), because it makes a D6 bore at F3000 0.044 mm small. Post option `roughingFilter`, default off.
  `SMOOTH_KEEP=1` (pin `keep-path`) keeps arcs to size, for testing finishes. `CHAIN=30 ./launch-jerk.sh` smooths short lines
  (`patches/tpnext-short-lines.patch`). What is still missing next to industrial controls: `docs/JERK_LIMITING.md`, "The gaps".
  tpnext needs `initf lcec.activate servo-thread` in HAL.
- **2.9.8 trajectory planner quirk:** with G64 blending, stop-to-stop moves only get **half** of
  `MAX_ACCELERATION` (LinuxCNC #4220), so a 100 mm move tops out around 23 m/min.
  Put `G61` in test programs. Jogging gets full acceleration.
- **Following error is split on purpose.** LinuxCNC `FERROR 1270 / MIN_FERROR 254` is
  effectively off. The drive enforces it: `6065 = 0.5 mm` (6554 counts; A widened to 3641 counts = 10° while unconnected, normally 182) and
  `6066 = 250 ms` → Er47.0 → `amp-fault-in`. The tuning tools raise 6065
  temporarily (inertia ID 2.0, one-click 1.0) and restore it in a `finally` block.
- **Digital inputs:** lcec reads raw DI from PDO `0x2040:05` → `lcec.0.N.di-1..5`
  (only di-1…5 exist). Drive DI functions are cleared with `0x2004:01/05/09/0d/11 = 0`,
  except the three home inputs (function 5).
  DB15/CN1: DI1=pin 10, DI2=9, DI3=8, DI4=7 (TouchProbe2), DI5=11 (TouchProbe1),
  COM=13, +24 V=15. Check NPN vs PNP wiring (GND+SIG vs 24V+SIG).
- **Current DI map** (`ethercat_mill.hal`; Y/Z short cleared and Z re-wired 2026-12-07):

  | Function | Pin | Notes |
  |---|---|---|
  | X home | `lcec.0.0.di-2` | debounce 5 ms |
  | X limit (both ends) | `lcec.0.0.di-5` | suppressed while X homes |
  | Y limit | `lcec.0.0.di-1` | took over the former Z− limit input |
  | Y home | `lcec.0.1.di-4` | 8 ms debounce; signal still named `yz-home`; Y drive DI4 function 5 |
  | Z home | `lcec.0.2.di-2` | own wire, CN1 pin 9; 5 ms debounce; Z drive DI2 function 5. Slave 2 COM (pin 13) must be at +24 V |
  | Z− limit | — | disabled (no free DI) |
  | Touch probe (T99) | `lcec.0.1.di-2` | swapped in HAL, not rewired |
  | Contact toolsetter | `lcec.0.1.di-5` | |
  | Laser DS-5V-M beam | `lcec.0.2.di-5` | TRUE = blocked. **Disconnected 2026-12-07** |
  | Software E-stop (NC) | `lcec.0.3.di-1` | gates `emc-enable-in` |

- **Homing:** REF ALL runs Z(seq 0) → X(1) → Y(2) → A(3, in place). X, Y and Z are
  homed by their drives (methods 5, 5, 3; `HOME_OFFSET` −3.5782 / 8.5167 / −5.0130)
  through `cia402_homecomp` and lcec `cia402`. Y and Z have separate switches since
  2026-12-07. A Y or Z drive home that starts on its own switch is aborted by HAL
  ("drive fault", no motion). `DRIVE_HOME_ENABLE = 0` with search/latch velocity 0
  homes a joint in place: change the three together. On switch homing, only home Y
  from above Y 5. `NO_FORCE_HOMING = 1` (Jon wants to be able to jog unhomed) and
  `HOME_IGNORE_LIMITS=YES`. The pendant MPG is wired to both joint and axis jog
  pins. `HOME_IS_SHARED=1` broke Z. See `docs/DRIVE_HOMING.md`.
- **Probe routing:** `halui.tool.number == 99` (`comp.0`) → touch probe only.
  Any other tool → toolsetter only. `M62 P0` switches `motion.probe-input` over to the laser
  for G38, and `M63 P0` restores it. Wrap **only** the G38 moves in M62.
- **Tool change:** `REMAP=M600` runs `tool_touch_off.ngc` (TooTall18T-derived). It parks at
  **G53 X289.5 Y29.1388 Z0** (moved 2026-12-23, was X270 Y100; also in `abort_tool_change.ngc` and `unload_spindle.ngc`), shows a custom OK dialog (green Resume / red ABORT),
  then probes on the setter at `#5181–5183`. If the same tool is already in the
  spindle with a known length it only lifts Z, applies `G43` and returns (not if
  `#4906` says its last measurement did not finish). It refuses unhomed or in G20. Built-in M6 motion is off. Tool-length Z must come out positive.
- **Spindle:** M3/M4 are swapped in `custom.hal` (VFD wiring). On this machine
  G-code `M3` means VFD reverse.
- **Coolant (MQL):** `M201 P<Hz 0.1–50> Q<duty 0–100> R<psi, stored only>`, `M202`
  applies the all-tools recipe, `M8`/`M9` turn it on/off. There's a Probe Basic tab in `user_tabs/mql_control/`.
  **Every tool uses MQL and presets aren't tied to tools** (2026-11-28): `[PRESET <name>]`
  sections in `probe_basic/coolant_tools.ini` are plain formulas; M202 gives any tool what
  `[DEFAULT]` says (its numbers, or `PRESET = <name>`). Don't show or build per-tool preset
  lists in the UI. The only `[T<n>]` exception is T99 (probe) → Dry. To change flow mid-program
  the tab has **FLOW OVERRIDE** (0–300 %, like feed override): it `halcmd setp`s the duty gain
  `mult2.16.in1` (0.01 = 100 %) in `coolant.hal`, so don't net or re-setp that pin elsewhere. Matching presets to
  Fusion operations is still to do (Jon will reconcile it).
  The python remap is imported at LinuxCNC start, so changes to
  `coolant_profiles.py` / `coolant_remap.py` need a LinuxCNC restart. Edits to the ini don't.
- **Key params:** `#3004–3039` are probe/toolsetter settings (`#3014=99` is the probe tool),
  `#5181–5183` is the setter position, `#5501/5502` beam XY, `#5503` probe RPM, `#5516` beam
  width cal, `#5517` master pin, `#5518` reverse-spindle flag, `#5580–5587` vise stop (docs/VISE_STOP.md), `#5590–5592` fixture H67 LEFT (docs/TEACH_POINTS.md), `#5593–5595` job park (docs/CAM.md), `#5596–5598` fixture INCEPTION, `#4907` MQL off during M600 (1 = off; MQL tab STOP IN TOOL CHANGE), `#4906` = the tool number while its length measurement is unfinished (0 = none). Don't use `#5599`: it is LinuxCNC's own DEBUG on/off flag and is reset to 1 at every start. No free 5xxx user params left, `#4901–4905` VISE ZERO wizard results (docs/VISE_ZERO.md). Max user param is **5599**.
  `linuxcnc.var` is **tracked in git** and must stay sorted ascending.

## LinuxCNC rules that bit us (details in the skills)

- **HAL** → `docs/agent-skills/linuxcnc-hal-edits/SKILL.md`: count=/names= mixing,
  one writer per signal, bit vs float types, TWOPASS load order, component inventory.
- **NGC / INI / remap** → `docs/agent-skills/linuxcnc-ngc-macros/SKILL.md`: nested
  comments, ASCII + LF only, G53 only with G0/G1, startup-code limits, the M100–199
  remap restriction, frozen `#<_hal[]>`.
- **Probe Basic:** it loads *every* folder in `probe_basic/user_tabs/`. Leftover tab dirs
  that only contain `__pycache__` (after a branch switch) crash PB; both launchers run
  `scripts/clean_stale_tabs.sh` to remove them.
  Don't `deleteLater()` QtPyVCP `MDIButton`s. Use standard checkable Qt buttons
  instead of custom click logic. Don't block the Qt thread. The font family is `BebasKai`
  (no space). PB's own dark background is `#2e3436` (panels `#363b3d`), but
  for new tabs Jon prefers the **CONVERSATIONAL page look**: page `#818584`,
  panels with the conversational gradient (`rgb(81,86,85)`→`rgb(109,115,118)`)
  and a 2 px black border (see `vise_stop.qss`).
- **In-process HAL reads:** `hal.get_value` only works on the thread that created
  the component, and it returns NaN for some pins (e.g. `joint.N.f-error`). Read the raw
  `lcec.0.N.*-fb` pins through `a6_servo_tune`'s component, and get host values from
  `linuxcnc.stat`. Don't run a `halcmd` subprocess per sample.
- **Startup noise you can ignore:** the Qt segfault in `QPlainTextEdit::focusOutEvent`
  on exit, "Failed to get reference clock time", and mb2hal transaction errors at shutdown.
- **Any process that imports qtpyvcp empties `~/qtpyvcp.log`.** The first
  `qtpyvcp.utilities.logger.getLogger()` call in a process runs `initBaseLogger`, which opens the
  log with mode `'w'`, and most qtpyvcp modules call it at import. A test run while Probe Basic is up
  wipes the live log (PB keeps appending, but everything before is gone; happened 2026-12-27
  mid-job). Tests stub `qtpyvcp` in `sys.modules` before importing PB code: see
  `probe_basic/home_prompt/test_home_prompt.py`.

## Open threads (as of 2026-11-28)

- **2026-12-31 review:** many fixes on this config have not run on the machine.
  Run the table in `docs/ROADMAP.md` ("Machine tests for the 2026-12-31 review"),
  safest first. The stored probe calibration (`#3032` = 0.0343) stays in use: Jon does
  not want to redo it for now, and it does not have to be (`docs/PROBE_BASIC_UI.md`).
- **One feature branch is left to test:** `dev-camera-probing` (`docs/CAMERA_PROBING.md`,
  on that branch). The jog fix is in: `motion.jog-is-active AND NOT manual` for 1 s
  pulses `motion.jog-stop` (`custom.hal`, `REVERT: JOG UNSTICK`); how the flag gets
  stuck is still unproven. New tabs that are not needed while cutting go in
  `probe_basic/hub_tabs/` (the MORE hub, shown as TEACH POINTS), not in `user_tabs/`.
  `[DISPLAY]HIDE_TABS` hides main tabs (now SETTINGS, STATUS, LASER SETTER, USER).
- **`linuxcnc.var` is only written on an interpreter sync** (mode change, abort, exit,
  `task_plan_synch`), not when an MDI macro ends. A tab that shows values from the file
  must sync first or say they may be stale.
- **Servo tuning engine v2.1: run on the machine 2026-11-27.** Gains on the
  drives now: X 150 Hz / 360 rad/s / 3 ms (RMS FERR 3.2× lower), Y 37.5 / 90 /
  3 (1.7×), **Z kept at 26 / 50 / 3**. Z's tune (34.4 / 82.5) whined audibly
  and was reverted. Don't load Z `new_tuning` / `one_click_20261127_234730`.
  Two engine fixes from the Z runs: an unscored warm-up move before the
  baselines (first-move spike inflated the bar to 15 %), and standstill
  torque RMS about the mean (gravity hold read as 12 % hiss). The tuner can't
  hear a whine above 500 Hz, so Z needs a listen. Results and plots:
  `docs/SERVO_TUNING.md` (First machine runs), lessons in
  `docs/ONE_CLICK_TUNING.md`. Deferred on purpose: chirp injection (command
  path) and 0x60B2 load rejection (PDO map). Both collide with
  `dev-drive-homing`, so do them after that merges.
- **The "clunk" (heard on the 2026-11-25 Reducer job): not mechanical on Y.**
  The reversal test (`scripts/clunk_*.py`, `docs/SERVO_TUNING.md#reversal--clunk-test`)
  found no backlash or loose-nut signature on Y with the new gains: every
  reversal overlays, asymmetry ≤ 1.7 µm. The only event was a one-cycle
  EtherCAT timing glitch on the generic driver (a late frame, missed position
  update, ±20 µm for 3 ms). It was gone in a 5 min stress run on the native
  driver, but that's not proven (it was rare on generic too). Not yet run on X
  or Z, or with a microphone. The drive's C13.09 invalid-frame counter read
  24 064 on slave 0 (others 0) on 2026-11-28. Check whether it grows.
- **Index (drive) homing: X and Y since 2026-11-28, Z configured 2026-12-07** (method 3,
  `HOME_OFFSET = -5.0130`, switch on slave 2 DI2, polarity and index checked; a Z or Y drive
  home that starts on its own switch is aborted by HAL). Z's first drive home was clean
  (2026-12-07); the guard test and a repeatability run are not done. `dev-drive-homing` is
  merged: lcec v1.49.0 + its `cia402` + `cia402_homecomp` (b13bf72, **patched**, see below),
  built for the tpnext RIP by `scripts/install-drive-homing.sh tpnext`. `[JOINT_n]DRIVE_HOME_ENABLE`
  picks drive or switch homing per joint. X: method 5, `HOME_OFFSET = -3.5782`, 20 homes within
  0.30 µm (switch: 24 µm). Y: method 5, `HOME_OFFSET = 8.5167`, 20 homes within 0.46 µm (switch:
  22–29 µm). A: in place. Home inputs are **active low** (`2004:06` / `2004:0e` = 0), and the DI
  function can only be written with the drive disabled. Everything is in `docs/DRIVE_HOMING.md`.
- **The Y home switch was moved 5.617 mm toward +Y on 2026-11-28** (it had come loose; it now
  hangs on one bolt, the other is stripped). It closes below Y 3.59 and opens above 4.68, so
  **Y parks at Y10 after homing** (`HOME = 10`, and `go_to_home.ngc` uses Y10), and a Y drive home
  that starts on the switch is aborted. Jog Y past 5 before REF ALL. Machine Y zero itself did not move.
  If a drive-homed axis ever homes exactly 10 mm off, the switch moved: `home_index_repeat.py`.
- **Oscillation guard: planned, not built** (`docs/OSCILLATION_GUARD.md`, which also lists every
  vibration and loss of control so far). A cloud agent is meant to implement it. Prototype:
  `scripts/guarded_home_all.py`.
- **Never run an unpatched `cia402_homecomp` with a drive-homed joint.** Upstream b13bf72 copies
  position feedback into the position command of an enabled drive after Home All or an aborted
  home ("recovery"); X and Y vibrated violently on 2026-11-28 and kept doing it on every enable.
  `patches/cia402_homecomp-recovery-while-enabled.patch` fixes it and the installer applies it.
  After any rebuild of tpnext or the module: `scripts/sim-test-drive-homing.sh` must say ALL
  PASSED before enabling. If `halcmd getp joint.N.cia-peer-abort` is TRUE with the machine on,
  E-stop and restart LinuxCNC. The patch is not upstream yet.
- **No motion with nobody at the E-stop** is the default. On 2026-11-28 Jon gave a temporary,
  one-evening allowance to restart, enable and home under software guards while he was away. It
  does not carry over: ask again.

- **Spindle back on Modbus (2026-11-18)** on its own CH340 adapter; fault→E-stop net reconnected. Confirm M3/at-speed/fault read on the machine.
- **MQL Probe Basic tab** clipping fixed 2026-11-18 (fits 1645x619). Not yet checked on the real screen.
- **Wiring:** EMI on the home inputs (the Y/Z short was cleared 2026-12-07). Z− limit has no DI. Reducing these
  to software workarounds was a deliberate choice ("move forward with that in mind").
- **Laser diameter on fluted endmills** reads about 0.25 mm small (optical
  silhouette). Pin repeatability is about ±7 µm. Next idea: PROBE RPM 400. Don't add a pulse
  stretcher on the G38 path. See `docs/LASER_TOOL_SETTER.md`.
- **Graphical inertia ID** is still unreliable because the 606C/6077 PDOs stair-step.
  Keep C00.06 ≈ 100–120 % (manual). Drive-internal ID (C07/F30) isn't reachable over EtherCAT.
- **"Must re-home to jog after a job":** after M30 the machine is still in Auto with a stuck jog. A HAL plan was drafted but never built.
- **Conversational tab** hard-codes `M6`. The fix lives in the system package `qtpyvcp_conversational_gcode`.
- **The probed block center shifts tens of µm between power-ups (parked, unsolved, 2026-11-25).**
  It's stable to under 1 µm within a session. Between 11-18 and 11-25 the shifts reached X +60, Y +45…64
  and Z +16 µm. Ruled out as the main cause: probe runout (~4 µm), home latch delay (≤12 µm), backlash
  and temperature. The leading suspect is the home sensors' switch point shifting between power-ups (if
  they're prox sensors, warm-up or supply voltage). Next tests: a fixed reference every session, a warm-up
  re-home with no restart, and restart vs power-cycle. The likely fix is index homing. Write-up:
  `logs/metrology/20261123_block/plots.html`. The T99 length (45.0422) is still unverified.
- **The INI on `dev-main` uses tpnext-only keys** (`TPMOD=tpnextmod`,
  `PLANNER_TYPE`, `MAX_JERK`) and the HAL has `initf`. Since 2026-12-03 `launch.sh` writes
  gitignored `ethercat_mill_stock.ini/.hal` copies with `TPMOD` and `initf` commented out and
  starts those (issue #68): edit the originals, never the copies. Since 2026-12-31 it also
  renames the `conv_*` components for 2.9. Not yet run on the machine.
- **Fixed 2026-12-03 from the open issues, not yet run on the machine** (checks in
  `docs/ROADMAP.md`): E-stop chain now also needs `lcec.0.all-op` and every
  `lcec.0.N.slave-oper` (`estop-chain`, a 6-input `logic`, `BUS-LOSS ESTOP`, #65); any non-zero
  VFD fault code E-stops (`comp.1`, `ANY-VFD-FAULT`, #67 part 1); M600 ignores `#5183` and
  spindle zero is always measured from G53 Z0 (`SETTER-Z-AT-HOME`, #66); tool-change ABORT
  aborts before releasing M6 (#73); Laser Setter LED reads `stat.din[3]` (#70); var-file
  writes are atomic (#71); metrology macros pass mode 1 instead of touching `#3030` (#74);
  coolant duty clamped 0–100 % after override (`limit1.5`, #75).
- **Drive faults (2026-12-07):** `drive_faults.hal` + `scripts/drive_fault_log.py` write every
  drive fault to `logs/drive_faults.csv` (codes `0x603F`/`0x203F`, statusword, machine state)
  and an E-stop reset then pulses `cia402.N.fault-reset` for the logged ones (those four nets
  are the only writers; `auto-fault-reset` stays 0). `--show` reads the log. Start-up `0x8700`
  blips (bus syncing, ~0.2 s, machine off) are filtered. Not yet seen end to end on a real
  fault. #65 and #75 passed on the machine 2026-12-07, #73 on 2026-12-08; #66 was closed
  without a machine test (Jon re-measures every tool after loading it). Still to run: #67
  part 1, #68, #71, #74 (#70 is skipped while the laser is disconnected).
- **Done in code 2026-12-31, not run:** #67 parts 2–3 (lost VFD link drops at-speed,
  stall guard holds the feed), #69 (Z top limit once homed), #72 (laser BEAM Z), #83
  (park after home, off), #85 (job log names). See `docs/ROADMAP.md`.
- **Y axis mechanical play (found and fixed 2026-12-23).** The table could be pushed in Y by hand:
  **the bolts from the Y axis to the ball-nut housing were loose**; Jon tightened them, and a 30 mm
  out-and-back returned to 0.00. Still to do: push test with the drives on, re-home Y, re-probe offsets,
  a test circle. If Y parts go oval or oversize again, check these bolts first. That explains the oval counterbores and D5 holes, the OP2 part at X 60.09 / Y 60.90,
  and the uneven chamfer. The encoder logs looked perfect because the play is after the motor.
  Y also ran much higher torque than X before the fix; compare after.
  Notes: `logs/jobs/20261222_op1_counterbores_ellipse/README.md`.
- **Added 2026-12-23/24 (all on `dev-main`):**
  - **PARK button** (Probe Basic's GO TO G30, relabelled at startup by `shop_hub.py`): M5 M9, `G53 Z0`,
    then JOB PARK `#5593/#5594` (`go_to_g30.ngc`, issue #80). Not yet pressed on the machine.
  - **WCS guard** (`probe_basic/wcs_guard/`, issue #81): banner listing the program's offsets with X Y Z;
    flashing red for no G5x / unset offset, steady red for a mismatch. Mismatch banner passed on the machine 12-24.
  - **Remote load:** `python3 scripts/pb_load.py "<file>"` loads a program into Probe Basic like its file
    browser. Use it instead of `linuxcnc.command().program_open()`, whose screen doesn't follow. Never start programs.
  - **Stall guard** stops the feed, aborts and lifts Z to `G53 Z0` on a trip (`stall_guard.hal`, `scripts/stall_guard.py`,
    `REVERT: STALL RETRACT`). Never seen trip on the machine yet.
  - Probe screen search feed `#3016` = 800 mm/min (slow measuring touch `#3015` = 50). MQL all-tools recipe
    `iwp023 mql` = 1.1 Hz / 10.2 %.
- **Added 2026-12-27 (on `dev-main`, not yet run on the machine):**
  - **Fast boot, PIN login, autostart** (`docs/SETUP.md#fast-boot-pin-login-autostart`): Jon runs
    `scripts/install-fast-boot.sh` himself (it asks for a PIN, his password and sudo; `pin`, `wallpaper`,
    `status`, `menu` (restart into the boot menu; desktop shortcut "Restart to boot menu"), `revert`). It hides the GRUB menu with no wait and no Debian picture (hold Esc for it; `noresume` on the kernel line), builds a `MODULES=dep` initramfs with
    `e1000e` + `i915` forced (keep `e1000e`: `ethercatctl` rmmods it before loading `ec_e1000e`), and adds a
    GRUB entry for the old `.pre-fast-boot` initrd. `42_lemontart_fallback` also sets GRUB's `recordfail`
    mark on every start (Debian reads it but never sets it; `grub-common.service` clears it), which is
    what makes the menu appear for 30 s after a failed start. Keep that pair together. Also: plymouth theme `lemontart`; LightDM PIN via
    `pam_exec` in `/etc/pam.d/lightdm` only (the password still works there; sudo and ssh are unchanged);
    keyring re-keyed to the PIN; NetworkManager-wait-online and ModemManager off; Probe Basic autostart
    (`scripts/fast_boot/autostart_mill.sh`, tpnext, waits for `ethercat.service`). Tests:
    `scripts/fast_boot/test_fast_boot.py` (dry runs only).
  - **Home prompt** (`probe_basic/home_prompt/`, `[DISPLAY] HOME_PROMPT`, `REVERT: HOME PROMPT` in
    `shop_hub.py`): YES/NO dialog when the machine is switched on unhomed; YES = Probe Basic's REF ALL.
- **Screen load** (`probe_basic/screen_load/`, `REVERT: SCREEN LOAD`, 2027-01-01): Probe Basic's 75 ms
  redraw is what makes every 75th servo cycle long while moving. Settings in `[DISPLAY]`, as shipped they
  change nothing. Not yet run on the machine: steps in `docs/PROBE_BASIC_UI.md`, "Screen load".
- **Session 2026-12-17 (state left on the machine):**
  - **A part is still clamped in the H67 vise.** `OP1 pocket side.ngc` was stopped at line 6187
    (OP1-2 Outside rough, T3, tip at G54 Z0.5) after chip welding: not enough MQL at
    2 Hz / 3 % (docs/COOLANT.md). Jon will finish it with better coolant and endmills. Don't
    move or re-zero G54 before then.
  - **G54 = H67 vise WCS, Z0 = jaw top** (re-probed: G54 Z −96.5594, matches the VISE ZERO
    wizard's −96.532; `linuxcnc.var` now holds −96.6864). The fixture copy H67 LEFT (`#5592`) still holds the older part-top Z
    (−74.129), so update it with SAVE FROM G5x if you're restoring it. G55 = Inception vise
    (fixture INCEPTION, `#5596–5598`). Job park `#5593/5594` = X 158.0727 Y 234.4483.
  - Jerk limiting: made the default off in the INI on 2026-12-22 (`PLANNER_TYPE = 0`).
  - **Abort left the spindle on:** after an `abort()` mid-program (warm-up, VFD link down)
    the spindle stayed enabled at 10000 RPM until a manual M5, although `on_abort.ngc` has M5.
    Not investigated yet.
  - The VFD Modbus link dropped (loose wire in the RS485 chain). After a USB re-enumeration
    (CH340 moved ttyUSB0 → ttyUSB2) only a LinuxCNC restart reconnects mb2hal.
  - LinuxCNC cut the T16 comment in `tool.tbl` short when it rewrote the file
    (`... 4FL 4.76 NECK 3.33 x 19` became `... 4FL 4.`).
