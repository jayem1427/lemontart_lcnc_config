# First run on real drives

A staged checklist for the first time Ringdown talks to a machine. It is
written for the Lemontart mill (four StepperOnline A6-EC drives, LinuxCNC with
the IgH master on the same PC), with notes where another machine differs.

Each stage has a pass condition. **Do not go on until the stage passes.**
Stages 0 to 3 cannot move anything: the core is opened in a mode that refuses
to enable a drive. From stage 4 on, someone stands at the E-stop.

Status of this document: every stage has been run against the simulator and
against emulated drives in the test suite. **None of it has been run on
hardware yet.** Expect to find something; write it in the last section.

The commands below use the installed interpreter
(`~/.local/lib/ringdown/venv/bin/python3`, see `INSTALL.md`). Shorten it once:

```sh
rd() { ~/.local/lib/ringdown/venv/bin/python3 -m ringdown.bus.rt "$@"; }
```

`<if>` is the EtherCAT network port, for example `enp0s31f6`. `rd list` prints
the names.

## Before you start

- [ ] Spindle stopped, no tool that can reach the vise or table, axes near the
      middle of travel (at least 20 mm from every end).
- [ ] You know what the E-stop button physically cuts. Ringdown does not read
      the mill's software E-stop input (slave 3 DI1) unless you add it as a
      limit input in stage 3.
- [ ] Ringdown is installed and the sudo steps from the installer are done
      (`packaging/install.sh --steps` prints them again): the raw-socket
      capability and the real-time limits. Details: `PERMISSIONS.md`.
- [ ] Back up the drive parameters if you have not (LinuxCNC tuning tab, SAVE
      preset). On the A6-EC every SDO write is stored in EEPROM.

## Stage 0: hand the bus over

Ringdown is its own EtherCAT master. It never shares the port with LinuxCNC.

1. Close LinuxCNC.
2. Stop the IgH master. These need your password, so run them yourself:

   ```sh
   sudo systemctl stop ethercat
   ```

3. Ask Ringdown whether the bus is free:

   ```sh
   rd conflict <if>
   ```

**Pass:** it prints `No other EtherCAT master found: the bus is free.`

If it does not, it prints what it found and the command that fixes it. On this
mill the IgH master uses the native `ec_e1000e` driver, so after the stop the
port may be missing from `rd list` altogether. Then:

```sh
sudo modprobe e1000e
sudo nmcli device set <if> managed no     # keep DHCP and IPv6 frames off the wire
```

The core runs the same test inside `scan` and `open` and refuses with the same
text, so a forgotten LinuxCNC cannot end in two masters on one wire.

## Stage 1: who is on the bus

![The bus after a scan](screenshots/01-connect-scan-1920.png)

*The Connect screen after a scan (simulated drives shown here).*

```sh
rd scan <if>
```

This goes no further than PREOP. No process data, nothing is written.

**Pass:** four slaves at positions 0 to 3, each vendor `0x00400000`, product
`0x00000715`, `DC yes`. Position N is joint N (0 = X, 1 = Y, 2 = Z, 3 = A).

- No slaves: wrong port, drive power, or the cable.
- `REFUSED: could not open network interface ...`: the raw-socket capability
  from the installer steps is missing.

## Stage 2: bus check (no enable)

```sh
rd check <if> --seconds 30
```

This is the first time the drives leave PREOP under Ringdown. It rewrites the
PDO mapping, locks the host loop to the reference clock, starts SYNC0, goes to
OP and watches for 30 s. Every drive is held at controlword `0x0006`; an enable
request is refused inside the cyclic thread. Motors stay off.

**Pass:** the first line reads `Bus check on <if>: PASS`, and in the report:

| Line | Expect |
|---|---|
| Each slave | `switch on disabled` or `ready to switch on`, mode 8, `PDO mapping read back OK`, `moved` under a few counts |
| `working counter` | `N of N`, 0 bad cycles |
| `distributed clock` | `locked`, worst phase error well under 20 µs |
| `jitter` | tens of µs on the PREEMPT_RT kernel, 0 overruns |
| `real-time` | `SCHED_FIFO, memory locked` |
| `limit input filter` | `5 cycles (5 ms)` |

What a failure means:

- **PDO mapping not confirmed.** The drive kept a different mapping. Do not
  go on: targets would land in the wrong object. Send the report.
- **Refused at SAFEOP or OP with an AL status code.** `0x001E`/`0x001D` is a
  process-data size mismatch (same cause as above). `0x0030`/`0x001B` is DC or
  watchdog: timing.
- **Jitter in the hundreds of µs, overruns, or "not real-time".** Fix
  scheduling first (`PERMISSIONS.md`). `--cycle-us 2000` is a fair way to
  check that the rest is healthy, but tune at 1000.
- **A drive reports a fault.** Read the code on its display. A following-error
  or bus fault left over from the handover clears with a fault reset in
  stage 4.
