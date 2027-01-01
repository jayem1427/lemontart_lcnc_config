# Troubleshooting

Symptoms seen on this mill and what actually caused them. Many of them have
a cause that isn't the obvious one, which is why they're written down. The
laser setter and one-click tuner have their own tables in
[LASER_TOOL_SETTER.md](LASER_TOOL_SETTER.md#troubleshooting) and
[ONE_CLICK_TUNING.md](ONE_CLICK_TUNING.md#the-journal).

## 4th axis unplugged: symptoms

Cause and fix for all of these: [CONFIG_TOUR.md](CONFIG_TOUR.md#running-without-the-4th-axis).

| Symptom | Cause |
|---|---|
| Won't leave E-stop | `[FOURTH_AXIS]` doesn't match the cables (motor out + cable in: `ENABLED = 0`, `CABLE = 1`; both out: `ENABLED = 0`, `CABLE = 0`; both in: `ENABLED = 1`), or LinuxCNC was started without the launcher |
| Software E-stop switch does nothing | `CABLE = 0`: the A drive is not on the bus. Plug its EtherCAT cable in and set `CABLE = 1` |
| "would exceed A's positive limit" | `ENABLED = 0`: the program turns A, and there is no 4th axis |
| Software E-stop switch does nothing | `ENABLED = 0`: the switch is wired to the A drive |
| Launch does nothing, `no_4th_axis.py:` in the terminal | A config line it edits was renamed. The message names it |

## Commands you'll use a lot

```bash
ethercat slaves                     # are all drives there, and in OP?
halcmd show pin lcec.0.1            # every pin on slave 1
halcmd getp motion.probe-input      # is the probe input tripped?
halcmd show pin halui.tool.number   # which tool LinuxCNC thinks is loaded
watch -n 0.2 halcmd getp spindle.0.at-speed   # live view of one pin
ls -l /dev/serial/by-id/            # which USB-serial adapter is which
```

Start LinuxCNC from a terminal (`./launch.sh`) so you can see HAL and mb2hal
errors.

---

## LinuxCNC won't start

| Symptom | Cause / fix |
|---------|-------------|
| Machine won't leave E-stop, nothing else wrong | The EtherCAT part of the E-stop chain is FALSE: a drive isn't in OP. `halcmd show pin estop-chain` shows which input. `lcec.0.all-op` and every `lcec.0.N.slave-oper` must be TRUE. Wait a few seconds after start; if one stays FALSE, check `ethercat slaves` |
| E-stop right after starting LinuxCNC, with a spindle fault code showing | Any non-zero VFD fault code E-stops now. The VFD is still holding an old fault: clear it at the VFD panel, then reset E-stop |
| `lcec_conf` fails, no slaves | EtherCAT master not running (`systemctl status ethercat`), wrong MAC in `/etc/ethercat.conf`, drives not powered |
| `ethercat master`: 0 slaves, Tx errors climbing, Tx frames 0 (after changing `DEVICE_MODULES`) | The old driver module is still loaded: `systemctl restart` reads the new config for its stop step. Stop the service, `sudo rmmod ec_generic ec_e1000e ec_master`, then start. See [SETUP.md](SETUP.md#ethercat-driver-and-timing) |
| `halcmd` says `HAL: ERROR: version code mismatch`, or `linuxcnc.stat()` reads all zeros, from a terminal script | LinuxCNC is the tpnext build. `source ~/src/linuxcnc-tpnext/scripts/rip-environment` first (`linuxcnc-tpnext-jerk` if you started with `launch-jerk.sh`) |
| `launch-jerk.sh` says the build is missing or did not pass its tests | Run `scripts/install-tpnext-jerk.sh` (LinuxCNC closed). See [JERK_LIMITING.md](JERK_LIMITING.md) |
| `vibration filter: not installed in ...` from `launch-smooth.sh` | Close LinuxCNC, run `scripts/install-smoothing.sh`. Needed again after every rebuild of tpnext |
| `vibration filter: the filter in ... is an older one` | Close LinuxCNC, run `scripts/install-smoothing.sh` again |
| `CHAIN needs the short-lines patch` from `launch-jerk.sh` | Run `scripts/install-tpnext-jerk.sh` again, then `sudo make setuid` as it says |
| The path is off by more than `G64 P` allows | LinuxCNC joined short lines first, which can double it. Write `G64 P0.01 Q0` |
| Bores come out small after `launch-smooth.sh` (D6 at F3000: about 0.04 mm) | The vibration filter was on in a finish pass. Put `M203 P0 Q0.001` before it, and don't cut parts with `SMOOTH_ALWAYS=1`. See [JERK_LIMITING.md](JERK_LIMITING.md#vibration-filter) |
| `launch-jerk.sh` says "may not run in realtime yet" | `cd ~/src/linuxcnc-tpnext-jerk/src && sudo make setuid`, once after every build |
| The 3D preview is empty and the log says `get_tool: expected a tool table entry with named fields` | The newer LinuxCNC build asks the preview for tools in another way. `shop_hub/preview_tools.py` handles it; look for "preview tool patch failed" in `~/qtpyvcp.log`. Only the picture is affected |
| HAL components "fail to load" (lowpass, limit1, …) | Usually stale LinuxCNC processes from a crash, not the component. Reboot, or `halrun -U` |
| Launch fails: `Signal 'x-home' can not add OUT pin 'debounce.0.0.out', it already has I/O pin 'joint.0.cia-home'` | The drive-homing branch named its "start drive homing" signals `x-home`…`a-home`, and `x-home` is already the X home switch. Fixed 2026-11-28: they are `x-drive-home`…`a-drive-home`. To check a HAL change before launching, run `scripts/hal_dryrun.sh` (loads the HAL without the GUI; only `iocontrol.0.*` / `halui.*` "pin does not exist" errors are expected) |
| A HAL file errors on a `net` line | Two writers on one signal, or `count=` and `names=` mixed for one component. See [CONFIG_TOUR.md](CONFIG_TOUR.md#hal-conventions-in-this-config) |
| "Parameter file out of order" | `linuxcnc.var` must be sorted by number. Sort it, or open the Laser Setter tab once |
| "Bad character 'o' used on startup" | An O-word call in `RS274NGC_STARTUP_CODE`. Not allowed there |
| Probe Basic crashes with `FileNotFoundError` for `x/x.py` | A leftover folder in `probe_basic/user_tabs/` after a branch switch. `launch.sh` and `launch-tpnext.sh` remove these now (`scripts/clean_stale_tabs.sh`). If the terminal shows `clean_stale_tabs: WARNING`, that folder has real files but no `x.py`: fix or delete it by hand |
| Probe Basic window blank or broken | Start with `QT_QUICK_BACKEND=software` (`launch.sh` does) |
| Fails on stock LinuxCNC 2.9 with a TP module or `conv_*` error | Start with `./launch.sh`, not `linuxcnc ethercat_mill.ini`: it makes stock copies of the INI and HAL. See [SETUP.md](SETUP.md#stock-linuxcnc-vs-the-tpnext-build) |
| `wait_hal_pin.sh: HAL pin ini.z.max_limit never appeared` | The LinuxCNC task did not start within 20 s. Look for the first error above it |

## Motion and drives

| Symptom | Cause / fix |
|---------|-------------|
| Whole machine shakes violently on enable | DC clock in R2M mode. Use M2R (`refClockSyncCycles="-1"`) |
| Violent vibration at REF ALL, then on every enable until LinuxCNC is restarted (2026-11-28) | A joint had `DRIVE_HOME_ENABLE = 1`. Bug in `cia402_homecomp`: home-all puts the not-yet-homing drive-homed joints into "recovery", which copies position feedback into the position command every cycle while the drive is enabled. Patched the same day (the installer applies `patches/cia402_homecomp-recovery-while-enabled.patch`; check with `scripts/sim-test-drive-homing.sh`). If it happens anyway: E-stop, **don't re-enable**, restart LinuxCNC, set `DRIVE_HOME_ENABLE = 0` with the switch-homing values. Check: `halcmd getp joint.N.cia-peer-abort` is TRUE on the affected joints. Full write-up: [DRIVE_HOMING.md](DRIVE_HOMING.md#ref-all-vibration-2026-11-28-a-bug-in-cia402_homecomp) |
| Holes oval, part oversize in one axis (e.g. Y 60.9 on a 60 part), chamfer uneven, but the signal logs show the motors tracked within ~0.03 mm | **Mechanical play after the motor** (found on Y 2026-12-23: the table could be pushed by hand; the bolts from the Y axis to the ball-nut housing were loose). The motor encoders can't see it. Check with the drives off: push and pull the table against a dial indicator mounted on the head; check the coupling screws, the ballscrew nut bolts and the thrust-bearing locknut; turn the screw by hand for tight spots. Don't cut until it's fixed |
| Red "STALL GUARD: ..." message, the job stops and Z lifts to the top | The cutter was loading up. Check for welded chips or a broken cutter. If a second message says "no retract", Z did not move: jog it up by hand. If the cutter is clean and the cut is right, raise the limit in `stall_guard.hal` after a `--replay` ([SPINDLE.md](SPINDLE.md#stall-guard)) |
| "joint N amplifier fault", or a red "X drive fault 0x…. (logged)" message | A drive raised a fault. **Read the log first:** `python3 scripts/drive_fault_log.py --show` lists every drive fault with its codes (`0x603F`, and the drive's own `0x203F`), the statusword, and what the machine was doing (state, program line, position, following error, torque). Then **reset the E-stop**: that sends a fault reset to every drive whose fault is in the log (`drive_faults.hal`). If the fault comes straight back it is real: look the code up in the A6 manual's alarm table. Without `drive_faults.hal`: power-cycle the drives, or `halcmd setp cia402.N.fault-reset 1` then `0` |
| A drive fault with `0x8700` after an EtherCAT cable was pulled or LinuxCNC died | Sync error latched in the drive; it survives a LinuxCNC restart because the drive stays powered. Seen on Y after the 2026-12-07 cable-pull test. Reset the E-stop (above). Each drive also shows `0x8700` / `0x0c11` for about 0.2 s at every start-up while the bus syncs and clears it by itself: normal, and not logged |
| "joint 3 amplifier fault" at startup or mid-tune, drive error `0x8611` (following error) | The unconnected A motor tripped its 0.5° window. A's `6065` is widened to 3641 counts (10°) in `ethercat-conf.xml`. Put it back to 182 when A is reconnected. Read a drive's last error with `ethercat upload -p 3 -t uint16 0x603F 0` |
| Machine turns off right after enable | Software E-stop open (slave 3 DI1), a drive fault, or any VFD fault code |
| "Exceeds joint 2 positive limit", or Z will not jog or move above the top | Once homed, Z stops 1 mm above machine zero (issue #69). That is meant. The 400 mm limit returns when Z is unhomed. See [CONFIG_TOUR.md](CONFIG_TOUR.md#z-top-limit) |
| "Home X Y Z first - REF ALL - nothing moved" | The macro makes `G53` moves and refuses unhomed (M600, PARK, go-to, unload, teach, vise, laser, pendant Safe-Z). REF ALL, or jog Z up by hand |
| "Needs G21 mm units - nothing moved" | The machine is in G20. MDI `G21` |
| Drive fault Er47.0 | Following error over 0.5 mm for 250 ms. Tune, or check for binding. See [CONFIG_TOUR.md](CONFIG_TOUR.md#following-error) |
| Er47.0 on fast rapids only, axis moves freely by hand (`dev-main`) | The axis needed more than its torque limit (`0x6072`: 80 % on every axis). Raise that axis's limit, see [SERVO_TUNING.md](SERVO_TUNING.md#torque-limits) |
| Drive tuning lost on every restart | Gain SDOs in `ethercat-conf.xml`. Remove them |
| Can't jog Z before homing | The saved position (`position.txt`) is outside the soft limits |
| A 100 mm move never reaches full speed | Stock 2.9 planner gives only half acceleration under `G64`. Test with `G61` |
| Need to re-home before jogging after a job | A jog flag is left set (`motion.jog-is-active` TRUE outside Manual), and LinuxCNC then refuses every mode change ("Ignoring task mode change while jogging"). The JOG UNSTICK block in `custom.hal` clears it after 1 s; you'll see "Jog aborted by jog-stop" once. If it still happens, run `scripts/jog_stuck_check.sh` before touching anything and keep the output. See [CONFIG_TOUR.md](CONFIG_TOUR.md#jog-unstick) |
| A program or a probe move sits still after `M5`, no message | It waits for the spindle to read stopped. If that never comes, the VFD link is down (`halcmd getp vfd-link-cmp.over` is TRUE) and nobody knows if the spindle turns. Look at it, press Stop, fix the RS485 link. Rapids don't wait |
| Following error jumps of 10 to 60 µm during dense roughing | Not explained yet. `python3 scripts/jump_capture.py` while it runs says which part is late. See [JERK_LIMITING.md](JERK_LIMITING.md#command-jumps) |
| Rare single spike in drive following error: the same 60F4 value twice, then about ±(speed × 1 ms) for 2–3 cycles and a few ms of ringing. Possibly an occasional "tick" | A late EtherCAT frame. The drive missed one position update, then got two at once. Seen once in 102 s on the `generic` driver; none in a 5 min stress run on native `ec_e1000e`. Check `halcmd show thread` max time and the drives' C13.04 / C13.12 counters. See [SETUP.md](SETUP.md#ethercat-driver-and-timing) |
| A tune (or any gain change) is still there after a power cycle | Expected. The A6 stores every SDO write in EEPROM (C13.10 = 1). Undo by LOAD of the `pre_one_click_*` preset + APPLY |

## Homing and switches

| Symptom | Cause / fix |
|---------|-------------|
| No drive input responds | A CN1 cable is unplugged. Really: check it |
| None of one drive's inputs respond, but a meter shows 24 V / 0 V between the input pin and pin 13 | That drive's COM (DB15 pin 13) isn't connected; no current flows through the input. For NPN sensors wire pin 13 to +24 V. Happened on slave 2 on 2026-12-07 after the laser harness came off. Find inputs with `scripts/di_announce.py` (speaks every DI edge on every drive) |
| Axis homes the wrong way | Home input polarity (an inverter on a normally-open sensor), not the velocity sign |
| An axis on drive homing homes with no fault but exactly 10 mm (one screw turn) off | It took the neighbouring index: the home switch's **release** edge is on the wrong side of, or too close to, an index. Happened on Y 2026-11-28 (switch hysteresis had grown from 0.08 to 1.04 mm). Check with `scripts/y_index_trial.py`; put the axis back on switch homing. [DRIVE_HOMING.md](DRIVE_HOMING.md#y-one-screw-turn-off-2026-11-28) |
| Y home stops at once with "drive fault", no motion | Y started on its home switch. Jog Y above 5 and home again |
| Y "homes" without moving, or runs toward −Y (switch homing, `DRIVE_HOME_ENABLE = 0`) | The Y home switch was already closed, and below Y 3.59 it never opens in that direction. Only home Y from above Y 5. Don't add `HOME_IS_SHARED` |
| Y runs away on REF ALL | `HOME_ABSOLUTE_ENCODER = 1`. Never use it here |
| Tool setter only works after pressing Z home | It's on a different input than HAL expects. Trip each sensor and watch `halcmd` |
| `cia402_homecomp: joint N homing aborted: drive fault` (branch `dev-drive-homing`) | **No motion, Y or Z, right at the start:** that axis was already on its home switch (HAL guard), or its sensor is stuck closed. Jog it off and home again. **During the move:** the drive alarmed; read the panel code (Er47.0, or a C10.08 homing timeout) |
| `cia402_homecomp: joint N homing aborted: drive reported homing error` | Statusword bit 13: unsupported method (panel ALF4.2), C10.08 timeout, or the switch was never found (is the DI function 5 set on that drive, and its polarity right? test H1.5). Run `scripts/drive_homing_d0.sh` |
| A drive-homed axis starts **away** from its home switch | The drive sees the switch as active: polarity (`0x2004` logic, test H1.5), or a short between home inputs. E-stop; do not wait for the timeout |
| Home lands 10 mm off (one screw turn) | The index next to the switch edge is too close to it (`scripts/index_survey.py`, want 2–8 mm). Move the switch flag or re-clock the coupling |
| A joint shows homed instantly without moving | `DRIVE_HOME_ENABLE = 0` with `HOME_SEARCH_VEL = HOME_LATCH_VEL = 0`: homed in place. Change the three together |
| `cia402_homecomp: joint N homing aborted: timeout` | Took longer than `DRIVE_HOME_TIMEOUT_MS`. If `joint.N.cia-state` sat at 1, the drive never reported mode 6 in `0x6061` (check `lcec.0.N.opmode-display`). If it sat at 2, the A6 may never set statusword bit 12: log `lcec.0.N.status-word` ([DRIVE_HOMING.md](DRIVE_HOMING.md), H2) |
| A joint shows homed instantly, without moving (branch `dev-drive-homing`) | `joint.N.request-custom-homing` isn't 1, so LinuxCNC's own homing (search/latch velocity 0) homed it in place. Check `halcmd show pin joint.N.is-custom-homing`. **Don't run anything; unhome and fix the HAL** |
| `HOMEMOD cia402_homecomp not found` / `cannot load cia402_homecomp`, or `cia402.N.pos-scale` / `stat-homing` not found | Module not built for the LinuxCNC you launched, or lcec is older than 1.49. Run `scripts/install-drive-homing.sh` (stock and tpnext) |

## Probing and tool changes

| Symptom | Cause / fix |
|---------|-------------|
| Probe never trips | Wrong tool loaded for the routing: T99 listens to the touch probe, anything else to the setter. Check `halui.tool.number` |
| Probe input stuck on | An unplugged NC probe floats high |
| PROBE SPINDLE NOSE is refused | A tool is loaded. Empty the collet and unload to T0 |
| M600 measures again although the same tool is loaded | The last measurement did not finish (`#4906` holds the tool number). That is meant |
| Jog buttons dead after ABORT in the tool change dialog | Press **Manual** |
| M600 never probes | Setter position (`#5181–#5183`) or spindle zero (`#3010`) not taught |
| "Spindle zero not configured" and every probe/laser setting reads 0 | `linuxcnc.var` got zeroed (seen after an unclean shutdown). Close LinuxCNC first (it rewrites the file on exit), then restore it from git: `git log -- linuxcnc.var` to find a good commit, `git show <commit>:linuxcnc.var > linuxcnc.var`. Check `git diff linuxcnc.var` before committing it |
| M600 doesn't stop at the setter | Correct: it stops at the tool-load spot (G53 X289.5 Y29.1388), then moves to the setter |
| M600 runs but never shows the dialog, only Z goes up | The same tool is already loaded with a known length. That's the skip, working as intended |
| Work Z jumps after Stop | Something issued `G49`. This config keeps `G43` on Stop. See [TOOL_CHANGE.md](TOOL_CHANGE.md#keep-g43-on-stop) |
| Pocket probe moves dangerously fast | `[3017]` vs `[#3017]` typo in a Probe Basic macro. Fixed here; re-check after upgrading |
| "Probe tripped during non-probe move" | Laser mux left on. MDI `M63 P0` |

## Program won't load

| Symptom | Cause / fix |
|---------|-------------|
| "Nested comment found" on a line that has no comment, e.g. `o<park_after_job> call` near the end of a Fusion program | The error is inside the **called macro**, not the program: LinuxCNC reports the caller's line. Seen 2026-12-17 in `park_after_job.ngc` line 6, `( … (Teach Points: …), )`, so every job posted with *Park after job* failed to load until it was fixed. Never put `(` `)` inside a comment; use dashes. Check every macro with the script in `docs/agent-skills/linuxcnc-ngc-macros/SKILL.md` |

## Spindle and coolant

| Symptom | Cause / fix |
|---------|-------------|
| VFD or injector doesn't answer at all | A/B swapped, a wire on GND instead of A/B, or the wrong adapter. See [MODBUS.md](MODBUS.md#bench-testing) |
| Spindle and coolant swapped after a reboot | `SERIAL_PORT` uses `/dev/ttyUSBn`. Use `/dev/serial/by-id/` |
| Spindle runs backwards | M3/M4 swap in `custom.hal` (look for `REVERT:`) |
| Program waits at M3 and never starts, RPM gauge frozen | The VFD Modbus link is lost, so at-speed stays false (`halcmd getp mb2hal.freq_fb.num_errors`, 3 or more). Check the RS-485 cable and adapter. If the adapter re-enumerated, restart LinuxCNC |
| "STALL GUARD: VFD LINK LOST" | Same, during a cut. **The spindle may still be running**: use the E-stop that cuts power, or the VFD's own stop |
| Program waits too long after M3 | The VFD ramp (about 3 to 5.5 s) plus the 0.5 s at-speed delay in `custom.hal` |
| RPM gauge in Probe Basic blank | `probe_basic_postgui.hal` must net `spindle-speed-in` |
| MQL tab FLOW OVERRIDE shows "HAL OFFLINE", buttons greyed | The tab couldn't read `mult2.16.in1` with `halcmd` (LinuxCNC not running, or `coolant.hal` not loaded). It re-reads each time the tab is shown |
| More or less oil than the program asks for | FLOW OVERRIDE on the MQL tab isn't 100 % (the header pill shows `× N %`). It stays through tool changes until reset or a LinuxCNC restart |
| Coolant sprays for 5 s then stops | The coil isn't being rewritten. The Microject's watchdog turned it off |
| Injector never fires | Coil address 0 vs 1 (`FIRST_ELEMENT`), 24 V missing, or the injector is on a different port |

## UI and pendant

| Symptom | Cause / fix |
|---------|-------------|
| Pendant wheel does nothing after starting the spindle from the screen | MDI mode took over. Tap Manual on the pendant. The feed knob must not be on Off or Lead |
| Pendant won't jog Z | Homing gate. `xhc-whb04b-6.hal` ties the pendant's "is homed" inputs to machine-on |
| Plots flat or NaN in a custom tab | `hal.get_value` only works on the thread that created the component, and returns NaN for some pins. Read raw `lcec` pins instead |
| Clipboard copy empty on the tuning tab | X11/Wayland quirk. Retry, or screenshot |

## Boot and login

With the fast boot / PIN login setup ([SETUP.md](SETUP.md#fast-boot-pin-login-autostart)).

| Symptom | Cause / fix |
|---------|-------------|
| PC doesn't boot after installing it | Switch it off and on: after a start that didn't finish, the boot menu shows by itself for 30 s (or hold **Esc** while it powers on; if it still starts, the desktop shortcut **Restart to boot menu** gets you there). Pick **LemonTart: boot image from before fast boot**, then run `scripts/install-fast-boot.sh revert` |
| Login screen doesn't come up, or won't take the PIN or the password | Ctrl+Alt+F3, log in with your user name and password, then `~/linuxcnc/configs/ethercat_mill/scripts/install-fast-boot.sh revert` (it works from the text console). Ctrl+Alt+F7 goes back to the login screen |
| Boot menu shows for 30 s at power-on | The start before didn't finish (power cut while it was starting, or a failed boot). It boots normally when the 30 s run out, or press Enter |
| Forgot the PIN | Your normal password still works on the login screen. Then `scripts/install-fast-boot.sh pin` |
| PIN refused, password works | `/etc/lemontart/login-pin` is missing or damaged. Set it again with `scripts/install-fast-boot.sh pin` |
| Login screen asks for a user name | LightDM didn't read `/etc/lightdm/lightdm.conf.d/50-lemontart.conf`. `/usr/sbin/lightdm --show-config` must list `greeter-hide-users=false` |
| "Unlock login keyring" popup after login | The keyring still has the old secret (that step was skipped or failed). Type the old password once, then run the installer again to move the keyring to the PIN |
| Text or a black screen instead of the splash | The theme isn't in the boot image: `scripts/install-fast-boot.sh status` shows the splash theme, and running the installer again rebuilds the image. If the theme is there, boot once with `plymouth.debug` added to the kernel line (press `e` on the boot menu entry) and look for "Parser error" or "Execution error" in `/var/log/plymouth-debug.log` |
| Probe Basic doesn't open at login | Read `~/.cache/lemontart-mill-autostart.log`. "ethercat.service is not active" means the EtherCAT master didn't load: `systemctl status ethercat` |
| Boot splash still shows the old wallpaper | The splash is baked into the boot image: `scripts/install-fast-boot.sh wallpaper`. The login screen picks up a new wallpaper at the next login by itself |

## One-click tune refuses to start: "realtime capture (sampler.0) not loaded"

Engine v2 needs the REALTIME CAPTURE block at the end of `custom.hal`. Check
`halcmd show pin sampler.0.enable`. If the block is there but the pin isn't,
LinuxCNC was not restarted after the HAL change. `--allow-python-sampler` runs
the old poller, but its FFT frequencies are wrong (it ran at 250–750 Hz).

## One-click tune stops: "did not settle after re-enable"

After the machine OFF→ON that each gain write needs, the axis moved more than
0.02 mm. On Z this is probably sag with the drive disabled. Park Z low or on a
support, or run `scripts/test_live_gain_write.py --axis Z`; if it passes, tune
with `--live-writes` so the drive never disables.

## One-click tune on Z: "standstill torque rms 12% > 5%", or the ladder stalls early

Both fixed 2026-11-27. The standstill check counted Z's steady gravity hold
(~12 % torque) as hiss; it now measures RMS about the mean. And the first move
of a campaign can spike (Z: 405 µm, 198 % torque) and blow the baseline spread
up to a 15 % improvement bar; one unscored warm-up move (`baseline_warmup`)
now runs before the baselines. After restarting Probe Basic, the journal's
standstill line shows `(about mean …%)`, and `warmup_1` appears before the
baselines.

## Z whines after a one-click tune

The tuner passed it (34.4 Hz / 82.5 rad/s on 2026-11-27) but you can hear it.
It samples at 1 kHz, so anything above 500 Hz is invisible to it. LOAD
`pre_one_click_20261127_233712` and APPLY (26 Hz / 50 rad/s). Listen to Z
before keeping any tune.

### Servo tuning: "sampler.0 is already capturing"

`sampler.0` has one FIFO, so only one reader works at a time. START PLOT on
the Servo Tuning tab holds it; one-click stops the stream before it starts
and restarts it after. If nothing is running (a crashed session left it on):
`halcmd setp sampler.0.enable 0`.
