# Oscillation guard: plan, and every scary vibration so far

**Status (2026-11-28): not built.** This page is the spec for whoever builds it,
plus the record of what has gone wrong on this mill. A Python prototype of the
detector exists and has been checked against real data
(`scripts/guarded_home_all.py`); the realtime version does not.

**Goal.** If any axis starts to oscillate, the machine turns itself off within
about 50 ms, whatever caused it and whatever mode the drive is in, without
anyone reaching for the E-stop.

**Why.** On 2026-11-28 X and Y vibrated violently at REF ALL and again on every
enable. No drive faulted, LinuxCNC raised no following error, and nothing would
have stopped it but the E-stop. The cause was software (below), and the next
one will be something else.

---

## Every vibration or loss of control so far

Read this before designing: the guard has to cover as many rows as it can, and
the last column says honestly which ones it can't.

| When | What happened | Cause | What stopped it | Would this guard catch it? |
|------|---------------|-------|-----------------|----------------------------|
| May 2026, first enable | Whole machine vibrated on enable, nearly tipped | EtherCAT DC clock in R2M mode. Fixed: M2R, `refClockSyncCycles="-1"` (CLAUDE.md rule 7) | E-stop | Yes, if it shows in drive following error or torque (not measured at the time) |
| 2026 (homing work) | Y ran away on REF ALL | `HOME_ABSOLUTE_ENCODER = 1` (CLAUDE.md rule 4) | E-stop | **No.** A runaway is one-directional motion, not oscillation. Needs a different check (see "Not covered") |
| 2026-07-16, Z one-click tune | First move after a gain write tripped at 1.0 mm in 13 samples; the tuner kept writing gains for 1.4 s | Unproven: Z sag on re-enable, or instability at the new gain. Tuner v2 now stops on the first fault | Drive fault | Yes (large fast following error) |
| Any one-click tune, by design | The tuner raises gains until the axis rings, then backs off | Intended. The tuner has its own stops | Tuner | It **must not** trip here, or tuning becomes impossible: the tuner needs a way to hold the guard off, or a higher threshold while it runs |
| 2026-11-27, Y one-click tune | A drive faulted (0x8611, following error) 0.4 s after a gain write on Y | A is a bare motor; its 0.5° window was too tight for the machine OFF→ON cycle. Window widened to 10° | Drive fault | Not needed (the drive caught it) |
| 2026-11-27, Z after tuning | Audible whine at 34.4 Hz / 82.5 rad/s. Tuner passed it | Too much gain; the whine is above 500 Hz | Jon's ears; gains reverted | **No.** 1 kHz sampling can't see above 500 Hz |
| 2026-11-27/28, Y during moves | One 31 µm jump in following error in 1 ms, then 5 ms of ringing. Possibly an audible tick | A late EtherCAT frame on the `generic` driver: the drive missed one position update. Native `ec_e1000e` driver since | Self-limiting | Should **not** trip: it is one event, not an oscillation. Good test case for false trips |
| **2026-11-28, REF ALL** | **X and Y vibrated violently, then again on every enable until LinuxCNC was restarted. No fault anywhere** | `cia402_homecomp` "recovery" copied position feedback into the position command of enabled drives every servo cycle. Patched (`patches/cia402_homecomp-recovery-while-enabled.patch`) | E-stop | **Yes. This is the case it is for** |
| 2026-11-28, after the above | Y home switch found loose; one of its two bolts is stripped | Probably shaken loose by the vibration | Found by measurement, re-fixed by hand | No (a consequence, not a vibration) |
| 2026-11-18 | Jog pressed while homing was still running: `rtapi_app` segfault, UI froze | NULL joint in `command.c` for joint −1 (tpnext). Not patched | Crash | No (realtime died; drives stop on their own when frames stop) |

Two things stand out: the worst event gave **no fault at all**, and it started
**at the moment of enable**, so the guard has to be live from the first servo
cycle after the drives turn on.

---

## Design

### Where it runs

In the realtime servo thread, as a HAL component, every 1 ms. Not Python: the
prototype reacts in tens of ms at best and dies with the GUI.

### What it reads

Per axis, signals the drives already send every cycle (end of `custom.hal`, the
same ones `sampler.0` uses):

| Signal | HAL signal | Notes |
|--------|------------|-------|
| Drive following error, 60F4 | `x-ferr-s32`, `y-ferr-s32`, `z-ferr-s32`, `a-ferr-s32` (counts, s32) | 13107.2 counts/mm on X/Y/Z. Works in every drive mode, including drive homing, when LinuxCNC's own following-error check is blind |
| Torque, 6077 | `x-torque-s32` … (0.1 % rated) | Better tell for oscillation: torque reverses on every swing. Stair-steps a little |
| Amp enable | `joint.N.cia-enable-out` | Only judge an axis while its drive is enabled |

