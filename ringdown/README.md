# Ringdown

Servo tuning for EtherCAT CiA402 drives, without a CNC controller in the loop.

Ringdown is its own EtherCAT master. Plug the PC into the drives, say which
drive is which axis, and it measures each axis, raises the loop gains step by
step, finds the resonance, sets a notch, and stops when the axis starts to
ring. It tunes one axis at a time or several at once, and shows every move it
made and why.

![Tuning two axes: gain ladder, the move just measured, and its spectrum](docs/screenshots/10-tune-running-1920.png)

First drive family: **StepperOnline A6-EC**. Other CiA402 drives can be
scanned, jogged and watched today, and tuned once they have a
[drive profile](docs/ADDING_A_DRIVE.md) (one Python file).

> **This moves real machinery.** Keep a hand on the E-stop, start with short
> travel limits, and try the built-in simulator first. Status: early. It has
> been developed against one mill (four A6-EC drives, Linux with PREEMPT_RT).

## Try it in two minutes (no hardware)

Linux, with Python 3.10+, a C compiler and git:

```sh
git clone https://github.com/jayem1427/lemontart_lcnc_config
lemontart_lcnc_config/ringdown/packaging/install.sh
ringdown serve --sim
```

That builds the app into `~/.local/lib/ringdown`, adds a `ringdown` command and
a menu entry, and opens the UI on four simulated drives. The installer never
runs `sudo`; it prints the two or three root steps real drives need and leaves
them to you. Windows and the details: [docs/INSTALL.md](docs/INSTALL.md).

## What it does

| | |
|---|---|
| ![Connect](docs/screenshots/02-connect-1366.png) | **Connect.** Pick the network port, scan, and see every drive with its identity and state. A LinuxCNC user can import axis names, scale and limits from an INI file instead of typing them. |
| ![Machine setup](docs/screenshots/03-setup-1366.png) | **Machine setup.** Which drive is which axis, counts per mm or degree, direction, how far it may travel, top speed and acceleration, and which drive inputs are end stops. |
| ![Jog](docs/screenshots/04-jog-1366.png) | **Jog.** Arm an axis where it stands (that spot becomes zero for the session, there is no homing) and nudge it to check direction and scale before anything automatic runs. |
| ![Limits](docs/screenshots/05-limits-1366.png) | **Limits.** Live view of every drive input and end stop, with a log of each edge. Useful on its own when wiring a machine. |
| ![Tune finished](docs/screenshots/11-tune-finished-1366.png) | **Tune.** One axis after another, or several in lockstep so that a gain change on X that makes Y ring is caught. Three profiles (conservative, balanced, aggressive) and a dry run that only measures. Ends with before and after for every axis. |
| ![Drive parameters](docs/screenshots/06-params-1366.png) | **Drive parameters.** Read and edit the gains by hand. Every write is preceded by a full backup, and any backup can be restored. |
| ![Runs](docs/screenshots/12-runs-1366.png) | **Runs.** Every tuning run is kept: each step, its trace and spectrum, and the verdict. |

The same engine runs without the UI:

```sh
ringdown scan enp3s0
ringdown tune --axis X --axis Y --simultaneous --profile balanced
ringdown tune --axis Z --dry-run          # measure only, write nothing
```

## How it keeps the machine safe

- The PC generates the motion (cyclic synchronous position, a new target every
  cycle) in a small C core. Every trajectory is checked against the travel
  limits, speed and acceleration before the first cycle, and again every cycle
  while it plays.
- End stops, drive faults, lost frames and following error all stop the move
  with a controlled ramp and latch. Nothing moves again until you clear it.
- If the app stops responding for half a second, the core stops and disables
  the drives by itself.
- The red **Stop** key (or `Esc`) is on every screen.
- Gains are backed up before every write, and a cancelled or failed run puts
  the old gains back.

The full list is in [ARCHITECTURE.md](ARCHITECTURE.md#safety-model-non-negotiable).

## Requirements

| | Linux (primary) | Windows (best effort) |
|---|---|---|
| Timing | PREEMPT_RT kernel recommended; 1 ms cycle | Not real time; use a 2 to 4 ms cycle |
| Network | A wired port used for nothing else | The same, plus [Npcap](https://npcap.com) |
| Privileges | No root. One file capability for the raw socket | Normal account |
| Build tools | Python 3.10+, C compiler, git (CMake is fetched if yours is older than 3.28) | Python 3.10+, CMake 3.28+, git, Visual Studio C++ build tools |

Ringdown cannot share the port with another EtherCAT master. If the PC also
runs LinuxCNC with the IgH master, stop that first;
[docs/PERMISSIONS.md](docs/PERMISSIONS.md) has the exact commands, and the
installer prints them for your machine.

## Documentation

- [docs/INSTALL.md](docs/INSTALL.md): installing, updating, removing, Windows, troubleshooting
- [docs/PERMISSIONS.md](docs/PERMISSIONS.md): what real hardware needs from the operating system, and why
- [docs/ADDING_A_DRIVE.md](docs/ADDING_A_DRIVE.md): supporting another CiA402 drive
- [ARCHITECTURE.md](ARCHITECTURE.md): how it is built, the safety model, the HTTP and WebSocket API
- [docs/CORE.md](docs/CORE.md): the real-time core
- [docs/UI.md](docs/UI.md) and [web/README.md](web/README.md): the interface and how to work on it

## Development

```sh
cd ringdown
core/build.sh                          # C core + its tests (simulator)
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                       # everything runs on simulated drives
```

CI (`.github/workflows/ringdown-ci.yml`) runs the installer and the tests on
Linux and Windows, the core under AddressSanitizer, and the UI type check.

## Licence

GPL-3.0-or-later: see [LICENSE](LICENSE). The real-time core links
[SOEM](https://github.com/OpenEtherCATsociety/SOEM), which is GPLv3. The
bundled fonts (Barlow Semi Condensed, B612) are SIL OFL 1.1. Npcap is not
bundled: Windows users install it themselves under its own licence.

## First run on real drives

Follow [docs/FIRST_RUN.md](docs/FIRST_RUN.md) stage by stage, with someone at the E-stop. Nothing in Ringdown has run on real hardware yet.

## More pictures

| | |
|---|---|
| ![Bus scan](docs/screenshots/01-connect-scan-1920.png) Scan: every drive in bus order, with the matched drive profile | ![Setup, reconnect prompt](docs/screenshots/03b-setup-reconnect-1920.png) Setup changes that need a reconnect say so |
| ![Tune setup](docs/screenshots/08-tune-setup-1920.png) Choosing axes, mode and profile | ![Safety confirmation](docs/screenshots/09-tune-confirm-1920.png) What will move, how far and how fast, before anything does |
| ![Live run](docs/screenshots/10-tune-running-1920.png) A run in progress | ![Ladder from the keyboard](docs/screenshots/10b-tune-ladder-keyboard-1920.png) Stepping through ladder points from the keyboard |
| ![Finished](docs/screenshots/11-tune-finished-1920.png) Before and after for every axis | ![Parameter write](docs/screenshots/07-params-confirm-1920.png) Every hand edit shows its diff and makes a backup first |
