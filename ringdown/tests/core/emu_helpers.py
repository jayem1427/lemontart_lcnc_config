"""Helpers for the tests that run the real SOEM path against the emulated
EtherCAT segment (``core/tests/emu/rd_esc_emu.c``, built as
``core/build/libringdown_rt_emu.so``)."""

from __future__ import annotations

import ctypes as C
import os
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
_NAME = "libringdown_rt_emu.so"
# $RINGDOWN_RT_EMU_LIB, the developer build (core/build.sh), or the build
# directory the installer (packaging/install.sh) leaves behind.
_CANDIDATES = [
    Path(os.environ["RINGDOWN_RT_EMU_LIB"]) if os.environ.get("RINGDOWN_RT_EMU_LIB") else None,
    ROOT / "core" / "build" / _NAME,
    Path(os.environ.get("RINGDOWN_PREFIX", str(Path.home() / ".local" / "lib" / "ringdown"))) / "build" / _NAME,
]
EMU_LIB = next((p for p in _CANDIDATES if p is not None and p.exists()), ROOT / "core" / "build" / _NAME)
EMU_IF = "emu0"
MAX = 8

DROP_PD, DROP_MBX_REPLY, DROP_MBX_REQUEST = 0, 1, 2
AL_INIT, AL_PREOP, AL_SAFEOP, AL_OP = 1, 2, 4, 8
CIA_SOD, CIA_READY, CIA_ON, CIA_OE, CIA_FAULT = range(5)


class EmuStats(C.Structure):
    _fields_ = [
        ("frames", C.c_int64),
        ("dropped_frames", C.c_int64),
        ("pd_frames", C.c_int64),
        ("pd_gap_max_ns", C.c_int64),
        ("pd_late", C.c_int64),
        ("mbx_datagrams", C.c_int64),
        ("mbx_from_pd_thread", C.c_int64),
        ("sdo_requests", C.c_int64),
        ("sdo_repeats", C.c_int64),
        ("wd_trips", C.c_int64),
        ("pd_thread_id", C.c_int64),
        ("n_slaves", C.c_int32),
        ("socket_open", C.c_int32),
        ("al_state", C.c_int32 * MAX),
        ("al_code", C.c_int32 * MAX),
        ("cia_state", C.c_int32 * MAX),
        ("controlword", C.c_int32 * MAX),
        ("target", C.c_int32 * MAX),
        ("position", C.c_int32 * MAX),
        ("sync0_active", C.c_int32 * MAX),
        ("sync0_cycle_ns", C.c_int32 * MAX),
        ("sync0_shift_ns", C.c_int32 * MAX),
        ("max_target_step", C.c_int32 * MAX),
        ("enables", C.c_int32 * MAX),
    ]


class Emu:
    """Control side of the emulated segment."""

    def __init__(self, lib: C.CDLL) -> None:
        self._lib = lib
        lib.rd_emu_reset.argtypes = [C.c_int]
        lib.rd_emu_reset.restype = None
        lib.rd_emu_set.argtypes = [C.c_int, C.c_char_p, C.c_int64]
        lib.rd_emu_set.restype = C.c_int
        lib.rd_emu_drop.argtypes = [C.c_int, C.c_int]
        lib.rd_emu_drop.restype = None
        lib.rd_emu_get_stats.argtypes = [C.POINTER(EmuStats)]
        lib.rd_emu_get_stats.restype = None
        lib.rd_emu_stats_size.restype = C.c_int
        assert lib.rd_emu_stats_size() == C.sizeof(EmuStats), "EmuStats does not match rd_esc_emu.h"

    def reset(self, n_slaves: int = 4) -> None:
        self._lib.rd_emu_reset(n_slaves)

    def set(self, name: str, value: int, slave: Optional[int] = None) -> None:
        if self._lib.rd_emu_set(-1 if slave is None else slave, name.encode(), int(value)) != 0:
            raise KeyError(name)

    def drop(self, kind: int, count: int) -> None:
        self._lib.rd_emu_drop(kind, count)

    def stats(self) -> EmuStats:
        out = EmuStats()
        self._lib.rd_emu_get_stats(C.byref(out))
        return out
