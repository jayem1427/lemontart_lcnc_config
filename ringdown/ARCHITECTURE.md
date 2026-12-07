# Ringdown architecture

Ringdown is a standalone servo tuning app for EtherCAT CiA402 drives. It is its
own EtherCAT master: no LinuxCNC, no IgH master, no HAL. It scans the bus,
identifies the drives, lets you say which drive is which axis (scale, travel,
direction, limit inputs), then runs the Lemontart one-click tuning engine on one
axis at a time or on several axes at once. It can also just watch the end-stop
inputs.

First drive family: StepperOnline A6-EC. Everything drive-specific sits behind a
drive profile so other CiA402 drives can be added later.

## Why the PC generates the motion

Tuning needs the drive in cyclic synchronous position (CSP, 0x6060 = 8) with
the host feeding a new target every cycle, exactly like LinuxCNC does. The
drive's own profile-position mode does not work for this on the A6-EC. So the
host needs a real-time cyclic loop. That loop lives in a small C library (the
"core") built on SOEM. Python never sits in the 1 ms loop: it uploads whole
trajectories (one target per cycle) and reads back lossless captures.

Linux with PREEMPT_RT is the target. Windows builds (SOEM + Npcap) work but are
not real time: use a longer cycle (2-4 ms) and expect more jitter; the UI shows
measured jitter so the user can judge.

## Layers and ownership

```
ringdown/
  core/                 C11 real-time core (CMake). SOEM via FetchContent.
    include/ringdown_rt.h   flat C ABI used by ctypes
    src/                    master, cyclic thread, cia402, playback, safety, capture
    src/sim/                simulated A6-like drives (same object dictionary keys)
    tests/                  C tests, run against sim://
  ringdown/             Python package
    contracts.py        shared dataclasses + Protocols (read this first)
    bus/rt.py           ctypes binding -> MotionBus (RtBus)
    bus/fake.py         pure-Python MotionBus for unit tests (engine layer)
    drives/             drive profiles: registry, generic CiA402, A6-EC
    engine/             tuning engine (ported from probe_basic/python/a6_auto_tune.py,
                        resonance_analysis.py, tune_trial.py), trajectory generator,
                        simultaneous coordinator, journal
    service.py          implements contracts.Service on top of a MotionBus
    linuxcnc_import.py  reads a LinuxCNC INI (+ HAL + ethercat-conf.xml) into MachineSetup
    server/             aiohttp app: REST + one WebSocket, serves web/dist
    cli.py              `ringdown` command (server + opens UI), `ringdown tune ...` headless
  web/                  UI source (TypeScript, Vite). Built output -> ringdown/server/static/
  docs/                 user docs (install, first run, safety, adding a drive)
  tests/                pytest
```

## Units and coordinates

* MotionBus: counts, counts/s, raw 0x6077 torque (0.1 % rated).
* Service and above: axis units (mm or deg), % rated torque.
* No homing. When an axis is **armed**, its current position becomes the
  session origin. Travel limits are `origin - travel_neg ... origin + travel_pos`
  and are pushed to the core as soft limits in counts. Every move is checked in
  Python *and* in the core.

## Safety model (non-negotiable)

These come from real incidents on the Lemontart mill (see ../CLAUDE.md).

1. The core refuses a trajectory whose first sample is more than 1 count from
   the current command, whose per-cycle step exceeds max_step_counts, or any
   sample of which is outside the soft limits. Checked before the first cycle.
2. During playback the core checks every cycle: WKC, drive fault bit, limit
   inputs, soft limits, host following-error trip. Any trip: stop playback with
   a controlled decel ramp (bounded by the axis accel), hold position, latch
   `stop_reason`. New motion is refused until `clear_stop()`.
3. Host heartbeat: if Python stops calling `heartbeat()` for 500 ms while any
   drive is enabled, the core stops and disables.
4. Comms loss: the drives' own watchdog handles it; the core marks the bus not
   OK and latches a stop.
5. Limit inputs: a limit input on side `neg` blocks motion toward negative
   while active, `pos` likewise, `both` blocks all motion except a move that
   leaves the switch at creep speed via explicit `jog`.
6. Gains are never written as startup SDOs. Every write is preceded by a backup
   of the full parameter set to the session folder. The A6-EC stores every SDO
   write in EEPROM, so "undo" = restore a backup.
