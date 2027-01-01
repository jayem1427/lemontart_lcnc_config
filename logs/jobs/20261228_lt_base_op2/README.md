# LT base OP2 (top side up), 2026-12-28

`LT base OP2 top side up (G55 Inception).ngc` (DJR Batch Post 1.4.0), Inception
vise, G55. Run 01:39:37 to 02:16:20, **36.7 min** including tool changes. No
notes from Jon; everything here is from the logs:

- `probe_log.csv`: copy of `logs/probe/2026-12-28_probe.csv` (bore probe + M600 touches)
- `signals_summary.txt`: copy of the signal logger summary. The full 82 MB CSV
  stays on the mill (`logs/signals/20261228_013937_unload_spindle.ngc.csv`,
  gitignored). The logger named it after `unload_spindle.ngc`, the file that was
  loaded when it started; it is the OP2 run.

Z setup (from the OP1 notes): the hat top is 15.2 mm above the Inception jaw top.

## Setup: bore probe (00:32–00:34)

T99, `probe_round_pocket_center` with the probe screen at slow 50 / fast 400 /
traverse 3000 mm/min. Two runs:

| Time | Active WCS | Centre X | Centre Y |
|---|---|---|---|
| 00:33:23 | **G54** (by mistake) | 163.8680 | 117.1313 |
| 00:33:27 | switched to G55 | | |
| 00:34:08 | G55 | 163.8694 | 117.1315 |

- The two centres agree to **1.4 µm in X and 0.2 µm in Y**.
- Each wall is touched twice (fast, then slow). Between the slow touches the
  stylus centre travels 6.889 mm in X and 6.984 mm in Y: the bore reads about
  **95 µm bigger in Y than in X**. Not checked whether that's the part or the
  probe's lobing (Probe Cal `#3032` is one number for both axes).
- G55 Z was not touched: it stays **−108.3007** (the 12-27 jaw-top touch-off;
  fixture INCEPTION still says −108.2843).
- **The first run overwrote G54 X Y** (was X 222.0478 Y 165.1658, the H67 vise
  WCS; Z unchanged at −96.6864). Re-probe G54 before the next H67 job.

## Ops and time

Times in seconds from the start of the log (tool-change times from the M600
touches, op starts from the program line).

| Op | Tool | Start | Time | Notes |
|---|---|---|---|---|
| B2-1 Starter holes D3.1 | T2 | 15 | ~3 min | incl. load + measure |
| B2-2 Rough all incl. top, M8s full depth | T3 | 193 | **11.3 min** | X hit the torque limit (below) |
| B2-3 Arc slot rough | T3 | 875 | 3.3 min | |
| B2-4 Floor finish, both levels | T3 | 1071 | 1.2 min | |
| B2-5 M8 counterbores D14 finish | T3 | 1144 | 0.6 min | |
| B2-6 Step wall finish | T3 | 1182 | 0.2 min | |
| tool change T10 | | 1193 | 2.6 min | |
| B2-7 Arc slot leftovers | T10 | 1351 | 4.2 min | |
| B2-8 M6 clearance D6.6 thru | T10 | 1603 | 1.8 min | |
| tool change T4 | | 1711 | 4.0 min | |
| B2-9 Arc slot finish, 3 mm ball | T4 | 1951 | 1.5 min | |
| tool change T9 | | 2042 | 2.1 min | |
| B2-10 Top chamfers 1.0 and ledge 0.5 | T9 | 2172 | 0.5 min | then M30, G54 reset |

About 9 of the 37 minutes are tool changes.

## Signals

| | X | Y | Z |
|---|---|---|---|
| Peak torque | **80.7 %** | 66.8 % | **80.8 %** |
| RMS torque | 7.7 % | 8.8 % | 14.8 % |
| Peak following error at the drive | 77 µm | 60 µm | 131 µm |
| Peak speed (mm/min) | 26 030 | 29 810 | 10 801 |

- **X reached its 80 % torque limit (0x6072) during B2-2 roughing**, 6 samples
  ≥ 79 % at 411–614 s (program lines 17389, 17814, 21234, 22777, 24640, 43167).
  All on adaptive moves at only 1.1–3.7 m/min with the spindle at 24 000, so
  it's cutting load, not acceleration. No drive fault, and the drive's following
  error stayed under 77 µm. If B2-2 is sped up, this is where it runs out first.
  *Later check (2026-12-31): these are single 10 ms samples that come with a jump in
  following error along the direction of travel, so more likely a position that reached
  the drive late than cutting load. The cause is open. See docs/JERK_LIMITING.md,
  "Command jumps".*
- **Z's 80.8 % was not cutting:** line 96333 at the start of B2-9, Z rapiding
  down at 9.5 m/min right after the T4 change (spindle still spinning up, 1140
  rpm). That's the acceleration peak of a rapid.
- Spindle: peak 3.55 A (B2-1 drilling), 23 994 rpm feedback at 24 000 commanded,
  no VFD fault. Roughing peaked at 2.45 A.
- MQL: 1.1 Hz / 10.2 % (the all-tools recipe) throughout; MQL stayed on during
  tool changes (`#5599` = 0).

## Tool lengths (M600 slow touch, setter at G53 X275.231 Y240.451)

| Tool | 12-28 | 12-27 (OP1) | Difference |
|---|---|---|---|
| T2 3.1 drill | −84.4299 | −84.2894 | 140.5 µm (re-clamped?) |
| T3 1/4" flat | −79.6719 | −79.6722 / −79.6746 | **0.3 µm** |
| T10 | −89.5795 | | |
| T4 3 mm ball | −90.5923 | | |
| T9 spot drill | −84.6981 | −84.7377 | 39.6 µm (re-clamped?) |

T3 stayed in its holder overnight and measures within 0.3 µm of yesterday. T2
and T9 differ by more than the setter's repeat, which fits the tools having been
taken out and put back.

## Not in the logs

`LT base OP2 FIX outside skin.ngc` (B2-11, T3 one pass around the outside at
Z10.5, posted 12-27 22:52) did not run in this session's logs.