- **The bus did not stay operational, or bad working counters.** Cable,
  connector, or something else still sending on the port.

Run it twice. The second run should look like the first.

## Stage 3: inputs and limits (still no enable)

![Limits screen](screenshots/05-limits-1920.png)

*The Limits screen: every drive input live, and a log of each edge.*

The report prints each drive's digital inputs and which ones changed during
the watch. Use a long watch and press each switch by hand:

```sh
rd check <if> --seconds 90
```

On the A6-EC the word is PDO `0x2040:05` and DI *n* is bit *n − 1*. This mill:

| Switch | Read on | Bit | Use in Ringdown |
|---|---|---|---|
| X limit (one input, both ends) | slave 0 DI5 | 4 | X limit, side `both` |
| Y limit | slave 0 DI1 | 0 | Y limit, side `both`, **source: slave 0** |
| X home | slave 0 DI2 | 1 | not a limit |
| Y and Z home (shared bus) | slave 1 DI4 | 3 | not a limit |
| Software E-stop (normally closed) | slave 3 DI1 | 0 | optional: a `both` input on every axis, source slave 3 |
| Z limit | none | | Z has no limit input: rely on soft limits and short moves |

**Pass:** for each limit switch, exactly the expected bit shows under "changed
while watching", and you have written down its resting level (that gives the
polarity: resting 1 means active low).

The Y limit is wired to the X drive. Ringdown's limit inputs take a source
drive, and the core reads that drive's inputs every cycle on behalf of Y, so
it stops Y as fast as it stops X. Enter it that way in the setup; a limit that
is only polled from Python is not good enough.

The limit filter is 5 ms by default (the inputs on this mill are noisy). A
switch has to read active for most of 5 ms to trip, and a chattering contact
still trips.

## Stage 4: first enable, one axis, at the E-stop

![Jog screen](screenshots/04-jog-1920.png)

*The Jog screen: arm one axis, check the readout, then nudge it.*

From here on use the app (`ringdown`), connected to the real port. Start with
**A** (slave 3): it is not connected to anything.

1. Connect. The status strip must show real-time yes, DC locked, jitter as in
   stage 2.
2. Check the axis setup before arming: counts per unit (XYZ 13107.2 /mm,
   A 364.0889 /°), soft limits a few mm either side of where the axis is now,
   limit inputs from stage 3, following-error trip.
3. Hand on the E-stop. Arm A.

**Pass:** the drive goes to "operation enabled", the position does not jump,
the following error stays at a few counts, no sound. Disarm, and the drive
goes back to "switched on disabled".

The core latches the command to the actual position on the cycle it enables
and never copies feedback into the command of an enabled drive.

Then the same for X, then Y, then **Z last**. Z has gravity and a brake: watch
that it does not drop on disarm. Stop here if it does.

## Stage 5: first motion

One axis at a time, A first.

1. Jog the smallest step (0.1 mm or less) at low speed, away from the nearest
   end. **Pass:** it moves the right distance in the right direction, and the
   plot shows position following command.
2. Press Stop during a longer slow move. **Pass:** a smooth ramp to rest, the
   stop is latched and has to be cleared.
3. Close the browser tab or kill the app during a slow move (heartbeat test).
   **Pass:** the axis ramps down within about half a second and the drive is
   disabled.

## Stage 6: limits for real

For X and Y, at the lowest jog speed:

1. Hold the limit switch closed by hand, then try to jog. **Pass:** refused
   before anything moves, and the reason names the switch.
2. Release it. Start a slow move and close the switch by hand during it.
   **Pass:** controlled stop, reason `limit slave N ...`.
3. For Y, the reason must end with `on slave 0`: that proves the cross-drive
   input is the one that tripped.
4. Jog slowly into a soft limit. **Pass:** stop at the limit, `soft limit`.

A both-sided switch blocks every move while it is closed. Getting off it uses
the creep allowance (small steps, short distance); the app offers it when a
move is refused for that reason.

## Stage 7: tuning

![Safety confirmation before a run](screenshots/09-tune-confirm-1920.png)

![A run in progress](screenshots/10-tune-running-1920.png)

Only now. Start with A, then X. Keep the first amplitudes small. Z needs a
listener: the tuner cannot hear a whine above 500 Hz in 1 ms data, and Z's
last automatic tune whined. Keep Z's backup preset at hand.

## Giving the bus back to LinuxCNC

1. Disconnect in the app (the drives are disabled and the bus goes to INIT).
2. ```sh
   sudo rmmod e1000e                       # only if you loaded it in stage 0
   sudo systemctl start ethercat
   ```
3. Start LinuxCNC as usual. Home before trusting positions.

Use stop, then start. Never `restart` (see the repo's `docs/SETUP.md`).

## What to send back if a stage fails

- The full output of the failing `rd` command (it names the slave and object).
- `rd list` and `rd conflict <if>`.
- The stage number, and what the drive displays showed.

## Notes from real runs

(none yet)
