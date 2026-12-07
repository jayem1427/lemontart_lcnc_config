"""ctypes binding to the real-time core (``libringdown_rt``): ``RtBus``.

``RtBus`` implements ``contracts.MotionBus``. All the per-cycle work happens in
the C library's cyclic thread; this file only converts between the contract
dataclasses / numpy arrays and the C structs in ``core/include/ringdown_rt.h``.
No Python code runs per sample.

Library lookup: ``$RINGDOWN_RT_LIB`` (a file path), else ``ringdown/lib/``.
Build it with ``ringdown/core/build.sh``.

Beyond the contract, ``RtBus`` has a few extras the service may use:
``quick_stop``, ``set_max_step``, ``set_stop_decel``, ``set_limit_creep``,
``version`` and the simulator calls ``sim_set_limit_switch``,
``sim_clear_limit_switches``, ``sim_set_param``, ``sim_get_param``,
``sim_drop_frames``.

Heartbeat: ``PlayHandle.wait()``, ``capture()`` and ``enable()`` feed the
core's host watchdog while they block (the calling thread is alive and
waiting on the bus). Everywhere else the caller must call ``heartbeat()`` at
5 Hz or more while a drive is enabled.
"""

from __future__ import annotations

import ctypes as C
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

import numpy as np

from ..contracts import (
    AxisSnapshot,
    BusSnapshot,
    Capture,
    LimitInput,
    NetInterface,
    PdoEntry,
    SlaveConfig,
    SlaveInfo,
)

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

RD_OK = 0
RD_ERR_ARG = -1
RD_ERR_STATE = -2
RD_ERR_TIMEOUT = -3
RD_ERR_IO = -4
RD_ERR_REFUSED = -5
RD_ERR_STOPPED = -6
RD_ERR_NOMEM = -7
RD_ERR_SDO = -8
RD_ERR_FAULT = -9
RD_ERR_UNSUPPORTED = -10


class RtBusError(RuntimeError):
    """The core refused or failed a request. ``code`` is the C rd_status."""

    def __init__(self, message: str, code: int = RD_ERR_STATE) -> None:
        super().__init__(message)
        self.code = code


class MotionRefused(RtBusError):
    """A safety check refused the move (first sample, step, soft limit, limit input)."""


class StopLatched(RtBusError):
    """A stop is latched: ``clear_stop()`` first."""


class SdoError(RtBusError):
    """SDO abort or mailbox failure."""


class BusTimeout(RtBusError, TimeoutError):
    """The drive or the bus did not get there in time."""


_ERROR_CLASS = {
    RD_ERR_REFUSED: MotionRefused,
    RD_ERR_STOPPED: StopLatched,
    RD_ERR_SDO: SdoError,
    RD_ERR_TIMEOUT: BusTimeout,
}

# --------------------------------------------------------------------------
# C structs (must match core/include/ringdown_rt.h; checked with rd_sizeof)
# --------------------------------------------------------------------------

RD_ABI_VERSION = 1
RD_MAX_SLAVES = 16
RD_MAX_PDO_ENTRIES = 24
RD_MAX_LIMIT_INPUTS = 8
RD_MAX_STARTUP_SDO_BYTES = 32
RD_NAME_LEN = 128
RD_REASON_LEN = 160

_ROLES = {
    "": 0,
    "controlword": 1,
    "target_position": 2,
    "modes_of_operation": 3,
    "torque_offset": 4,
    "statusword": 16,
    "position_actual": 17,
    "velocity_actual": 18,
    "torque_actual": 19,
    "following_error": 20,
    "digital_inputs": 21,
    "modes_display": 22,
}
_RX_ROLES = {"", "controlword", "target_position", "modes_of_operation", "torque_offset"}
_SIDES = {"neg": 0, "pos": 1, "both": 2}
_AL_STATES = {1: "INIT", 2: "PREOP", 3: "BOOT", 4: "SAFEOP", 8: "OP"}


class _PdoEntry(C.Structure):
    _fields_ = [("index", C.c_uint16), ("subindex", C.c_uint8), ("bits", C.c_uint8), ("role", C.c_int32)]


class _StartupSdo(C.Structure):
    _fields_ = [
        ("index", C.c_uint16),
        ("subindex", C.c_uint8),
        ("size", C.c_uint8),
        ("data", C.c_uint8 * RD_MAX_STARTUP_SDO_BYTES),
    ]


class _LimitInput(C.Structure):
    _fields_ = [("bit", C.c_uint8), ("active_high", C.c_uint8), ("side", C.c_uint8), ("reserved", C.c_uint8)]


class _SlaveConfig(C.Structure):
    _fields_ = [
        ("position", C.c_int32),
        ("n_rx", C.c_int32),
        ("n_tx", C.c_int32),
        ("n_startup_sdos", C.c_int32),
        ("rx", _PdoEntry * RD_MAX_PDO_ENTRIES),
        ("tx", _PdoEntry * RD_MAX_PDO_ENTRIES),
        ("startup_sdos", C.POINTER(_StartupSdo)),
        ("dc_sync0_shift_ns", C.c_int32),
        ("n_limit_inputs", C.c_int32),
        ("limit_inputs", _LimitInput * RD_MAX_LIMIT_INPUTS),
        ("has_soft_min", C.c_int32),
        ("has_soft_max", C.c_int32),
        ("soft_min_counts", C.c_double),
        ("soft_max_counts", C.c_double),
        ("max_step_counts", C.c_double),
        ("ferr_trip_counts", C.c_double),
        ("stop_decel_counts_s2", C.c_double),
    ]


