"""RingdownService: the application layer between the HTTP server and a bus.

Implements ``contracts.Service``. Everything here speaks axis units (mm or
deg) and % rated torque; counts stay below (bus, engine.io).

Threads (all daemon, started on first use):

* heartbeat   10 Hz ``bus.heartbeat()`` while connected. If this process
              hangs, the core stops and disables the drives after 500 ms.
* state       ~20 Hz "state" events, plus "limit" and "stop" edge events
* scope       100 Hz sampling, ~10 Hz "scope" batches; also watches limit
              inputs that are wired to another drive (see ``foreign_slave``)
* tune worker one per tuning run

Safety-relevant behaviour, in one place:

* connect refuses a real network card while LinuxCNC / the IgH master is up
* nothing moves unless the axis is armed; arming records the session origin
  and pushes soft limits, limit inputs and the following-error trip to the bus
* every move is checked against the travel window here and again in the core
* every parameter write is preceded by a backup of the full parameter set
* a 0x6065 window left wide by a crashed run is restored at the next connect
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .contracts import (
    AxisSetup,
    AxisSnapshot,
    BusSnapshot,
    Event,
    LimitInput,
    MachineSetup,
    MotionBus,
    SlaveConfig,
    TuneRequest,
)
from .drives import DriveProfile, match_slave
from .engine.config import PROFILES, config_for_axis, estimate_campaign_seconds
from .engine.io import StandaloneTuneIO, wait_play
from .engine.journal import jsonable
from .engine.simultaneous import Member, SimultaneousCoordinator
from .engine.trajectory import scurve_move
from .engine.tuner import Measurement, OneClickResult, OneClickTuner

SIM_PREFIX = "sim://"
BusFactory = Callable[[], MotionBus]

LINUXCNC_PROCESS_NAMES = ("linuxcnc", "linuxcncsvr", "rtapi_app", "milltask")
IGH_DEVICE = "/dev/EtherCAT0"
LIMIT_ESCAPE_DISTANCE = 5.0  # axis units a creep jog may travel with the switch still active


class ServiceError(RuntimeError):
    """A request the service refuses; the message is meant for the user."""


class NotFound(ServiceError, KeyError):
    """Unknown axis, run or backup (the HTTP layer answers 404)."""

    def __str__(self) -> str:  # KeyError would add quotes
        return str(self.args[0]) if self.args else ""


class BadRequest(ServiceError, ValueError):
    """The request itself is wrong (the HTTP layer answers 400)."""


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


@dataclass
class Paths:
    config_dir: str
    data_dir: str

    @property
    def setup_file(self) -> str:
        return os.path.join(self.config_dir, "setup.json")

    @property
    def runs_dir(self) -> str:
        return os.path.join(self.data_dir, "runs")

    @property
    def backups_dir(self) -> str:
        return os.path.join(self.data_dir, "backups")

    @property
    def state_dir(self) -> str:
        return os.path.join(self.data_dir, "state")


def default_paths(home: Optional[str] = None, sim: bool = False) -> Paths:
    """Where Ringdown keeps its files.

    ``RINGDOWN_HOME`` (or ``home``) puts everything under one folder (tests,
    portable installs). Otherwise Linux uses ``~/.config/ringdown`` and
    ``~/.local/share/ringdown`` (XDG variables respected), Windows
    ``%APPDATA%\\ringdown``.
    """
    root = home or os.environ.get("RINGDOWN_HOME")
    if root:
        paths = Paths(os.path.join(root, "config"), os.path.join(root, "data"))
    elif sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        root = os.path.join(base, "ringdown")
        paths = Paths(root, root)
    else:
        user = os.path.expanduser("~")
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(user, ".config")
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(user, ".local", "share")
        paths = Paths(os.path.join(config, "ringdown"), os.path.join(data, "ringdown"))
    if sim:
        # Simulator sessions keep their own setup, runs and backups so trying
        # the app never overwrites a real machine's files.
        paths = Paths(os.path.join(paths.config_dir, "sim"), os.path.join(paths.data_dir, "sim"))
    return paths


def default_sim_setup(interface: str = "sim://a6x4") -> MachineSetup:
    """Four simulated axes, laid out like the Lemontart mill."""
    return MachineSetup(
        name="Simulated machine",
        interface=interface,
        cycle_us=1000,
        axes=[
            AxisSetup("X", 0),
            AxisSetup("Y", 1),
            AxisSetup("Z", 2, vertical=True),
            AxisSetup("A", 3, unit="deg", counts_per_unit=364.088888889,
                      travel_neg=45.0, travel_pos=45.0, max_vel=360.0, max_accel=1200.0,
                      max_jerk=30000.0, ferr_trip=5.0),
        ],
        source="manual",
    )


# ---------------------------------------------------------------------------
# Setup (de)serialisation and validation
# ---------------------------------------------------------------------------


def setup_to_dict(setup: MachineSetup) -> Dict[str, Any]:
    return asdict(setup)


def _pick(cls: Any, data: Dict[str, Any]) -> Dict[str, Any]:
    names = {f.name for f in dataclasses.fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def setup_from_dict(data: Dict[str, Any]) -> MachineSetup:
    """Tolerant loader: unknown keys are dropped, missing ones get defaults."""
    axes = []
    for raw in data.get("axes") or []:
        fields_ = _pick(AxisSetup, raw)
        fields_["limit_inputs"] = [
            LimitInput(**_pick(LimitInput, li)) for li in raw.get("limit_inputs") or []
        ]
        fields_["stimulus"] = dict(raw.get("stimulus") or {})
        axes.append(AxisSetup(**fields_))
    top = _pick(MachineSetup, data)
    top["axes"] = axes
    return MachineSetup(**top)


def tune_request_from(req: Any) -> TuneRequest:
    if isinstance(req, TuneRequest):
        return req
    return TuneRequest(**_pick(TuneRequest, dict(req)))


def foreign_slave(inp: LimitInput) -> Optional[int]:
    """Slave whose DI word carries this input, when it is not the axis' own.

    ``contracts.LimitInput`` only has a bit number, which the core reads from
    the axis' own drive. Machines wire limit switches to whatever drive has a
    free input (the Lemontart mill's Y limit is on the X drive), so a label
    containing ``@slaveN`` marks an input that lives on drive N. Those are
    watched here at 100 Hz instead of every cycle in the core.
    """
    if getattr(inp, "source_slave", None) is not None:
        return int(inp.source_slave)
    found = re.search(r"@slave\s*(\d+)", inp.label or "")
    return int(found.group(1)) if found else None


def core_limit_inputs(axis_slave: int, inputs: Sequence[LimitInput], core_reads_other_drives: bool) -> List[LimitInput]:
    """Limit inputs to hand to the bus for one axis.

    The C core (RtBus) checks inputs on any drive every cycle via
    ``source_slave``; other buses only see the axis' own drive, so inputs on
    another drive stay with the Python watcher.
    """
    out: List[LimitInput] = []
    for li in inputs:
        other = foreign_slave(li)
        if other in (None, axis_slave):
            out.append(li)
        elif core_reads_other_drives:
            out.append(dataclasses.replace(li, source_slave=other))
    return out


def validate_setup(setup: MachineSetup) -> List[str]:
    """Raise ServiceError for unusable setups; return warnings otherwise."""
    warnings: List[str] = []
    names = [a.name for a in setup.axes]
    if any(not n or not str(n).strip() for n in names):
        raise BadRequest("every axis needs a name")
    if len(set(names)) != len(names):
        raise BadRequest("axis names must be unique")
    slaves = [a.slave for a in setup.axes]
    if len(set(slaves)) != len(slaves):
        raise BadRequest("two axes use the same drive (slave position)")
    if not 250 <= int(setup.cycle_us) <= 20000:
        raise BadRequest("cycle time must be between 250 and 20000 us")
    for a in setup.axes:
        where = f"axis {a.name}: "
        if a.slave < 0:
            raise BadRequest(where + "slave position must be >= 0")
        if a.unit not in ("mm", "deg"):
            raise BadRequest(where + "unit must be mm or deg")
        if not (a.counts_per_unit > 0 and math.isfinite(a.counts_per_unit)):
            raise BadRequest(where + "counts per unit must be positive")
        if a.direction not in (1, -1):
            raise BadRequest(where + "direction must be +1 or -1")
        if a.travel_neg < 0 or a.travel_pos < 0:
            raise BadRequest(where + "travel must be >= 0 on both sides")
        if a.max_vel <= 0 or a.max_accel <= 0 or a.max_jerk <= 0:
            raise BadRequest(where + "max velocity, acceleration and jerk must be positive")
        if a.ferr_trip <= 0:
            raise BadRequest(where + "following error trip must be positive")
        for inp in a.limit_inputs:
            if not 0 <= inp.bit < 32:
                raise BadRequest(where + f"limit input bit {inp.bit} out of range")
            if inp.side not in ("neg", "pos", "both"):
                raise BadRequest(where + "limit input side must be neg, pos or both")
            other = foreign_slave(inp)
            if other is not None and other not in slaves:
                warnings.append(
                    where + f"limit input '{inp.label}' is on slave {other}, which is not "
                    "an axis in this setup: it cannot be read and will be ignored"
                )
        if a.travel_neg + a.travel_pos == 0:
            warnings.append(where + "travel is 0: the axis cannot be jogged or tuned")
        if not a.limit_inputs:
            warnings.append(
                where + "no limit inputs: only the travel window protects the end stops"
            )
        if a.vertical:
            warnings.append(
                where + "vertical: parameter writes disable the drive for a moment; "
                "make sure the brake holds (or enable live writes)"
            )
    if not setup.axes:
        warnings.append("no axes configured")
    if not setup.interface:
        warnings.append("no network interface selected")
    return warnings


# ---------------------------------------------------------------------------
# LinuxCNC coexistence
# ---------------------------------------------------------------------------


def linuxcnc_conflicts(dev_path: str = IGH_DEVICE, proc_root: str = "/proc") -> List[str]:
    """What is running that owns the EtherCAT bus (empty list = clear)."""
    found: List[str] = []
    if os.path.exists(dev_path):
        found.append(f"the IgH EtherCAT master is running ({dev_path} exists)")
    try:
        entries = os.listdir(proc_root)
    except OSError:
        entries = []
    seen = set()
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, entry, "comm"), "r", encoding="utf-8") as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name in LINUXCNC_PROCESS_NAMES and name not in seen:
            seen.add(name)
            found.append(f"process '{name}' is running (pid {entry})")
    return found


def coexistence_error(conflicts: Sequence[str]) -> str:
    return (
        "Ringdown cannot share the network card with LinuxCNC's EtherCAT master "
        "(one master per card). Found: "
        + "; ".join(conflicts)
        + ". Close LinuxCNC, then stop the master in a terminal: "
        "`sudo systemctl stop ethercat`. Start it again with "
        "`sudo systemctl start ethercat` before you launch LinuxCNC. "
        "(If the card is then missing from the interface list, an IgH native "
        "driver (ec_...) still owns it: stopping the service unloads it.)"
    )


# ---------------------------------------------------------------------------
# Bus access
# ---------------------------------------------------------------------------


class _LockedBus:
    """Serialise SDO traffic: the tune worker and the UI share one mailbox."""

    def __init__(self, bus: MotionBus) -> None:
        self._bus = bus
        self._sdo_lock = threading.RLock()

    def sdo_read(self, slave: int, index: int, sub: int, size: int) -> bytes:
        with self._sdo_lock:
            return self._bus.sdo_read(slave, index, sub, size)

    def sdo_write(self, slave: int, index: int, sub: int, data: bytes) -> None:
        with self._sdo_lock:
            self._bus.sdo_write(slave, index, sub, data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bus, name)


def default_bus_factory() -> MotionBus:
    """The real-time core. Raises when the C library is not built."""
    from .bus.rt import RtBus  # noqa: PLC0415 - optional at import time

    return RtBus()


@dataclass
class _AxisRuntime:
    profile: DriveProfile
    armed: bool = False
    origin_counts: Optional[float] = None
    zero_counts: float = 0.0  # display zero while not armed
    error: str = ""
    limits: Dict[str, bool] = field(default_factory=lambda: {"neg": False, "pos": False})
    job: Any = None  # PlayHandle of a jog in flight
    writing: bool = False  # a parameter write is cycling the enable


@dataclass
class _TuneState:
    run_id: str = ""
    running: bool = False
    phase: str = ""
    axis: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None
    events: List[Dict[str, Any]] = field(default_factory=list)  # tune.* events of this run


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class RingdownService:
    def __init__(
        self,
        bus_factory: Optional[BusFactory] = None,
        home: Optional[str] = None,
        force_sim: bool = False,
        fake_time_scale: float = 1.0,
        engine_overrides: Optional[Dict[str, Any]] = None,
        disable_settle_s: float = 0.15,
    ) -> None:
        self.paths = default_paths(home, sim=force_sim)
        self._bus_factory = bus_factory
        self._force_sim = force_sim
        self._fake_time_scale = fake_time_scale
        self._engine_overrides = dict(engine_overrides or {})
        self._disable_settle_s = disable_settle_s

        self._lock = threading.RLock()  # service state
        self._motion = threading.Lock()  # one motion job (jog / test / tune) at a time
        self._subs: List[Callable[[Event], None]] = []
        self._bus: Optional[_LockedBus] = None
        self.backend = ""  # "rt" | "fake"
        self.fallback_reason = ""
        self._connected = False
        self._ifname = ""
        self._rt: Dict[str, _AxisRuntime] = {}
        self._tune = _TuneState()
        self._t0 = time.monotonic()
        self._threads_started = False
        self._closing = threading.Event()
        self._last_stop = False
        self._foreign_stop_sent = False
        self.last_import_warnings: List[str] = []
        self._setup = self._load_setup()
        if force_sim and not self._setup.axes:
            self._setup = default_sim_setup()

    # ---------------------------------------------------------------- events

    def subscribe(self, cb: Callable[[Event], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append(cb)
        self._start_threads()

        def unsubscribe() -> None:
            with self._lock:
                if cb in self._subs:
                    self._subs.remove(cb)

        return unsubscribe

    def _now(self) -> float:
        return round(time.monotonic() - self._t0, 3)

    def _emit(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for cb in subs:
            try:
                cb(event)
            except Exception:  # noqa: BLE001 - one bad subscriber must not stop the rest
                pass

    def _emit_run(self, state: "_TuneState", event: Event) -> None:
        """Emit a tune.* event and keep it for the run's stored history."""
        event.setdefault("t", self._now())
        state.events.append(event)
        self._emit(event)

    def _log(self, level: str, message: str) -> None:
        self._emit({"type": "log", "level": level, "message": message, "t": self._now()})

    # ------------------------------------------------------------------- bus

    def _get_bus(self) -> _LockedBus:
        with self._lock:
            if self._bus is not None:
                return self._bus
            bus: Optional[MotionBus] = None
            if self._bus_factory is not None:
                bus = self._bus_factory()
                self.backend = "fake" if getattr(bus, "is_fake", False) else "rt"
            else:
                try:
                    bus = default_bus_factory()
                    self.backend = "rt"
                except Exception as exc:  # noqa: BLE001 - library missing / not built
                    self.fallback_reason = (
                        f"real-time core not available ({type(exc).__name__}: {exc}); "
                        "using the built-in Python simulator. Real hardware needs the "
                        "C core built (ringdown/core)"
                    )
            if bus is None:
                from .bus.fake import FakeBus  # noqa: PLC0415

                bus = FakeBus(time_scale=self._fake_time_scale)
                self.backend = "fake"
            self._bus = _LockedBus(bus)
            return self._bus

    def interfaces(self) -> List[Dict[str, Any]]:
        bus = self._get_bus()
        out = [asdict(i) for i in bus.list_interfaces()]
        if self._force_sim:
            out = [i for i in out if i.get("is_sim")] or out
        return out

    def _scan(self, interface: str) -> List[Tuple[Any, DriveProfile]]:
        bus = self._get_bus()
        infos = bus.scan(interface)
        return [(info, match_slave(info)) for info in infos]

    def scan(self, interface: str) -> List[Dict[str, Any]]:
        if not interface:
            raise ServiceError("no interface given")
        self._check_coexistence(interface)
        out = []
        for info, profile in self._scan(interface):
            row = asdict(info)
            row["profile_id"] = profile.id
            row["profile_name"] = profile.name
            row["tunable"] = profile.has_gain_map()
            row["di_labels"] = profile.di_labels()
            out.append(row)
        return out

    def _check_coexistence(self, interface: str) -> None:
        if interface.startswith(SIM_PREFIX) or not sys.platform.startswith("linux"):
            return
        conflicts = linuxcnc_conflicts()
        if conflicts:
            raise ServiceError(coexistence_error(conflicts))

    def connect(self, setup: Optional[MachineSetup] = None) -> None:
        if setup is not None and not isinstance(setup, MachineSetup):
            setup = setup_from_dict(dict(setup))
        with self._lock:
            if self._connected:
                raise ServiceError("already connected: disconnect first")
            if setup is not None:
                self.put_setup(setup)
            setup = self._setup
            if not setup.interface:
                raise ServiceError("no network interface selected")
            if not setup.axes:
                raise ServiceError("no axes configured: assign at least one drive to an axis")
            interface = setup.interface
            self._check_coexistence(interface)
            bus = self._get_bus()
            if self.backend == "fake" and not interface.startswith(SIM_PREFIX):
                raise ServiceError(
                    self.fallback_reason
                    or "the Python stand-in bus can only open sim:// interfaces"
                )
            scanned = {info.position: profile for info, profile in self._scan(interface)}
            dt = setup.cycle_us * 1e-6
            configs: List[SlaveConfig] = []
            runtime: Dict[str, _AxisRuntime] = {}
            for axis in setup.axes:
                if axis.slave not in scanned:
                    raise ServiceError(
                        f"axis {axis.name}: no drive at bus position {axis.slave} "
                        f"({len(scanned)} found). Scan again and fix the setup."
                    )
                profile = scanned[axis.slave]
                own = core_limit_inputs(axis.slave, axis.limit_inputs, self._core_reads_other_drives())
                configs.append(
                    SlaveConfig(
                        position=axis.slave,
                        rx_pdos=list(profile.rx_pdos),
                        tx_pdos=list(profile.tx_pdos),
                        startup_sdos=list(profile.startup_sdos),
                        limit_inputs=own,
                        max_step_counts=axis.max_vel * axis.counts_per_unit * dt * 1.25 + 2.0,
                        ferr_trip_counts=axis.ferr_trip * axis.counts_per_unit,
                    )
                )
                runtime[axis.name] = _AxisRuntime(profile=profile)
            bus.open(interface, configs, setup.cycle_us)
            self._ifname = interface
            self._rt = runtime
            self._connected = True
            self._last_stop = False
            snap = bus.snapshot()
            for axis in setup.axes:
                for a in snap.axes:
                    if a.position == axis.slave:
                        runtime[axis.name].zero_counts = float(a.pos_counts)
        self._start_threads()
        self._recover_ferr_windows()
        self._log(
            "info",
            f"connected to {interface}: "
            + ", ".join(f"{a.name} = slave {a.slave} ({runtime[a.name].profile.name})" for a in setup.axes),
        )
        if self.fallback_reason:
            self._log("warn", self.fallback_reason)

    def disconnect(self) -> None:
        self.cancel_tune()
        thread = self._tune.thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=30.0)
        with self._lock:
            if not self._connected:
                return
            bus = self._bus
            self._connected = False
            try:
                if bus is not None:
                    try:
                        if any(a.busy for a in bus.snapshot().axes):
                            bus.stop_all("disconnect")
                    except Exception:  # noqa: BLE001
                        pass
                    bus.close()
            finally:
                self._rt = {}
        self._log("info", "disconnected")

    def close(self) -> None:
        """Stop threads and release the bus (process shutdown)."""
        try:
            self.disconnect()
        finally:
            self._closing.set()

    # --------------------------------------------------------------- threads

    def _start_threads(self) -> None:
        with self._lock:
            if self._threads_started:
                return
            self._threads_started = True
        for name, target in (
            ("ringdown-heartbeat", self._heartbeat_loop),
            ("ringdown-state", self._state_loop),
            ("ringdown-scope", self._scope_loop),
        ):
            threading.Thread(target=target, name=name, daemon=True).start()

    def _heartbeat_loop(self) -> None:
        while not self._closing.wait(0.1):
            bus = self._bus
            if self._connected and bus is not None:
                try:
                    bus.heartbeat()
                except Exception:  # noqa: BLE001
                    pass

    def _state_loop(self) -> None:
        while not self._closing.is_set():
            try:
                self._emit(self.status())
            except Exception as exc:  # noqa: BLE001
                self._log("error", f"status failed: {exc}")
            self._closing.wait(0.05 if self._connected else 0.5)

    def _scope_loop(self) -> None:
        period = 0.01
        batch: Dict[str, Dict[str, List[float]]] = {}
        t_batch = self._now()
        count = 0
        next_t = time.monotonic()
        while not self._closing.is_set():
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                self._closing.wait(delay)
            else:
                next_t = time.monotonic()
            if not self._connected or self._bus is None:
                batch, count = {}, 0
                continue
            try:
                snap = self._bus.snapshot()
            except Exception:  # noqa: BLE001
                continue
            by_slave = {a.position: a for a in snap.axes}
            self._watch_foreign_limits(snap, by_slave)
            if count == 0:
                t_batch = self._now()
            for axis in self._setup.axes:
                a = by_slave.get(axis.slave)
                rt = self._rt.get(axis.name)
                if a is None or rt is None:
                    continue
                k = (1.0 if axis.direction >= 0 else -1.0) / axis.counts_per_unit
                row = batch.setdefault(axis.name, {"ferr": [], "torque_pct": [], "vel": []})
                row["ferr"].append(round(a.ferr_counts * k, 6))
                row["torque_pct"].append(
                    round(float(rt.profile.torque_pct(a.torque_raw)) * (1 if k > 0 else -1), 2)
                )
                row["vel"].append(round(a.vel_counts_s * k, 4))
            count += 1
            if count >= 10:
                self._emit({"type": "scope", "t0": t_batch, "dt": period, "axes": batch})
                batch, count = {}, 0

    def _core_reads_other_drives(self) -> bool:
        return self.backend == "rt"

    def _foreign_inputs(self, axis: AxisSetup) -> List[Tuple[LimitInput, int]]:
        """Inputs on another drive that this process has to watch itself."""
        out: List[Tuple[LimitInput, int]] = []
        if self._core_reads_other_drives():
            return out
        for inp in axis.limit_inputs:
            other = foreign_slave(inp)
            if other is not None and other != axis.slave:
                out.append((inp, other))
        return out

    def _limit_state(
        self, axis: AxisSetup, own: AxisSnapshot, by_slave: Dict[int, AxisSnapshot]
    ) -> Dict[str, bool]:
        limits = {
            "neg": bool(own.limit_active.get("neg")),
            "pos": bool(own.limit_active.get("pos")),
        }
        for inp, other in self._foreign_inputs(axis):
            src = by_slave.get(other)
            if src is None:
                continue
            if bool((src.di_word >> inp.bit) & 1) == bool(inp.active_high):
                if inp.side in ("neg", "both"):
                    limits["neg"] = True
                if inp.side in ("pos", "both"):
                    limits["pos"] = True
        return limits

    def _watch_foreign_limits(
        self, snap: BusSnapshot, by_slave: Dict[int, AxisSnapshot]
    ) -> None:
        """Stop motion into a limit switch that the core cannot see."""
        if snap.stop_latched:
            return
        for axis in self._setup.axes:
            foreign = self._foreign_inputs(axis)
            own = by_slave.get(axis.slave)
            if not foreign or own is None or not own.busy:
                continue
            sign = 1.0 if axis.direction >= 0 else -1.0
            vel = own.vel_counts_s * sign
            for inp, other in foreign:
                src = by_slave.get(other)
                if src is None:
                    continue
                if bool((src.di_word >> inp.bit) & 1) != bool(inp.active_high):
                    continue
                creep = 1.5 * self._creep_speed(axis)
                into = (
                    (inp.side == "neg" and vel < 0)
                    or (inp.side == "pos" and vel > 0)
                    or (inp.side == "both" and abs(vel) > creep)
                )
                if into:
                    try:
                        self._bus.stop_all(
                            f"limit {axis.name} {inp.side} ({inp.label or 'input'} on slave {other})"
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    return

    # ---------------------------------------------------------------- status

    def status(self) -> Dict[str, Any]:
        tune = self._tune
        event: Dict[str, Any] = {
            "type": "state",
            "t": self._now(),
            "connected": self._connected,
            "sim": self._ifname.startswith(SIM_PREFIX) if self._connected else False,
            "interface": self._ifname if self._connected else "",
            "backend": self.backend,
            "fallback": self.backend == "fake" and bool(self.fallback_reason),
            "fallback_reason": self.fallback_reason,
            "bus": {
                "in_op": False,
                "cycle_us": self._setup.cycle_us,
                "wkc_ok": False,
                "jitter_us_max": 0.0,
                "jitter_us_rms": 0.0,
                "stop_latched": False,
                "stop_reason": "",
            },
            "axes": [],
            "tune": {
                "running": tune.running,
                "run_id": tune.run_id,
                "phase": tune.phase,
                "axis": tune.axis,
            },
        }
        if not self._connected or self._bus is None:
            return event
        try:
            snap = self._bus.snapshot()
        except Exception as exc:  # noqa: BLE001
            event["bus"]["stop_reason"] = f"status unavailable: {exc}"
            return event
        event["sim"] = bool(snap.sim)
        event["bus"] = {
            "in_op": snap.in_op,
            "cycle_us": snap.cycle_us,
            "wkc_ok": snap.wkc_ok,
            "jitter_us_max": snap.jitter_us_max,
            "jitter_us_rms": snap.jitter_us_rms,
            "stop_latched": snap.stop_latched,
            "stop_reason": snap.stop_reason,
        }
        extra_fn = getattr(self._bus, "snapshot_extra", None)
        if callable(extra_fn):
            try:
                extra = extra_fn() or {}
                # False = the cyclic loop runs without real-time scheduling.
                event["bus"]["realtime"] = bool(extra.get("rt_scheduled", True))
                event["bus"]["realtime_note"] = str(extra.get("rt_note", ""))
            except Exception:  # noqa: BLE001
                pass
        by_slave = {a.position: a for a in snap.axes}
        for axis in self._setup.axes:
            a = by_slave.get(axis.slave)
            rt = self._rt.get(axis.name)
            if a is None or rt is None:
                continue
            sign = 1.0 if axis.direction >= 0 else -1.0
            k = sign / axis.counts_per_unit
            zero = rt.origin_counts if rt.armed and rt.origin_counts is not None else rt.zero_counts
            limits = self._limit_state(axis, a, by_slave)
            for side in ("neg", "pos"):
                if limits[side] != rt.limits[side]:
                    self._emit(
                        {
                            "type": "limit",
                            "axis": axis.name,
                            "side": side,
                            "active": limits[side],
                            "t": event["t"],
                        }
                    )
            rt.limits = limits
            # A parameter write (manual or by the tuner) disables the drive
            # for a moment on purpose; a fault is never on purpose.
            cycling = rt.writing or tune.running
            if rt.armed and (a.fault or (not a.enabled and not cycling)):
                rt.armed = False  # the drive dropped out: the origin is no longer trusted
                rt.error = a.last_error or ("drive fault" if a.fault else "drive disabled")
                self._log("error", f"axis {axis.name} dropped out of enable: {rt.error}")
            event["axes"].append(
                {
                    "name": axis.name,
                    "slave": axis.slave,
                    "unit": axis.unit,
                    "profile_id": rt.profile.id,
                    "profile_name": rt.profile.name,
                    "tunable": rt.profile.has_gain_map(),
                    "armed": rt.armed,
                    "enabled": a.enabled,
                    "fault": a.fault,
                    "pos": round((a.pos_counts - zero) * k, 6),
                    "origin": 0.0 if rt.armed else None,
                    "cmd": round((a.cmd_counts - zero) * k, 6),
                    "vel": round(a.vel_counts_s * k, 5),
                    "torque_pct": round(float(rt.profile.torque_pct(a.torque_raw)) * sign, 2),
                    "ferr": round(a.ferr_counts * k, 6),
                    "di": rt.profile.di_states(a.di_word),
                    "di_labels": rt.profile.di_labels(),
                    "limits": limits,
                    "travel": [-axis.travel_neg, axis.travel_pos],
                    "busy": a.busy,
                    "error": rt.error or a.last_error,
                }
            )
        if snap.stop_latched and not self._last_stop:
            self._emit({"type": "stop", "reason": snap.stop_reason, "t": event["t"]})
        self._last_stop = snap.stop_latched
        return event

    # ----------------------------------------------------------------- setup

    def _load_setup(self) -> MachineSetup:
        try:
            with open(self.paths.setup_file, "r", encoding="utf-8") as fh:
                return setup_from_dict(json.load(fh))
        except FileNotFoundError:
            return MachineSetup()
        except Exception:  # noqa: BLE001 - a damaged file must not stop the app
            return MachineSetup()

    def get_setup(self) -> MachineSetup:
        return self._setup

    def put_setup(self, setup: MachineSetup) -> List[str]:
        if not isinstance(setup, MachineSetup):
            setup = setup_from_dict(dict(setup))
        warnings = validate_setup(setup)
        with self._lock:
            if self._tune.running:
                raise ServiceError("a tuning run is in progress")
            if self._connected:
                if any(rt.armed for rt in self._rt.values()):
                    raise ServiceError("disarm every axis before changing the setup")
                old = self._setup
                structural = (
                    old.interface != setup.interface
                    or old.cycle_us != setup.cycle_us
                    or [(a.name, a.slave, a.limit_inputs) for a in old.axes]
                    != [(a.name, a.slave, a.limit_inputs) for a in setup.axes]
                )
                if structural:
                    raise ServiceError(
                        "disconnect before changing the interface, cycle time, "
                        "drive assignment or limit inputs"
                    )
            self._setup = setup
            _write_json(self.paths.setup_file, setup_to_dict(setup))
        return warnings

    def import_linuxcnc(self, ini_path: str) -> MachineSetup:
        from .linuxcnc_import import import_ini  # noqa: PLC0415

        try:
            result = import_ini(ini_path)
        except (OSError, ValueError) as exc:
            raise ServiceError(f"could not import {ini_path}: {exc}") from exc
        self.last_import_warnings = list(result.warnings)
        for warning in result.warnings:
            self._log("warn", f"import: {warning}")
        setup = result.setup
        if not setup.interface:
            setup.interface = self._setup.interface
        return setup

    # ---------------------------------------------------------- axis helpers

    def _axis(self, name: str) -> AxisSetup:
        for axis in self._setup.axes:
            if axis.name == name:
                return axis
        raise NotFound(f"unknown axis {name!r}")

    def _require(self, name: str) -> Tuple[AxisSetup, _AxisRuntime, _LockedBus]:
        if not self._connected or self._bus is None:
            raise ServiceError("not connected")
        axis = self._axis(name)
        return axis, self._rt[axis.name], self._bus

    def _snap(self, slave: int) -> Tuple[BusSnapshot, AxisSnapshot]:
        snap = self._bus.snapshot()
        for a in snap.axes:
            if a.position == slave:
                return snap, a
        raise ServiceError(f"slave {slave} is not on the bus")

    def _io(self, axis: AxisSetup, rt: _AxisRuntime, cfg: Any = None) -> StandaloneTuneIO:
        return StandaloneTuneIO(
            self._bus,
            axis,
            rt.profile,
            rt.origin_counts if rt.armed else None,
            cfg,
            backup_fn=lambda label, notes, _a=axis.name: self._save_backup(_a, label, notes),
            state_dir=self.paths.state_dir,
            disable_settle_s=self._disable_settle_s,
        )

    @staticmethod
    def _creep_speed(axis: AxisSetup) -> float:
        """Speed for leaving a limit switch (axis units per second)."""
        return min(1.0, 0.02 * axis.max_vel)

    def _no_tune(self) -> None:
        if self._tune.running:
            raise ServiceError("a tuning run is in progress: cancel it first")

    # -------------------------------------------------------- manual control

    def arm(self, axis: str) -> None:
        setup, rt, bus = self._require(axis)
        self._no_tune()
        snap, a = self._snap(setup.slave)
        if snap.stop_latched:
            raise ServiceError(f"stop is latched ({snap.stop_reason}): clear it first")
        if a.fault:
            bus.fault_reset(setup.slave)
        try:
            bus.enable(setup.slave)
        except Exception as exc:  # noqa: BLE001
            rt.error = str(exc)
            raise ServiceError(f"could not enable axis {axis}: {exc}") from exc
        _, a = self._snap(setup.slave)
        origin = float(a.cmd_counts)
        ends = sorted(
            (
                origin - setup.direction * setup.travel_neg * setup.counts_per_unit,
                origin + setup.direction * setup.travel_pos * setup.counts_per_unit,
            )
        )
        bus.set_soft_limits(setup.slave, ends[0], ends[1])
        bus.set_limit_inputs(
            setup.slave,
            core_limit_inputs(setup.slave, setup.limit_inputs, self._core_reads_other_drives()),
        )
        bus.set_ferr_trip(setup.slave, setup.ferr_trip * setup.counts_per_unit)
        # Optional refinements of the real-time core (not part of MotionBus).
        dt = self._setup.cycle_us * 1e-6
        if hasattr(bus, "set_stop_decel"):
            bus.set_stop_decel(setup.slave, setup.max_accel * setup.counts_per_unit)
        if hasattr(bus, "set_limit_creep"):
            bus.set_limit_creep(
                setup.slave,
                1.5 * self._creep_speed(setup) * setup.counts_per_unit * dt,
                LIMIT_ESCAPE_DISTANCE * setup.counts_per_unit,
            )
        rt.origin_counts = origin
        rt.armed = True
        rt.error = ""
        limits = self._limit_state(setup, a, {x.position: x for x in self._bus.snapshot().axes})
        if limits["neg"] or limits["pos"]:
            self._log(
                "warn",
                f"axis {axis} armed while a limit input is active: only a slow jog "
                "away from the switch is possible",
            )
        self._log("info", f"axis {axis} armed: origin set at the current position")

    def disarm(self, axis: str) -> None:
        setup, rt, bus = self._require(axis)
        self._no_tune()
        _, a = self._snap(setup.slave)
        if a.busy:
            raise ServiceError(f"axis {axis} is moving: stop it first")
        bus.disable(setup.slave)
        bus.set_soft_limits(setup.slave, None, None)
        rt.zero_counts = rt.origin_counts if rt.origin_counts is not None else rt.zero_counts
        rt.armed = False
        rt.origin_counts = None
        self._log("info", f"axis {axis} disarmed")

    def jog(self, axis: str, distance: float, speed: Optional[float] = None) -> None:
        setup, rt, bus = self._require(axis)
        self._no_tune()
        if not rt.armed or rt.origin_counts is None:
            raise ServiceError(f"axis {axis} is not armed")
        distance = float(distance)
        if distance == 0.0 or not math.isfinite(distance):
            raise BadRequest("jog distance must be a non-zero number")
        snap, a = self._snap(setup.slave)
        if snap.stop_latched:
            raise ServiceError(f"stop is latched ({snap.stop_reason}): clear it first")
        if a.busy:
            raise ServiceError(f"axis {axis} is already moving")
        sign = 1.0 if setup.direction >= 0 else -1.0
        k = sign / setup.counts_per_unit
        pos = (a.cmd_counts - rt.origin_counts) * k
        target = pos + distance
        lo, hi = -setup.travel_neg, setup.travel_pos
        if not (lo - 1e-9 <= target <= hi + 1e-9):
            raise ServiceError(
                f"jog to {target:.3f} {setup.unit} is outside the travel window "
                f"[{lo:g}, {hi:g}] (now at {pos:.3f})"
            )
        v = abs(float(speed)) if speed else 0.1 * setup.max_vel
        v = min(v, setup.max_vel)
        limits = self._limit_state(setup, a, {x.position: x for x in snap.axes})
        if limits["neg"] and limits["pos"]:
            v = min(v, self._creep_speed(setup))
            self._log("warn", f"axis {axis}: limit input active, jogging at creep speed")
        elif limits["neg"] and distance < 0:
            raise ServiceError(f"axis {axis}: negative limit input is active")
        elif limits["pos"] and distance > 0:
            raise ServiceError(f"axis {axis}: positive limit input is active")
        if v <= 0:
            raise ServiceError("jog speed must be positive")
        traj = scurve_move(
            a.cmd_counts,
            rt.origin_counts + target / k,
            v * setup.counts_per_unit,
            setup.max_accel * setup.counts_per_unit,
            setup.max_jerk * setup.counts_per_unit,
            snap.cycle_us * 1e-6,
        )
        try:
            handle = bus.play({setup.slave: traj}, pre_s=0.0, post_s=0.05,
                              capture_slaves=[setup.slave])
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"jog refused: {exc}") from exc
        rt.job = handle
        rt.error = ""

        def watch() -> None:
            try:
                capture = wait_play(handle, None, traj.size * snap.cycle_us * 1e-6)
                if capture.aborted and capture.abort_reason not in ("user", "user stop"):
                    rt.error = f"jog stopped: {capture.abort_reason}"
                    self._log("warn", f"axis {axis} jog stopped: {capture.abort_reason}")
            except Exception as exc:  # noqa: BLE001
                rt.error = f"jog failed: {exc}"
            finally:
                if rt.job is handle:
                    rt.job = None

        threading.Thread(target=watch, name="ringdown-jog", daemon=True).start()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until no axis is moving (tests, CLI). True when idle."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._connected or self._bus is None:
                return True
            jobs = any(rt.job is not None for rt in self._rt.values())
            if not jobs and not any(a.busy for a in self._bus.snapshot().axes):
                return True
            time.sleep(0.005)
        return False

    def stop(self) -> None:
        self._tune.cancel.set()
        if self._connected and self._bus is not None:
            self._bus.stop_all("user stop")
            self._log("warn", "stop: motion halted, drives hold position")

    def clear_stop(self) -> None:
        if not self._connected or self._bus is None:
            raise ServiceError("not connected")
        self._bus.clear_stop()
        self._last_stop = False

    # ------------------------------------------------------ drive parameters

    def read_params(self, axis: str) -> Dict[str, Any]:
        setup, rt, bus = self._require(axis)
        values, failed = rt.profile.read_params(bus, setup.slave, setup.counts_per_unit)
        return {
            "params": values,
            "schema": rt.profile.schema(setup.unit),
            "failed": failed,
            "profile": rt.profile.describe(),
        }

    def _backup_dir(self, axis: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", axis) or "axis"
        return os.path.join(self.paths.backups_dir, safe)

    def _save_backup(self, axis: str, label: str, notes: str = "") -> str:
        """Read the full parameter set and store it. Returns the backup id."""
        setup, rt, bus = self._require(axis)
        values, failed = rt.profile.read_params(bus, setup.slave, setup.counts_per_unit)
        if not values:
            raise ServiceError(f"backup failed: no parameter of axis {axis} could be read")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or "backup"
        base = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe}"
        folder = self._backup_dir(axis)
        backup_id, n = base, 1
        while os.path.exists(os.path.join(folder, backup_id + ".json")):
            n += 1
            backup_id = f"{base}_{n}"
        _write_json(
            os.path.join(folder, backup_id + ".json"),
            {
                "id": backup_id,
                "created": datetime.now().isoformat(timespec="seconds"),
                "label": label,
                "notes": notes,
                "axis": axis,
                "slave": setup.slave,
                "profile": rt.profile.id,
                "counts_per_unit": setup.counts_per_unit,
                "params": values,
                "unread": failed,
            },
        )
        return backup_id

    def _write_checked(
        self, axis: str, values: Dict[str, float], label: str
    ) -> Dict[str, Any]:
        setup, rt, bus = self._require(axis)
        self._no_tune()
        by_key = rt.profile.param_by_key
        unknown = [k for k in values if k not in by_key]
        if unknown:
            raise BadRequest(f"unknown parameter(s): {', '.join(sorted(unknown))}")
        readonly = [k for k in values if not by_key[k].writable]
        if readonly:
            raise BadRequest(f"read-only parameter(s): {', '.join(sorted(readonly))}")
        clean: Dict[str, float] = {}
        for key, value in values.items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise BadRequest(f"{key}: not a number") from None
            defn = by_key[key]
            if not math.isfinite(number) or not defn.min <= number <= defn.max:
                raise BadRequest(
                    f"{key} = {value} is outside the allowed range {defn.min:g}..{defn.max:g}"
                )
            clean[key] = number
        _, a = self._snap(setup.slave)
        if a.busy:
            raise ServiceError(f"axis {axis} is moving: wait for it to stop")
        backup_id = self._save_backup(axis, label, "automatic backup before a parameter write")
        rt.writing = True
        try:
            result = self._io(setup, rt).write_profile_params(clean)
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(
                f"parameter write failed: {exc} (backup {backup_id} holds the previous values)"
            ) from exc
        finally:
            rt.writing = False
        fresh, _ = rt.profile.read_params(bus, setup.slave, setup.counts_per_unit)
        out = {
            "params": fresh,
            "backup_id": backup_id,
            "written": result["written"],
            "failed": [{"key": k, "error": e} for k, e in result["failed"]],
        }
        if result["failed"]:
            self._log(
                "error",
                f"axis {axis}: {len(result['failed'])} parameter(s) not written: "
                + "; ".join(f"{k}: {e}" for k, e in result["failed"]),
            )
        return out

    def write_params(self, axis: str, values: Dict[str, float]) -> Dict[str, Any]:
        if not values:
            raise BadRequest("no values given")
        return self._write_checked(axis, dict(values), "pre_write")

    def list_backups(self, axis: str) -> List[Dict[str, Any]]:
        self._axis(axis)
        folder = self._backup_dir(axis)
        out: List[Dict[str, Any]] = []
        if not os.path.isdir(folder):
            return out
        for name in sorted(os.listdir(folder), reverse=True):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(folder, name), "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:  # noqa: BLE001
                continue
            out.append(
                {
                    "id": data.get("id", name[:-5]),
                    "created": data.get("created", ""),
                    "label": data.get("label", ""),
                    "notes": data.get("notes", ""),
                    "profile": data.get("profile", ""),
                }
            )
        return out

    def restore_backup(self, axis: str, backup_id: str) -> Dict[str, Any]:
        setup, rt, bus = self._require(axis)
        if not re.fullmatch(r"[A-Za-z0-9._-]+", backup_id or ""):
            raise BadRequest("bad backup id")
        path = os.path.join(self._backup_dir(axis), backup_id + ".json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise NotFound(f"no backup {backup_id!r} for axis {axis}") from None
        if data.get("profile") and data["profile"] != rt.profile.id:
            raise ServiceError(
                f"backup {backup_id} is for drive profile {data['profile']}, "
                f"axis {axis} is {rt.profile.id}"
            )
        current, _ = rt.profile.read_params(bus, setup.slave, setup.counts_per_unit)
        by_key = rt.profile.param_by_key
        cpu = setup.counts_per_unit
        todo = {
            key: float(value)
            for key, value in (data.get("params") or {}).items()
            if key in by_key
            and by_key[key].writable
            and (
                key not in current
                or by_key[key].to_raw(float(value), cpu) != by_key[key].to_raw(current[key], cpu)
            )
        }
        if not todo:
            return {"params": current, "backup_id": "", "restored": [], "failed": []}
        result = self._write_checked(axis, todo, "pre_restore")
        result["restored"] = result.pop("written")
        self._log("info", f"axis {axis}: restored {len(result['restored'])} parameter(s) from {backup_id}")
        return result

    def _recover_ferr_windows(self) -> None:
        """Restore a 0x6065 window that a crashed run left widened."""
        folder = self.paths.state_dir
        if not os.path.isdir(folder):
            return
        for axis in self._setup.axes:
            marker = os.path.join(folder, f"ferr_window_{axis.name}.json")
            if not os.path.exists(marker):
                continue
            try:
                with open(marker, "r", encoding="utf-8") as fh:
                    prior = float(json.load(fh)["prior"])
                rt = self._rt[axis.name]
                key = rt.profile.ferr_window_key
                result = rt.profile.write_params(
                    self._bus, axis.slave, {key: prior}, axis.counts_per_unit
                )
                if result["failed"]:
                    raise RuntimeError(str(result["failed"]))
                os.remove(marker)
                self._log(
                    "warn",
                    f"axis {axis.name}: an earlier run ended without restoring the 0x6065 "
                    f"following error window; restored it to {prior:g} {axis.unit}",
                )
            except Exception as exc:  # noqa: BLE001
                self._log(
                    "error",
                    f"axis {axis.name}: could not restore the 0x6065 window left by an "
                    f"earlier run ({exc}). Check it on the Parameters page.",
                )

    # ---------------------------------------------------------------- tuning

    def _engine_config(self, axis: AxisSetup, req: TuneRequest) -> Tuple[Any, List[str]]:
        options = dict(self._engine_overrides)
        options.update(req.options or {})
        return config_for_axis(axis, req.profile, req.dry_run, options)

    def _check_tunable(self, req: TuneRequest) -> None:
        if not self._connected or self._bus is None:
            raise ServiceError("not connected")
        if not req.axes:
            raise BadRequest("no axes selected")
        if len(set(req.axes)) != len(req.axes):
            raise ServiceError("an axis is listed twice")
        if req.profile not in PROFILES:
            raise ServiceError(f"unknown profile {req.profile!r}")
        if req.mode not in ("sequential", "simultaneous"):
            raise ServiceError(f"unknown mode {req.mode!r}")
        snap = self._bus.snapshot()
        if snap.stop_latched:
            raise ServiceError(f"stop is latched ({snap.stop_reason}): clear it first")
        for name in req.axes:
            axis, rt, _ = self._require(name)
            if not rt.armed:
                raise ServiceError(f"axis {name} is not armed")
            if not req.dry_run and not rt.profile.has_gain_map():
                raise ServiceError(
                    f"axis {name}: no gain map for this drive ({rt.profile.name}). "
                    "Monitoring, jogging and dry runs work; tuning needs a drive profile "
                    "(docs/ADDING_A_DRIVE.md)"
                )
            try:
                self._engine_config(axis, req)
            except (TypeError, ValueError) as exc:
                raise ServiceError(f"axis {name}: {exc}") from exc

    def start_tune(self, req: TuneRequest) -> str:
        req = tune_request_from(req)
        with self._lock:
            if self._tune.running:
                raise ServiceError("a tuning run is already in progress")
            self._check_tunable(req)
            if any(a.busy for a in self._bus.snapshot().axes):
                raise ServiceError("an axis is still moving")
            run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + "".join(req.axes)
            run_id = re.sub(r"[^A-Za-z0-9._-]+", "_", run_id)
            n = 1
            base = run_id
            while os.path.exists(os.path.join(self.paths.runs_dir, run_id)):
                n += 1
                run_id = f"{base}_{n}"
            state = _TuneState(run_id=run_id, running=True, phase="starting")
            state.thread = threading.Thread(
                target=self._tune_worker, args=(state, req), name="ringdown-tune", daemon=True
            )
            self._tune = state
        estimate = 0.0
        for name in req.axes:
            cfg, _ = self._engine_config(self._axis(name), req)
            estimate = (
                max(estimate, estimate_campaign_seconds(cfg))
                if req.mode == "simultaneous"
                else estimate + estimate_campaign_seconds(cfg)
            )
        self._emit_run(
            state,
            {
                "type": "tune.started",
                "run_id": run_id,
                "request": asdict(req),
                "estimate_s": round(estimate),
            },
        )
        state.thread.start()
        return run_id

    def cancel_tune(self) -> None:
        self._tune.cancel.set()

    def wait_tune(self, timeout: Optional[float] = None) -> bool:
        """Block until the current run ends (tests, CLI). True when done."""
        thread = self._tune.thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _make_engine(
        self, state: _TuneState, req: TuneRequest, name: str, run_dir: str
    ) -> Tuple[OneClickTuner, StandaloneTuneIO]:
        axis, rt, _ = self._require(name)
        cfg, ignored = self._engine_config(axis, req)
        if ignored:
            self._log("warn", f"ignored unknown tuning options: {', '.join(sorted(ignored))}")
        io = self._io(axis, rt, cfg)

        def progress(phase: str, message: str, step: Optional[int], of: Optional[int]) -> None:
            state.phase, state.axis = phase, name
            self._emit_run(
                state,
                {
                    "type": "tune.progress",
                    "run_id": state.run_id,
                    "axis": name,
                    "phase": phase,
                    "message": message,
                    "step": step,
                    "of": of,
                },
            )

        def measured(m: Measurement, detail: Dict[str, Any]) -> None:
            self._emit_run(state, measurement_event(state.run_id, name, m, detail))

        def journal_hook(entry: Dict[str, Any]) -> None:
            if entry["kind"] in ("CRITICAL", "exception"):
                self._log("error", f"{name}: {entry['message']}")
            elif entry["kind"] == "warning":
                self._log("warn", f"{name}: {entry['message']}")

        engine = OneClickTuner(
            cfg,
            io,
            journal_dir=os.path.join(run_dir, re.sub(r"[^A-Za-z0-9._-]+", "_", name)),
            progress=progress,
            on_measurement=measured,
            journal_hook=journal_hook,
            cancel=state.cancel,
        )
        return engine, io

    def _tune_worker(self, state: _TuneState, req: TuneRequest) -> None:
        run_dir = os.path.join(self.paths.runs_dir, state.run_id)
        started = datetime.now().isoformat(timespec="seconds")
        results: Dict[str, OneClickResult] = {}
        coupling: List[Dict[str, Any]] = []
        error = ""
        meta = {
            "run_id": state.run_id,
            "started": started,
            "axes": list(req.axes),
            "mode": req.mode,
            "profile": req.profile,
            "dry_run": req.dry_run,
            "request": asdict(req),
            "machine": self._setup.name,
            "interface": self._ifname,
            "backend": self.backend,
        }
        _write_json(os.path.join(run_dir, "run.json"), {**meta, "status": "running"})
        with self._motion:
            try:
                if req.mode == "simultaneous" and len(req.axes) > 1:
                    members = []
                    for name in req.axes:
                        engine, io = self._make_engine(state, req, name, run_dir)
                        members.append(Member(engine, io))

                    def on_round(n: int, labels: Dict[str, str]) -> None:
                        state.phase, state.axis = "lockstep", "+".join(req.axes)
                        self._emit_run(
                            state,
                            {
                                "type": "tune.progress",
                                "run_id": state.run_id,
                                "axis": "+".join(req.axes),
                                "phase": "lockstep",
                                "message": f"round {n}: "
                                + ", ".join(f"{a} {l}" for a, l in labels.items()),
                                "step": n,
                                "of": None,
                            },
                        )

                    def on_coupling(event: Dict[str, Any]) -> None:
                        self._log("warn", event["message"])

                    coordinator = SimultaneousCoordinator(
                        self._bus, members, cancel=state.cancel,
                        on_coupling=on_coupling, on_round=on_round,
                    )
                    results = coordinator.run()
                    coupling = coordinator.coupling
                else:
                    for name in req.axes:
                        if state.cancel.is_set():
                            results[name] = OneClickResult(
                                name, "cancelled", "cancelled before this axis started", None
                            )
                            continue
                        engine, _io = self._make_engine(state, req, name, run_dir)
                        results[name] = engine.run()
            except Exception as exc:  # noqa: BLE001 - never lose a run to a bug
                error = f"{type(exc).__name__}: {exc}"
                self._log("error", f"tuning run failed: {error}")
            finally:
                status = overall_status(results, req.axes, error)
                summary = {name: r.to_dict() for name, r in results.items()}
                record = {
                    **meta,
                    "status": status,
                    "finished": datetime.now().isoformat(timespec="seconds"),
                    "error": error,
                    "summary": summary,
                    "coupling": coupling,
                }
                state.running = False
                state.phase = ""
                state.axis = ""
                self._emit_run(
                    state,
                    {
                        "type": "tune.finished",
                        "run_id": state.run_id,
                        "status": status,
                        "summary": jsonable(summary),
                        "coupling": jsonable(coupling),
                        "error": error,
                    },
                )
                try:
                    _write_json(os.path.join(run_dir, "run.json"), record)
                    _write_json(os.path.join(run_dir, "events.json"), state.events, indent=None)
                    self._export_run(run_dir, record, results)
                except Exception as exc:  # noqa: BLE001
                    self._log("error", f"could not write run files: {exc}")

    def _export_run(
        self, run_dir: str, record: Dict[str, Any], results: Dict[str, OneClickResult]
    ) -> None:
        """Write ``apply_gains.sh`` (IgH ``ethercat download`` lines) + summary.md."""
        script = [
            "#!/bin/sh",
            f"# Ringdown run {record['run_id']} ({record['status']})",
            "# Re-applies the tuned gains with the IgH EtherCAT master's command line tool,",
            "# for a machine that normally runs LinuxCNC. The drives already hold these",
            "# values after the run; use this to copy the tune to a spare drive or to put",
            "# it back later. Run it with LinuxCNC's machine power OFF (drives disabled).",
            "# Do NOT put these objects into ethercat-conf.xml: start-up SDOs overwrite",
            "# bench tuning on every launch.",
            "set -e",
        ]
        md = [
            f"# Ringdown run {record['run_id']}",
            "",
            f"- status: **{record['status']}**",
            f"- machine: {record['machine']} on `{record['interface']}`",
            f"- mode: {record['request']['mode']}, profile: {record['request']['profile']}",
            f"- started: {record['started']}, finished: {record.get('finished', '')}",
            "",
        ]
        if record.get("error"):
            md += [f"**Error:** {record['error']}", ""]
        for name, result in results.items():
            try:
                axis = self._axis(name)
                rt = self._rt.get(name)
            except ServiceError:
                continue
            md += [f"## Axis {name}: {result.status}", "", result.reason, ""]
            if result.baseline_metrics or result.final_metrics:
                md += ["| metric | before | after |", "|---|---|---|"]
                for key in ("ferr_peak", "ferr_rms", "score", "torque_peak_pct", "ms"):
                    md.append(
                        f"| {key} | {_cell(result.baseline_metrics.get(key))} | "
                        f"{_cell(result.final_metrics.get(key))} |"
                    )
                md.append("")
            if result.final_values:
                md += ["| parameter | before | after |", "|---|---|---|"]
                for key in sorted(set(result.baseline_values) | set(result.final_values)):
                    md.append(
                        f"| {key} | {_cell(result.baseline_values.get(key))} | "
                        f"{_cell(result.final_values.get(key))} |"
                    )
                md.append("")
            for note in result.notes:
                md.append(f"- {note}")
            if result.backup_name:
                md.append(f"- backup before the run: `{result.backup_name}`")
            if result.preset_name:
                md.append(f"- backup of the result: `{result.preset_name}`")
            md.append("")
            if rt is None or rt.profile.tuning is None:
                continue
            if result.status not in ("improved", "margin_limited"):
                continue
            roles = rt.profile.tuning.as_dict()
            script.append(f"\n# Axis {name} (slave {axis.slave}, {rt.profile.name})")
            for role in sorted(result.final_values):
                key = roles.get(role)
                defn = rt.profile.param_by_key.get(key) if key else None
                if defn is None or not defn.writable:
                    continue
                value = result.final_values[role]
                raw = defn.to_raw(value, axis.counts_per_unit)
                kind = ("int" if defn.signed else "uint") + str(8 * defn.size)
                script.append(
                    f"ethercat download -p {axis.slave} -t {kind} "
                    f"0x{defn.index:04X} 0x{defn.sub:02X} {raw}"
                    f"  # {defn.label} = {value:g} {defn.unit}".rstrip()
                )
        if record.get("coupling"):
            md += ["## Cross-axis coupling", ""]
            md += [f"- {c['message']}" for c in record["coupling"]]
            md.append("")
        with open(os.path.join(run_dir, "apply_gains.sh"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(script) + "\n")
        with open(os.path.join(run_dir, "summary.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(md) + "\n")

    def list_runs(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        root = self.paths.runs_dir
        if not os.path.isdir(root):
            return out
        for name in sorted(os.listdir(root), reverse=True):
            try:
                with open(os.path.join(root, name, "run.json"), "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:  # noqa: BLE001
                continue
            data.setdefault("run_id", name)
            request = data.get("request") or {}
            for key in ("axes", "mode", "profile", "dry_run"):
                data.setdefault(key, request.get(key))
            data["axis_status"] = {
                a: s.get("status") for a, s in (data.get("summary") or {}).items()
            }
            out.append(data)
        return out

    def get_run(self, run_id: str) -> Dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id or ""):
            raise BadRequest("bad run id")
        run_dir = os.path.join(self.paths.runs_dir, run_id)
        try:
            with open(os.path.join(run_dir, "run.json"), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise NotFound(f"no run {run_id!r}") from None
        journals: Dict[str, Any] = {}
        for entry in sorted(os.listdir(run_dir)):
            path = os.path.join(run_dir, entry, "journal.json")
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        journals[entry] = json.load(fh)
                except Exception:  # noqa: BLE001
                    pass
        data["journals"] = journals
        events: List[Dict[str, Any]] = []
        if self._tune.run_id == run_id and self._tune.running:
            events = list(self._tune.events)  # still running: what we have so far
        else:
            try:
                with open(os.path.join(run_dir, "events.json"), "r", encoding="utf-8") as fh:
                    events = json.load(fh)
            except (OSError, ValueError):
                pass
        data["events"] = events
        data["measurements"] = [e for e in events if e.get("type") == "tune.measurement"]
        data["files"] = {
            "dir": run_dir,
            "script": os.path.join(run_dir, "apply_gains.sh"),
            "summary": os.path.join(run_dir, "summary.md"),
        }
        for key in ("script", "summary"):
            try:
                with open(data["files"][key], "r", encoding="utf-8") as fh:
                    data[key + "_text"] = fh.read()
            except OSError:
                data[key + "_text"] = ""
        return data

    def test_move(self, axes: List[str]) -> Dict[str, Any]:
        """One stimulus on the given axes (together), scored, nothing written."""
        req = TuneRequest(axes=list(axes), dry_run=True)
        with self._lock:
            self._no_tune()
            self._check_tunable(req)
        if not self._motion.acquire(blocking=False):
            raise ServiceError("another motion job is running")
        try:
            members: List[Member] = []
            payloads: Dict[str, Dict[str, Any]] = {}
            for name in axes:
                axis, rt, _ = self._require(name)
                cfg, _ = self._engine_config(axis, req)
                io = self._io(axis, rt, cfg)
                engine = OneClickTuner(
                    cfg,
                    io,
                    journal_dir=None,
                    on_measurement=lambda m, d, _n=name: payloads.__setitem__(
                        _n, measurement_event("", _n, m, d)
                    ),
                )
                try:
                    engine._preflight()
                    engine._read_baseline()
                except Exception as exc:  # noqa: BLE001
                    raise ServiceError(f"axis {name}: {exc}") from exc
                members.append(Member(engine, io))
            coordinator = SimultaneousCoordinator(self._bus, members, final_check=False)
            tracks = list(coordinator.tracks.values())
            try:
                played = coordinator._play_together(tracks)
            except Exception as exc:  # noqa: BLE001
                raise ServiceError(f"test move refused: {exc}") from exc
            capture = played["capture"]
            if capture is None or played["early"]:
                raise ServiceError("test move refused: an axis could not hold its start point")
            for track in tracks:
                engine, io = track.member.engine, track.member.io
                samples, meta = io.extract(
                    capture, engine.abort_ferr, played["windows"][track.member.axis]
                )
                io.recover(meta)
                io.end_session()
                engine.score_external("test_move", samples, meta)
            ordered = [payloads[n] for n in axes if n in payloads]
            out: Dict[str, Any] = {"measurements": ordered, "axes": payloads}
            if len(ordered) == 1:
                out.update(ordered[0])
            return jsonable(out)
        finally:
            self._motion.release()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def overall_status(results: Dict[str, OneClickResult], axes: Sequence[str], error: str = "") -> str:
    """Collapse per-axis results into the ``tune.finished`` status."""
    statuses = [results[a].status for a in axes if a in results]
    if error or not statuses or "failed" in statuses:
        return "failed"
    if "cancelled" in statuses:
        return "cancelled"
    if all(s == "dry_run" for s in statuses):
        return "dry_run"
    if "improved" in statuses:
        return "improved"
    if "margin_limited" in statuses:
        return "margin_limited"
    return "no_change"  # includes "reverted": the drive holds its old gains


def _decimate(values: Any, step: int) -> List[float]:
    if values is None:
        return []
    arr = np.asarray(values, dtype=float)[::step]
    return [round(float(v), 6) for v in np.nan_to_num(arr)]


def measurement_event(
    run_id: str, axis: str, m: Measurement, detail: Dict[str, Any]
) -> Dict[str, Any]:
    """Build a ``tune.measurement`` event (traces decimated to <= 2000 points)."""
    samples = detail.get("samples")
    n = len(samples) if samples is not None else 0
    step = max(1, int(math.ceil(n / 2000.0)))
    fs = float(detail.get("fs_hz") or m.fs_hz or 1000.0)
    spectrum = {"freq_hz": [], "amp": []}
    report = m.report
    if report is not None and report.freqs_hz is not None and len(report.freqs_hz):
        freqs = np.asarray(report.freqs_hz, dtype=float)
        mag = np.asarray(report.magnitude, dtype=float)
        group = max(1, int(math.ceil(freqs.size / 1000.0)))
        usable = (freqs.size // group) * group
        if usable:
            f2 = freqs[:usable].reshape(-1, group)
            m2 = mag[:usable].reshape(-1, group)
            pick = np.argmax(m2, axis=1)  # keep peaks when thinning
            rows = np.arange(f2.shape[0])
            spectrum = {
                "freq_hz": [round(float(v), 3) for v in f2[rows, pick]],
                "amp": [float(f"{v:.6g}") for v in m2[rows, pick]],
            }
    dominant = report.dominant if report is not None else None
    return {
        "type": "tune.measurement",
        "run_id": run_id,
        "axis": axis,
        "label": m.label,
        "verdict": m.verdict(),
        "why": m.unstable_why,
        "gains": dict(m.gains),
        "metrics": m.metrics(),
        "resonance": (
            {"freq_hz": dominant.freq_hz, "prominence": dominant.prominence}
            if dominant is not None
            else None
        ),
        "trace": {
            "dt": step / fs,
            "cmd": _decimate(detail.get("pos_cmd"), step),
            "ferr": _decimate(samples, step),
            "torque_pct": _decimate(detail.get("torque_pct"), step),
        },
        "spectrum": spectrum,
    }


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.5g}"
    except (TypeError, ValueError):
        return str(value)


def _write_json(path: str, data: Any, indent: Optional[int] = 2) -> None:
    """Atomic JSON write (a crash never leaves half a file)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(jsonable(data), fh, indent=indent)
    os.replace(tmp, path)
