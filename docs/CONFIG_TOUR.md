# Config tour

How the files in this repo fit together, and where this config differs from
a stock LinuxCNC / Probe Basic setup. Read this before editing HAL. Most
"LinuxCNC won't start" problems come from changing one file without
knowing what another one expects.

---

## Startup order

When LinuxCNC starts, it reads `ethercat_mill.ini` and loads the HAL files in
this order:

```
ethercat_mill.ini
 [HAL] (TWOPASS = on)
  1. ethercat_loadusr.hal   starts lcec_conf with ethercat-conf.xml (once only)
  2. ethercat_mill.hal      EtherCAT driver, joints, homing/limits, probe routing, E-stop
  3. probe_beep.hal         beep on probe / laser / home switch trip (optional)
  4. drive_faults.hal       drive fault log; E-stop reset clears logged drive faults (optional)
  5. xhc-whb04b-6.hal       pendant
  6. custom.hal             spindle over Modbus, at-speed, VFD faults, servo telemetry
  7. stall_guard.hal        warning or feed stop on high Z push or ramp load (optional)
  8. coolant.hal            Microject MQL coolant over Modbus
 POSTGUI_HALFILE
  9. probe_basic/probe_basic_postgui.hal   UI widgets (spindle RPM/load, tool change dialog, cycle timer),
                                           Z top limit once homed
 SHUTDOWN
     shutdown.hal           runs when LinuxCNC closes: tells the VFD to stop
```

`TWOPASS` lets several files `loadrt` the same component. It reads every file
once to collect the loads, then runs them. The catch: it can run `loadusr`
twice, and `lcec_conf` must only run once. That's why `ethercat_loadusr.hal`
is a separate file marked `#NOTWOPASS` and listed first.

---

## What each file does

| File | What's in it | Edit it when… |
|------|--------------|---------------|
| `ethercat_mill.ini` | Machine limits, homing, scales, UI settings, remaps, `[HAL]` list | Changing axes, travel, speeds, homing, adding a HAL file |
| `ethercat-conf.xml` | One `<slave>` per drive: PDO map, startup SDOs, DC clock | Different drives, different number of axes |
| `ethercat_mill.hal` | Position scaling to/from the drives, CiA 402 enable, limit/home logic, probe routing, laser input, E-stop, tool-change handshake | Rewiring switches or probes |
| `custom.hal` | Spindle RPM ↔ VFD frequency, run/direction, at-speed delay, VFD fault → E-stop, drive telemetry for tuning | Different spindle, changing at-speed behaviour |
| `coolant.hal` | Hz / duty % → Microject pulse and period, M7/M8 → injector on | Different coolant hardware |
| `xhc-whb04b-6.hal` | Pendant wiring (stock LinuxCNC example, lightly changed) | Different pendant |
| `probe_beep.hal` | Plays `beep.mp3` when the probe input, the laser or a home switch (X, Y, Z) trips | Never, or comment it out |
| `stall_guard.hal` | Warns when a cutter is loading up, and can stop the feed (`scripts/stall_guard.py` shows the message and logs it). Limits are at the top, the warn/stop switch at the bottom. See [SPINDLE.md](SPINDLE.md#stall-guard) | To tune the limits, or comment it out |
| `drive_faults.hal` | Loads `scripts/drive_fault_log.py`: every drive fault goes to `logs/drive_faults.csv`, and resetting the E-stop clears the faults that are logged | Never, or comment it out |
| `shutdown.hal` | Writes "stop" to the VFD when LinuxCNC closes. See [SPINDLE.md](SPINDLE.md) | Never, or delete `SHUTDOWN` in the INI |
| `h100.mb2hal`, `microject.mb2hal` | Modbus register maps for the two serial devices | Different VFD / coolant, different adapter |
| `probe_basic/subroutines/` | All G-code macros: M600 tool change, probing, laser, coolant | Changing tool-change behaviour |
| `probe_basic/python/` | Remap Python (`toplevel.py`, coolant profiles) and servo-tuning engines | Rarely |
| `probe_basic/user_tabs/` | The four custom tabs. Probe Basic loads **every** folder here | Adding/removing tabs |
| `probe_basic/custom_config.yml` | Swaps in the custom tool-change dialog | Rarely |
| `linuxcnc.var` | Saved parameters: work offsets, taught positions, probe settings. **Tracked in git** | LinuxCNC writes it; keep it sorted |
| `probe_basic/tool.tbl` | Tool table | LinuxCNC writes it |

---

## EtherCAT

`ethercat-conf.xml` has one `<slave>` block per drive, in bus order. Each block:

- maps the PDOs: control/status word, position command/feedback, velocity
  (606C), torque (6077), drive following error (60F4), and the five digital
  inputs (`0x2040:05`);
- sets CSP mode (`6060 = 8`);
- sets the drive's following-error fault window (`6065` = 0.5 mm / 0.5°,
  `6066` = 250 ms);
