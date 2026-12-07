# The real-time core (`libringdown_rt`)

The core is a small C11 library that owns the EtherCAT bus while Ringdown is
connected. It runs the cyclic exchange, the CiA402 state machines, trajectory
playback, the safety checks and the capture. Python talks to it through a flat C
ABI (`core/include/ringdown_rt.h`) with ctypes (`ringdown/bus/rt.py`, class
`RtBus`, which implements `contracts.MotionBus`).

The same library contains a simulator (`sim://a6x4`). Only the transport is
simulated: the cyclic loop, state machines, playback, safety checks and capture
are the code that runs on hardware.

## Build

```sh
cmake -S ringdown/core -B ringdown/core/build && cmake --build ringdown/core/build
# or, the same plus the C tests:
ringdown/core/build.sh
```

The build copies `libringdown_rt.so` (`ringdown_rt.dll` on Windows) to
`ringdown/ringdown/lib/`, which is where `RtBus` looks. That folder is
gitignored. Set `RINGDOWN_RT_LIB` to use a library somewhere else.

| Option | Default | Meaning |
|---|---|---|
| `RINGDOWN_WITH_SOEM` | ON | Fetch and link SOEM. OFF builds a simulator-only library (`build.sh --sim-only`), no network access needed |
| `RINGDOWN_SOEM_TAG` | `v2.0.1` | SOEM tag fetched with CMake FetchContent |
| `RINGDOWN_BUILD_TESTS` | ON | Build `test_core` (ctest name `core_sim`) |
| `RINGDOWN_SANITIZE` | OFF | AddressSanitizer + UBSan (`build.sh --asan`, builds in `build-asan/`, not copied) |
| `RINGDOWN_COPY_LIB` | ON | Copy the library into the Python package |

Tests:

```sh
ctest --test-dir ringdown/core/build --output-on-failure
cd ringdown && python3 -m pytest tests/core -q
# under AddressSanitizer:
ringdown/core/build.sh --asan
cd ringdown && ASAN_OPTIONS=detect_leaks=0 \
  RINGDOWN_RT_LIB=$PWD/core/build-asan/libringdown_rt.so \
  LD_PRELOAD=$(gcc -print-file-name=libasan.so) python3 -m pytest tests/core -q
```

## Licence (read this before distributing)

SOEM **v2.0.1 is GPLv3 or commercial** (RT-Labs). The v1.x releases were GPLv2
with a linking exception; v2 dropped the exception. So:

- A `libringdown_rt` built with SOEM is a GPLv3 work, and an application that
  loads it has to be distributed under a GPL-3.0-compatible licence. The core
  sources carry `SPDX-License-Identifier: GPL-3.0-or-later`.
- For any other licence there are two ways out: buy the RT-Labs commercial
  licence, or build with `-DRINGDOWN_WITH_SOEM=OFF` (simulator only, no SOEM
  code in the binary) and add a different transport behind the same
  `rd_transport` interface (`core/src/rd_internal.h`).
- SOEM v1.4.0 still has the linking exception, but it has no cyclic mailbox
  handler, so SDO access while in OP would have to be redesigned.

Nothing from SOEM is copied into this repository; it is downloaded at build time.

## Layout

| File | What it holds |
|---|---|
| `include/ringdown_rt.h` | The public C ABI (structs carry sizes; `rd_sizeof()` lets the binding check them) |
| `src/rd_core.c` | Public API, open/close, command channel, trajectory validation, capture buffers |
| `src/rd_rt.c` | The cyclic thread: everything that runs every cycle |
| `src/rd_pdo.c` | PDO layout, drive configuration over SDO in PREOP, error text helpers |
| `src/rd_soem.c` | SOEM transport (real EtherCAT) |
| `src/sim/rd_sim.c` | Simulator transport: object dictionary, drive loops, plant |
| `src/rd_platform.c` | Clock, sleep, threads, mutexes, scheduling (Linux and Win32) |
| `tests/test_core.c` | C tests against the simulator |

## Threads and hand-off

There is one real-time thread per open bus. Everything else (Python, the web
server) is "the host".

- **Host to RT:** one command slot protected by a mutex that the RT thread only
  try-locks, with sequence counters. A host call writes the command, waits for
  the RT thread to acknowledge it and reads the result. The RT thread takes at
  most one command per cycle.
- **RT to host:** a snapshot struct published every cycle under a try-lock (a
  cycle that finds the lock held skips publishing). `rd_snapshot()` copies it.
- **Captures:** the buffer is allocated and touched (pre-faulted) by the host
  before the play starts, handed to the RT thread, and belongs to it until the
  state says done. The RT thread never allocates, frees, or writes to a file.