class _OpenOptions(C.Structure):
    _fields_ = [
        ("struct_size", C.c_uint32),
        ("cycle_us", C.c_int32),
        ("rt_priority", C.c_int32),
        ("cpu_affinity", C.c_int32),
        ("lock_memory", C.c_int32),
        ("heartbeat_timeout_ms", C.c_int32),
        ("wkc_error_limit", C.c_int32),
        ("limit_debounce_cycles", C.c_int32),
        ("ferr_delay_cycles", C.c_int32),
        ("dc_enable", C.c_int32),
        ("dc_lock_window_ns", C.c_int32),
        ("dc_lock_timeout_ms", C.c_int32),
        ("state_timeout_ms", C.c_int32),
        ("sim_fast", C.c_int32),
        ("reserved", C.c_int32 * 8),
    ]


class _InterfaceInfo(C.Structure):
    _fields_ = [
        ("name", C.c_char * RD_NAME_LEN),
        ("description", C.c_char * RD_NAME_LEN),
        ("mac", C.c_char * 24),
        ("is_sim", C.c_int32),
    ]


class _SlaveInfo(C.Structure):
    _fields_ = [
        ("position", C.c_int32),
        ("vendor_id", C.c_uint32),
        ("product_code", C.c_uint32),
        ("revision", C.c_uint32),
        ("serial", C.c_uint32),
        ("has_dc", C.c_int32),
        ("al_state", C.c_int32),
        ("name", C.c_char * 64),
    ]


class _AxisSnapshot(C.Structure):
    _fields_ = [
        ("position", C.c_int32),
        ("enabled", C.c_int32),
        ("fault", C.c_int32),
        ("busy", C.c_int32),
        ("tracking", C.c_int32),
        ("limit_neg", C.c_int32),
        ("limit_pos", C.c_int32),
        ("modes_display", C.c_int32),
        ("statusword", C.c_uint32),
        ("controlword", C.c_uint32),
        ("di_word", C.c_uint32),
        ("pos_counts", C.c_int32),
        ("torque_raw", C.c_int32),
        ("ferr_counts", C.c_int32),
        ("cmd_counts", C.c_double),
        ("vel_counts_s", C.c_double),
        ("last_error", C.c_char * RD_REASON_LEN),
    ]


class _BusSnapshot(C.Structure):
    _fields_ = [
        ("open", C.c_int32),
        ("in_op", C.c_int32),
        ("sim", C.c_int32),
        ("cycle_us", C.c_int32),
        ("cycle_count", C.c_int64),
        ("wkc_ok", C.c_int32),
        ("wkc", C.c_int32),
        ("wkc_expected", C.c_int32),
        ("rt_scheduled", C.c_int32),
        ("memory_locked", C.c_int32),
        ("dc_active", C.c_int32),
        ("wkc_errors", C.c_int64),
        ("overruns", C.c_int64),
        ("jitter_us_max", C.c_double),
        ("jitter_us_rms", C.c_double),
        ("jitter_us_max_ever", C.c_double),
        ("exec_us_max", C.c_double),
        ("dc_error_ns", C.c_double),
        ("stop_latched", C.c_int32),
        ("stop_code", C.c_int32),
        ("play_active", C.c_int32),
        ("n_axes", C.c_int32),
        ("heartbeat_age_ms", C.c_int64),
        ("stop_reason", C.c_char * RD_REASON_LEN),
        ("rt_note", C.c_char * RD_REASON_LEN),
        ("axes", _AxisSnapshot * RD_MAX_SLAVES),
    ]


class _PlayStatus(C.Structure):
    _fields_ = [
        ("state", C.c_int32),
        ("aborted", C.c_int32),
        ("n_capture_slaves", C.c_int32),
        ("reserved", C.c_int32),
        ("rows", C.c_int64),
        ("pre_rows", C.c_int64),
        ("run_rows", C.c_int64),
        ("post_rows", C.c_int64),
        ("first_cycle", C.c_int64),
        ("last_cycle", C.c_int64),
        ("capture_slaves", C.c_int32 * RD_MAX_SLAVES),
        ("abort_reason", C.c_char * RD_REASON_LEN),
    ]


_SIZE_CHECK = (
    (0, _SlaveConfig),
    (1, _OpenOptions),
    (2, _BusSnapshot),
    (3, _AxisSnapshot),
    (4, _PlayStatus),
    (5, _InterfaceInfo),
    (6, _SlaveInfo),
    (7, _StartupSdo),
)

RD_PLAY_DONE = 2

# --------------------------------------------------------------------------
# Library loading
# --------------------------------------------------------------------------

