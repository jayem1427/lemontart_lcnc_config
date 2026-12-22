# OP1 pocket side: chip welding, 2026-12-17 and 2026-12-21

Aluminium part in the H67 vise (G54, Z0 = jaw top). T3 is a 1/4" 3-flute flat
endmill at S24000. MQL recipe "iwp023 mql", 2 Hz / 3 %. On 12-21 FLOW OVERRIDE
was 200 %, so the log shows a 30 ms pulse every 500 ms (6 %). Chips welded to
the endmill on both nights. On 12-21 the endmill was destroyed.

## G-code (copies of what ran, from `nc_files/fusion/`)

| File | What it is |
|---|---|
| `OP1 pocket side.ngc` | First post (12-16). Run on 12-17 and stopped at line 6187 (OP1-2 Outside rough) after the first chip weld |
| `OP1 pocket side real bore fixed.ngc` | Re-post (12-21). OP1-2 is identical to the first post |
| `... - from OP1-2.ngc` | Header + everything from OP1-2. Run on 12-21 and cancelled at its line 1250 (air) |
| `... - OP1-2 from line 2000.ngc` | Header + `G53 Z0` + entry, then line 2000 onward of the file above (just before where 12-17 stopped). This is the run where the endmill died |

## Signal logs (`logs/signals/`, 100 Hz, columns in the CSV header)

| Log | Run |
|---|---|
| `20261217_022712_OP1_pocket_side.ngc.csv.gz` | 12-17, short start |
| `20261217_022813_OP1_pocket_side.ngc.csv.gz` | 12-17, the run that welded in OP1-2 |
| `20261221_231447_..._from_OP1-2.ngc.csv.gz` | 12-21, OP1-2 from the start, cancelled (air) |
| `20261221_232121_..._OP1-2_from_line_2000.ngc.csv.gz` | 12-21, the run that killed the endmill (160 s) |

Each has a `.summary.txt` next to it.

## First look at the 12-21 failure run (not a full analysis)

- The `line` column stays on the last line read ahead, so it can't be used for position.
  Use `x_pos/y_pos/z_pos` (machine mm) minus G54 (X 97.4299, Y 142.1589, Z −96.5594)
  and the T3 length (23.1579).
- **The spindle current peaked at 5.3 A at t = 122.4 s**, at G54 X −4.3 Y −6.2,
  tip Z about 6.7. That's in the centre recess, so most likely **OP1-4 Recess rough**
  (its floor is Z5.8), not OP1-2. The current was about 1.8 A while cutting before that.
  This is the first place to look.
- The Y drive following error of 2.63 mm (in the summary) happened at t = 0.5 s
  during the first rapid, with the spindle still stopped. It isn't the crash.
- All three axes reach about 80 % torque somewhere in the run. That's the `0x6072`
  torque limit, and the rapids reach it too. Check which peaks happen while cutting.

To do: plot spindle amps, axis torque and following error against G54 position
for t = 100–160 s. Find where the load starts climbing, and whether the axes
were held back by the torque limit before the endmill broke.