- clears the drive's own input functions (`0x2004:01/05/09/0d/11 = 0`), except
  the home inputs, which get function 5 for drive homing;
- sets `C01.10 = 3` (speed observer) via `0x2001:0x11`.

**Never put loop gains (C00/C01 parameters) in this file.** lcec writes these
SDOs every time LinuxCNC starts, so any gains here overwrite your tuning on
every launch (and the drive stores each of those writes in EEPROM, C13.10 = 1).
Tune with the Servo Tuning tab instead; its writes persist the same way. The only exceptions are the two above (`C01.10`, and
the 6065/6066 fault windows).

The DC clock runs in M2R mode (`refClockSyncCycles="-1"`). Don't switch it to
R2M.

---

## Motion and scaling

Each joint goes through lcec's `cia402` component, which scales the position and
runs the drive's state machine:

```
joint.N.motor-pos-cmd (mm) → cia402.N (× pos-scale) → lcec.0.N.pos-cmd (counts)
lcec.0.N.pos-fb (counts)   → cia402.N (÷ pos-scale) → joint.N.motor-pos-fb (mm)
```

`pos-scale` is `[JOINT_N]SCALE` from the INI, so changing it there is enough.

---

## Homing

X, Y and Z are homed by their drives: the drive finds its home switch, backs off
it and takes the first encoder index. LinuxCNC starts and supervises it through
the `cia402_homecomp` module (`[EMCMOT]HOMEMOD`) and lcec ≥ 1.49 `cia402`.
A homes in place. Details and history: [DRIVE_HOMING.md](DRIVE_HOMING.md).

| Setting | Value | Why |
|---------|-------|-----|
| Order | Z → X → Y → A (`HOME_SEQUENCE` 0/1/2/3) | Z clears first |
| X | Method 5 (switch at the − end), `HOME_OFFSET` −3.5782, parks at 0 | |
| Y | Method 5 (switch at the − end), `HOME_OFFSET` 8.5167, parks at 10 | Y0 is inside its switch |
| Z | Method 3 (switch at the top), `HOME_OFFSET` −5.0130, parks at 0 | |
| A | `DRIVE_HOME_ENABLE = 0`, search and latch velocity 0 | No switch. "Homing" A just marks it homed where it is |
| Start on the switch | Y or Z: HAL aborts with "drive fault", no motion | Jog off the switch and home again |
| `HOME_IGNORE_LIMITS` | YES on X/Y/Z | Limits are ignored while homing |
| `NO_FORCE_HOMING` | 1 | Jog and MDI work before homing. The park, tool change and go-to macros still refuse unhomed |

`DRIVE_HOME_ENABLE` and the search and latch velocities change together. The
`REVERT:` lines in each `[JOINT_N]` give the switch-homing values. **Only home Y
on its switch from above Y 5.** **Never check out `main`** or a commit older than
2026-12-07 on this machine: the switches have been rewired and moved since.