7. DC: SYNC0 every cycle, shift 300 us, master follows the reference clock
   (the slave's clock is the reference; the host adjusts its loop to it).
   Never drive the slave clocks from the host clock: on the Lemontart mill that
   made the machine vibrate on enable.
8. The tuning engine's own guards stay: torque guard from 0x6072, following
   error abort at 0.8 x 0x6065, relaxed 0x6065 restored in `finally`.

## Simulator

`sim://a6x4` (and `sim://a6xN`) opens N simulated A6-EC drives inside the C
core: the same cyclic thread, state machine, safety checks and capture, with a
plant model (two-mass, velocity PI + position P loop driven by the C00/C01 gain
objects, torque filter, notches, a resonance) instead of SOEM. The simulator is
how the whole stack is tested in CI and how someone without hardware tries the
app. It honours SDO reads/writes of the A6 gain objects so tuning changes the
response.

## HTTP API (server/)

JSON everywhere. Errors: HTTP 4xx/5xx with `{"error": "message"}`.

| Method | Path | Body / result |
|---|---|---|
| GET | /api/interfaces | `[NetInterface]` |
| POST | /api/scan | `{interface}` -> `[SlaveInfo + profile_id + profile_name]` |
| POST | /api/connect | `MachineSetup` (optional; default = saved setup) |
| POST | /api/disconnect | |
| GET | /api/status | state event payload |
| GET/PUT | /api/setup | `MachineSetup` (PUT returns `{setup, warnings}`) |
| POST | /api/import/linuxcnc | `{ini_path}` -> `MachineSetup` |
| POST | /api/axes/{axis}/arm, /disarm | |
| POST | /api/axes/{axis}/jog | `{distance, speed?}` |
| POST | /api/stop, /api/clear_stop | |
| GET | /api/axes/{axis}/params | `{params: {key: value}, schema: [{key, label, unit, min, max, group, writable, help}]}` |
| PUT | /api/axes/{axis}/params | `{values}` -> `{params, backup_id}` |
| GET | /api/axes/{axis}/backups | `[{id, created, label}]` |
| POST | /api/axes/{axis}/backups/{id}/restore | |
| POST | /api/tune | `TuneRequest` -> `{run_id}` |
| POST | /api/tune/cancel | |
| GET | /api/runs, /api/runs/{id} | run summaries / full journal |
| POST | /api/test_move | `{axes}` -> measurement (as in tune.measurement) |
| WS | /ws | server -> client events below; client -> server `{"type": "ping"}` |

## Events (WebSocket, also Service.subscribe)

```jsonc
{"type": "state", "t": 12.3, "connected": true, "sim": true, "interface": "sim://a6x4",
 "bus": {"in_op": true, "cycle_us": 1000, "wkc_ok": true, "jitter_us_max": 18.2,
         "jitter_us_rms": 3.1, "stop_latched": false, "stop_reason": ""},
 "axes": [{"name": "X", "slave": 0, "armed": true, "enabled": true, "fault": false,
           "pos": 1.2345, "origin": 0.0, "cmd": 1.2345, "vel": 0.0, "torque_pct": 3.2,
           "ferr": 0.0004, "di": [false, true, false, false, false],
           "limits": {"neg": false, "pos": false}, "travel": [-10, 10], "busy": false,
           "error": ""}],
 "tune": {"running": false, "run_id": "", "phase": "", "axis": ""}}
// ~20 Hz

{"type": "scope", "t0": 12.3, "dt": 0.001, "axes": {"X": {"ferr": [...], "torque_pct": [...], "vel": [...]}}}
// live strip-chart data, decimated, ~10 Hz batches

{"type": "tune.started", "run_id": "...", "request": {...}, "estimate_s": 340}
{"type": "tune.progress", "run_id": "...", "axis": "X", "phase": "speed", "message": "...", "step": 3, "of": 8}
{"type": "tune.measurement", "run_id": "...", "axis": "X", "label": "speed_3", "verdict": "stable|ringing|hf|fault",
 "gains": {...}, "metrics": {"ferr_rms": ..., "ferr_peak": ..., "torque_peak_pct": ..., "ms": ..., "score": ...},
 "resonance": {"freq_hz": ..., "prominence": ...} | null,
 "trace": {"dt": 0.001, "cmd": [...], "ferr": [...], "torque_pct": [...]}, // decimated to <= 2000 points
 "spectrum": {"freq_hz": [...], "amp": [...]}}
{"type": "tune.finished", "run_id": "...", "status": "improved|margin_limited|no_change|dry_run|failed|cancelled",
 "summary": {"X": {"before": {...gains, metrics}, "after": {...}, "notes": [...]}}}
{"type": "limit", "axis": "X", "side": "neg", "active": true, "t": 12.3}
{"type": "stop", "reason": "limit X neg", "t": 12.3}
{"type": "log", "level": "info|warn|error", "message": "...", "t": 12.3}
```

## Simultaneous tuning

`mode = "simultaneous"` runs one engine per axis in lockstep: each measurement
step, every axis builds its stimulus, the coordinator plays them together in
one `play()` call, and each engine scores its own axis from the shared capture.
Axes that finish early hold position (they still get measured, so a gain
change on X that makes Y ring is visible as Y's rest/ferr metrics getting
worse; the coordinator reports cross-axis coupling when an axis that did not
change degrades by more than its noise bar). Sequential mode tunes axes one
after another with the others enabled and holding.

## LinuxCNC

Ringdown cannot share the network card with a running IgH master (one master
per NIC). On Linux, `connect` refuses when `/dev/EtherCAT0` exists or a
`linuxcnc`/`rtapi_app` process is running, and the UI says how to stop it.
`import_linuxcnc` reads axis/joint names, SCALE, limits, MAX_VELOCITY /
MAX_ACCELERATION, and slave order from ethercat-conf.xml, so a LinuxCNC user
can start from their config. Results can be exported back as an `ethercat`
CLI script and a summary; gains are never written into ethercat-conf.xml.