_LIB_NAMES = ("libringdown_rt.so", "ringdown_rt.dll", "libringdown_rt.dll", "libringdown_rt.dylib")


def find_library() -> Path:
    """Path of the compiled core, or raise with instructions."""
    env = os.environ.get("RINGDOWN_RT_LIB")
    if env:
        path = Path(env).expanduser()
        if not path.is_file():
            raise RtBusError(f"RINGDOWN_RT_LIB points to {path}, which is not a file", RD_ERR_IO)
        return path
    lib_dir = Path(__file__).resolve().parent.parent / "lib"
    for name in _LIB_NAMES:
        candidate = lib_dir / name
        if candidate.is_file():
            return candidate
    raise RtBusError(
        f"The real-time core is not built: no libringdown_rt in {lib_dir}. "
        "Build it with ringdown/core/build.sh (needs cmake and a C compiler), "
        "or set RINGDOWN_RT_LIB to the library file.",
        RD_ERR_IO,
    )


_lib_lock = threading.Lock()
_libs: Dict[str, C.CDLL] = {}


def _declare(lib: C.CDLL) -> None:
    p = C.c_void_p
    i32p = C.POINTER(C.c_int32)
    dp = C.POINTER(C.c_double)
    sig = {
        "rd_version": (C.c_char_p, []),
        "rd_abi_version": (C.c_int, []),
        "rd_has_ethercat": (C.c_int, []),
        "rd_last_error": (C.c_char_p, []),
        "rd_sizeof": (C.c_int, [C.c_int]),
        "rd_list_interfaces": (C.c_int, [C.POINTER(_InterfaceInfo), C.c_int]),
        "rd_scan": (C.c_int, [C.c_char_p, C.POINTER(_SlaveInfo), C.c_int]),
        "rd_default_options": (None, [C.POINTER(_OpenOptions)]),
        "rd_open": (p, [C.c_char_p, C.POINTER(_SlaveConfig), C.c_int, C.POINTER(_OpenOptions)]),
        "rd_close": (None, [p]),
        "rd_snapshot": (C.c_int, [p, C.POINTER(_BusSnapshot)]),
        "rd_heartbeat": (C.c_int, [p]),
        "rd_sdo_read": (C.c_int, [p, C.c_int, C.c_uint16, C.c_uint8, C.c_void_p, C.POINTER(C.c_int)]),
        "rd_sdo_write": (C.c_int, [p, C.c_int, C.c_uint16, C.c_uint8, C.c_void_p, C.c_int]),
        "rd_enable": (C.c_int, [p, C.c_int, C.c_int]),
        "rd_disable": (C.c_int, [p, C.c_int, C.c_int]),
        "rd_fault_reset": (C.c_int, [p, C.c_int, C.c_int]),
        "rd_quick_stop": (C.c_int, [p, C.c_int]),
        "rd_stop_all": (C.c_int, [p, C.c_char_p]),
        "rd_clear_stop": (C.c_int, [p]),
        "rd_set_soft_limits": (C.c_int, [p, C.c_int, C.c_int, C.c_double, C.c_int, C.c_double]),
        "rd_set_limit_inputs": (C.c_int, [p, C.c_int, C.POINTER(_LimitInput), C.c_int]),
        "rd_set_ferr_trip": (C.c_int, [p, C.c_int, C.c_double]),
        "rd_set_max_step": (C.c_int, [p, C.c_int, C.c_double]),
        "rd_set_stop_decel": (C.c_int, [p, C.c_int, C.c_double]),
        "rd_set_limit_creep": (C.c_int, [p, C.c_int, C.c_double, C.c_double]),
        "rd_play": (
            C.c_int,
            [p, i32p, C.POINTER(dp), C.POINTER(C.c_int64), C.c_int, C.c_double, C.c_double, i32p, C.c_int,
             C.POINTER(C.c_int64)],
        ),
        "rd_play_status_get": (C.c_int, [p, C.c_int64, C.POINTER(_PlayStatus)]),
        "rd_play_wait": (C.c_int, [p, C.c_int64, C.c_int]),
        "rd_play_abort": (C.c_int, [p, C.c_int64, C.c_char_p]),
        "rd_play_read": (
            C.c_int64,
            [p, C.c_int64, C.c_int, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p,
             C.c_int64],
        ),
        "rd_play_free": (C.c_int, [p, C.c_int64]),
        "rd_sim_set_limit_switch": (C.c_int, [p, C.c_int, C.c_int, C.c_int, C.c_double, C.c_double, C.c_int]),
        "rd_sim_clear_limit_switches": (C.c_int, [p, C.c_int]),
        "rd_sim_set_param": (C.c_int, [p, C.c_int, C.c_char_p, C.c_double]),
        "rd_sim_get_param": (C.c_int, [p, C.c_int, C.c_char_p, dp]),
        "rd_sim_drop_frames": (C.c_int, [p, C.c_int]),
    }
    for name, (restype, argtypes) in sig.items():
        fn = getattr(lib, name)
        fn.restype = restype
        fn.argtypes = argtypes