- **Heartbeat:** `rd_heartbeat()` stores a timestamp in an atomic.

The cycle, in order:

1. Receive the previous frame, check the working counter, decode inputs.
2. Distributed-clock follower: adjust the next wake-up time.
3. Take one host command, if any.
4. Limit inputs (debounced), heartbeat age, CiA402 state machine per drive.
5. Motion: next trajectory sample, or the stop ramp. Soft-limit check on the step.
6. Following-error check.
7. Encode outputs, send the frame.
8. Append one capture row. Publish the snapshot.
9. Service mailboxes (SDO traffic), outside the timing-critical part.

## Timing

- Absolute-deadline loop: `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME)`.
  On Windows a high-resolution waitable timer.
- The thread asks for `SCHED_FIFO` (priority 80 by default), `mlockall`, an
  optional CPU affinity, and holds `/dev/cpu_dma_latency` at 0 while open. Each
  of these is optional: when one is refused the core carries on and says so in
  the snapshot (`rt_scheduled`, `memory_locked`, `rt_note`). See
  `PERMISSIONS.md`.
- Statistics in the snapshot: wake-up jitter (recent max and RMS, and max ever), longest cycle execution time, overruns (a wake-up later than
  one whole cycle; the loop then re-bases instead of bursting to catch up),
  working counter and its error count.
- Cycle time is 250 µs to 20 ms. 1 ms is the default and what the mill uses.

### Distributed clocks

The host follows the bus; it never pushes its own time into the drives.

- The first DC-capable slave is the reference clock (SOEM `ecx_configdc`).
  Every frame carries the reference clock time back to the host.
- A PI loop (P 0.01, I 0.00002 per cycle, output clamped to ±5 % of a cycle)
  moves the host's wake-up time so the frame leaves at a fixed phase of the
  reference clock. This is the same relationship as LinuxCNC's M2R mode
  (`refClockSyncCycles="-1"`).
- SYNC0 is programmed on each drive with the cycle time and
  `dc_sync0_shift_ns` (default 300 µs), **after** the follower reports lock
  (error inside `dc_lock_window_ns`, default 100 µs, for 200 ms). If it
  does not lock within `dc_lock_timeout_ms` (5 s) the open fails.
- `dc_enable = 0` in the options (or `?dc=0` on a sim URL) runs free-run.

## Bring-up and shutdown

`rd_open()`:

1. Open the interface, enumerate slaves (they land in PREOP).
2. For each configured drive, over SDO in PREOP: clear and rewrite the PDO
   assignment and mapping (`0x1C12`, `0x1C13`, `0x1600`, `0x1A00`) from the
   config, write the startup SDOs, and if `0x6060` is not in the RxPDO write
   `0x6060 = 8` (CSP) and read it back.
3. Map the process image and check that the byte counts match the config.
4. Configure DC, start the RT thread, wait for the follower to lock, program SYNC0.
5. SAFEOP, then OP, with frames flowing. Mailbox service moves to the RT thread.

Any step that fails stops the open, returns the bus to INIT and reports a
sentence that names the slave and the object.

`rd_close()`: stop ramp if moving, disable every drive, leave OP with frames
still flowing, stop the thread, switch SYNC0 off, INIT, close the socket.

Startup SDOs are for mode and safety windows. For the A6-EC (vendor
`0x00400000`, product `0x715`) the core refuses gain objects (`0x2000:*`,
`0x2001:*` other than `0x2001:0x11`) as startup SDOs: every SDO write on these
drives lands in EEPROM and would overwrite bench tuning on each connect.

## CiA402

- A drive that is not asked to be enabled is held at controlword `0x0006`
  (shutdown). While it is not in "operation enabled" its target position is its
  actual position every cycle.
- Enable: `0x0006` → `0x0007` → `0x000F`, each on the matching statusword. On
  the cycle `0x000F` is first sent the command is **latched** to the actual
  position, and from then on it only changes through playback or a stop ramp.
  Feedback is never copied into the command of an enabled drive.
- If `0x6061` is mapped and is not 8, the drive is not enabled.
- Fault reset: 3 cycles of `0x0000`, then `0x0080` until the fault bit clears
  (at most 40 cycles). Refused while the drive is enabled.
- Quick stop: controlword `0x0002`, then disabled, and the stop is latched.
- A drive that leaves "operation enabled" by itself is a stop for everyone.

## Playback and capture

`rd_play()` takes one trajectory per drive (target positions in encoder
counts, one sample per cycle), plus `pre_s` and `post_s`.

Refused before anything moves, with a reason:

