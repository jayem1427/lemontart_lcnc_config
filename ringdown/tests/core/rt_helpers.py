"""Helpers shared by the real-time core tests (imported as ``rt_helpers``)."""

from __future__ import annotations

import struct
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ringdown.contracts import PdoEntry, SlaveConfig  # noqa: E402

CPR = 131072  # counts per motor revolution (17-bit encoder)


def a6_config(position: int, mode_in_pdo: bool = True, **kw) -> SlaveConfig:
    """The A6-EC mapping used on the Lemontart mill (ethercat-conf.xml), trimmed."""
    rx = [
        PdoEntry(0x6040, 0, 16, "controlword"),
        PdoEntry(0x607A, 0, 32, "target_position"),
    ]
    if mode_in_pdo:
        rx.append(PdoEntry(0x6060, 0, 8, "modes_of_operation"))
    tx = [
        PdoEntry(0x6041, 0, 16, "statusword"),
        PdoEntry(0x6061, 0, 8, "modes_display"),
        PdoEntry(0x6064, 0, 32, "position_actual"),
        PdoEntry(0x606C, 0, 32, "velocity_actual"),
        PdoEntry(0x6077, 0, 16, "torque_actual"),
        PdoEntry(0x60F4, 0, 32, "following_error"),
        PdoEntry(0x2040, 5, 16, "digital_inputs"),
    ]
    return SlaveConfig(position=position, rx_pdos=rx, tx_pdos=tx, **kw)


def smooth_move(start: float, dist: float, seconds: float, cycle_s: float = 0.001, dwell: float = 0.0) -> np.ndarray:
    """Quintic point-to-point move: starts and ends at rest. First sample = start."""
    n = max(int(round(seconds / cycle_s)), 2)
    tau = np.arange(1, n + 1) / n
    x = start + dist * (10 * tau**3 - 15 * tau**4 + 6 * tau**5)
    if dwell > 0:
        x = np.concatenate([x, np.full(int(round(dwell / cycle_s)), x[-1])])
    return np.concatenate([[start], x])


def there_and_back(start: float, dist: float, seconds: float, cycle_s: float = 0.001, dwell: float = 0.1) -> np.ndarray:
    out = smooth_move(start, dist, seconds, cycle_s, dwell)
    back = smooth_move(out[-1], -dist, seconds, cycle_s, dwell)
    return np.concatenate([out, back[1:]])


def wr16(bus, slave: int, index: int, sub: int, value: int) -> None:
    bus.sdo_write(slave, index, sub, struct.pack("<H", int(value)))


def rd16(bus, slave: int, index: int, sub: int) -> int:
    return struct.unpack("<H", bus.sdo_read(slave, index, sub, 2))[0]


def wr32(bus, slave: int, index: int, sub: int, value: int) -> None:
    bus.sdo_write(slave, index, sub, struct.pack("<I", int(value)))


def cmd_of(bus, slave: int) -> float:
    return next(a for a in bus.snapshot().axes if a.position == slave).cmd_counts


def axis_of(bus, slave: int):
    return next(a for a in bus.snapshot().axes if a.position == slave)


def stiffen(bus, slave: int, pos_gain: float = 100.0, speed_gain: float = 100.0) -> None:
    """Gains that track well: position gain, speed gain and 100 % speed feed-forward."""
    wr16(bus, slave, 0x2001, 0x01, round(pos_gain * 10))
    wr16(bus, slave, 0x2001, 0x02, round(speed_gain * 10))
    wr16(bus, slave, 0x2001, 0x14, 1)
    wr16(bus, slave, 0x2001, 0x15, 1000)


def settle(bus, seconds: float = 0.5) -> None:
    bus.capture(seconds)


def sleep_hb(bus, seconds: float) -> None:
    """Sleep while feeding the core's host watchdog, like the service does."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        bus.heartbeat()
        time.sleep(0.02)
    bus.heartbeat()