Do **not** use `joint.N.f-error`: it includes EtherCAT round-trip lag and was
blind during the 2026-11-28 event (feedback was being copied into command).

### How it decides

Start with the rule the prototype uses, because it has been checked on data:

```
for each axis, every servo cycle, over the last 100 samples (100 ms):
    sign = +1 if ferr >  OSC_AMP
           -1 if ferr < -OSC_AMP
            0 otherwise
    reversals = number of times the non-zero sign alternates
    trip if reversals >= OSC_REVERSALS          (oscillation)
    trip if |ferr| > HARD_LIMIT                 (size)
```

Prototype values: `OSC_AMP = 150` counts (11 µm), `OSC_REVERSALS = 6` in 100 ms
(so 30 Hz or faster), `HARD_LIMIT = 3000` counts (0.23 mm; the drives fault at
6554 counts after 250 ms).

Offline check of exactly this rule (2026-11-28):

| Data | Result |
|------|--------|
| Six real drive homes (A, X, Y; `logs/drive_homing/*_drivehome_*.csv`) | At most 1 reversal in any 100 ms. No trip |
| 102 s + 303 s of hard Y reversals at up to F12000, G61 and G64 (`logs/clunk/*.csv.gz`), including the 31 µm EtherCAT glitch | At most 3 reversals. No trip |
| Synthetic sine added to a real X drive home: 250 Hz ±20 µm, 250 Hz ±50 µm, 400 Hz ±15 µm | Trips 14–18 ms after onset |
| Synthetic 80 Hz ±30 µm / 40 Hz ±30 µm | Trips after 40 ms / 78 ms |

Things to improve on in the real version:

- **Add the torque channel** with the same reversal count (threshold from data:
  standstill ripple is about ±1–2 % rated; a normal move reverses torque a few
  times, not ten). Trip if either channel says so.
- **Count in a ring buffer**, O(1) per cycle. No allocation, no loops over 100
  samples per axis per cycle if it can be avoided.
- **Z cutting loads and the tuner** need their own thresholds or an inhibit pin
  (below).

### What it does when it trips

