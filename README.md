# Lemontart LinuxCNC config

The complete LinuxCNC config for my Lemontart 33 Metal CNC mill: four EtherCAT
servos, a Probe Basic UI with a stack of custom tabs, a Modbus spindle, two
tool setters, MQL coolant, and a servo tuner that runs from the machine's own
screen.

It is a **real machine config**, not a product. It runs my mill every day, but
your machine will differ. Plan on editing the EtherCAT chain, scales, limits,
serial ports and homing before anything moves. You can copy the whole thing,
lift one feature, or just read it to see how something is wired.

<!-- PHOTO: the machine. Save as docs/assets/readme/machine.jpg, then uncomment:
<p align="center"><img src="docs/assets/readme/machine.jpg" width="820" alt="The Lemontart mill"></p>
-->

## The short version

| | |
|---|---|
| **Motion** | 30 m/min rapids, 0.15 g acceleration, optional jerk limiting (experimental `tpnext` build, off by default) at a 1 kHz EtherCAT cycle |
| **Servo tuning from the UI** | Read and write drive gains over EtherCAT, live following-error plot, FFT resonance finder, one-click auto-tune. No vendor software, no USB cable |
| **Index homing** | X, Y and Z home on the motor encoder's index pulse: 20 homes land within **0.3–0.5 µm**, against 24–29 µm on the switches |
| **Tool measurement** | Contact setter for length (`M600`), laser beam sensor for diameter, touch probe as T99 |
| **Guided setups** | Step-by-step vise zero and vise stop pages with rendered pictures of the actual vise |
| **MQL coolant** | Pulse rate and duty from G-code (`M201`/`M202`), named presets, and a flow override that works mid-program |
| **Logging** | Every program logs drive following error, torque, velocity and spindle current to CSV |

## Servo tuning, on the machine's own screen

The **Servo Tuning** tab talks to the A6-EC drives directly over EtherCAT. It
has four pages:

| Page | What it does |
|------|--------------|
| **Parameter table** | Every gain, filter and notch on the drive: the value on the drive next to your pending edit, with units and ranges. APPLY writes them with read-back checks |
| **FERR plot** | The drive's own following error (CiA 60F4), live, for any mix of axes, in mm or encoder counts |
| **FFT / ANALYZE** | Spectrum of the last 10 s, captured in realtime at the true 1 kHz servo rate. Finds the main resonance, gives a stable / unstable verdict, and loads a suggested notch filter in one press |
| **Inertia** | Measures the load inertia ratio from a torque and velocity capture (work in progress) |

Plus named presets per axis, and COPY buttons that put the gains, the plot or
the FFT report on the clipboard to paste into an AI chat.

