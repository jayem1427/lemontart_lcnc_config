# Teach points

Every taught position on the mill, where its value lives, and how to teach it.
The **TEACH POINTS** tab in Probe Basic (inside MORE) shows the same list with
live values, one line per point. **Tap a line** and the bar at the bottom shows
its code, how to teach it, and its buttons. Amber NOT TAUGHT means a point
still needs teaching, a grey dash means optional and unset, green is the
active work offset.

All buttons are refused unless the machine is on, X Y Z are homed and LinuxCNC
is idle.

- **The values are refreshed first.** GO TO XY, GO TO Z, SAVE and SET have
  LinuxCNC write `linuxcnc.var`, and refuse if that fails or the file does not
  match the live work offset.
- **Everything is checked again after a dialog.** If you jogged, changed the
  tool or changed the offset while it was up, nothing happens: press again.
- **SAVE and SET need G21.**
- **They report success only when the value is really there**, otherwise NOT
  SAVED, NOT TAUGHT or WORK OFFSET NOT SET.

- **GO TO XY.** Tap it once: it turns amber **CONFIRM** for 3 s and the bar
  says where it will go. Tap again. It runs `o<teach_go_xy>`: `G53 G0 Z0` (top
  of travel) first, then a `G53 G0` in X and Y only. Refused if the target is
  outside the soft limits.
- **GO TO Z.** Only works once X and Y are at that point (GO TO XY first). It
  asks in a dialog, showing the exact machine Z, then feeds there at
  1000 mm/min (`o<teach_go_z>`, `G53 G1`). For a **work zero** (work offsets
  and fixtures) it adds the loaded tool's length from the tool table, so the
  tool **tip** goes to Z0; a tool with no length is refused. For machine
  points (park, tool load, setter, G28) Z is the spindle-nose position.
  **Refused while the touch probe (T99) is loaded**: a plain `G1` has no probe
  stop, so it would drive the stylus into whatever is at Z0. Checked in the tab
  and again in the macro.
  Refused above machine Z0 or below the Z soft minimum. **Nothing checks what
  is under the tool**: a part taller than Z0 will be hit, so watch it and keep
  a hand on feed hold.
- **TEACH HERE** (JOB PARK): stores the current machine X Y after asking.
  Refused below Y 5 or outside the soft limits. See [CAM.md](CAM.md), "End of
  the program".
- **SAVE FROM G5x / SET G5x** (fixtures only), see below.

## Fixtures

A fixture is a named work zero for something that always sits in the same
place, kept in permanent parameters so it survives whatever happens to G54.
The first one is **LEFT 52MM PLATE, H67 JAWS ALONG Y** (`#5590 #5591 #5592`,
X Y Z in machine mm; row `H67 LEFT`).

**G54 is the work offset for anything in the H67 vise on the zero-point
plate** (set 2026-12-17). Its value was saved into this fixture the same day:
X 97.4299, Y 142.1589, Z −74.1291. That Z is 22.4 mm above the jaw top the
VISE ZERO wizard probed (`#4901` = −96.532), so it's the top of the part or
block that was clamped then, not the jaw. Re-probe Z for each part. If G54
ever gets overwritten, make G54 active, tap H67 LEFT, **SET G5x**.
**Since 2026-12-30 the live G54 is not the H67 vise:** X Y are the Inception bore centre (12-28)
and Z is the Inception jaw top. Jon knows and is fine with it. Re-probe G54 before an H67 job.

**G55 is the work offset for the Inception vise** (set 2026-12-17, re-set
2026-12-23), saved in fixture **INCEPTION** (`#5596 #5597 #5598`):
X 223.4315, Y 165.4948, Z −108.2843 (G53 mm; re-probed 2026-12-24 after the Y ball-nut
bolts were tightened: bore centre with the touch probe, Z with T99 on the jaw top, 0.020 mm
above the T3 touch-off of 12-23).

- **X0 Y0 is the centre of the part / bore** (first jogged by Jon with T3 on 2026-12-23 at
  X 222.9720 Y 162.9762; re-probed 2026-12-24). Until
  then it was the back right corner of the fixed jaw, X 260.7079 Y 195.6527, which
  is 37.74 mm in +X and 32.68 mm in +Y from the new centre.
