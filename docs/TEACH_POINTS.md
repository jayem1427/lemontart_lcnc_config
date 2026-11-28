# Teach points

Every taught position on the mill, where its value lives, and how to teach it.
The **TEACH POINTS** tab in Probe Basic shows the same list with live values:
amber means a point still needs teaching, grey means optional and unset, green
marks the active work offset. The tab is read only: it never moves the machine
or changes a value.

The values come from `linuxcnc.var`, which LinuxCNC only saves on a mode
change, an abort and on exit. If you have just taught something, press
**REFRESH**: it asks LinuxCNC to save now (only while it is idle) and reads
the file again.

This page is generated. The list is
`probe_basic/user_tabs/teach_points/points.py`; after changing it, run:

```
python3 probe_basic/user_tabs/teach_points/points.py --markdown
```

and paste the output below the line. "Code" is what to search for: a `#number`
is a parameter in `linuxcnc.var`, anything else is an INI key or a constant in
a macro. Values are the ones committed in the repo, in machine (G53) mm.

---

## Machine

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| Home (Machine Zero) | `INI [JOINT_n] HOME_OFFSET` | REF ALL. A joint with DRIVE_HOME_ENABLE = 1 homes on its encoder index, the rest on their switch. Offsets are measured, see DRIVE_HOMING.md | Everything in G53 | OFFSETS  X -3.5782  Y 8.5167  Z 2.0   INDEX HOMING  X ON  Y ON  Z OFF |
| Park After Homing | `INI [JOINT_n] HOME` | Edit the INI. GO TO HOME (go_to_home.ngc) uses the same X and Y | Where each axis stops after REF ALL | X 0.000  Y 10.0  Z 0.0 |
| Soft Limits | `INI [AXIS_*] MIN_LIMIT / MAX_LIMIT` | Edit the INI | Jogging and every move | X -254.0..370.0  Y -254.0..308.0  Z -203.2..400.0 |

## Tool Change (G53 mm)

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| Tool Load Spot | `tool_touch_off.ngc  #<tool_load_x/y/z_coords>` | Edit the three numbers in the macro | M600: where the spindle waits for you to swap the tool | X 270.000  Y 100.000  Z 0.000 |
| Tool Setter Position | `#5181 #5182 #5183  (G30)` | Jog over the setter, Tool page: SET TOOL TOUCH OFF POS (G30.1) | M600 length probe, GO TO G30 | X 275.231  Y 240.451  Z 0.000 |
| Spindle Nose Zero | `#3010` | No tool in the spindle, Tool page: PROBE SPINDLE NOSE ZERO | M600: tool length = trip height - this | Z 102.2019 |
| G28 Park | `#5161 #5162 #5163  (G28)` | MDI G28.1 at the spot (unused here: GO TO HOME goes to the park position) | G28 in a program | not set |

## Probe (T99)

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| Probe Tool Number | `#3014  (HAL routing is fixed at 99)` | Probe screen, then UPDATE PROBE PARAMS | Probe routines; probe input routing | T99 |
| Probe Calibration Offset | `#3032` | Probe screen: calibrate on a ring or square of known size | Every XY probe result | 0.0343 MM |

## Laser Setter (G53 mm)

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| Beam X / Y | `#5501 #5502` | Laser Setter tab: CAPTURE BEAM | Laser diameter measurement | X 1.102  Y 276.469 |
| Beam Z | `#5504` | MDI: o<laser_set_beam_z> call (length experiment only) | Laser MEASURE LENGTH | not set |
| Beam Width Cal / Master Pin | `#5516 #5517` | Laser Setter tab: calibrate on the master pin | diameter = raw + #5516 | -0.9997 MM   PIN 6.000 |

## Vise Stop

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| Vise Wcs / Jaw Axis / Pin Side | `#5586 #5580 #5581` | Vise Stop tab. The WCS itself is probed at the vise center | GO TO STOP | NOT SET   JAWS ALONG Y   PART TOWARD - |
| Pin Depth / Nose Clearance / Part Length | `#5583 #5587 #5585` | Vise Stop tab (depth and clearance: edit linuxcnc.var) | GO TO STOP | 10.0 BELOW Z0   5.0 ABOVE   L 0.000 |

## Work Offsets (G53 mm)

| Point | Code | How to teach it | Used by | Value in the repo |
|---|---|---|---|---|
| G54 | `#5221-#5223  (R #5230)` | Probe screen routines, SET Z, or G10 L2 P1 | Programs running in G54; vise stop if selected | X 97.013  Y 141.891  Z -96.891 |
| G55 | `#5241-#5243  (R #5250)` | Probe screen routines, SET Z, or G10 L2 P2 | Programs running in G55; vise stop if selected | X 97.013  Y 141.891  Z 0.000 |
| G56 | `#5261-#5263  (R #5270)` | Probe screen routines, SET Z, or G10 L2 P3 | Programs running in G56; vise stop if selected | not set |
| G57 | `#5281-#5283  (R #5290)` | Probe screen routines, SET Z, or G10 L2 P4 | Programs running in G57; vise stop if selected | not set |
| G58 | `#5301-#5303  (R #5310)` | Probe screen routines, SET Z, or G10 L2 P5 | Programs running in G58; vise stop if selected | not set |
| G59 | `#5321-#5323  (R #5330)` | Probe screen routines, SET Z, or G10 L2 P6 | Programs running in G59; vise stop if selected | not set |
| G59.1 | `#5341-#5343  (R #5350)` | Probe screen routines, SET Z, or G10 L2 P7 | Programs running in G59.1 | not set |
| G59.2 | `#5361-#5363  (R #5370)` | Probe screen routines, SET Z, or G10 L2 P8 | Programs running in G59.2 | not set |
| G59.3 | `#5381-#5383  (R #5390)` | Probe screen routines, SET Z, or G10 L2 P9 | Programs running in G59.3 | not set |
