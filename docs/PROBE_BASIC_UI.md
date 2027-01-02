# Probe Basic UI changes

[Probe Basic](https://github.com/kcjengr/probe_basic) 0.6.6 is the UI. This
page covers what's different from a stock install: INI display settings, a
custom DRO with a **SET Z** shortcut, a tool-change dialog with an **ABORT**
button, five custom tabs, a work offset warning, a homing prompt at machine-on, and a few fixes
to Probe Basic's own macros.

---

## Display settings (`[DISPLAY]` in the INI)

| Setting | Value | Why |
|---------|-------|-----|
| `DRO_DISPLAY` | `XYZA` | Loads the custom DRO below |
| `GEOMETRY` | `XYZA` | 4-axis backplot |
| `TOOL_TABLE_COLUMNS` | `TDZR` | No pocket column. It's a manual mill |
| `ATC_TAB_DISPLAY` | `0` | Hides the ATC tab. `[ATC] POCKETS = 1` is still set because Probe Basic's macros read it |
| `MAX_FEED_OVERRIDE` | `2.5` | 250 % instead of 200 % |
| `USER_TABS_PATH` | `probe_basic/user_tabs/` | Custom tabs |
| `HIDE_TABS` | `SETTINGS, STATUS, LASER SETTER, USER` | Not a Probe Basic setting: the TEACH POINTS tab (`user_tabs/shop_hub/`) reads it and hides those main tabs to make room on the tab bar. Hidden, not deleted (the tab is still built). Use the tab's text as shown; delete a name and restart to get it back |
| `PARK_AFTER_HOME` | `0` | Not a Probe Basic setting: [park after REF ALL](#park-after-home) (`1` = on). Ships off |
| `WCS_GUARD` | `1` | Not a Probe Basic setting: turns the [WCS guard](#wcs-guard) banner on (`1`) or off (`0`). Restart Probe Basic after changing it |
| `HOME_PROMPT` | `1` | Not a Probe Basic setting: turns the [home prompt](#home-prompt) at machine-on on (`1`) or off (`0`). Restart Probe Basic after changing it |
| `CONFIG_FILE` | `probe_basic/custom_config.yml` | Swaps in the custom tool-change dialog |

`[TRAJ] AXES = 4` is required too. Probe Basic's go-to-zero / go-to-home
macros read it, and without it those buttons fail.

When upgrading Probe Basic, compare your INI with
[`probe_basic/pb_required_ini_settings.ini`](../probe_basic/pb_required_ini_settings.ini).

If Probe Basic doesn't draw properly on your graphics card, start it with
`QT_QUICK_BACKEND=software` (`launch.sh` already does this).

---

## SET Z on the DRO

The XYZA DRO (`probe_basic/user_dro_display/xyza_dros/`) adds a **SET Z**
button and a number field. It sets the active work offset so the current tool
tip reads the number you type:

| Type | Means |
|------|-------|
| `0` | The tip is exactly at work Z zero |
| `0.05` | The tip is 0.05 mm above zero, e.g. resting on a 50 µm shim |
| `-5` | The tip is 5 mm below the Z zero you want |

Press Enter or click SET Z. It runs `o<set_wco_z> call [value]`, which does
`G92.1` then `G10 L20 P0 Z<value>`. It changes only the work offset, never tool
length.

**REF ALL** on this DRO always reads "REF ALL". It doesn't switch to "HOMED".

The `xyzac_dros/` and `xyzbc_dros/` folders are unused alternatives. Only the
one named by `DRO_DISPLAY` loads.

---

## Tool-change dialog with ABORT

`custom_config.yml` replaces QtPyVCP's tool-change dialog with
`probe_basic/toolchange_dialog.py`:

```yaml
dialogs:
  toolchange:
    provider: toolchange_dialog:ToolChangeDialog
    kwargs:
      ui_file: {{ file.dir }}/toolchange_dialog_pb.ui
```

| | Stock | This config |
|---|-------|-------------|
| Continue | OK button | **ONCE TOOL IS LOADED - PRESS TO RESUME** |
| Cancel | Esc or closing the window | **ABORT** button only. Esc and close are ignored |
| After ABORT | Unclear state | Program aborted → `G49` → retract → park at the tool-load spot |

It uses the same HAL pins as stock (`qtpyvcp_manualtoolchange`), so nothing
changes in postgui HAL. Behaviour around it: [TOOL_CHANGE.md](TOOL_CHANGE.md).

---

## Postgui HAL

`probe_basic/probe_basic_postgui.hal` differs from Probe Basic's sim version:

| Stock sim | Here |
|-----------|------|
| Loops `probe-in` through `qtpyvcp.probe-in` | Not connected: `ethercat_mill.hal` already drives the probe signal, and a second writer won't load |
| RPM from a simulated encoder | RPM from the VFD (`spindle-speed-in`) |
| — | Spindle load % from VFD current (`mult2.7`, assumes ~4.2 A full load) |
| Cycle timer idle from `halui.program.is-idle` | Same signal, via the pendant's `pdnt.program.is-idle` net |

---

## Custom tabs

| Tab | Folder | Page |
|-----|--------|------|
| Servo Tuning | `probe_basic/user_tabs/servo_tuner/` | [SERVO_TUNING.md](SERVO_TUNING.md) |
| Logging | `probe_basic/user_tabs/signal_monitor/` | [SIGNAL_LOGGING.md](SIGNAL_LOGGING.md) |
| Laser Setter | `probe_basic/user_tabs/laser_setter/` | [LASER_TOOL_SETTER.md](LASER_TOOL_SETTER.md) |
| MQL | `probe_basic/user_tabs/mql_control/` | [COOLANT.md](COOLANT.md#the-mql-tab) |
| Vise Stop | `probe_basic/user_tabs/vise_stop/` | [VISE_STOP.md](VISE_STOP.md) |
| More (hub) | `probe_basic/user_tabs/shop_hub/` | [below](#more-tabs-the-more-hub) |
| Teach Points (inside More) | `probe_basic/hub_tabs/teach_points/` | [TEACH_POINTS.md](TEACH_POINTS.md) |

`template_main/` and `template_sidebar/` are Probe Basic's empty templates.

**Probe Basic loads every folder in `user_tabs/`**, and crashes at startup if
a folder doesn't contain `<name>/<name>.py`. That happens after switching git
branches: a tab that exists on one branch leaves a folder with only
`__pycache__` behind. Both launchers now run `scripts/clean_stale_tabs.sh`
first, which deletes such folders (only when nothing but `__pycache__` is in
them) and warns about any other folder that is missing its `.py`. If you start
LinuxCNC some other way, run the script by hand or delete those folders.

```bash
ls probe_basic/user_tabs/*/   # every folder should have its matching .py
```

To add a tab to another machine, copy its folder into your `USER_TABS_PATH`
and restart. Each tab's page lists the HAL and files it depends on.

### More tabs: the MORE hub

Probe Basic's tab bar is full: tabs past the right edge just aren't shown (that's
how the MQL tab "vanished" on 2026-11-29; `HIDE_TABS` above makes room). The hub
tab (`user_tabs/shop_hub/`, shown as **TEACH POINTS** since 2026-11-29, called MORE below) holds
any number of extra tabs behind a row of buttons along its top. A tab goes
into MORE by living in `probe_basic/hub_tabs/` instead of `user_tabs/`. The
folder layout is the same (`<name>/<name>.py`, `class UserTab`), so moving one
is a single command and no code change:

```bash
git mv probe_basic/user_tabs/<name> probe_basic/hub_tabs/<name>    # into MORE
git mv probe_basic/hub_tabs/<name> probe_basic/user_tabs/<name>    # back out
```

| | Top-level tab (`user_tabs/`) | Inside MORE (`hub_tabs/`) |
|---|---|---|
| Reach | One press | Two presses (MORE remembers the last page) |
| Room | 1645 x 619 | About 40 px less height (the button row) |
| Built | At startup | The first time it is shown |
| If it fails to load | **Probe Basic does not start** | Its page shows the error, everything else works |
| Leftover `__pycache__` folder after a branch switch | Crashes Probe Basic | Ignored |

Keep the tabs you use while cutting (MQL, Vise Stop) at the top level. Setup
and reference pages (Teach Points, Camera Probe calibration, Logging) suit
MORE. Tabs with a fixed-size layout tuned to 619 px (the MQL tab) will clip
inside MORE unless their layout is loosened first.

Button order: `probe_basic/hub_tabs/order.txt`, one folder name per line.
Anything not listed follows alphabetically.

To remove the hub: move the hosted folders back to `user_tabs/` and delete
`user_tabs/shop_hub/` and `hub_tabs/`.

### Regenerating the README screenshots

The tab screenshots in `docs/assets/readme/` are rendered offscreen from the
real `UserTab` classes, on any PC (no LinuxCNC needed):

```bash
pip install PyQt5 pyqtgraph numpy qtpy
QT_QPA_PLATFORM=offscreen python3 scripts/render_readme_screens.py   # --only tab_mql ... for some
```

`scripts/_render_stubs.py` stands in for `linuxcnc`, `hal`, `qtpyvcp` and the
drives: machine on, homed, idle, T3 loaded; SDO reads answered from the X/Y
presets in `config/tuning/presets/`; plots fed from `logs/tuning/one_click/20261127_233356_X/`
and a `logs/signals/` Reducer run. Every subprocess (`ethercat`, `halcmd setp`,
`sudo`) is refused and every write into the repo goes to a temp folder, so
`linuxcnc.var`, `coolant_tools.ini` and the presets are never touched. The font
is `scripts/fonts/BebasKai.ttf` (SIL OFL, from dharmatype/Bebas-Kai; it registers
as "Bebas Kai", so the script maps the QSS's `BebasKai` to it). On the FFT
shot the script puts the header chip and resonance text back to their
pre-ANALYZE state after ANALYZE, so the verdict isn't shown. Re-run after
changing a tab; never edit the PNGs by hand.

---

## WCS guard

**Checked on the machine 2026-12-24:** loading a program with the wrong work
offset active raised the banner as intended.

A big banner over the main screen when the loaded program's work offset
(G54-G59.3) needs a second look (issue #81). A program that contains `G54`
switches the machine to G54 by itself, so what actually cuts in the wrong place
is an offset with the wrong **values**, or a program with no offset at all. The
banner therefore always lists the offsets the program uses with their X Y Z.

| Banner | When |
|--------|------|
| **Red, flashing**: NO WORK OFFSET IN PROGRAM | No G54-G59 in the file: it runs in whatever is active (shown with its values) |
| **Red, flashing**: G56 NOT SET | An offset the program uses is all zeros |
| **Red, steady**: PROGRAM SWITCHES TO G54, "You are in G55. Did you probe / set the right one?" | The program starts in another offset than the active one |
| Amber: PROGRAM USES 2 WORK OFFSETS | Several offsets in the file and the first one is active |

- **Values:** the active offset is read live from `linuxcnc.stat`; the others
  from `linuxcnc.var` every 2 s. LinuxCNC only writes that file on an interpreter
  sync (mode change, abort, exit), so a value set a moment ago can lag until then.
  An offset missing from the file shows "values unknown" and is not treated as unset.
- **When it checks:** when a file is loaded or reloaded (a re-posted file is
  picked up by its new timestamp), and four times a second against the active
  offset, so MDI `G55`, probing or Teach Points SET clear or raise it at once.
- **Hidden while a program or MDI runs** (or is paused).
- **Quiet after the program ends.** M2/M30 always put LinuxCNC back in G54
  (standard LinuxCNC), which used to raise "PROGRAM SWITCHES TO G55" after every
  G55 job. Once the loaded program has run in Auto, that G54 no longer counts as
  a mismatch; loading another file or a re-post re-arms it, and so does any
  other offset (`REVERT: IGNORE M30 G54` in `wcs_guard.py`, 2026-12-27).
- **Tap the banner to hide it.** It comes back when the file, the active offset
  or the warning itself changes (e.g. an offset re-probed).
- **What counts:** G54-G59, G59.1, G59.2, G59.3 words. Comments `( )` and `;`,
  `o<name>` / `#<name>` names, G54.1 and values like `X54` don't. Offsets set
  inside a called subroutine file aren't seen.
- **Not done:** no Cycle Start confirmation; it only warns. If the file
  changes on disk (Syncthing) without a reload, the banner describes the new
  file while LinuxCNC still has the old one.
- **Code:** `probe_basic/wcs_guard/` (`wcs_scan.py` does the scan, the
  `linuxcnc.var` read and the verdict; `wcs_guard.py` the banner). The TEACH
  POINTS tab (`user_tabs/shop_hub/shop_hub.py`, `REVERT: WCS GUARD`) starts it,
  because every folder in `user_tabs/` becomes a tab.
- **SCREEN SHOWS G55, G-CODE USES G54** (flashing red, 2026-12-31): after an
  E-stop or drive fault near the end of a G55 job, LinuxCNC has already read the
  `M30` that goes back to G54, but the DRO still shows G55. MDI moves, probing and
  zeroing would then use G54. Type the offset you want in MDI and the banner goes.
  STOP does not cause this. (`REVERT: STALE WCS`)
- **Off:** `[DISPLAY] WCS_GUARD = 0`, or delete the `REVERT: WCS GUARD`
  blocks in `shop_hub.py`.
- **Tests:** `python3 probe_basic/wcs_guard/test_wcs_scan.py` (no LinuxCNC or
  Qt needed).


## Park after home

With `[DISPLAY] PARK_AFTER_HOME = 1`, the machine parks by itself after REF ALL
(issue #83): Z to the top, then X Y to JOB PARK, using `o<park_after_job>`. It
**ships off**, because it moves the machine unasked. Try it once with a hand on
the E-stop.

- Only when X, Y and Z were all homed in one go. Homing one axis again never
  parks.
- Only from Manual, machine on, nothing running, within 3 s of the last axis
  finishing. Miss that and nothing happens.
- The macro's own guards apply: Y below 5, soft limits, `#5595 = 0`.
- Code: `probe_basic/park_after_home/`, started by `user_tabs/shop_hub/`
  (`REVERT: PARK AFTER HOME`). Off: set `0` and restart Probe Basic.

---

## Teach Points checks

GO TO, SAVE, SET and TEACH read fresh values first, check again after the
dialog, and refuse in G20. They report success only if the values changed. Full
list in [TEACH_POINTS.md](TEACH_POINTS.md).

## Manual mode comes back

The MQL, Vise Stop, Vise Zero, Teach Points, Laser Setter and Servo Tuning tabs
send commands through MDI. If the machine was in Manual before, it goes back to
Manual when the move has really finished, so the jog buttons keep working
(issue #78). `probe_basic/python/mdi_mode.py`; off with `RESTORE = False`
there.

- MQL refuses while an axis is moving (BLOCKED: MACHINE MOVING).
- The ABORT button of the tool-change dialog is not covered. If jogging is dead
  after it, press Manual.

---

## Probing: what the macros refuse

All checks happen before anything moves.

| Refused | Which macros | What to do |
|---------|--------------|------------|
| Machine in G20 | Every probe button | `G21` |
| Active work offset rotated (R not 0), unless PROBE POSITION ONLY is on | Everything that writes X or Y: side, corner, boss, pocket, ridge, valley, calibration | `G10 L2 P0 R0` |
| EDGE WIDTH 0 or less | The edge-angle macros | Set EDGE WIDTH |
| Calibration diameter or width 0 or less | The calibration macros | Set it |

- **The stored calibration (`#3032` = 0.0343) stays valid for a normal probe**,
  one that triggers slightly late: the old and new formulas give the same number.
  The old one only dropped a minus sign, which matters if the tip acts larger
  than its diameter in the tool table. To check, probe a part you have miked with
  PROBE POSITION ONLY on: with the wrong sign a boss reads about 0.14 mm too big
  and a bore 0.14 mm too small. Centers, Z and the tool setter are not affected.
- `#3032` can now be negative. `custom_config.yml` sets `min_value: -1000` for
  that field, or Probe Basic would turn a negative value into 0.
- `#3032` is written only when a calibration finishes. A failed or aborted run
  keeps the old value.
- Edge angle: the zero on the axis along the edge now lands on the start point
  (the current offset is added). In PROBE POSITION ONLY mode the rotation is
  left alone and the angle shown is relative to it.

---

## Remote load

`scripts/pb_load.py "<file>.ngc"` loads a G-code file into the running Probe
Basic **the same way its file browser does** (qtpyvcp `program_actions.load`),
so the program name, text and backplot on screen show what will run. Added
2026-12-24 after a file opened from a script with `linuxcnc.command().program_open()`
was loaded in the task while the screen still showed the old program.

- **How:** the script writes `probe_basic/remote_load/.load_request.json`; the
  watcher inside Probe Basic (`probe_basic/remote_load/remote_load.py`, started by
  the TEACH POINTS tab, `REVERT: REMOTE LOAD` in `user_tabs/shop_hub/shop_hub.py`)
  checks it twice a second, loads the file and writes `.load_result.json`. The
  script prints `LOADED:` / `REFUSED: <why>` / `NO ANSWER`.
- **Refuses** while a program runs, is paused or MDI is busy; files that don't
  exist, aren't `.ngc`/`.nc`/`.tap`, or are outside `[DISPLAY]PROGRAM_PREFIX`
  (`nc_files/`). It never starts a program: Cycle Start stays manual.
- **Off:** `[DISPLAY] REMOTE_LOAD = 0` (restart Probe Basic), or delete the
  `REVERT: REMOTE LOAD` blocks. Needs a Probe Basic restart after it's added.

## Home prompt

**Not yet run on the machine.**

When the machine is switched on and not every joint is homed, Probe Basic asks
**HOME THE MACHINE?** with **YES, HOME ALL AXES** (green) and **NO, NOT NOW**.

- **YES** runs Probe Basic's own REF ALL (`machine.home.all`): every joint in
  `HOME_SEQUENCE` order, Z, then X, then Y (A homes in place). Joints that are
  already homed are homed again, so Z always goes up first.
- **NO**, Esc or Alt+F4 close it. It asks again at the next machine-on.
- **When it asks:** once per machine-on, 0.5 s after the machine comes on (drives
  enabled), and only when nothing else is going on: no program, MDI or pause, no
  axis moving (jog, pendant), no homing, Probe Basic's window up and no other
  dialog open. If Probe Basic starts with the machine already on, it asks once
  the window is up.
- **After an aborted homing** it names what is left: "X, Y and A are not homed.
  Homing moves Z, then X, then Y." YES still homes everything, Z first.
- **It closes by itself** on machine off or E-stop, when homing starts some other
  way (REF ALL, pendant), when everything is homed, and when a program or MDI
  starts. It doesn't come back until the next machine-on.
- **Hard to hit by accident:** Enter and Space do nothing (no default button, no
  keyboard focus). Both buttons ignore clicks for their first 0.6 s on screen, so
  a click meant for the screen behind can't land on YES. After a click it stays
  0.4 s with that button held down, so the second click of a double-click can't
  hit a button behind it. YES checks again (machine on, idle, nothing moving, not
  homing) before it homes.
- **Look:** the house panel (flat `#636666`, 2 px black border, BebasKai), YES in
  the tool-change RESUME green, NO the house grey button. Centred over the main
  window. The shadow under it comes from xfwm4's compositor.
- **Code:** `probe_basic/home_prompt/home_prompt.py`, started by the TEACH POINTS
  tab (`user_tabs/shop_hub/shop_hub.py`, `REVERT: HOME PROMPT`).
- **Off:** `[DISPLAY] HOME_PROMPT = 0` (restart Probe Basic), or delete the
  `REVERT: HOME PROMPT` blocks in `shop_hub.py`.
- **Tests:** `python3 probe_basic/home_prompt/test_home_prompt.py` (no LinuxCNC
  needed, Qt offscreen; `--preview PATH` draws it).

---

## Local fixes to Probe Basic macros

The `probe_basic/subroutines/` folder holds Probe Basic's macros with a few
machine-specific fixes. Re-apply them if you merge in a newer Probe Basic:

- **Pocket / valley / calibration probe feed.** Several `probe_*.ngc` files
  passed `[3017]` (a literal 3017 mm/min) instead of `[#3017]` (the traverse
  feed parameter). Fixed here.
- **`probe_spindle_nose.ngc`** refuses to run with any tool loaded (it needs
  an empty collet, T0). With the touch probe loaded, HAL routes the probe input
  to the probe, so a setter probe would never trip and Z would crash.
- **Probe macros** refuse G20, a rotated work offset and zero widths. See
  [Probing](#probing-what-the-macros-refuse).
- **`tool_touch_off.ngc`** has many changes. See
  [TOOL_CHANGE.md](TOOL_CHANGE.md#how-the-length-is-calculated).

---

## Upgrading Probe Basic

1. Compare your INI with the new `pb_required_ini_settings.ini`.
2. Keep: `SUBROUTINE_PATH`, `REMAP=M600/M201/M202/M203`, `TOOL_CHANGE_*`,
   `ON_ABORT_COMMAND`, `USER_DROS_PATH`, `USER_TABS_PATH`, `CONFIG_FILE`.
3. Merge `probe_basic_postgui.hal` by hand. Keep the spindle and probe
   differences above.
4. If you take new macros, re-apply the local fixes.
5. If `linuxcnc.var` got reset, re-teach the setter position (`#5181–#5183`)
   and spindle zero (`#3010`).

## Screen load

**Why:** while the machine moves, Probe Basic reads the status every 75 ms and redraws positions,
backplot and G-code view. In the recordings of 2027-01-01 the EtherCAT frame leaves 0.1 to 0.4 ms
late at exactly those moments (`logs/jobs/20270101_mill_session`, section 1c). `sync0Shift` 600000
keeps that harmless; this makes it rarer and shorter.

`probe_basic/screen_load/`, started by `user_tabs/shop_hub` (`REVERT: SCREEN LOAD`). Settings in
`[DISPLAY]`, read when Probe Basic starts. As shipped nothing changes.

| Setting | As shipped | Lighter | What you notice |
|---|---|---|---|
| `BACKPLOT_SMOOTHING` | 1 | 0 | Jagged lines in the 3D view |
| `FPS` (Probe Basic's own) | not set, 30 | 2 | The tool in the 3D view moves in steps |
| `GCODE_FOLLOW_MS` | 0 | 500 | The highlighted line jumps twice a second |
| `SCREEN_REFRESH_MS` | 75 | 200 | Everything updates 5 times a second, positions too |

**The test** (about 10 minutes, air only, no spindle), on the launcher the jump tests used:

1. `python3 scripts/jump_test_gcode.py` if `jump_test.ngc` is not in `nc_files` yet.
2. In `ethercat_mill.ini` set `SCREEN_TEST = 1`. Never edit `ethercat_mill_no4th.ini` or another copy:
   every launcher writes them again from `ethercat_mill.ini`, with these settings in them.
3. Close LinuxCNC if it started by itself, then `./launch-tpnext.sh`. Home, Z up, 60 mm free in X and 30 each way in Y. Hand on the E-stop.
4. Second terminal: `source ~/src/linuxcnc-tpnext/scripts/rip-environment`, then
   `python3 scripts/jump_capture.py --blocks --tag screen`. Start it before the program.
5. Run `jump_test.ngc` to the end (3.5 minutes), wait 5 seconds, then Ctrl+C. Every 4 seconds
   another part of the screen freezes. That is the test. Positions, E-stop and buttons stay live.
6. `python3 scripts/screen_report.py` says if it is the screen and which settings to use.
7. Put those in `ethercat_mill.ini`, `SCREEN_TEST = 0`, restart with `./launch-tpnext.sh`, and record
   `jump_test.ngc` once more with `--tag screenfix`. Fewer and smaller late sends in its report: keep them.

For jerk limiting use `./launch-jerk.sh` and `~/src/linuxcnc-tpnext-jerk` in the same steps. The settings
work with every launcher.

It only acts while a program named `jump_test*` runs. **Undo:** the values as shipped, or delete the
`REVERT: SCREEN LOAD` blocks.