def load_library(path: Optional[os.PathLike] = None) -> C.CDLL:
    """Load (once per path) and check the core library."""
    lib_path = Path(path) if path else find_library()
    key = str(lib_path.resolve())
    with _lib_lock:
        if key in _libs:
            return _libs[key]
        try:
            lib = C.CDLL(key)
        except OSError as exc:
            raise RtBusError(f"Could not load {lib_path}: {exc}", RD_ERR_IO) from exc
        try:
            _declare(lib)
        except AttributeError as exc:
            raise RtBusError(f"{lib_path} is not a matching libringdown_rt (rebuild it): {exc}", RD_ERR_IO) from exc
        abi = lib.rd_abi_version()
        if abi != RD_ABI_VERSION:
            raise RtBusError(
                f"{lib_path} has ABI version {abi}, this binding needs {RD_ABI_VERSION}: rebuild the core "
                "(ringdown/core/build.sh)",
                RD_ERR_IO,
            )
        for which, struct in _SIZE_CHECK:
            if lib.rd_sizeof(which) != C.sizeof(struct):
                raise RtBusError(
                    f"{lib_path}: struct {struct.__name__} is {lib.rd_sizeof(which)} bytes in the library and "
                    f"{C.sizeof(struct)} in rt.py. Rebuild the core (ringdown/core/build.sh).",
                    RD_ERR_IO,
                )
        _libs[key] = lib
        return lib


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


# --------------------------------------------------------------------------
# Play handle
# --------------------------------------------------------------------------