- a stop is latched, or another play is running;
- a drive is not enabled;
- the first sample is more than 1 count from the drive's current command;
- any sample is not finite, is outside int32, or is outside the soft limits;
- any step is larger than `max_step_counts`;
- a limit input is active and the first step goes toward it (a both-sided
  input refuses any move, except a creep move, see below).

All drives of one play start on the same cycle. A capture row is written every
cycle from `pre_s` before the first sample to `post_s` after the last, so the
row count is exactly `pre + longest trajectory + post` and the rows are gapless
(`first_cycle`, `last_cycle` in the capture are cycle counter values). Columns
per drive: command, position, velocity, torque, following error, digital
inputs. The buffer for 120 s × 8 drives at 1 kHz is about 25 MB (26 bytes per drive per row).

Row alignment: row *k* holds the command sent in cycle *k* and the inputs
received in cycle *k*, which the drive sampled one cycle earlier. Velocity is
`0x606C` as the drive reports it; when it is not mapped, velocity is the
difference of the position. Following error is `0x60F4` when mapped; otherwise
it is the command from `ferr_delay_cycles` (default 2) cycles ago minus the
position.

`rd_play_abort()` is a controlled stop that does not latch. A safety stop
during a play ends it the same way, latches, and the capture says why.

## Safety checks (every cycle)

| Check | Reaction |
|---|---|
| Working counter wrong for `wkc_error_limit` (3) cycles in a row, or a slave left OP | Stop, latch `comms` |
| Statusword fault bit on any configured drive | Stop the others, latch `drive fault slave N` |
| Drive left "operation enabled" on its own | Stop, latch |
| Limit input active (after debounce) while the command moves toward it | Stop, latch `limit slave N neg/pos/both` |
| Next command outside a soft limit | Stop, latch `soft limit slave N` |
| Following error above `ferr_trip_counts` | Stop, latch `following error slave N` |
| No `rd_heartbeat()` for `heartbeat_timeout_ms` (500) while any drive is powered | Stop, hold 200 ms, **disable all drives**, latch `host heartbeat lost` |
| `rd_stop_all()` | Stop, latch `user` |

"Stop" is a controlled deceleration of **every** drive, not a step to zero
velocity: each drive's command ramps down at `stop_decel` if one was set
(`rd_set_stop_decel`), otherwise at the larger of the trajectory's own peak
acceleration and "current speed to zero in 100 ms". The ramp is clamped at the
soft limits. A latched stop refuses `rd_play()` and `rd_enable()` until
`rd_clear_stop()`.

Limit inputs are bits of the TxPDO entry whose role is `digital_inputs`
(`0x2040:05` on the A6-EC, `0x60FD` on most other drives), with polarity and
side per input:

