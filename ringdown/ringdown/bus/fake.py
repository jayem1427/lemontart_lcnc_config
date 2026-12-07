"""Pure-Python MotionBus with a caricature plant, for fast tests.

This is NOT a physics model (the C core's ``sim://`` is the realistic
simulator). It is a stand-in with the right monotonic behaviours so the
layers above the bus can be tested in milliseconds and the app still runs
when the C library is not built:

* tracking error shrinks as the position / speed loop gains rise
* a resonance tone appears above a speed-gain threshold unless a notch
  covers it; violent oscillation above a critical speed gain
* a lazy integral leaves an offset while moving; an over-tight one hunts
* standstill torque hiss grows with speed gain; optional gravity torque
* optional cross-axis coupling: one drive's high gain makes another ring

It honours the same SDO objects as an A6-EC (gain objects 0x2000/0x2001,
0x6065, 0x6066, 0x6072), and enforces the same pre-flight and run-time
checks as the real-time core: first sample within one count of the command,
per-cycle step limit, soft limits, limit inputs, host following-error trip,
the drive's own 0x6065 fault, a stop latch, and (in real-time mode) the
heartbeat watchdog.

Time: with ``time_scale=0`` (default) a play completes instantly, which is
what unit tests want. With ``time_scale=1`` it takes as long as the real
thing; larger values run faster than real time.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..contracts import (
    AxisSnapshot,
    BusSnapshot,
    Capture,
    LimitInput,
    NetInterface,
    SlaveConfig,
    SlaveInfo,
)
from ..drives import a6ec
from ..drives.base import AXIS_UNIT

SIM_PREFIX = "sim://"
HEARTBEAT_TIMEOUT_S = 0.5


class BusError(RuntimeError):
    """The bus refused a request (same role as the C core's error codes)."""


@dataclass
class FakePlant:
    """Knobs describing the pretend mechanics of one drive."""

    counts_per_unit: float = 13107.2
    resonance_hz: float = 180.0
    resonance_gain_threshold_hz: float = 90.0
    critical_speed_hz: float = 140.0
    noise_units: float = 0.0003
    track_c1: float = 0.02  # ~ v / pos_gain contribution
    track_c2: float = 1.0  # ~ v / (pos_gain * speed_gain) contribution
    offset_per_ms: float = 0.0002  # lag while moving ~ integral_ms
    hunt_below_ms: float = 1.5
    resonance_base_amp: float = 0.004
    instability_amp: float = 0.5
    torque_per_accel: float = 0.01  # % rated per unit/s^2
    torque_friction_pct: float = 3.0
    gravity_torque_pct: float = 0.0  # steady holding torque (vertical axis)
    rest_torque_base_pct: float = 0.5
    rest_torque_per_hz: float = 0.01
    # Torque FF: 0 = no effect. >0: tracking error shrinks to 30 % at this
    # FF % and grows again either side of it (only when the FF source is on).
    torque_ff_ideal_pct: float = 0.0


@dataclass
class FakeCoupling:
    """``src``'s speed gain above ``threshold_hz`` makes ``dst`` ring."""

    src: int
    dst: int
    threshold_hz: float = 60.0
    amp_units: float = 0.004
    freq_hz: float = 95.0


@dataclass
class _Drive:
    cfg: SlaveConfig
    plant: FakePlant
    enabled: bool = False
    fault: bool = False
    cmd: float = 0.0
    pos: int = 0
    vel: float = 0.0
    torque: int = 0
    ferr: int = 0
    di_word: int = 0
    last_error: str = ""
    soft_min: Optional[float] = None
    soft_max: Optional[float] = None
    limit_inputs: List[LimitInput] = field(default_factory=list)
    ferr_trip: float = 0.0
    max_step: float = 0.0


@dataclass
class _Play:
    slaves: List[int]
    capture: Capture
    moving: List[int]
    t_start: float
    duration: float
    aborted: bool = False
    committed: bool = False


class FakePlayHandle:
    def __init__(self, bus: "FakeBus", play: _Play) -> None:
        self._bus = bus
        self._play = play

    def done(self) -> bool:
        return self._bus._play_done(self._play)

    def wait(self, timeout: Optional[float] = None) -> Capture:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.done():
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("play did not finish in time")
            time.sleep(0.002)
        return self._play.capture

    def abort(self, reason: str = "user") -> None:
        self._bus._abort_play(self._play, reason)


class FakeBus:
    """See module docstring. Implements contracts.MotionBus."""

    is_fake = True

    def __init__(
        self,
        n_slaves: int = 4,
        *,
        time_scale: float = 0.0,
        seed: int = 1,
        plants: Optional[Dict[int, FakePlant]] = None,
        couplings: Optional[Sequence[FakeCoupling]] = None,
        enforce_disable_for_gains: bool = False,
        creep_counts_per_s: float = 30000.0,
        stop_ramp_s: float = 0.05,
    ) -> None:
        self.n_slaves = n_slaves
        self.time_scale = float(time_scale)
        self.plants = dict(plants or {})
        self.couplings = list(couplings or [])
        self.enforce_disable_for_gains = enforce_disable_for_gains
        self.creep_counts_per_s = creep_counts_per_s
        self.stop_ramp_s = stop_ramp_s
        # Test hooks ---------------------------------------------------------
        # di_fn(slave, pos_counts array) -> di word array (position-dependent
        # switches). None: the static word set with set_di().
        self.di_fn: Optional[Callable[[int, np.ndarray], np.ndarray]] = None
        self.fail_sdo_writes_from: Optional[int] = None  # 1-based write ordinal
        self.fail_sdo_reads: set = set()  # {(index, sub)}
        self.sdo_write_log: List[Tuple[int, int, int, int]] = []  # slave, idx, sub, raw
        self.play_log: List[Dict[str, object]] = []
        self.heartbeats = 0

        self._lock = threading.RLock()
        self._rng_seed = seed
        self._plays = 0
        self._open = False
        self._ifname = ""
        self._cycle_us = 1000
        self._drives: Dict[int, _Drive] = {}
        self._sdo: Dict[Tuple[int, int, int], bytes] = {}
        self._play: Optional[_Play] = None
        self._stop_latched = False
        self._stop_reason = ""
        self._t0 = time.monotonic()
        self._cycles = 0
        self._last_heartbeat = time.monotonic()
        self._sdo_writes = 0

    # ------------------------------------------------------------ discovery

    def list_interfaces(self) -> List[NetInterface]:
        return [
            NetInterface(
                name=f"{SIM_PREFIX}a6x{self.n_slaves}",
                description=f"Simulated: {self.n_slaves} x A6-EC (Python stand-in)",
                is_sim=True,
            )
        ]

    def _sim_count(self, ifname: str) -> int:
        if not ifname.startswith(SIM_PREFIX):
            raise BusError(
                f"the Python stand-in bus can only open {SIM_PREFIX}... interfaces "
                f"(got {ifname!r}); build the C core for real hardware"
            )
        found = re.search(r"x(\d+)$", ifname)
        return int(found.group(1)) if found else self.n_slaves

    def scan(self, ifname: str) -> List[SlaveInfo]:
        count = self._sim_count(ifname)
        state = "OP" if self._open else "PREOP"
        return [
            SlaveInfo(
                position=i,
                name="A6-EC (simulated)",
                vendor_id=a6ec.VENDOR_ID,
                product_code=a6ec.PRODUCT_CODE,
                revision=1,
                serial=1000 + i,
                has_dc=True,
                state=state,
            )
            for i in range(count)
        ]

    # ------------------------------------------------------------- lifecycle

    def open(self, ifname: str, slaves: Sequence[SlaveConfig], cycle_us: int = 1000) -> None:
        with self._lock:
            if self._open:
                raise BusError("bus already open")
            count = self._sim_count(ifname)
            self._drives = {}
            self._sdo = {}
            for cfg in slaves:
                if not 0 <= cfg.position < count:
                    raise BusError(f"no slave at position {cfg.position}")
                plant = self.plants.get(cfg.position) or FakePlant()
                self.plants[cfg.position] = plant
                drive = _Drive(cfg=cfg, plant=plant)
                drive.soft_min, drive.soft_max = cfg.soft_min_counts, cfg.soft_max_counts
                drive.limit_inputs = list(cfg.limit_inputs)
                drive.ferr_trip = cfg.ferr_trip_counts
                drive.max_step = cfg.max_step_counts
                self._drives[cfg.position] = drive
                self._load_defaults(cfg.position, plant)
                for index, sub, _unused, data in cfg.startup_sdos:
                    self._sdo[(cfg.position, index, sub)] = bytes(data)
            self._ifname = ifname
            self._cycle_us = int(cycle_us)
            self._open = True
            self._stop_latched = False
            self._stop_reason = ""
            self._t0 = time.monotonic()
            self._last_heartbeat = time.monotonic()

    def _load_defaults(self, slave: int, plant: FakePlant) -> None:
        overrides = {"torque_filter_hz": 600.0, "following_error": 0.5}
        for defn in a6ec.PROFILE.params:
            value = overrides.get(defn.key, defn.default)
            if value is None:
                continue
            if defn.scale == AXIS_UNIT:
                raw = int(round(value * plant.counts_per_unit))
            else:
                raw = int(round(value / float(defn.scale)))
            self._sdo[(slave, defn.index, defn.sub)] = defn.sdo.encode(raw)

    def close(self) -> None:
        with self._lock:
            for drive in self._drives.values():
                drive.enabled = False
            self._play = None
            self._open = False

    # ------------------------------------------------------------------- SDO

    def sdo_read(self, slave: int, index: int, sub: int, size: int) -> bytes:
        with self._lock:
            self._require_open()
            if (index, sub) in self.fail_sdo_reads:
                raise BusError(f"SDO upload 0x{index:04X}:{sub:02X} failed (injected)")
            data = self._sdo.get((slave, index, sub))
            if data is None:
                raise BusError(
                    f"SDO abort 0x06020000: object 0x{index:04X}:{sub:02X} does not exist"
                )
            return bytes(data[:size]).ljust(size, b"\0")

    def sdo_write(self, slave: int, index: int, sub: int, data: bytes) -> None:
        with self._lock:
            drive = self._drive(slave)
            self._sdo_writes += 1
            if (
                self.fail_sdo_writes_from is not None
                and self._sdo_writes >= self.fail_sdo_writes_from
            ):
                raise BusError(f"SDO download failed (injected, write #{self._sdo_writes})")
            if (
                self.enforce_disable_for_gains
                and drive.enabled
                and index in (0x2000, 0x2001)
            ):
                raise BusError("SDO abort 0x08000022: not writable while the drive is enabled")
            if (slave, index, sub) not in self._sdo:
                raise BusError(
                    f"SDO abort 0x06020000: object 0x{index:04X}:{sub:02X} does not exist"
                )
            self._sdo[(slave, index, sub)] = bytes(data)
            self.sdo_write_log.append((slave, index, sub, int.from_bytes(data, "little")))

    def raw(self, slave: int, index: int, sub: int) -> int:
        """Test helper: current raw value of an object."""
        return int.from_bytes(self._sdo[(slave, index, sub)], "little")

    def set_raw(self, slave: int, index: int, sub: int, raw: int, size: int = 2) -> None:
        """Test helper: preset an object without going through sdo_write."""
        self._sdo[(slave, index, sub)] = int(raw).to_bytes(size, "little")

    def gains(self, slave: int) -> Dict[str, float]:
        """Plant-relevant gains in display units, from the object dictionary."""

        def obj(sub: int, scale: float = 1.0, index: int = 0x2001) -> float:
            return self.raw(slave, index, sub) * scale

        notches = []
        for n in range(5):
            base = 0x41 + 3 * n
            notches.append((obj(base), obj(base + 1, 0.1), obj(base + 2, 0.1)))
        return {
            "pos": max(obj(0x01, 0.1), 0.1),
            "speed": max(obj(0x02, 0.1), 0.1),
            "integral": max(obj(0x03, 0.01), 0.15),
            "ff_source": obj(0x17),
            "ff_pct": obj(0x18, 0.1),
            "notches": notches,  # type: ignore[dict-item]
        }

    # ------------------------------------------------------------- snapshots

    def snapshot(self) -> BusSnapshot:
        with self._lock:
            self._tick()
            axes = [self._axis_snapshot(p) for p in sorted(self._drives)]
            return BusSnapshot(
                open=self._open,
                in_op=self._open,
                sim=True,
                cycle_us=self._cycle_us,
                cycle_count=self._cycles
                + int((time.monotonic() - self._t0) * 1e6 / max(self._cycle_us, 1)),
                wkc_ok=self._open,
                jitter_us_max=0.0,
                jitter_us_rms=0.0,
                stop_latched=self._stop_latched,
                stop_reason=self._stop_reason,
                axes=axes,
            )

    def _axis_snapshot(self, slave: int) -> AxisSnapshot:
        drive = self._drives[slave]
        cmd, pos, vel, torque, ferr = drive.cmd, drive.pos, drive.vel, drive.torque, drive.ferr
        busy = False
        play = self._play
        if play is not None and not play.committed and slave in play.capture.cmd:
            cap = play.capture
            i = self._play_index(play)
            cmd = float(cap.cmd[slave][i])
            pos = int(cap.pos[slave][i])
            vel = float(cap.vel[slave][i])
            torque = int(cap.torque[slave][i])
            ferr = int(cap.ferr[slave][i])
            busy = slave in play.moving
        di = self._di_word(slave, pos)
        status = 0x0008 if drive.fault else (0x0237 if drive.enabled else 0x0231)
        return AxisSnapshot(
            position=slave,
            enabled=drive.enabled,
            fault=drive.fault,
            statusword=status,
            cmd_counts=cmd,
            pos_counts=pos,
            vel_counts_s=vel,
            torque_raw=torque,
            ferr_counts=ferr,
            di_word=di,
            limit_active=self._limit_active(drive, di),
            busy=busy,
            last_error=drive.last_error,
        )

    def _di_word(self, slave: int, pos: int) -> int:
        if self.di_fn is not None:
            return int(np.asarray(self.di_fn(slave, np.array([pos])))[0])
        return self._drives[slave].di_word

    @staticmethod
    def _limit_active(drive: _Drive, di_word: int) -> Dict[str, bool]:
        out = {"neg": False, "pos": False}
        for inp in drive.limit_inputs:
            active = bool((di_word >> inp.bit) & 1) == bool(inp.active_high)
            if active:
                if inp.side in ("neg", "both"):
                    out["neg"] = True
                if inp.side in ("pos", "both"):
                    out["pos"] = True
        return out

    def set_di(self, slave: int, word: int) -> None:
        """Test helper: set the static digital-input word of a drive."""
        with self._lock:
            self._drive(slave).di_word = int(word)

    # ------------------------------------------------------------ drive state

    def enable(self, slave: int) -> None:
        with self._lock:
            drive = self._drive(slave)
            if drive.fault:
                raise BusError(f"slave {slave} is in fault: reset it first")
            self._last_heartbeat = time.monotonic()
            drive.cmd = float(drive.pos)  # command starts at the actual position
            drive.ferr = 0
            drive.enabled = True
            drive.torque = int(round(drive.plant.gravity_torque_pct * 10))

    def disable(self, slave: int) -> None:
        with self._lock:
            drive = self._drive(slave)
            drive.enabled = False
            drive.torque = 0

    def fault_reset(self, slave: int) -> None:
        with self._lock:
            drive = self._drive(slave)
            drive.fault = False
            drive.last_error = ""

    def stop_all(self, reason: str = "user") -> None:
        with self._lock:
            if self._play is not None and not self._play.committed:
                self._abort_play(self._play, reason)
            self._latch(reason)

    def clear_stop(self) -> None:
        with self._lock:
            self._stop_latched = False
            self._stop_reason = ""

    def set_soft_limits(
        self, slave: int, min_counts: Optional[float], max_counts: Optional[float]
    ) -> None:
        with self._lock:
            drive = self._drive(slave)
            drive.soft_min, drive.soft_max = min_counts, max_counts

    def set_limit_inputs(self, slave: int, inputs: Sequence[LimitInput]) -> None:
        with self._lock:
            self._drive(slave).limit_inputs = list(inputs)

    def set_ferr_trip(self, slave: int, counts: float) -> None:
        with self._lock:
            self._drive(slave).ferr_trip = float(counts)

    def heartbeat(self) -> None:
        self.heartbeats += 1
        self._last_heartbeat = time.monotonic()

    # ----------------------------------------------------------------- motion

    def play(
        self,
        trajectories: Dict[int, np.ndarray],
        pre_s: float = 0.1,
        post_s: float = 0.3,
        capture_slaves: Optional[Sequence[int]] = None,
    ) -> FakePlayHandle:
        with self._lock:
            self._require_open()
            self._tick()
            if self._stop_latched:
                raise BusError(f"stop latched ({self._stop_reason}): clear it first")
            if self._play is not None and not self._play.committed:
                raise BusError("a trajectory is already playing")
            if not trajectories:
                raise BusError("no trajectories given")
            dt = self._cycle_us * 1e-6
            trajs: Dict[int, np.ndarray] = {}
            for slave, traj in trajectories.items():
                drive = self._drive(slave)
                arr = np.asarray(traj, dtype=float)
                self._preflight_trajectory(slave, drive, arr, dt)
                trajs[slave] = arr
            cap_slaves = sorted(
                set(capture_slaves if capture_slaves is not None else self._drives)
                | set(trajs)
            )
            n_pre = int(round(pre_s / dt))
            n_post = int(round(post_s / dt))
            length = max(a.size for a in trajs.values())
            cmds: Dict[int, np.ndarray] = {}
            for slave in cap_slaves:
                drive = self._drive(slave)
                if slave in trajs:
                    arr = trajs[slave]
                    body = np.concatenate([arr, np.full(length - arr.size, arr[-1])])
                    cmds[slave] = np.concatenate(
                        [np.full(n_pre, arr[0]), body, np.full(n_post, arr[-1])]
                    )
                else:
                    cmds[slave] = np.full(n_pre + length + n_post, drive.cmd)
            self._plays += 1
            seed = self._rng_seed * 100003 + self._plays
            capture = self._simulate(cmds, sorted(trajs), dt, seed)
            trip = self._first_trip(capture, sorted(trajs), dt)
            reason = ""
            if trip is not None:
                k, reason, fault_slave = trip
                cmds = self._stopped(cmds, k, dt)
                capture = self._simulate(cmds, sorted(trajs), dt, seed)
                capture.aborted = True
                capture.abort_reason = reason
                self._latch(reason)
                if fault_slave is not None:
                    drive = self._drives[fault_slave]
                    drive.fault = True
                    drive.enabled = False
                    drive.last_error = reason
            play = _Play(
                slaves=cap_slaves,
                capture=capture,
                moving=sorted(trajs),
                t_start=time.monotonic(),
                duration=float(capture.t[-1]) if capture.t.size else 0.0,
            )
            self._play = play
            self.play_log.append(
                {
                    "slaves": sorted(trajs),
                    "lengths": {s: int(a.size) for s, a in trajs.items()},
                    "start_cycle": self._cycles,
                    "aborted": capture.aborted,
                    "reason": reason,
                }
            )
            if self.time_scale <= 0.0:
                self._commit(play)
            return FakePlayHandle(self, play)

    def capture(self, seconds: float, slaves: Optional[Sequence[int]] = None) -> Capture:
        with self._lock:
            self._require_open()
            if self._play is not None and not self._play.committed:
                raise BusError("cannot start a rest capture while a trajectory is playing")
            dt = self._cycle_us * 1e-6
            n = max(2, int(round(seconds / dt)))
            cap_slaves = sorted(slaves if slaves is not None else self._drives)
            cmds = {s: np.full(n, self._drive(s).cmd) for s in cap_slaves}
            self._plays += 1
            capture = self._simulate(cmds, [], dt, self._rng_seed * 100003 + self._plays)
            self._cycles += n
        if self.time_scale > 0.0:
            time.sleep(seconds / self.time_scale)
        return capture

    # --------------------------------------------------------------- internals

    def _require_open(self) -> None:
        if not self._open:
            raise BusError("bus is not open")

    def _drive(self, slave: int) -> _Drive:
        self._require_open()
        drive = self._drives.get(slave)
        if drive is None:
            raise BusError(f"slave {slave} is not configured")
        return drive

    def _latch(self, reason: str) -> None:
        if not self._stop_latched:
            self._stop_latched = True
            self._stop_reason = reason

    def _tick(self) -> None:
        """Advance lazily-evaluated state: finished plays, heartbeat watchdog."""
        play = self._play
        if play is not None and not play.committed and self._play_done(play):
            pass  # _play_done commits
        if self.time_scale > 0.0 and any(d.enabled for d in self._drives.values()):
            if time.monotonic() - self._last_heartbeat > HEARTBEAT_TIMEOUT_S:
                if play is not None and not play.committed:
                    self._abort_play(play, "host heartbeat lost")
                self._latch("host heartbeat lost")
                for drive in self._drives.values():
                    drive.enabled = False

    def _play_index(self, play: _Play) -> int:
        n = play.capture.t.size
        if self.time_scale <= 0.0 or n == 0:
            return max(n - 1, 0)
        elapsed = (time.monotonic() - play.t_start) * self.time_scale
        return min(n - 1, int(elapsed / (self._cycle_us * 1e-6)))

    def _play_done(self, play: _Play) -> bool:
        with self._lock:
            if play.committed:
                return True
            if self._play_index(play) >= play.capture.t.size - 1:
                self._commit(play)
                return True
            return False

    def _commit(self, play: _Play) -> None:
        cap = play.capture
        for slave in play.slaves:
            drive = self._drives[slave]
            drive.cmd = float(cap.cmd[slave][-1])
            drive.pos = int(cap.pos[slave][-1])
            drive.vel = 0.0
            drive.torque = int(cap.torque[slave][-1])
            drive.ferr = int(cap.ferr[slave][-1])
        self._cycles += int(cap.t.size)
        play.committed = True

    def _abort_play(self, play: _Play, reason: str) -> None:
        with self._lock:
            if play.committed:
                return
            k = self._play_index(play)
            dt = self._cycle_us * 1e-6
            cmds = self._stopped({s: play.capture.cmd[s] for s in play.slaves}, k, dt)
            seed = self._rng_seed * 100003 + self._plays
            capture = self._simulate(cmds, play.moving, dt, seed)
            capture.aborted = True
            capture.abort_reason = reason
            play.capture = capture
            play.aborted = True
            self._commit(play)

    def _preflight_trajectory(
        self, slave: int, drive: _Drive, arr: np.ndarray, dt: float
    ) -> None:
        if arr.ndim != 1 or arr.size < 1 or not np.all(np.isfinite(arr)):
            raise BusError(f"slave {slave}: trajectory must be a finite 1-D array")
        if not drive.enabled or drive.fault:
            raise BusError(f"slave {slave}: drive is not enabled")
        if abs(arr[0] - drive.cmd) > 1.0:
            raise BusError(
                f"slave {slave}: first sample {arr[0]:.1f} is more than 1 count "
                f"from the current command {drive.cmd:.1f}"
            )
        steps = np.abs(np.diff(arr)) if arr.size > 1 else np.zeros(1)
        if drive.max_step > 0 and float(np.max(steps)) > drive.max_step + 1e-6:
            raise BusError(
                f"slave {slave}: step of {float(np.max(steps)):.1f} counts/cycle exceeds "
                f"the limit {drive.max_step:.1f}"
            )
        if drive.soft_min is not None and float(np.min(arr)) < drive.soft_min - 0.5:
            raise BusError(f"slave {slave}: trajectory goes below the soft limit")
        if drive.soft_max is not None and float(np.max(arr)) > drive.soft_max + 0.5:
            raise BusError(f"slave {slave}: trajectory goes above the soft limit")

    def _stopped(self, cmds: Dict[int, np.ndarray], k: int, dt: float) -> Dict[int, np.ndarray]:
        """Commands cut at sample k: velocity ramps to zero, then hold."""
        n_ramp = max(2, int(round(self.stop_ramp_s / dt)))
        out: Dict[int, np.ndarray] = {}
        for slave, cmd in cmds.items():
            k = min(k, cmd.size - 1)
            v0 = cmd[k] - cmd[k - 1] if k > 0 else 0.0
            ramp = v0 * np.cumsum(np.linspace(1.0, 0.0, n_ramp, endpoint=False))
            tail = np.concatenate([cmd[k] + ramp, np.full(n_ramp, cmd[k] + ramp[-1])])
            out[slave] = np.concatenate([cmd[: k + 1], tail])
        return out

    def _simulate(
        self, cmds: Dict[int, np.ndarray], moving: List[int], dt: float, seed: int
    ) -> Capture:
        n = next(iter(cmds.values())).size if cmds else 0
        t = np.arange(n) * dt
        cap = Capture(t=t, cmd={}, pos={}, vel={}, torque={}, ferr={}, di={})
        for slave, cmd in cmds.items():
            drive = self._drives[slave]
            rng = np.random.default_rng(seed * 31 + slave)
            ferr_u, torque_pct = self._respond(slave, drive, cmd, t, dt, rng, moving)
            cpu = drive.plant.counts_per_unit
            if not drive.enabled:
                pos = np.full(n, drive.pos, dtype=np.int64)
                torque_pct = np.zeros(n)
            else:
                pos = np.rint(cmd - ferr_u * cpu).astype(np.int64)
            limit = self.raw(slave, 0x6072, 0) / 10.0
            torque_pct = np.clip(torque_pct, -limit, limit)
            cap.cmd[slave] = cmd.astype(float)
            cap.pos[slave] = pos
            cap.vel[slave] = np.gradient(pos.astype(float), dt) if n > 1 else np.zeros(n)
            cap.torque[slave] = np.rint(torque_pct * 10.0).astype(np.int64)
            cap.ferr[slave] = (cmd - pos).astype(float)
            cap.di[slave] = (
                np.asarray(self.di_fn(slave, pos), dtype=np.int64)
                if self.di_fn is not None
                else np.full(n, drive.di_word, dtype=np.int64)
            )
        return cap

    def _respond(
        self,
        slave: int,
        drive: _Drive,
        cmd: np.ndarray,
        t: np.ndarray,
        dt: float,
        rng: np.random.Generator,
        moving: List[int],
    ) -> Tuple[np.ndarray, np.ndarray]:
        """(following error in units, torque in % rated) for one command array."""
        plant = drive.plant
        g = self.gains(slave)
        pos_gain, speed, integral = g["pos"], g["speed"], g["integral"]
        n = cmd.size
        u = cmd / plant.counts_per_unit
        v = np.gradient(u, dt) if n > 1 else np.zeros(n)
        a = np.gradient(v, dt) if n > 1 else np.zeros(n)
        kernel = np.hanning(max(3, int(0.012 / dt) | 1))
        kernel /= kernel.sum()
        v_lag = np.convolve(v, kernel, mode="same") if n >= kernel.size else v

        track = (plant.track_c1 / pos_gain + plant.track_c2 / (pos_gain * speed)) * v_lag
        if plant.torque_ff_ideal_pct > 0 and g["ff_source"]:
            ideal = plant.torque_ff_ideal_pct
            miss = min(1.0, abs(g["ff_pct"] - ideal) / ideal)
            track = track * (0.3 + 0.7 * miss)
        v_ref = max(float(np.max(np.abs(v_lag))), 1e-9)
        signal = track + plant.offset_per_ms * integral * np.tanh(3.0 * v_lag / v_ref)

        if speed > plant.resonance_gain_threshold_hz and not self._notched(plant, g):
            excess = (speed - plant.resonance_gain_threshold_hz) / plant.resonance_gain_threshold_hz
            amp = plant.resonance_base_amp * (1.0 + 4.0 * excess)
            signal = signal + amp * np.sin(2.0 * np.pi * plant.resonance_hz * t)
        unstable = speed > plant.critical_speed_hz
        if unstable:
            grow = np.linspace(0.2, 1.0, n)
            signal = signal + (
                plant.instability_amp
                * (speed / plant.critical_speed_hz)
                * grow
                * np.sin(2.0 * np.pi * plant.resonance_hz * 1.3 * t)
            )
        if integral < plant.hunt_below_ms:
            signal = signal + 0.003 * np.sin(2.0 * np.pi * 12.0 * t)
        for link in self.couplings:
            if link.dst != slave or link.src not in self._drives:
                continue
            if not self._drives[link.src].enabled:
                continue
            src_speed = self.gains(link.src)["speed"]
            if src_speed > link.threshold_hz:
                excess = (src_speed - link.threshold_hz) / link.threshold_hz
                signal = signal + link.amp_units * (1.0 + 4.0 * excess) * np.sin(
                    2.0 * np.pi * link.freq_hz * t
                )
        signal = signal + rng.normal(0.0, plant.noise_units, n)

        hiss = plant.rest_torque_base_pct + plant.rest_torque_per_hz * speed
        torque = (
            plant.gravity_torque_pct
            + plant.torque_per_accel * a
            + plant.torque_friction_pct * np.tanh(3.0 * v_lag / v_ref) * (v_ref > 1e-6)
            + rng.normal(0.0, hiss, n)
        )
        if unstable:
            torque = torque + 300.0 * np.sign(signal)
        return signal, torque

    @staticmethod
    def _notched(plant: FakePlant, g: Dict[str, float]) -> bool:
        for freq, _width, depth in g["notches"]:  # type: ignore[union-attr]
            if freq >= 7999.0 or depth >= 100.0:
                continue
            if abs(freq - plant.resonance_hz) <= 0.15 * plant.resonance_hz:
                return True
        return False

    def _first_trip(
        self, cap: Capture, moving: List[int], dt: float
    ) -> Optional[Tuple[int, str, Optional[int]]]:
        """Earliest run-time trip: (sample, reason, faulted slave or None)."""
        best: Optional[Tuple[int, str, Optional[int]]] = None

        def consider(k: int, reason: str, fault: Optional[int] = None) -> None:
            nonlocal best
            if best is None or k < best[0]:
                best = (int(k), reason, fault)

        for slave in cap.cmd:
            drive = self._drives[slave]
            if not drive.enabled:
                continue
            ferr = np.abs(cap.ferr[slave])
            if drive.ferr_trip > 0:
                over = np.nonzero(ferr >= drive.ferr_trip)[0]
                if over.size:
                    consider(
                        over[0],
                        f"following error slave {slave}: {ferr[over[0]]:.0f} counts "
                        f">= trip {drive.ferr_trip:.0f}",
                    )
            window = self.raw(slave, 0x6065, 0)
            hold_n = max(1, int(round(self.raw(slave, 0x6066, 0) * 1e-3 / dt)))
            if window > 0:
                above = (ferr > window).astype(int)
                if above.sum() >= hold_n:
                    run = np.convolve(above, np.ones(hold_n, dtype=int), mode="valid")
                    hit = np.nonzero(run >= hold_n)[0]
                    if hit.size:
                        consider(
                            hit[0] + hold_n - 1,
                            f"drive fault slave {slave}: following error (0x6065)",
                            slave,
                        )
            if slave in moving and drive.limit_inputs:
                step = np.diff(cap.cmd[slave], prepend=cap.cmd[slave][0])
                creep = self.creep_counts_per_s * dt
                words = cap.di[slave]
                for inp in drive.limit_inputs:
                    active = ((words >> inp.bit) & 1).astype(bool) == bool(inp.active_high)
                    if inp.side == "neg":
                        bad = active & (step < 0)
                    elif inp.side == "pos":
                        bad = active & (step > 0)
                    else:
                        bad = active & (np.abs(step) > creep)
                    hit = np.nonzero(bad)[0]
                    if hit.size:
                        consider(hit[0], f"limit input slave {slave} {inp.side}")
        return best
