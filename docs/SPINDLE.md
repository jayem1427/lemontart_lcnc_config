# Spindle (H100 VFD over Modbus)

The spindle is a 24 000 RPM motor on an H100 VFD. LinuxCNC talks to the VFD
over RS-485 Modbus. It sets the speed and direction, reads back the actual
frequency and current, and watches for faults. There is no encoder.

If you've never set up Modbus in LinuxCNC, read [MODBUS.md](MODBUS.md) first.

## Connection

| Setting | Value |
|---------|-------|
| Adapter | CH340 USB-RS485, `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0` |
| Serial | 38400 baud, 8 data bits, no parity, 1 stop bit (8N1) |
| Modbus slave ID | 1 |
| Driver | `mb2hal` (component name `mb2hal`), loaded at the top of `custom.hal` |
| Register map | `h100.mb2hal` |

The VFD's own communication settings (baud, format, address, and "run and
frequency from RS-485") are set on the VFD's keypad. The parameter numbers are
in the H100 manual: [`reference/h100 manual.pdf`](reference/h100%20manual.pdf).

## Registers used

Register numbers in `.mb2hal` files are **decimal**. The manual lists them in
hex.

| What | Register (hex / decimal) | Function | HAL pin |
|------|--------------------------|----------|---------|
| Set frequency | 0x0201 / 513 | 06 write | `mb2hal.freq_set.00.float` |
| Run / stop / direction | 0x0200 / 512 | 06 write | `mb2hal.vfd_ctrl.00.float` |
| Output frequency, current, … | 0x0000 / 0, 4 registers | 04 read | `mb2hal.freq_fb.00` … `.03` |
| Current fault code | 0x000A / 10 | 04 read | `mb2hal.vfd_fault.00.float` |

## How it's wired in HAL (`custom.hal`)

```
spindle speed (RPM) → × 0.166666 → freq_set           (RPM → VFD 0.1 Hz units)
M3 / M4 / M5 → mux4 → vfd_ctrl                        (3 = run fwd, 5 = run rev, 8 = stop)
freq_fb.00 → × 6 → spindle.0.speed-in                 (back to RPM)
freq_fb.02 → × 0.01 → spindle-current                 (amps)
|command − feedback| ≤ 50 RPM, and the Modbus link is up → wait 0.5 s → spindle.0.at-speed
any fault code ≠ 0 → halui.estop.activate
LinuxCNC closes → shutdown.hal writes stop (8) to vfd_ctrl
```

- **M3 and M4 are swapped.** The VFD's forward/reverse is backwards relative
  to LinuxCNC on this machine, so **`M3` runs the VFD in reverse**. The swap is
  two lines in `custom.hal` marked `REVERT:`.