- `neg` / `pos` block motion toward that side only, so you can drive off a switch.
- `both` (one switch for both ends, like the mill's X) blocks all motion. To
  get off it, set a creep allowance with `rd_set_limit_creep(step, distance)`:
  a play that **starts** on the switch may run if no step exceeds `step` counts
  per cycle and it stays within `distance` of where it started. Running onto a
  both-sided switch always trips.
- Debounce is `limit_debounce_cycles` (default 2) consecutive active cycles.
  The mill's home/limit inputs are noisy; raise it if EMI trips it.

Soft limits are checked on the commanded position, not on the measured one.

## SDO access

`rd_sdo_read()` / `rd_sdo_write()` may be called from any host thread at any
time, including during a play. One transfer runs at a time (a mutex). In OP the
mailbox frames are sent and received by the RT thread after the process-data
frame (SOEM v2's `ecx_mbxhandler`), so the host thread only queues the request
and waits. An SDO abort comes back as an error with the abort code and its text.

## Simulator

`sim://a6xN` (N = 1 to 16) simulates N A6-EC-like drives. URL options:
`?fast=1` (run faster than real time while a play or capture is active),
`?noise=0` (no sensor or torque noise), `?dc=0` (no reference clock). The
`sim_fast` open option is the same as `?fast=1`.

### Drive model

- Object dictionary: identity, PDO mapping objects, `0x2000` / `0x2001` gain
  objects with the A6's raw units and ranges, `0x2004` DI functions,
  `0x2013:0B`, `0x2040:05`, and the CiA402 objects (`6040/41`, `6060/61`,
  `6062`, `6064`, `6065`, `6066`, `606C`, `6072`, `6077`, `607A`, `60B2`,
  `60F4`, `60FD`, `603F`, `6502`, homing objects). Unknown objects and
  out-of-range values abort like a drive does. The dictionary is not kept
  between opens.
- CiA402 state machine with a servo-on delay (8 ms), quick stop, fault and
  fault reset.
- Loops at 8 kHz (125 µs): position P (`C01.00`, rad/s) with speed
  feed-forward (`C01.13/14`), speed PI (`C01.01` Hz, `C01.02` ms) scaled by the
  inertia ratio `C00.06`, torque feed-forward, torque low-pass (`C01.03`), five
  notch filters (`0x2001:41…4F`: frequency, width, depth), one sample of
  computation delay, a 1.5 kHz current loop, and torque saturation at `0x6072`.
  The CSP target is interpolated linearly across the bus cycle.
- Following-error fault: |error| above `0x6065` for `0x6066` ms gives error
  code `0x8611` and the fault state, like the A6's Er47.0.

| Default | Value |
|---|---|
| Position gain | 30.0 rad/s |
| Speed gain | 20.0 Hz |
| Speed integral | 31.84 ms |
| Torque filter | 600 Hz |
| Inertia ratio `C00.06` | 100 % |
| `0x6065` / `0x6066` | 393216 counts / 0 ms |
| `0x6072` | 3000 (300 %) |

These defaults are deliberately soft, so a tuner has something to improve.

### Plant model

Two masses (motor and load) joined by a spring and damper, integrated with
four semi-implicit Euler steps per control step (32 kHz). 17-bit encoder on the
motor (131072 counts/rev). Coulomb and viscous friction on the load. The third
axis of every four (index 2, "Z") has a gravity torque and a holding brake.

| Parameter (`rd_sim_set_param`) | Default | Meaning |
|---|---|---|
| `acc_rated` | 25000 | Motor-only acceleration at rated torque, rad/s² |
| `load_ratio` | 1.6, 2.4, 1.2, 0.6 (axes 0–3) | Load inertia / motor inertia |
| `resonance_hz` | 700, 900, 760, 1100 | Two-mass resonance |
| `zeta` | 0.03 | Damping ratio of the coupling |
| `viscous` | 6e-5 | Viscous friction, torque fraction per rad/s |
| `coulomb` | 0.02 | Coulomb friction, fraction of rated torque |
| `gravity` | 0.15 on axis 2, else 0 | Constant load torque, fraction of rated |
| `brake` | 1 on axis 2, else 0 | Holding brake while the drive is off |
| `enc_noise`, `speed_noise`, `torque_noise` | 0.5 counts, 0.02 rad/s, 0.002 | Noise levels |
| `current_bw_hz` | 1500 | Current-loop bandwidth |
| `servo_on_ms` | 8 | Delay from enable to torque |
| `qstop_decel` | 4e7 | Quick-stop deceleration, counts/s² |
| `position` | 0 | Set the axis position (drive off only) |

Axes 4 and up repeat the pattern with the inertia ratio 7 % and the resonance
5 % higher per group of four.

What to expect from it:

- Following error without feed-forward is velocity / position gain.
- Raising the speed gain stiffens the axis until, at roughly 200–400 Hz on the
  default axes, it rings just above its resonance and the torque saturates. A
  notch at the resonance (width 10 %, depth 10 %) roughly doubles the usable
  gain. A notch in the wrong place does not help.
- **The default resonances are above 500 Hz**, the Nyquist frequency of a 1 ms
  capture, so in 1 kHz data the ring shows up aliased (700 Hz reads as 300 Hz).
  This is on purpose: it is what the real drives did (the Z whine the first
  tuner could not hear). Capture at 250 µs to see the true frequency, or set
  `resonance_hz` lower for a test. Resonances well below the loop's phase
  limit (300–450 Hz) are damped by the speed loop in this model and do not
  limit the gain.

### Simulated switches and faults

- `rd_sim_set_limit_switch(bus, slave, slot, bit, lo, hi, level)`: digital
  input `bit` reads `level` while the load is between `lo` and `hi` counts.
  Eight slots per drive. `rd_sim_clear_limit_switches()` removes them.
- `rd_sim_drop_frames(bus, n)`: the next `n` cycles return a wrong working
  counter (tests the comms stop).
- The simulated reference clock runs 40 ppm fast, so the DC follower has
  something to follow in paced mode.

## Windows

The platform layer has a Win32 branch (waitable timer, `SetThreadPriority`,
`VirtualLock`, SOEM over Npcap) and the code is written to compile with MSVC,
but **it has not been built or run on Windows**. Treat it as a starting point.

## Not done yet

- Homing (the homing objects exist in the simulator's dictionary only).
- Torque/velocity offsets in the cyclic command. `0x60B2` can be mapped (role
  `torque_offset`) and is written as zero every cycle.
- More than one RxPDO and one TxPDO per drive.
- Hot-plug or automatic recovery after a slave drops out: the bus stops, and
  you close and reopen.