The screenshots below are rendered offline from the real tab code, fed with
logged data from the mill; they are not captured on the machine
(`scripts/render_readme_screens.py`, see [PROBE_BASIC_UI.md](docs/PROBE_BASIC_UI.md#regenerating-the-readme-screenshots)).

<p align="center">
  <img src="docs/assets/readme/tuning_ferr.png" width="49%" alt="Servo Tuning tab: parameter table and live following-error plot">
  <img src="docs/assets/readme/tuning_fft.png" width="49%" alt="Servo Tuning tab: FFT of a logged X move">
</p>
<p align="center">
  <img src="docs/assets/readme/tuning_one_click.png" width="49%" alt="Servo Tuning tab: a one-click tune just finished">
  <img src="docs/assets/readme/tuning_inertia.png" width="49%" alt="Servo Tuning tab: inertia page">
</p>

### One-click tune

Pick an axis, press one button. The tuner moves the axis back and forth,
raises the gains step by step until the axis starts to ring, settles at a
fixed stability margin below that point, adds a notch if it finds a resonance,
checks for noise at standstill, and saves the result as a preset. Every step
goes into a journal, and the original gains come back if anything fails or
you cancel.

The first runs on the real machine (2026-11-27), same test move before and
after:

![Drive following error on X and Y before and after one-click tuning](docs/assets/tuning_20261127/x_y_before_after.png)

| Axis | Following error, RMS | Peak | Kept? |
|------|----------------------|------|-------|
| X | 2.15 → 0.67 µm (3.2× lower) | 8.7 → 3.2 µm | Yes |
| Y | 17.7 → 10.3 µm (1.7× lower) | 51 → 24 µm | Yes |
| Z | 19.3 → 10.4 µm (1.9× lower) | 49 → 28 µm | **No.** It passed every check and then whined audibly, so Z went back to its old gains. Your ears are the last check |

How each step is judged (a score from peak and RMS error, then a pass/fail
gate for ringing):

![How the tuner accepts or rejects a gain step](docs/assets/auto_tune_scoring/03_ladder_accept_reject.png)

More: [SERVO_TUNING.md](docs/SERVO_TUNING.md) (the tab, results, manual
tuning) · [ONE_CLICK_TUNING.md](docs/ONE_CLICK_TUNING.md) (how the tuner
works, lessons learned) · [SERVO_TUNING_LLM.md](docs/SERVO_TUNING_LLM.md)
(tuning with an AI's help).

## Index homing

A home switch repeats to a few hundredths of a millimetre. The encoder index
on the motor is a mark that sits in exactly the same place on every turn. So
X, Y and Z now home inside the drives: find the switch, then creep to the next
index pulse and call that home.

![Homing repeatability, switch vs index](docs/assets/readme/homing_switch_vs_index.png)

| Axis | On its switch | On its index |
|------|---------------|--------------|
| X | 10 homes within 24.3 µm | 20 homes within **0.30 µm** |
| Y | 10 homes within 29.1 µm | 20 homes within **0.46 µm** |

It is switched on per axis with one INI key (`DRIVE_HOME_ENABLE`), so axes can
move over one at a time. Z has had its own switch wire since 2026-12-07 (its
index repeatability is not measured yet) and A homes in place.

Getting there turned up two things worth reading before you try it:

- **A bug in the upstream homing module** made X and Y vibrate violently after
  Home All. The fix is in `patches/`, the installer applies it, and a seven-test
  simulation must pass before the machine is enabled after any rebuild.
- **Y first homed exactly one screw turn (10 mm) off**, because the switch
  sat too close to an index pulse. Moving the switch 5.6 mm fixed it.

The numbers measure homing against the motor encoder, not the whole machine
(no thermal growth, nothing between motor and table). Full write-up, test
plan and rollback: [DRIVE_HOMING.md](docs/DRIVE_HOMING.md).

## Finding a 1 ms glitch

The mill sometimes "clunked" during moves. A reversal test, sampling the
drive's following error every servo cycle, showed it wasn't mechanical: every
reversal overlaid within 1.7 µm. The one odd event was a single late EtherCAT
frame, a 1 ms stall followed by a 20–30 µm jump. Switching the network card
from the generic EtherCAT driver to the native `ec_e1000e` driver made it go
away in a 5 minute stress run. (Not proven: it was rare on the generic driver
too.)

![EtherCAT timing glitch on the generic driver, none on the native driver](docs/assets/ethercat_timing/ethercat_driver_before_after.png)

More: [SETUP.md](docs/SETUP.md#ethercat-driver-and-timing) ·
[SERVO_TUNING.md](docs/SERVO_TUNING.md#reversal--clunk-test).

## Guided setups

Two Probe Basic tabs walk through fixture setup with pictures of the real
vise (an H67 self-centering vise on a zero-point plate), rendered from its CAD
model by `tools/vise_render/`.

**Vise zero** finds the true center of the vise. A block is never clamped
exactly in the middle, so it is probed twice with the vise turned half a turn
in between. The error points the opposite way the second time, and the mean
of the two centers is the true center. (Written, not yet run on the machine.)

<p align="center">
  <img src="probe_basic/user_tabs/vise_zero/images/jaw_z.png" width="32%" alt="Step 1: probe the jaw top">
  <img src="probe_basic/user_tabs/vise_zero/images/probe_a.png" width="32%" alt="Step 2: probe the clamped block">
  <img src="probe_basic/user_tabs/vise_zero/images/rotate.png" width="32%" alt="Step 3: turn the vise 180 degrees and probe again">
</p>

**Vise stop** means no probing per part at all. The work offset stays at the
vise center for good. Type in the part length and a pin in the spindle parks
where the part has to stop to end up centered. Push the part against the pin,
clamp, run. Flipping for op 2 is the same move.

<p align="center">
  <img src="probe_basic/user_tabs/vise_stop/images/vise_Y_pos.png" width="40%" alt="Vise stop: push the part against the pin">
</p>

<p align="center">
  <img src="docs/assets/readme/tab_vise_zero.png" width="49%" alt="VISE ZERO tab">
  <img src="docs/assets/readme/tab_vise_stop.png" width="49%" alt="VISE STOP tab">
</p>

More: [VISE_ZERO.md](docs/VISE_ZERO.md) · [VISE_STOP.md](docs/VISE_STOP.md) ·
[TEACH_POINTS.md](docs/TEACH_POINTS.md) (every taught position on one page,
with GO TO buttons).

## More custom tabs

| Tab | What it does | Page |
|-----|--------------|------|
| **MQL** | Sliders for pulse rate and duty with a to-scale preview of the valve timing, named presets, and **flow override**: like feed override, for oil, 0–300 % while a program runs | [COOLANT.md](docs/COOLANT.md) |
| **Laser Setter** | Measures tool diameter by passing the tool through a laser beam | [LASER_TOOL_SETTER.md](docs/LASER_TOOL_SETTER.md) |
| **Logging** | Records and plots HAL signals. Every program run is logged automatically | [SIGNAL_LOGGING.md](docs/SIGNAL_LOGGING.md) |
| **Teach Points** | Every taught position with its live value, how to teach it, and guarded GO TO buttons | [TEACH_POINTS.md](docs/TEACH_POINTS.md) |

<p align="center">
  <img src="docs/assets/readme/tab_mql.png" width="49%" alt="MQL tab">
  <img src="docs/assets/readme/tab_logging.png" width="49%" alt="Logging tab">
</p>
<p align="center">
  <img src="docs/assets/readme/tab_laser_setter.png" width="49%" alt="Laser Setter tab">
  <img src="docs/assets/readme/tab_teach_points.png" width="49%" alt="Teach Points tab">
</p>

What's coming next (camera-assisted probing, an oscillation guard, Z on its
index) is in [ROADMAP.md](docs/ROADMAP.md).

## What's on the machine

| Area | Hardware | How it's driven |
|------|----------|-----------------|
| Motion | 4× StepperOnline A6-EC servos (XYZ 400 W, A 100 W) | EtherCAT (IgH master + linuxcnc-ethercat) |
| UI | [Probe Basic](https://github.com/kcjengr/probe_basic) 0.6.6 | QtPyVCP, plus the custom tabs shown above |
| Spindle | H100 VFD, 24 000 RPM | Modbus RTU over USB-RS485 (`mb2hal`) |
| Coolant | Dan Mills Microject MQL injector | Modbus RTU over a second USB-RS485 |
| Tool length | Contact tool setter | `M600` macro (TooTall18T-style) |
| Tool diameter | Kexin DS-5V-M laser beam sensor | Laser Setter tab + G38 macros |
| Work probe | Touch probe as tool T99 | Shares the probe input with the setter |
| Pendant | XHC WHB04B-6 wireless | `xhc-whb04b-6` driver |
| CAM | Fusion 360 | Custom post in `post-processor/` |

## Where to start

| You want to… | Read |
|--------------|------|
| Build a machine like this from scratch | [docs/SETUP.md](docs/SETUP.md), then [docs/HARDWARE.md](docs/HARDWARE.md) |
| Understand how the files fit together | [docs/CONFIG_TOUR.md](docs/CONFIG_TOUR.md) |
| Copy one feature to your own mill | That feature's page below. Each one has a "copying this to another machine" section |
| Fix something that broke | [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |

**Feature guides**

| Feature | Page |
|---------|------|
| Tool changes and length probing (`M600`) | [TOOL_CHANGE.md](docs/TOOL_CHANGE.md) |
| Fusion 360 post processor | [CAM.md](docs/CAM.md) |
| Laser diameter measurement | [LASER_TOOL_SETTER.md](docs/LASER_TOOL_SETTER.md) |
| Spindle (H100 VFD) | [SPINDLE.md](docs/SPINDLE.md) |
| MQL coolant (Microject) | [COOLANT.md](docs/COOLANT.md) |
| Modbus basics for both of the above | [MODBUS.md](docs/MODBUS.md) |
| Probe Basic changes and custom tabs | [PROBE_BASIC_UI.md](docs/PROBE_BASIC_UI.md) |
| Servo tuning (manual, AI-assisted, one-click) | [SERVO_TUNING.md](docs/SERVO_TUNING.md) |
| Index (drive) homing | [DRIVE_HOMING.md](docs/DRIVE_HOMING.md) |
| Vise zero, vise stop, taught positions | [VISE_ZERO.md](docs/VISE_ZERO.md), [VISE_STOP.md](docs/VISE_STOP.md), [TEACH_POINTS.md](docs/TEACH_POINTS.md) |
| Logging HAL signals to CSV | [SIGNAL_LOGGING.md](docs/SIGNAL_LOGGING.md) |

The full list is in [docs/README.md](docs/README.md).

## Before you copy anything

A few things in this repo are specific to my machine and **will** be wrong on
yours:

- **The EtherCAT NIC** (`/etc/ethercat.conf`) and the slave list in `ethercat-conf.xml`.
- **Scales, limits and homing** in `ethercat_mill.ini`, and the switch wiring in `ethercat_mill.hal`.
- **Serial ports** in `h100.mb2hal` and `microject.mb2hal` (they use my adapters' `/dev/serial/by-id/` names).
- **`PROGRAM_PREFIX`** in the INI points at my G-code folder.
- **The trajectory planner.** This branch (`dev-main`) uses an experimental jerk-limited planner build. On stock LinuxCNC 2.9 start it with `./launch.sh`, which adjusts copies of the config for you. See [SETUP.md](docs/SETUP.md#stock-linuxcnc-vs-the-tpnext-build).

Bring the machine up **one subsystem at a time**, in the order in
[SETUP.md](docs/SETUP.md). Every time I skipped ahead, I lost a weekend.

## Repo layout

```
ethercat_mill.ini        main INI (start here)
ethercat_loadusr.hal     loads the EtherCAT config once
ethercat_mill.hal        joints, homing/limits, probe routing, E-stop
custom.hal               spindle (VFD), servo telemetry for tuning
coolant.hal              MQL coolant
xhc-whb04b-6.hal         pendant
probe_beep.hal           beep when a probe, the laser or a home switch trips (optional)
drive_faults.hal         drive fault log + fault reset on E-stop reset (optional)
stall_guard.hal          warns (or stops the feed) when a cutter is loading up (optional)
ethercat-conf.xml        EtherCAT slaves, PDOs, drive startup settings
h100.mb2hal              spindle Modbus map
microject.mb2hal         coolant Modbus map
probe_basic/             UI config, macros (subroutines/), custom tabs, tool table
post-processor/          Fusion 360 post
config/                  tuning presets, logging channel list
scripts/                 helper scripts (beep, tuning CLI, plotting)
docs/                    everything you're reading
launch.sh                start LinuxCNC with this config
```

## Using an AI assistant with this repo

Most of this config was built with AI coding assistants, and the docs are
written so they can be handed to one. Some useful starting points:

- [CLAUDE.md](CLAUDE.md) is the working brief I give my own assistant: safety
  rules (each one learned from a real incident), machine facts and open issues.
- [docs/agent-skills/](docs/agent-skills/) has two short checklists, one for
  editing HAL and one for G-code macros. They cover the mistakes that most
  often stop LinuxCNC from starting.
- [docs/CURSOR_HISTORY.md](docs/CURSOR_HISTORY.md) is a month-by-month record
  of what was tried, what failed and why. Point your assistant at it before it
  suggests something I already abandoned.
- [docs/SERVO_TUNING_LLM.md](docs/SERVO_TUNING_LLM.md) is a prompt for
  AI-assisted servo tuning.
- [agent/README.md](agent/README.md) describes a self-contained "agent pack"
  (two skills plus a copy of these docs, built into `release/lemontart-agent/`)
  for assistants that can read files but can't see this repo.

Give it several of the config files at once. They reference each other heavily,
and most mistakes come from editing one without the others.

## Safety

Test E-stop, drive enables and the spindle on the bench before you cut. Comments
marked `REVERT:` or `BREAKOUT OFF` in the config are temporary shortcuts and are
**not** safe for unattended running. The INI following-error limits are
deliberately loose (the drives enforce the real limit), so read
[CONFIG_TOUR.md](docs/CONFIG_TOUR.md#following-error) before you rely on them.

## Credits

| Project | What came from it |
|---------|-------------------|
| [TooTall18T/tool_length_probe](https://github.com/TooTall18T/tool_length_probe) | `M600` tool change and setter macros |
| [kcjengr/probe_basic](https://github.com/kcjengr/probe_basic) | The UI and probing routines |
| [linuxcnc-ethercat](https://github.com/linuxcnc-ethercat/linuxcnc-ethercat) | The EtherCAT HAL driver |
| [kalico sota-motion](https://github.com/dderg/kalico/tree/sota-motion) | Tuning A6 drives over SDO |
| Dan Mills | The Microject MQL controller |

Forks and PRs are welcome. If you adapt this, write down *why* you changed
something, not just what. That's the part future-you forgets.