- Drops machine enable through the existing E-stop chain, so every drive
  disables together. The chain is `and2.2` (UI and software E-stop) into
  `estop-chain`, a 6-input `logic` AND that also watches the EtherCAT bus
  (issue #65), into `iocontrol.0.emc-enable-in`:

  ```
  loadrt logic names=estop-chain personality=0x106
  net estop-ui-sw     and2.2.out       => estop-chain.in-00
  ...                                     (in-01 to in-05: bus and slaves)
  net estop-loop      estop-chain.and  => iocontrol.0.emc-enable-in
  ```

  Add the guard's "ok" output as one more input: raise the personality to
  `0x107` and net it to `estop-chain.in-06`. Never rebuild the chain around
  `and2.2`: that drops the bus-loss E-stop. Check who owns every pin first
  (CLAUDE.md rule 8, `docs/agent-skills/linuxcnc-hal-edits/SKILL.md`).
- **Latches.** Stays tripped until an E-stop reset.
- Says which axis and why, once (`rtapi_print_msg` at ERR level reaches the
  operator as an error message). Nothing on the screen in normal running
  ("keep the UI quiet").
- Exposes pins for logging: per-axis reversal count, peak, and the trip cause.

### Component sketch

```
component osc_guard "trip machine enable when a drive oscillates";
pin in  s32   ferr-#[4];        // 60F4 counts
pin in  s32   torque-#[4];      // 0.1 % rated
pin in  bit   enabled-#[4];     // judge only while the drive is enabled
pin in  bit   inhibit;          // TRUE: watch and report, never trip (tuner, bring-up)
pin in  bit   reset;            // rising edge clears the latch (wire to E-stop reset)
pin out bit   ok;               // FALSE = tripped; goes into the E-stop chain
pin out s32   tripped-axis;     // -1 none
pin out s32   reversals-#[4];
param rw s32  osc-amp-#[4]       = 150;
param rw s32  osc-reversals      = 6;
param rw s32  window             = 100;     // servo cycles
param rw s32  hard-limit-#[4]    = 3000;
param rw bit  monitor-only       = 1;       // start in this mode
```

Build with `halcompile --install` inside the tpnext RIP environment
(`source ~/src/linuxcnc-tpnext/scripts/rip-environment`). tpnext uses the 64-bit
HAL API (2026-09-18): a `.comp` file handles that by itself, hand-written C does
not. `scripts/install-drive-homing.sh` shows the build pattern used here.

---

## Not covered, on purpose or not yet

| Case | Why | What would cover it |
|------|-----|---------------------|
| Whine above 500 Hz (Z, 2026-11-27) | Sampling is 1 kHz | Nothing in LinuxCNC. A microphone or accelerometer, or the drive's own vibration detection if the A6 has one reachable over EtherCAT (not checked) |
| Runaway (Y, `HOME_ABSOLUTE_ENCODER`) | Not an oscillation | A separate "moving while it should be still" or "velocity far from commanded" check. Could live in the same component: commanded velocity is `joint.N.vel-cmd`, actual is 606C (`x-vel-s32`) |
| Realtime crash | The guard dies with it | Drives stop when EtherCAT frames stop |
| Slow hunting below ~30 Hz | Six reversals don't fit in 100 ms | A second, longer window (e.g. 4 reversals in 400 ms) with a larger amplitude |

---

## The risk: false trips while cutting

Chatter also makes following error and torque swing, and an E-stop in the
middle of a cut scraps the part. So it goes in stages:

1. **Monitor only** (`monitor-only = 1`): it computes everything and logs
   "would have tripped" with a timestamp, but never touches the E-stop chain.
   Run it through at least a week of real jobs.
2. **Review the log.** If real cutting gets within a factor of two of a
   threshold, change the rule before arming, don't just raise the number.
3. **Armed.** Fenced with a `REVERT:` block so one line turns it off.

The one-click tuner drives axes to the edge of ringing on purpose. It must set
`inhibit` for the duration of a run (and clear it in a `finally`, the way it
restores the 6065 window), or use its own thresholds.

---

## How to test it before trusting it

1. **Offline replay.** Feed every capture in the repo through the rule and
   count trips. The snippet that produced the table above is in the commit that
   added `scripts/guarded_home_all.py`; turn it into
   `scripts/osc_guard_replay.py`. Captures and formats:

   | Files | Format |
   |-------|--------|
   | `logs/drive_homing/*_drivehome_<AXIS>.csv` | `t_s,pos_cmd,ferr_counts,torque_pct` at 1 kHz |
   | `logs/clunk/*.csv.gz` | line 1 a JSON comment, then `t_s,pos_cmd_mm,ferr_mm,ferr_x_mm,ferr_y_mm,ferr_z_mm` (the stress file has all three axes) |
   | `logs/tuning/one_click/<run>/NN_<label>.csv` | 2 header lines, then `ferr` in mm at 1 kHz. Includes steps the tuner called unstable: these are real ringing and **should** trip |
   | `logs/drive_homing/2026-11-28_Y_home_velocity_wrong_index.csv` | `t_s,vel_mm_s,pos_rel_mm,ferr_counts` |

   Pass: zero trips on normal motion and homing; a trip within 50 ms on the
   tuner's unstable steps and on synthetic oscillation from 30 to 450 Hz at
   ±15 µm and up.
2. **Simulation.** The `cia402_homecomp` sim harness
   (`scripts/sim-test-drive-homing.sh`) runs a real LinuxCNC with a virtual
   drive. Load the component there, run the **unpatched** homing module (it
   makes the drive walk away when feedback is disturbed) with a virtual drive
   that has some lag, and show the guard turns the machine off.
3. **On the machine, bare A motor first.** Arm it on A only with a very low
   threshold, make A oscillate on purpose (raise its position gain), and confirm
   the machine drops out and latches. Then monitor-only on X/Y/Z.

There is **no recording of the 2026-11-28 vibration itself**: nothing was
capturing when it happened. The thresholds come from normal data and synthetic
oscillation, not from the event.

---

## Prototype and pointers

| File | What it is |
|------|------------|
| `scripts/guarded_home_all.py` | REF ALL with this rule as a Python thread on the `sampler.0` stream. Used on the machine 2026-11-28; never tripped falsely |
| `scripts/drive_home_capture.py` | One-axis drive home with a simpler following-error watchdog and a wrong-direction check |
| `probe_basic/python/rt_capture.py` | How the 1 kHz stream is read (`RtStream`), channel layout |
| `docs/DRIVE_HOMING.md` | The 2026-11-28 event in full, and the homing module patch |
| `docs/SETUP.md#ethercat-driver-and-timing` | The one-cycle EtherCAT glitch |
| `CLAUDE.md` | Safety rules; "No motion with nobody at the E-stop" |

Rules for whoever builds it: don't change the command path, don't put anything
in `on_abort.ngc`, keep it one HAL block with `REVERT:` markers, and don't test
on X, Y or Z before it has passed on A.
