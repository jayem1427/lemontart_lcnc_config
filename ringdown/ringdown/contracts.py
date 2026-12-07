"""Shared interfaces between the Ringdown layers.

Three seams, each owned by a different part of the code base:

    UI (web/)  --HTTP+WS-->  server/  --Python-->  Service   (service.py)
    Service / engine          --Python-->  MotionBus          (bus/rt.py, C core)

Everything here is plain dataclasses and typing.Protocol so each layer can be
built and tested against fakes. Units:
  * The MotionBus speaks raw drive units: encoder counts, counts/s, drive
    torque units (0.1 % rated for CiA402 0x6077), statusword bits.
  * The Service and everything above it speak axis units (mm or deg) and
    percent of rated torque. Conversion lives in drives/ + service.py.

Do not change a signature here without updating every implementation and
ARCHITECTURE.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, Sequence, Tuple

import numpy as np

# ---------------------------------------------------------------------------
# Bus level (raw drive units)
# ---------------------------------------------------------------------------


@dataclass
class NetInterface:
    name: str  # what open() takes: "eth0", "\\Device\\NPF_{...}", or "sim://a6x4"
    description: str
    mac: str = ""
    is_sim: bool = False


@dataclass
class SlaveInfo:
    position: int  # 0-based position on the bus
    name: str  # from SII
    vendor_id: int
    product_code: int
    revision: int
    serial: int
    has_dc: bool
    state: str  # "INIT" | "PREOP" | "SAFEOP" | "OP" | "BOOT" | "?"
    profile_id: str = ""  # filled by drives.registry.match(): "a6ec", "generic-cia402", ""


@dataclass
class PdoEntry:
    index: int
    subindex: int
    bits: int
    role: str = ""  # see PDO_ROLES; "" = mapped but unused by the core


# Roles the core understands. Rx = master -> drive, Tx = drive -> master.
PDO_ROLES_RX = ("controlword", "target_position", "modes_of_operation", "torque_offset")
PDO_ROLES_TX = (
    "statusword",
    "position_actual",
    "velocity_actual",
    "torque_actual",
    "following_error",
    "digital_inputs",
    "modes_display",
)


@dataclass
class LimitInput:
    """A digital input that means 'end of travel'."""

    bit: int  # bit number inside the digital_inputs PDO word
    active_high: bool = True
    side: Literal["neg", "pos", "both"] = "both"
    label: str = ""
    # Bus position of the drive whose digital inputs carry this switch.
    # None = the axis' own drive. Machines often wire a limit switch to
    # whichever drive has a free input.
    source_slave: Optional[int] = None


@dataclass
class SlaveConfig:
    """What the core needs to run one drive in CSP."""

    position: int
    rx_pdos: List[PdoEntry]  # mapped into 0x1600 (core writes 0x1C12/0x1600)
    tx_pdos: List[PdoEntry]  # mapped into 0x1A00 (core writes 0x1C13/0x1A00)
    startup_sdos: List[Tuple[int, int, int, bytes]] = field(default_factory=list)
    # (index, sub, unused, raw little-endian bytes) written in PREOP. Never loop gains.
    dc_sync0_shift_ns: int = 300_000
    limit_inputs: List[LimitInput] = field(default_factory=list)
    soft_min_counts: Optional[float] = None
    soft_max_counts: Optional[float] = None
    max_step_counts: float = 0.0  # max |cmd change| per cycle; 0 = no check
    ferr_trip_counts: float = 0.0  # host-side following error trip; 0 = off


@dataclass
class AxisSnapshot:
    position: int
    enabled: bool
    fault: bool
    statusword: int
    cmd_counts: float
    pos_counts: int
    vel_counts_s: float
    torque_raw: int  # 0x6077, 0.1 % rated
    ferr_counts: int
    di_word: int
    limit_active: Dict[str, bool]  # {"neg": bool, "pos": bool}
    busy: bool  # trajectory playing / stopping
    last_error: str = ""


@dataclass
class BusSnapshot:
    open: bool
    in_op: bool
    sim: bool
    cycle_us: int
    cycle_count: int
    wkc_ok: bool
    jitter_us_max: float
    jitter_us_rms: float
    stop_latched: bool  # core stopped everything; clear_stop() to continue
    stop_reason: str
    axes: List[AxisSnapshot]


@dataclass
class Capture:
    """One row per bus cycle, all configured slaves, same time base."""

    t: np.ndarray  # seconds from capture start
    cmd: Dict[int, np.ndarray]  # by slave position, counts (float)
    pos: Dict[int, np.ndarray]
    vel: Dict[int, np.ndarray]  # counts/s
    torque: Dict[int, np.ndarray]  # raw 0.1 %
    ferr: Dict[int, np.ndarray]  # counts (drive 0x60F4 if mapped, else cmd - pos)
    di: Dict[int, np.ndarray]
    aborted: bool = False
    abort_reason: str = ""


class PlayHandle(Protocol):
    def done(self) -> bool: ...
    def wait(self, timeout: Optional[float] = None) -> Capture: ...
    def abort(self, reason: str = "user") -> None: ...  # controlled decel, then hold


class MotionBus(Protocol):
    """Owns the EtherCAT master and a real-time cyclic thread.

    The real-time side does: CiA402 state machine, CSP target playback,
    soft-limit / max-step / limit-input / following-error / WKC checks,
    a host heartbeat watchdog, and lossless capture. On any trip it stops
    playback with a controlled ramp (or holds position if no motion), latches
    stop_reason, and refuses new motion until clear_stop().
    """

    def list_interfaces(self) -> List[NetInterface]: ...
    def scan(self, ifname: str) -> List[SlaveInfo]: ...
    def open(self, ifname: str, slaves: Sequence[SlaveConfig], cycle_us: int = 1000) -> None: ...
    def close(self) -> None: ...  # disables drives first
    def snapshot(self) -> BusSnapshot: ...

    def sdo_read(self, slave: int, index: int, sub: int, size: int) -> bytes: ...
    def sdo_write(self, slave: int, index: int, sub: int, data: bytes) -> None: ...

    def enable(self, slave: int) -> None: ...  # blocks until operation enabled or raises
    def disable(self, slave: int) -> None: ...
    def fault_reset(self, slave: int) -> None: ...
    def stop_all(self, reason: str = "user") -> None: ...  # latches
    def clear_stop(self) -> None: ...

    def set_soft_limits(self, slave: int, min_counts: Optional[float], max_counts: Optional[float]) -> None: ...
    def set_limit_inputs(self, slave: int, inputs: Sequence[LimitInput]) -> None: ...
    def set_ferr_trip(self, slave: int, counts: float) -> None: ...

    def play(
        self,
        trajectories: Dict[int, np.ndarray],
        pre_s: float = 0.1,
        post_s: float = 0.3,
        capture_slaves: Optional[Sequence[int]] = None,
    ) -> PlayHandle:
        """Play per-cycle absolute position targets (counts) on several drives,
        all starting on the same cycle. Each array's first sample must be within
        1 count of that drive's current command. Captures every cycle from
        pre_s before the first sample to post_s after the last."""
        ...

    def capture(self, seconds: float, slaves: Optional[Sequence[int]] = None) -> Capture: ...
    def heartbeat(self) -> None: ...  # call >= 5 Hz while drives are enabled


# ---------------------------------------------------------------------------
# Service level (axis units) - what the HTTP server calls
# ---------------------------------------------------------------------------


@dataclass
class AxisSetup:
    name: str  # "X", "Y", "Z", "A", ... unique
    slave: int
    unit: Literal["mm", "deg"] = "mm"
    counts_per_unit: float = 13107.2
    direction: int = 1  # +1 or -1
    # Travel the app may use, relative to the position where the axis was
    # when the session was armed (no homing needed). Both >= 0.
    travel_neg: float = 10.0
    travel_pos: float = 10.0
    max_vel: float = 100.0  # unit/s
    max_accel: float = 2000.0  # unit/s^2
    max_jerk: float = 50000.0  # unit/s^3
    vertical: bool = False  # gravity-loaded (Z): only positive-first moves, gravity-aware rest stats
    limit_inputs: List[LimitInput] = field(default_factory=list)
    ferr_trip: float = 0.5  # unit; host trip, in addition to the drive's 0x6065
    stimulus: Dict[str, float] = field(default_factory=dict)  # stroke, feed, cycles overrides


@dataclass
class MachineSetup:
    name: str = "Untitled machine"
    interface: str = ""
    cycle_us: int = 1000
    axes: List[AxisSetup] = field(default_factory=list)
    source: str = ""  # "manual" | path of an imported LinuxCNC INI


@dataclass
class TuneRequest:
    axes: List[str]
    mode: Literal["sequential", "simultaneous"] = "sequential"
    profile: Literal["conservative", "balanced", "aggressive"] = "balanced"
    dry_run: bool = False
    options: Dict[str, Any] = field(default_factory=dict)  # OneClickConfig overrides


Event = Dict[str, Any]  # {"type": "...", ...}; see ARCHITECTURE.md "Events"


class Service(Protocol):
    def subscribe(self, cb: Callable[[Event], None]) -> Callable[[], None]: ...

    # bus
    def interfaces(self) -> List[Dict[str, Any]]: ...
    def scan(self, interface: str) -> List[Dict[str, Any]]: ...
    def connect(self, setup: MachineSetup) -> None: ...
    def disconnect(self) -> None: ...
    def status(self) -> Dict[str, Any]: ...  # same shape as the "state" event

    # setup
    def get_setup(self) -> MachineSetup: ...
    def put_setup(self, setup: MachineSetup) -> List[str]: ...  # returns validation warnings
    def import_linuxcnc(self, ini_path: str) -> MachineSetup: ...

    # manual control
    def arm(self, axis: str) -> None: ...  # enable + record session origin for travel window
    def disarm(self, axis: str) -> None: ...
    def jog(self, axis: str, distance: float, speed: Optional[float] = None) -> None: ...
    def stop(self) -> None: ...
    def clear_stop(self) -> None: ...

    # drive parameters
    def read_params(self, axis: str) -> Dict[str, Any]: ...  # {"params": {...}, "schema": [...]}
    def write_params(self, axis: str, values: Dict[str, float]) -> Dict[str, Any]: ...
    def list_backups(self, axis: str) -> List[Dict[str, Any]]: ...
    def restore_backup(self, axis: str, backup_id: str) -> Dict[str, Any]: ...

    # tuning
    def start_tune(self, req: TuneRequest) -> str: ...  # run id
    def cancel_tune(self) -> None: ...
    def list_runs(self) -> List[Dict[str, Any]]: ...
    def get_run(self, run_id: str) -> Dict[str, Any]: ...
    def test_move(self, axes: List[str]) -> Dict[str, Any]: ...  # one stimulus + metrics + traces