After homing XYZ with A still unhomed, LinuxCNC stays in **joint** mode. The
pendant is wired to both joint and axis jog pins so it keeps working either
way. **REF ALL** on the DRO always reads "REF ALL" (it no longer flips to
"HOMED").

If you need to "home in place" on an axis with no switch, set search, latch
and final velocity and `HOME_OFFSET` all to 0. **Don't** use
`HOME_ABSOLUTE_ENCODER = 1` for this: on this mill it caused a Y runaway.

---

## Running without the 4th axis

**Since 2026-12-30 the mill runs like this:** the A drive's motor is unplugged, its EtherCAT
cable is plugged back in, and `ethercat_mill.ini` has:

```ini
[FOURTH_AXIS]
ENABLED = 0
CABLE = 1
```

| Cable | Motor | Settings | Software E-stop switch |
|---|---|---|---|
| in | in | `ENABLED = 1` | works (normal) |
| in | out | `ENABLED = 0`, `CABLE = 1` | **works** |
| out | out | `ENABLED = 0`, `CABLE = 0` (2026-12-29) | **does nothing** |

The switch is wired to the A drive (DI1), so it only works while that drive is on the bus. The mains
E-stop and the on-screen E-stop always work.

**`CABLE = 1`:** the A drive is on the bus for its inputs only. It is never enabled and its fault is
not looked at: with no motor it sits in an encoder alarm (status word 0x1608, error 0x7305), which is
normal. Pulling its cable out now E-stops the machine, like any other drive.

### Getting the 4th axis back

1. Turn the A drive's power off and plug the motor back in (power and encoder).
2. Plug the EtherCAT cable from the Z drive back into the A drive. Power on.
3. `ethercat slaves` lists four drives, 0 to 3.
4. Set `[FOURTH_AXIS] ENABLED = 1` in `ethercat_mill.ini` (`CABLE` is then ignored; leave it).
5. Start LinuxCNC and **test the software E-stop switch**: pressing it must drop the machine to E-stop.

That one number is the whole revert.

### What it does

Both launchers run `scripts/no_4th_axis.py`. With `ENABLED = 1` it changes nothing. With `0` it
builds `*_no4th` copies of the config at every launch and starts those. The original HAL and
EtherCAT files are never touched. The copies are gitignored: edit the originals.

| Copy | Difference |
|---|---|
| `ethercat-conf_no4th.xml` | slave 3 left out. Not made with `CABLE = 1`: the original is used |
| `ethercat_mill_no4th.hal` (or `ethercat_mill_stock_no4th.hal`) | A drive lines commented out; joint 3 follows its own command; the two E-stop chain inputs from the A drive (`and2.2.in1` switch, `estop-chain.in-05` drive online) held TRUE. The other bus-loss checks stay. With `CABLE = 1` those two lines stay live instead |
| `custom_no4th.hal` | A torque, velocity and following-error readings commented out (they read 0) |
| `ethercat_loadusr_no4th.hal` | loads the XML copy. Not made with `CABLE = 1` |
| `ethercat_mill_no4th.ini` | uses those files; A limited to ±1° |

- **A still shows on the screen and homes in place.** Keeping the joint means the pendant, macros,
  offsets and tool table need no changes. Nothing turns.
- **4-axis programs are refused:** "would exceed A's positive limit". Without the ±1° limit LinuxCNC
  would cut as if the table had turned. (Not 0: the stored G30 position has A at 0.03°.)
- **Start with the launchers or desktop icons.** `linuxcnc ethercat_mill.ini` skips the switch and
  stays in E-stop.
- **The settings have to match the cable.** Cable in with `CABLE = 0`, or cable out with `CABLE = 1`
  or `ENABLED = 1`, keeps the machine in E-stop.
- If one of the lines it edits is ever renamed, the script stops the launch and says which one.

**Tested 2026-12-29:** every HAL file loads (`iocontrol` and `halui` lines left out, no task running);
on the real bus the three drives reach OP and the E-stop chain goes TRUE (drives never enabled); in a
LinuxCNC simulation XYZ moves, homing works and A moves over 1° are refused. **Not tested:** a full
launch with Probe Basic, homing and motion on the machine.