- **The 0.5 s at-speed delay.** After the feedback matches the command
  (±50 RPM), HAL waits another 0.5 s before releasing the program. It was 5 s
  until 2026-12-30 (issue #84). In 32 logged speed changes (12-27 and 12-28) the
  RPM was within 6 of the command 0.5 s after that point, so the rest of the wait
  did nothing: about 4.5 s lost per change. Change
  `spindle-at-speed-delay.on-delay` to tune it (`SPINDLE SETTLE` in `custom.hal`).
- **Any VFD fault stops the machine.** Every non-zero fault code triggers a
  software E-stop (`comp.1`, marked `ANY-VFD-FAULT` in `custom.hal`). Until
  2026-12-03 only 64 (E.OCS, overcurrent) and 92 (E.oHS, inverter overheat)
  did, so any other trip let the spindle coast to a stop while the program
  kept feeding (issue #67). The E-stop fires on the change to a fault, so a
  code the VFD keeps reporting E-stops once: reset it at the VFD.
- **Lost Modbus link** (issue #67). `mb2hal` keeps the last good reading when the
  RS-485 cable or adapter drops. So `custom.hal` (`VFD LINK LOST`) counts failed
  reads of the frequency: 3 or more in a row means the link is lost. It takes
  about 6 s to notice a cut cable. While lost, `spindle.0.at-speed` is false, so
  a program waits instead of cutting, and the [stall guard](#stall-guard) holds
  the feed if it is cutting. A lost link does not E-stop, and `M5` cannot reach
  the VFD: use the E-stop that cuts power, or the VFD's own stop.
- **Closing LinuxCNC stops the spindle.** `shutdown.hal` (`[HAL]SHUTDOWN` in the
  INI) writes "stop" to the VFD on the way out, also when Probe Basic crashes.
  Before, the VFD kept its last "run".
- **What none of this covers.** If the PC itself dies, or the cable is already
  off, nothing can tell the VFD to stop. A stalled cutter is not seen either:
  the VFD reports the frequency it sends, not the speed the spindle turns at.
  The E-stop is the answer to both.
- **Probe Basic's RPM and load gauges** read `spindle-speed-in` and
  `spindle-current` (`probe_basic_postgui.hal`). Load % assumes about 4.2 A at
  full load (`mult2.7.in1 = 23.81`).

## Stall guard

`stall_guard.hal` watches for a cutter that is loading up. Added after the
12-21 chip weld, when T3 snapped in a ramp with every drive under its 80 %
torque limit. **Stop mode is on (2026-12-22)**: a trip of check 1, 2 or 3 stops
the feed. It has not yet been seen on the machine: the first-run steps are in
[ROADMAP.md](ROADMAP.md).

| Check | Trips when | Must last | In STOP mode |
|-------|-----------|-----------|--------------|
| 1. Z push | Z servo pushes down harder than 30 % | 50 ms | Holds the feed, then aborts and lifts Z |
| 2. Load | Spindle over 4.2 A while Z has been feeding down for 0.5 s | 0.3 s | Holds the feed, then aborts and lifts Z |
| 3. Spindle | VFD output under 70 % of the commanded rpm, or the VFD link is lost | 4 s (a lost link: at once when detected, about 6 s after the cable is cut) | Holds the feed. **Never lifts Z** |
| 4. X / Y torque | X or Y servo torque over 33 % (issue #79) | 50 ms | **Warns only, always.** Once per program run for each axis |

Checks 1 to 3 look only during G1/G2/G3 in a running program with the spindle on
and the axes moving. Rapids, probing, jogging and waiting for at-speed are
ignored. The load check is for ramps and plunges only: flat cutting passes have
run at 4.5 A. A G1 typed in MDI with the spindle on is watched too.

Check 3 catches a VFD that stopped or slowed down. It cannot catch a stalled
cutter: the VFD "feedback" sits 6 rpm under the command whatever the load (it
did so through the whole 12-21 failure). Its 4 s is longer than the VFD takes to
ramp up (3.9 s from 0 to 24 000 rpm), so raising the spindle override in a cut
does not trip it. It never lifts Z, so a cutter that may not be turning is not
dragged out of the part. X and Y limits: healthy jobs peaked at 26 %, the 12-21
run that snapped T3 reached 41 %.

**Warn only** (`stall-hold.in-3` = 0). A trip shows a red message and adds a row to
`logs/stall_guard.csv`. The program carries on. Each check warns once per run.

**Stop mode (the default).** `stall-hold.in-3` is 1 at the bottom of `stall_guard.hal`
(switch live with `halcmd setp stall-hold.in-3 0/1` until the next restart; do it with no
program running, or a warning already given in that run stops the feed at once). A trip then holds
`motion.feed-inhibit`: the axes stop at once (realtime HAL, no Python involved).

**Then, after a Z or load trip, it stops the job and lifts Z (2026-12-22, `REVERT: STALL RETRACT`).**
`scripts/stall_guard.py` aborts the program, waits for the latch to clear (it
releases when the program stops), and lifts **Z only** to `G53 Z0`: the first
5 mm at F500 so a welded lump or a broken stub comes out gently, then a rapid.
X and Y never move. The abort runs `on_abort.ngc` (M5), but the lift starts
within a fraction of a second, while the VFD is still slowing the spindle down,
so the cutter climbs out turning. After the lift it sends `M5 M9` again (an abort
once left the spindle on) and switches to Manual so you can jog. It only moves if
the machine is on, Z is homed and the latch has cleared; otherwise it says why and
you jog up by hand. Each lift move is checked to have arrived: if you press STOP,
or the feed override is 0, nothing more is sent, the spindle is stopped and the
message says to jog Z up by hand. The log row says what it did. The job can't be resumed: start
again from a line. Switch off: `setp stall-guard.retract-enable 0` at the bottom of
`stall_guard.hal` (live: `halcmd setp stall-guard.retract-enable 0`); you then get
the plain feed hold: **STOP**, jog Z up, or **FEED HOLD**, **CYCLE START** to carry on.
Not yet seen on the machine. Also not known: how long the VFD takes to slow down
from 24 000 rpm (the logs stop too soon after an M5 to show it).
LinuxCNC ignores feed-inhibit while feed override is switched off (M50 P0) and
in spindle-synchronised moves, and a feed override of 0 % stalls the lift.

- Trips so far: `python3 scripts/stall_guard.py --show`
- Try a limit on old logs first:
  `python3 scripts/stall_guard.py --replay logs/signals/<run>.csv.gz --set stall-z-cmp.min=-35`
- After editing any HAL file: `python3 scripts/stall_guard.py --check` and `--selftest`,
  then `scripts/hal_dryrun.sh` on the mill (only that proves the pins exist in the build it runs)
- Off: comment out `HALFILE = stall_guard.hal` in `ethercat_mill.ini`

**What the logs say** (7 logs with feed data, 11-25 to 12-21):

| | Worst Z push for 50 ms | Worst ramp current for 0.3 s |
|---|---|---|
| Six runs where nothing broke | -16 % | 3.3 A |
| Limit | -30 % | 4.2 A |
| 12-21 run that snapped T3 | -46 % | 5.3 A |

On the 12-21 run the load check trips at 121.62 s (the first bad ramp, 38 s
before the break) and the Z push check at 159.42 s. The cutter snapped at
159.72 s. No other log trips. A Z limit of -20 % still gives no false trip; -15 %
does. A current limit of 3.5 A gives none; 3.0 A does.

**What it cannot do.** It would not have caught the 12-17 weld, where ramp load
only crept from 2.9 to 3.4 A. The VFD current updates about every 0.3 s, so only
the Z push check is fast, and 0.3 s of warning may not save a cutter. The limits
come from few cuts, all with a 1/4 in cutter: a big drill or cutter may push
past 30 % legitimately.

## Checking it

```bash
halcmd show pin mb2hal                 # all VFD pins
halcmd getp mb2hal.vfd_fault.00.float  # 0 = no fault
```

`halcmd getp mb2hal.freq_fb.num_errors` is 0 while the link is good.

Then `M3 S6000`. `spindle.0.speed-in` should read about 6000, and
`spindle.0.at-speed` should go true about 0.5 s after that. `M5` stops it.

To test the wiring without LinuxCNC, see [MODBUS.md](MODBUS.md#bench-testing).

## Different spindle?

Keep the structure (scale → command, feedback → `speed-in`, compare →
at-speed) and change `h100.mb2hal` to your VFD's registers. Recompute the
scale factor: it converts RPM into whatever units your VFD's frequency
register uses. If you have an encoder instead, wire it to `spindle.0.speed-in`
and drop the Modbus feedback.