class RtPlayHandle:
    """Result of ``RtBus.play``: implements ``contracts.PlayHandle``."""

    def __init__(self, bus: "RtBus", play_id: int, dt: float) -> None:
        self._bus = bus
        self._id = play_id
        self._dt = dt
        self._capture: Optional[Capture] = None
        self._lock = threading.Lock()

    def done(self) -> bool:
        if self._capture is not None:
            return True
        return self._bus._play_state(self._id) == RD_PLAY_DONE

    def wait(self, timeout: Optional[float] = None) -> Capture:
        """Block until the move and its post-capture are over, return the capture.

        A stop or abort does not raise: the capture comes back with
        ``aborted=True`` and the reason. Raises ``TimeoutError`` (``BusTimeout``)
        if it is still running after ``timeout`` seconds; the move carries on.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            while self._capture is None:
                self._bus.heartbeat()  # this thread is alive and waiting on the bus
                if self._bus._play_wait(self._id, 50):
                    self._capture = self._bus._play_collect(self._id, self._dt)
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    raise BusTimeout("the move is still running", RD_ERR_TIMEOUT)
            return self._capture

    def abort(self, reason: str = "user") -> None:
        """Controlled decel ramp, then hold. Does not latch a stop."""
        if self._capture is None:
            self._bus._play_abort(self._id, reason)

    def __del__(self) -> None:  # best effort: free the C-side buffers of a result nobody read
        try:
            if self._capture is None and self._bus.is_open and self._bus._play_state(self._id) == RD_PLAY_DONE:
                self._bus._play_free(self._id)
        except Exception:  # noqa: BLE001 - never raise from a finalizer
            pass


# --------------------------------------------------------------------------
# The bus
# --------------------------------------------------------------------------


class RtBus:
    """``contracts.MotionBus`` on the C real-time core.

    Parameters are real-time settings for ``open``; the defaults suit a
    PREEMPT_RT Linux machine and fall back gracefully without permissions
    (see ``snapshot_extra()["rt_note"]`` and docs/PERMISSIONS.md).
    """

    def __init__(
        self,
        lib_path: Optional[os.PathLike] = None,
        *,
        rt_priority: int = 80,
        cpu_affinity: int = -1,
        lock_memory: bool = True,
        heartbeat_timeout_ms: int = 500,
        sim_fast: bool = False,
        options: Optional[Dict[str, int]] = None,
    ) -> None:
        self._lib = load_library(lib_path)
        self._handle: Optional[int] = None
        self._ifname = ""
        self._cycle_us = 1000
        self._positions: List[int] = []
        self._open_kwargs = {
            "rt_priority": int(rt_priority),
            "cpu_affinity": int(cpu_affinity),
            "lock_memory": 1 if lock_memory else 0,
            "heartbeat_timeout_ms": int(heartbeat_timeout_ms),
            "sim_fast": 1 if sim_fast else 0,
        }
        if options:
            self._open_kwargs.update({k: int(v) for k, v in options.items()})
        # close() must not free the handle under a call in another thread
        self._cv = threading.Condition()
        self._in_flight = 0
        self._closing = False

    # -- plumbing -----------------------------------------------------------

    def _error(self, rc: int, fallback: str = "") -> RtBusError:
        message = _text(self._lib.rd_last_error() or b"") or fallback or f"error {rc}"
        return _ERROR_CLASS.get(rc, RtBusError)(message, rc)

    def _check(self, rc: int) -> None:
        if rc != RD_OK:
            raise self._error(rc)

    @contextmanager
    def _use(self) -> Iterator[int]:
        with self._cv:
            if self._handle is None or self._closing:
                raise RtBusError("the bus is not open", RD_ERR_STATE)
            self._in_flight += 1
            handle = self._handle
        try:
            yield handle
        finally:
            with self._cv:
                self._in_flight -= 1
                self._cv.notify_all()

    @property
    def is_open(self) -> bool:
        return self._handle is not None and not self._closing

    @property
    def cycle_us(self) -> int:
        return self._cycle_us

    def version(self) -> str:
        return _text(self._lib.rd_version())

    def has_ethercat(self) -> bool:
        return bool(self._lib.rd_has_ethercat())

    # -- discovery ----------------------------------------------------------

    def list_interfaces(self) -> List[NetInterface]:
        buf = (_InterfaceInfo * 64)()
        n = self._lib.rd_list_interfaces(buf, 64)
        return [
            NetInterface(
                name=_text(buf[i].name),
                description=_text(buf[i].description),
                mac=_text(buf[i].mac),
                is_sim=bool(buf[i].is_sim),
            )
            for i in range(max(n, 0))
        ]

    def scan(self, ifname: str) -> List[SlaveInfo]:
        buf = (_SlaveInfo * 200)()
        n = self._lib.rd_scan(ifname.encode(), buf, 200)
        if n < 0:
            raise self._error(n)
        return [
            SlaveInfo(
                position=buf[i].position,
                name=_text(buf[i].name),
                vendor_id=buf[i].vendor_id,
                product_code=buf[i].product_code,
                revision=buf[i].revision,
                serial=buf[i].serial,
                has_dc=bool(buf[i].has_dc),
                state=_AL_STATES.get(buf[i].al_state & 0x0F, "?"),
            )
            for i in range(n)
        ]

    # -- lifetime -----------------------------------------------------------

    @staticmethod
    def _pdo_entries(entries: Sequence[PdoEntry], rx: bool, position: int, out) -> int:
        if len(entries) > RD_MAX_PDO_ENTRIES:
            raise ValueError(f"slave {position}: at most {RD_MAX_PDO_ENTRIES} PDO entries per direction")
        for k, entry in enumerate(entries):
            role = entry.role or ""
            if role not in _ROLES or (role in _RX_ROLES) != rx and role != "":
                kind = "RxPDO" if rx else "TxPDO"
                raise ValueError(f"slave {position}: role {role!r} is not a known {kind} role")
            out[k].index = int(entry.index)
            out[k].subindex = int(entry.subindex)
            out[k].bits = int(entry.bits)
            out[k].role = _ROLES[role]
        return len(entries)

    @staticmethod
    def _limit_struct(inputs: Sequence[LimitInput], position: int):
        if len(inputs) > RD_MAX_LIMIT_INPUTS:
            raise ValueError(f"slave {position}: at most {RD_MAX_LIMIT_INPUTS} limit inputs")
        arr = (_LimitInput * RD_MAX_LIMIT_INPUTS)()
        for k, lim in enumerate(inputs):
            if lim.side not in _SIDES:
                raise ValueError(f"slave {position}: limit side must be neg, pos or both, not {lim.side!r}")
            if not 0 <= int(lim.bit) <= 31:
                raise ValueError(f"slave {position}: limit input bit {lim.bit} out of range")
            arr[k].bit = int(lim.bit)
            arr[k].active_high = 1 if lim.active_high else 0
            arr[k].side = _SIDES[lim.side]
        return arr

    def open(self, ifname: str, slaves: Sequence[SlaveConfig], cycle_us: int = 1000) -> None:
        if self._handle is not None:
            raise RtBusError("the bus is already open: close() first", RD_ERR_STATE)
        if not slaves:
            raise ValueError("open() needs at least one SlaveConfig")
        if len(slaves) > RD_MAX_SLAVES:
            raise ValueError(f"at most {RD_MAX_SLAVES} drives")
        cfgs = (_SlaveConfig * len(slaves))()
        keep = []  # startup SDO arrays must outlive rd_open
        for i, sc in enumerate(slaves):
            c = cfgs[i]
            c.position = int(sc.position)
            c.n_rx = self._pdo_entries(sc.rx_pdos, True, sc.position, c.rx)
            c.n_tx = self._pdo_entries(sc.tx_pdos, False, sc.position, c.tx)
            if sc.startup_sdos:
                sdos = (_StartupSdo * len(sc.startup_sdos))()
                for k, item in enumerate(sc.startup_sdos):
                    index, sub, data = int(item[0]), int(item[1]), bytes(item[-1])
                    if not 1 <= len(data) <= RD_MAX_STARTUP_SDO_BYTES:
                        raise ValueError(
                            f"slave {sc.position}: startup SDO 0x{index:04X}:{sub:02X} must be "
                            f"1..{RD_MAX_STARTUP_SDO_BYTES} bytes"
                        )
                    sdos[k].index = index
                    sdos[k].subindex = sub
                    sdos[k].size = len(data)
                    C.memmove(sdos[k].data, data, len(data))
                keep.append(sdos)
                c.startup_sdos = C.cast(sdos, C.POINTER(_StartupSdo))
                c.n_startup_sdos = len(sc.startup_sdos)
            c.dc_sync0_shift_ns = int(sc.dc_sync0_shift_ns)
            c.limit_inputs = self._limit_struct(sc.limit_inputs, sc.position)
            c.n_limit_inputs = len(sc.limit_inputs)
            c.has_soft_min = 0 if sc.soft_min_counts is None else 1
            c.has_soft_max = 0 if sc.soft_max_counts is None else 1
            c.soft_min_counts = float(sc.soft_min_counts or 0.0)
            c.soft_max_counts = float(sc.soft_max_counts or 0.0)
            c.max_step_counts = float(sc.max_step_counts)
            c.ferr_trip_counts = float(sc.ferr_trip_counts)
            c.stop_decel_counts_s2 = float(getattr(sc, "stop_decel_counts_s2", 0.0) or 0.0)
        opt = _OpenOptions()
        self._lib.rd_default_options(C.byref(opt))
        opt.cycle_us = int(cycle_us)
        for key, value in self._open_kwargs.items():
            if not hasattr(opt, key):
                raise ValueError(f"unknown core option {key!r}")
            setattr(opt, key, value)
        handle = self._lib.rd_open(ifname.encode(), cfgs, len(slaves), C.byref(opt))
        del keep
        if not handle:
            raise self._error(RD_ERR_IO, f"could not open {ifname}")
        with self._cv:
            self._handle = handle
            self._closing = False
            self._ifname = ifname
            self._cycle_us = int(cycle_us)
            self._positions = [int(sc.position) for sc in slaves]

    def close(self) -> None:
        """Stop motion, disable every drive, leave OP, release the adapter."""
        with self._cv:
            if self._handle is None or self._closing:
                return
            self._closing = True
            while self._in_flight:
                self._cv.wait(0.05)
            handle = self._handle
        try:
            self._lib.rd_close(handle)
        finally:
            with self._cv:
                self._handle = None
                self._closing = False
                self._positions = []

    def __enter__(self) -> "RtBus":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    # -- state --------------------------------------------------------------

    def _raw_snapshot(self) -> Optional[_BusSnapshot]:
        try:
            with self._use() as h:
                snap = _BusSnapshot()
                self._check(self._lib.rd_snapshot(h, C.byref(snap)))
                return snap
        except RtBusError:
            if self._handle is None or self._closing:
                return None
            raise

    def snapshot(self) -> BusSnapshot:
        s = self._raw_snapshot()
        if s is None:
            return BusSnapshot(
                open=False, in_op=False, sim=False, cycle_us=self._cycle_us, cycle_count=0, wkc_ok=False,
                jitter_us_max=0.0, jitter_us_rms=0.0, stop_latched=False, stop_reason="", axes=[],
            )
        axes = []
        for i in range(s.n_axes):
            a = s.axes[i]
            axes.append(
                AxisSnapshot(
                    position=a.position,
                    enabled=bool(a.enabled),
                    fault=bool(a.fault),
                    statusword=a.statusword,
                    cmd_counts=a.cmd_counts,
                    pos_counts=a.pos_counts,
                    vel_counts_s=a.vel_counts_s,
                    torque_raw=a.torque_raw,
                    ferr_counts=a.ferr_counts,
                    di_word=a.di_word,
                    limit_active={"neg": bool(a.limit_neg), "pos": bool(a.limit_pos)},
                    busy=bool(a.busy),
                    last_error=_text(a.last_error),
                )
            )
        return BusSnapshot(
            open=bool(s.open),
            in_op=bool(s.in_op),
            sim=bool(s.sim),
            cycle_us=s.cycle_us,
            cycle_count=s.cycle_count,
            wkc_ok=bool(s.wkc_ok),
            jitter_us_max=s.jitter_us_max,
            jitter_us_rms=s.jitter_us_rms,
            stop_latched=bool(s.stop_latched),
            stop_reason=_text(s.stop_reason),
            axes=axes,
        )

    def snapshot_extra(self) -> Dict[str, object]:
        """Diagnostics that are not in the contract's BusSnapshot."""
        s = self._raw_snapshot()
        if s is None:
            return {}
        return {
            "rt_scheduled": bool(s.rt_scheduled),
            "memory_locked": bool(s.memory_locked),
            "rt_note": _text(s.rt_note),
            "dc_active": bool(s.dc_active),
            "dc_error_ns": s.dc_error_ns,
            "wkc": s.wkc,
            "wkc_expected": s.wkc_expected,
            "wkc_errors": s.wkc_errors,
            "overruns": s.overruns,
            "jitter_us_max_ever": s.jitter_us_max_ever,
            "exec_us_max": s.exec_us_max,
            "stop_code": s.stop_code,
            "play_active": bool(s.play_active),
            "heartbeat_age_ms": s.heartbeat_age_ms,
            "axes": {
                s.axes[i].position: {
                    "controlword": s.axes[i].controlword,
                    "tracking": bool(s.axes[i].tracking),
                    "modes_display": s.axes[i].modes_display,
                }
                for i in range(s.n_axes)
            },
        }

    def heartbeat(self) -> None:
        with self._use() as h:
            self._lib.rd_heartbeat(h)

    # -- SDO ----------------------------------------------------------------

    def sdo_read(self, slave: int, index: int, sub: int, size: int) -> bytes:
        cap = max(int(size), 1)
        buf = (C.c_uint8 * cap)()
        n = C.c_int(cap)
        with self._use() as h:
            self._check(self._lib.rd_sdo_read(h, int(slave), int(index), int(sub), buf, C.byref(n)))
        return bytes(buf[: n.value])

    def sdo_write(self, slave: int, index: int, sub: int, data: bytes) -> None:
        raw = bytes(data)
        buf = (C.c_uint8 * max(len(raw), 1)).from_buffer_copy(raw or b"\0")
        with self._use() as h:
            self._check(self._lib.rd_sdo_write(h, int(slave), int(index), int(sub), buf, len(raw)))

    # -- drive state ----------------------------------------------------------

    def enable(self, slave: int, timeout: float = 5.0) -> None:
        with self._use() as h:
            self._check(self._lib.rd_enable(h, int(slave), int(timeout * 1000)))

    def disable(self, slave: int, timeout: float = 3.0) -> None:
        with self._use() as h:
            self._check(self._lib.rd_disable(h, int(slave), int(timeout * 1000)))

    def fault_reset(self, slave: int, timeout: float = 2.0) -> None:
        with self._use() as h:
            self._check(self._lib.rd_fault_reset(h, int(slave), int(timeout * 1000)))

    def quick_stop(self, slave: int) -> None:
        """CiA402 quick stop on one drive (its own ramp, ends disabled). Latches a stop."""
        with self._use() as h:
            self._check(self._lib.rd_quick_stop(h, int(slave)))

    def stop_all(self, reason: str = "user") -> None:
        with self._use() as h:
            self._check(self._lib.rd_stop_all(h, (reason or "user").encode("utf-8", "replace")))

    def clear_stop(self) -> None:
        with self._use() as h:
            self._check(self._lib.rd_clear_stop(h))

    # -- limits ---------------------------------------------------------------

    def set_soft_limits(self, slave: int, min_counts: Optional[float], max_counts: Optional[float]) -> None:
        with self._use() as h:
            self._check(
                self._lib.rd_set_soft_limits(
                    h,
                    int(slave),
                    0 if min_counts is None else 1,
                    float(min_counts or 0.0),
                    0 if max_counts is None else 1,
                    float(max_counts or 0.0),
                )
            )

    def set_limit_inputs(self, slave: int, inputs: Sequence[LimitInput]) -> None:
        arr = self._limit_struct(inputs, slave)
        with self._use() as h:
            self._check(self._lib.rd_set_limit_inputs(h, int(slave), arr, len(inputs)))

    def set_ferr_trip(self, slave: int, counts: float) -> None:
        with self._use() as h:
            self._check(self._lib.rd_set_ferr_trip(h, int(slave), float(counts)))

    def set_max_step(self, slave: int, counts_per_cycle: float) -> None:
        with self._use() as h:
            self._check(self._lib.rd_set_max_step(h, int(slave), float(counts_per_cycle)))

    def set_stop_decel(self, slave: int, counts_s2: float) -> None:
        """Decel of the stop ramp. 0 = derive it from the trajectory being played."""
        with self._use() as h:
            self._check(self._lib.rd_set_stop_decel(h, int(slave), float(counts_s2)))

    def set_limit_creep(self, slave: int, step_counts: float, max_distance_counts: float) -> None:
        """Allow a slow move off an active ``both`` limit input (see docs/CORE.md)."""
        with self._use() as h:
            self._check(self._lib.rd_set_limit_creep(h, int(slave), float(step_counts), float(max_distance_counts)))

    # -- motion + capture -----------------------------------------------------

    def play(
        self,
        trajectories: Dict[int, np.ndarray],
        pre_s: float = 0.1,
        post_s: float = 0.3,
        capture_slaves: Optional[Sequence[int]] = None,
    ) -> RtPlayHandle:
        if not trajectories:
            raise ValueError("play() needs at least one trajectory (use capture() to record at rest)")
        return self._start(trajectories, pre_s, post_s, capture_slaves)

    def capture(self, seconds: float, slaves: Optional[Sequence[int]] = None) -> Capture:
        if not seconds > 0:
            raise ValueError("capture() needs a positive duration")
        handle = self._start({}, float(seconds), 0.0, slaves)
        return handle.wait(timeout=float(seconds) + 10.0)

    def _start(
        self,
        trajectories: Dict[int, np.ndarray],
        pre_s: float,
        post_s: float,
        capture_slaves: Optional[Sequence[int]],
    ) -> RtPlayHandle:
        n = len(trajectories)
        arrays = []
        slaves = (C.c_int32 * max(n, 1))()
        ptrs = (C.POINTER(C.c_double) * max(n, 1))()
        lens = (C.c_int64 * max(n, 1))()
        for k, (slave, traj) in enumerate(trajectories.items()):
            arr = np.ascontiguousarray(traj, dtype=np.float64)
            if arr.ndim != 1 or arr.size == 0:
                raise ValueError(f"slave {slave}: the trajectory must be a non-empty 1-D array")
            arrays.append(arr)  # keep alive across the call (the core copies)
            slaves[k] = int(slave)
            ptrs[k] = arr.ctypes.data_as(C.POINTER(C.c_double))
            lens[k] = arr.size
        cap_n = 0
        cap = None
        if capture_slaves is not None:
            cap_list = [int(s) for s in capture_slaves]
            if not cap_list:
                raise ValueError("capture_slaves is empty (None = every drive)")
            cap_n = len(cap_list)
            cap = (C.c_int32 * cap_n)(*cap_list)
        play_id = C.c_int64(0)
        with self._use() as h:
            self._check(
                self._lib.rd_play(h, slaves, ptrs, lens, n, float(pre_s), float(post_s), cap, cap_n, C.byref(play_id))
            )
        del arrays
        return RtPlayHandle(self, play_id.value, self._cycle_us * 1e-6)

    def _play_state(self, play_id: int) -> int:
        st = _PlayStatus()
        with self._use() as h:
            self._check(self._lib.rd_play_status_get(h, play_id, C.byref(st)))
        return st.state

    def _play_wait(self, play_id: int, timeout_ms: int) -> bool:
        with self._use() as h:
            rc = self._lib.rd_play_wait(h, play_id, timeout_ms)
        if rc == RD_OK:
            return True
        if rc == RD_ERR_TIMEOUT:
            return False
        raise self._error(rc)

    def _play_abort(self, play_id: int, reason: str) -> None:
        with self._use() as h:
            self._check(self._lib.rd_play_abort(h, play_id, (reason or "user").encode("utf-8", "replace")))

    def _play_free(self, play_id: int) -> None:
        with self._use() as h:
            self._lib.rd_play_free(h, play_id)

    def _play_collect(self, play_id: int, dt: float) -> Capture:
        st = _PlayStatus()
        with self._use() as h:
            self._check(self._lib.rd_play_status_get(h, play_id, C.byref(st)))
            rows = int(st.rows)
            cap = Capture(
                t=np.arange(rows, dtype=np.float64) * dt,
                cmd={}, pos={}, vel={}, torque={}, ferr={}, di={},
                aborted=bool(st.aborted),
                abort_reason=_text(st.abort_reason),
            )
            for k in range(st.n_capture_slaves):
                slave = int(st.capture_slaves[k])
                cols = [np.zeros(rows, dtype=np.float64) for _ in range(5)]
                di = np.zeros(rows, dtype=np.uint32)
                got = self._lib.rd_play_read(
                    h, play_id, slave, *(c.ctypes.data_as(C.c_void_p) for c in cols), di.ctypes.data_as(C.c_void_p),
                    rows,
                )
                if got != rows:
                    raise self._error(int(got) if got < 0 else RD_ERR_STATE, "capture read failed")
                cap.cmd[slave], cap.pos[slave], cap.vel[slave], cap.torque[slave], cap.ferr[slave] = cols
                cap.di[slave] = di
            self._lib.rd_play_free(h, play_id)
        # Not in the contract, handy for checks: the bus cycle numbers of the first and last row.
        cap.first_cycle = int(st.first_cycle)  # type: ignore[attr-defined]
        cap.last_cycle = int(st.last_cycle)  # type: ignore[attr-defined]
        cap.pre_rows = int(st.pre_rows)  # type: ignore[attr-defined]
        return cap

    # -- simulator only -------------------------------------------------------

    def sim_set_limit_switch(
        self, slave: int, bit: int, lo_counts: float, hi_counts: float, active_level: bool = True, slot: int = 0
    ) -> None:
        """Simulated switch on DI ``bit``: reads ``active_level`` while lo <= position <= hi."""
        with self._use() as h:
            self._check(
                self._lib.rd_sim_set_limit_switch(
                    h, int(slave), int(slot), int(bit), float(lo_counts), float(hi_counts), 1 if active_level else 0
                )
            )

    def sim_clear_limit_switches(self, slave: int) -> None:
        with self._use() as h:
            self._check(self._lib.rd_sim_clear_limit_switches(h, int(slave)))

    def sim_set_param(self, slave: int, name: str, value: float) -> None:
        """Plant parameter of a simulated drive (docs/CORE.md lists them)."""
        with self._use() as h:
            self._check(self._lib.rd_sim_set_param(h, int(slave), name.encode(), float(value)))

    def sim_get_param(self, slave: int, name: str) -> float:
        value = C.c_double(0.0)
        with self._use() as h:
            self._check(self._lib.rd_sim_get_param(h, int(slave), name.encode(), C.byref(value)))
        return value.value

    def sim_drop_frames(self, cycles: int) -> None:
        """Simulate ``cycles`` lost frames (working counter 0)."""
        with self._use() as h:
            self._check(self._lib.rd_sim_drop_frames(h, int(cycles)))


if __name__ == "__main__":  # quick manual check: python -m ringdown.bus.rt
    bus = RtBus()
    print(bus.version())
    for itf in bus.list_interfaces():
        print(f"  {itf.name:28s} {itf.mac:18s} {itf.description}")
    sys.exit(0)