**`CABLE = 1` tested 2026-12-30:** every HAL file loads; on the real bus all four drives reach OP,
the switch input reads TRUE (closed), the A drive's control word stays 0 and the E-stop chain follows
the on-screen E-stop. **Not tested: pressing the switch.** Do that first after the next launch: it
must drop the machine to E-stop.

---

## Z top limit

`[JOINT_2]MAX_LIMIT` is 400 mm so an unhomed Z, which can read +300, can still be
jogged. Once Z is homed, `z-top-limit` (a `mux2` in
`probe_basic_postgui.hal`, issue #69) sets the limit to **1 mm above machine
zero**, and back to 400 when Z is unhomed. A `G53 Z5` on a homed machine is
refused.

- It lives in the postgui HAL because the `ini.*` pins only exist once the
  LinuxCNC task runs. `scripts/wait_hal_pin.sh` waits for them (up to 20 s).
- `mux2` is loaded in `custom.hal`: a component type cannot be loaded again from
  the postgui file.
- To remove: delete the `Z TOP LIMIT` block and the `loadrt mux2` line in
  `custom.hal`.

---

## Jog unstick

**Symptom it fixes:** after a job (or sometimes an MDI command) the pendant
and jog buttons are dead until you re-home.

**Why.** LinuxCNC's task controller refuses any mode change while
`motion.jog-is-active` is TRUE (`emcTaskSetMode`: "Ignoring task mode change
while jogging"). The per-joint wheel-jog flags behind that pin are only
cleared while motion is in joint (free) mode, and the per-axis ones only in
teleop mode or on an abort. If a flag is still set when motion goes to
coordinated mode, nothing clears it, so Manual can never be entered again.
Homing "fixed" it only because it forces joint mode. This config is more
exposed than most because the pendant counts are wired to both `axis.*` and
`joint.*` jog pins and the counts are low-pass filtered, so counts can still
arrive as a mode change starts.

How the flag gets left set has not been caught on the machine yet; the
refusal mechanism is read straight from the LinuxCNC 2.9 source
(`emctask.cc`, `control.c`, `axis.c`).

**The fix** (the JOG UNSTICK block in `custom.hal`):

```
motion.jog-is-active AND NOT halui.mode.is-manual, for 1 s  ->  motion.jog-stop
```

`motion.jog-stop` is LinuxCNC's own input for cancelling jogs. It clears the
joint and axis jog flags and nothing else: no mode change, no effect on a
running program (it only acts on jog planners, which are idle outside Manual),
no commanded motion. It lets go as soon as `jog-is-active` drops. LinuxCNC
prints "Jog aborted by jog-stop" once when it acts.

| Case | What happens |
|------|--------------|
| Normal jog in Manual | `is-manual` is TRUE, logic never fires |
| Program running, flag stuck | Flag cleared after 1 s, program unaffected |
| Job ends, you turn the wheel | Flag already clear, pendant switches to Manual as designed |
| Mode change while a jog is still coasting | LinuxCNC already refuses the change. If one slips through, the jog is cancelled 1 s later |
| You switch to Manual and jog at once | `halui.mode.is-manual` can lag the real switch by a few tenths of a second. That is what the 1 s delay is for. If the UI ever stalls longer, the worst case is one jog stopping with "Jog aborted by jog-stop" |
| A program left spindle override off (`M51 P0`) | LinuxCNC ignores `jog-stop` until `M51 P1` (its code tests the spindle-override bit). Nothing in this config uses `M51`, so this is only a note |
| Pendant HAL file removed | `pdnt.mode.is-manual` has no writer: net `halui.mode.is-manual` in the block instead, or delete the block |

**Before pulling this onto the machine**, check the pin exists on the build
you launch (it does on 2.9; the tpnext build should have it too):
`halcmd show pin motion.jog-stop`. If it is missing, LinuxCNC will not start
with this block: delete the block.

**Test, in order:**

1. Start LinuxCNC. `halcmd show pin jog-unstick` lists the `jog-unstick-logic`
   and `jog-unstick-delay` pins, and `motion.jog-stop` is FALSE.
2. Home, jog every axis with the pendant and the screen buttons. No "Jog
   aborted" message, jogging feels the same.
3. Run a short program to `M30`. Turn the wheel: it jogs without re-homing.
4. Force it: in Manual, `halcmd setp jog-unstick-logic.function 0xA` makes the
   logic ignore the mode. Start a slow continuous jog: it stops after 1 s
   with "Jog aborted by jog-stop". Put it back: `setp ... function 0x2`.
5. Run M600 and a probe cycle once each. Nothing should change.

**If it happens again anyway**, run `scripts/jog_stuck_check.sh` before
touching anything and keep the output.

## Following error

Following error is checked in two places, on purpose:

| Where | Limit | Role |
|-------|-------|------|
| LinuxCNC (INI `FERROR` / `MIN_FERROR`) | 1270 / 254 mm | Effectively off |
| Drive (SDO 6065 / 6066) | 0.5 mm (A: 0.5°, widened to 10° while unconnected) for 250 ms → fault Er47.0 → `amp-fault-in` | **The real protection** |

The drive measures following error at its own servo rate, without the
EtherCAT round-trip lag LinuxCNC sees, so it's the better place for the limit.
The tuning tools temporarily raise 6065 during test moves (2.0 mm for inertia
ID, 1.0 mm for one-click) and always restore it.

If you'd rather have LinuxCNC enforce it too, tighten `FERROR` per joint
after tuning, and check you don't get false trips under cutting loads.

---

## Startup G-code

```ini
RS274NGC_STARTUP_CODE = F10 S300 G21 G17 G40 G54 G64 P0.001 G80 G90 G91.1 G94 G97 G98
```

Two deliberate differences from Probe Basic's template:

- **No `G49`.** On a manual-collet mill the cutter stays loaded between jobs.
  `G49` on Stop dropped the tool length, so work Z appeared to jump. See
  [TOOL_CHANGE.md](TOOL_CHANGE.md#keep-g43-on-stop).
- **No O-word calls.** `RS274NGC_STARTUP_CODE` can't call subroutines
  (`Bad character 'o' used on startup`). `ON_ABORT_COMMAND` can, so the
  tool-length restore lives there.

---

## HAL conventions in this config

These rules keep the HAL files loading. Break one and LinuxCNC won't start.

- **One writer per signal.** Two output pins on one `net` is an error.
  Probe Basic's sim config wires `qtpyvcp.probe-in` to the probe signal. This
  config doesn't, because `ethercat_mill.hal` already drives it.
- **Don't mix `count=` and `names=` for the same component.** `or2`, `and2`,
  `not`, `mult2`, `div2`, `conv_*` are loaded with `count=`. To add instances,
  add another `loadrt <comp> count=N` line. The new ones are numbered after the
  existing ones.
- **Check who owns an instance before using it.** For example:

  | Instance | Used by |
  |----------|---------|
  | `or2.0`, `or2.3` | Probe routing (`ethercat_mill.hal`) |
  | `or2.1`, `comp.1` | VFD fault → E-stop (`custom.hal`) |
  | `estop-chain` (`logic`, 6 inputs) | E-stop chain: UI enable, E-stop switch, EtherCAT bus state |
  | `limit1.5` | Coolant duty clamp (`coolant.hal`) |
  | `or2.4` | Y home ignore logic (`or2.2`, `and2.11` are free since Z got its own switch) |
  | `conv_uint_real.0` / `.1` | Tool number for probe routing / VFD link check (`custom.hal`) |
  | `z-top-limit` (`mux2`) | Z top limit once homed (loaded in `custom.hal`, used in postgui) |
  | `or2.6`, `or2.7`, `flipflop.0/1`, `oneshot.0/1` | Y and Z drive-home guards (switch closed at the start → abort) |
  | `or2.5` | Flood OR mist → coolant on (`coolant.hal`) |
  | `not.0` | Reserved by `probe_basic_postgui.hal` |
  | `mult2.4`–`.6`, `near.0`–`.2` | Spindle (`custom.hal`) |

  `grep -n "or2\." *.hal probe_basic/*.hal` before you pick a number.
- **Stock LinuxCNC 2.9** has other names for some of these (`conv_u32_float`
  for `conv_uint_real`). `launch.sh` translates them into `*_stock.hal` copies.
- **`mux2` is float-only.** Bit routing (like the probe mux) uses `and2` + `or2`.

More detail for AI assistants: [agent-skills/linuxcnc-hal-edits](agent-skills/linuxcnc-hal-edits/SKILL.md).

---

## Differences from stock, at a glance

| Area | Stock | This config | Details |
|------|-------|-------------|---------|
| Tool change from CAM | `T M6` | `T M600` (remap); M6 only shows the dialog | [TOOL_CHANGE.md](TOOL_CHANGE.md) |
| M6 motion | Optional move to G30 | Off (`TOOL_CHANGE_AT_G30 = 0`); macros do all moves | [TOOL_CHANGE.md](TOOL_CHANGE.md) |
| Tool-change dialog | Esc cancels | Custom dialog with an **ABORT** button; Esc is ignored | [PROBE_BASIC_UI.md](PROBE_BASIC_UI.md) |
| Probe input | One sensor | Touch probe or tool setter, chosen by the tool in the spindle | [TOOL_CHANGE.md](TOOL_CHANGE.md#probe-routing) |
| Stop / abort | `G49` | Keeps `G43` for the loaded tool | [TOOL_CHANGE.md](TOOL_CHANGE.md#keep-g43-on-stop) |
| Spindle feedback | Encoder / sim | VFD frequency over Modbus | [SPINDLE.md](SPINDLE.md) |
| At-speed | Immediate | RPM match and Modbus link up, then 0.5 s | [SPINDLE.md](SPINDLE.md) |
| M3 / M4 | Forward / reverse | Swapped to match VFD wiring | [SPINDLE.md](SPINDLE.md) |
| Coolant | Relay on M7/M8 | Pulsed MQL injector; `M201`/`M202` set rate and duty | [COOLANT.md](COOLANT.md) |
| Homing | Forced | `NO_FORCE_HOMING = 1`; X/Y/Z on drive (index) homing; A homes in place | [Homing](#homing) |
| Following error | Tight INI values | Loose INI, drive enforces | [Following error](#following-error) |
| Feed override max | 200 % | 250 % | |
| ATC | Carousel tab | Hidden; `POCKETS = 1` keeps Probe Basic macros happy | [PROBE_BASIC_UI.md](PROBE_BASIC_UI.md) |
| Kinematics | XYZ | `trivkins coordinates=XYZA` (table rotary on X, no TCP) | [CAM.md](CAM.md) |
| Probe Basic macros | Upstream | A few local fixes (pocket probe feed typo, spindle-nose guard) | [PROBE_BASIC_UI.md](PROBE_BASIC_UI.md#local-fixes-to-probe-basic-macros) |

### Going back toward stock

| To get… | Do |
|---------|----|
| Forced homing | Remove `NO_FORCE_HOMING` |
| Real limits on Z/A | Wire switches; remove them from the `a-lims-gagged` net in `ethercat_mill.hal` |
| Stock M6 with motion | `TOOL_CHANGE_AT_G30 = 1`, drop the `M600` remap, use the stock tool-change dialog |
| Immediate at-speed | Remove the `timedelay` in `custom.hal` |
| One probe input | Replace the probe mux with a single `net` to `motion.probe-input` |
| Tight following error | Lower `FERROR` / `MIN_FERROR` per joint |
| `G49` on abort | See [TOOL_CHANGE.md](TOOL_CHANGE.md#keep-g43-on-stop) |

Air-test after every change.