- **Z0 is the top of the Inception vise's jaw** (T3's tip, length 23.7223,
  touched on it; was −108.3711). **The part bottom (the seat) is 2.99 mm below the
  jaw top**, at G55 Z−2.99 (G53 Z −111.3616), probed 2026-12-30 with T99. **In CAM use 3.00**
  (the vise model's step; Jon, 2026-12-31): stock bottom at Z−3.00 in this WCS. Until then this page said 3.4 mm, which was 0.41 mm too deep.
  **The LT base CAM (run 12-27/28) used 3.5 mm**, and the plate came out 0.35 to 0.45 mm thin.
  One spot each on the seat and the jaw so far. Readings and what is left to do:
  [logs/metrology/20261230_inception_seat](../logs/metrology/20261230_inception_seat/README.md).
- **Live G55 on 2026-12-30:** Z −108.3690 (jaw top re-probed), X 163.8694 Y 117.1315 (bore
  centre of the 12-28 part). The INCEPTION fixture still holds the 12-24 values above, so
  **SET G5x would bring the old ones back** until SAVE FROM G5x is used.
- **Plan for this part:** the CAM is split into two setups. Setup 1 mills the hat
  down using this G55. Setup 2 probes the centre of the bore and runs the rest of
  the ops from that probed centre.
- To restore G55: make G55 active, tap INCEPTION, **SET G5x**.

- **Teach it:** probe the vise zero into a work offset as usual, make that
  offset active, tap the fixture row, **SAVE FROM G5x**. It asks first, then
  copies the offset's X Y Z into the fixture (`o<teach_fixture_save>`).
- **Use it:** make the offset you want active, tap the row, **SET G5x**. It
  asks, then writes the fixture's X Y Z into the active offset
  (`o<teach_fixture_apply>`, `G10 L2 P0`). It also sets that offset's rotation
  to 0, so a rotation left by edge-angle probing does not turn the job.
- **Add another:** add a line to `FIXTURES` in `points.py` with three free
  parameter numbers (5599 belongs to LinuxCNC: it turns DEBUG messages on and is set to 1 at every start) and add those numbers to
  `linuxcnc.var`, keeping it sorted, so LinuxCNC keeps them.

The values come from `linuxcnc.var`, which LinuxCNC only saves on a mode
change, an abort and on exit. If you have just taught something, press
**REFRESH**: it asks LinuxCNC to save now (only while it is idle) and reads
the file again.

This page is generated. The list is
`probe_basic/hub_tabs/teach_points/points.py`; after changing it, run:

```
python3 probe_basic/hub_tabs/teach_points/points.py --markdown
```

and paste the output below the line. "Code" is what to search for: a `#number`
is a parameter in `linuxcnc.var`, anything else is an INI key or a constant in
a macro. Values are the ones committed in the repo, in machine (G53) mm.

---


## Machine

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Home | `INI [JOINT_n] HOME_OFFSET` | REF ALL. A joint with DRIVE_HOME_ENABLE = 1 homes on its encoder index, the rest on their switch. Offsets are measured, see DRIVE_HOMING.md | Everything in G53 |  | X -3.5782  Y 8.5167  Z -5.0130 |
| Park | `INI [JOINT_n] HOME` | Edit the INI. GO TO HOME (go_to_home.ngc) uses the same X and Y | Where each axis stops after REF ALL | XY Z | X 0.000  Y 10.0  Z 0.0 |
| Job Park | `#5593 #5594  (#5595 = 0: off)` | Jog there, tap the row, TEACH HERE. Not taught: the PARK position. Y must be 5 or more | End of every job posted with 'Park after job' (o<park_after_job>) | XY | X 158.073  Y 234.448 |

## Tool Change (G53 mm)

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Tool Load | `tool_touch_off.ngc  #<tool_load_x/y/z_coords>` | Edit the three numbers in the macro | M600: where the spindle waits for you to swap the tool | XY Z | X 289.500  Y 29.139  Z 0.000 |
| Setter | `#5181 #5182 #5183  (G30)` | Jog over the setter, Tool page: SET TOOL TOUCH OFF POS (G30.1) | M600 length probe (X Y only, probes down from G53 Z0), GO TO G30 | XY Z | X 275.231  Y 240.451  Z 0.000 |
| Nose Zero | `#3010` | Empty collet (T0) over the setter, Tool page: PROBE SPINDLE NOSE ZERO (measures from G53 Z0); then re-measure every tool | M600: tool length = trip height - this |  | Z 102.2019 |
| G28 | `#5161 #5162 #5163  (G28)` | MDI G28.1 at the spot (unused here: GO TO HOME goes to the park position) | G28 in a program | XY Z | not set |

## Probe (T99)

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Tool No | `#3014  (HAL routing is fixed at 99)` | Probe screen, then UPDATE PROBE PARAMS | Probe routines; probe input routing |  | T99 |
| Probe Cal | `#3032` | Probe screen: calibrate on a ring or square of known size | Every XY probe result |  | 0.0343 |

## Laser Setter (G53 mm)

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Beam Xy | `#5501 #5502` | Laser Setter tab: CAPTURE BEAM | Laser diameter measurement | XY | X 1.102  Y 276.469 |
| Beam Z | `#5504` | MDI: o<laser_set_beam_z> call (length experiment only) | Laser MEASURE LENGTH |  | not set |
| Beam Cal | `#5516 #5517` | Laser Setter tab: calibrate on the master pin | diameter = raw + #5516 |  | -0.9997  PIN 6.000 |

## Vise Stop

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Vise | `#5586 #5580 #5581` | Vise Stop tab. The WCS itself is probed at the vise center | GO TO STOP |  | G54  JAWS Y  PART - |
| Stop Pin | `#5583 #5587 #5585` | Vise Stop tab. DEPTH below the vise Z0 and nose CLEARance above it: edit linuxcnc.var | GO TO STOP |  | DEPTH 10.0  CLEAR 5.0  LEN 30.000 |

## Fixtures (G53 mm)

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| Left 52Mm Plate, H67 Jaws Along Y | `#5590 #5591 #5592` | Probe its zero into a work offset, make that offset active, then SAVE | SET copies it into the active work offset | XY Z | X 97.430  Y 142.159  Z -74.129 |
| Inception Vise, Part Centre, Z Jaw Top | `#5596 #5597 #5598` | Probe its zero into a work offset, make that offset active, then SAVE | SET copies it into the active work offset | XY Z | X 223.432  Y 165.495  Z -108.284 |

## Work Offsets (G53 mm)

| Point | Code | How to teach it | Used by | Go to | Value in the repo |
|---|---|---|---|---|---|
| G54 | `#5221-#5223  (R #5230)` | Probe screen routines, SET Z, or G10 L2 P1 | Programs running in G54; vise stop if selected | XY Z | X 222.048  Y 165.166  Z -96.686 |
| G55 | `#5241-#5243  (R #5250)` | Probe screen routines, SET Z, or G10 L2 P2 | Programs running in G55; vise stop if selected | XY Z | X 223.432  Y 165.495  Z -108.284 |
| G56 | `#5261-#5263  (R #5270)` | Probe screen routines, SET Z, or G10 L2 P3 | Programs running in G56; vise stop if selected | XY Z | X 223.253  Y 175.778  Z -94.940 |
| G57 | `#5281-#5283  (R #5290)` | Probe screen routines, SET Z, or G10 L2 P4 | Programs running in G57; vise stop if selected | XY Z | not set |
| G58 | `#5301-#5303  (R #5310)` | Probe screen routines, SET Z, or G10 L2 P5 | Programs running in G58; vise stop if selected | XY Z | X 0.000  Y 224.003  Z 0.000 |
| G59 | `#5321-#5323  (R #5330)` | Probe screen routines, SET Z, or G10 L2 P6 | Programs running in G59; vise stop if selected | XY Z | not set |
| G59.1 | `#5341-#5343  (R #5350)` | Probe screen routines, SET Z, or G10 L2 P7 | Programs running in G59.1 | XY Z | not set |
| G59.2 | `#5361-#5363  (R #5370)` | Probe screen routines, SET Z, or G10 L2 P8 | Programs running in G59.2 | XY Z | not set |
| G59.3 | `#5381-#5383  (R #5390)` | Probe screen routines, SET Z, or G10 L2 P9 | Programs running in G59.3 | XY Z | not set |
