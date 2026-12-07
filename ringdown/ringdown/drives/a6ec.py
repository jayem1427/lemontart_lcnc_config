"""StepperOnline A6-EC (AS715N firmware) drive profile.

Ported from the Lemontart mill's ``probe_basic/python/a6_servo_tune.py``,
which has been run on four A6-EC drives. Panel parameter ``Cxx.yy`` maps to
object ``0x20xx`` subindex ``yy + 1``.

Things worth knowing about this drive:

* Every SDO write is stored to EEPROM by the drive itself (C13.10 = 1, the
  factory default). There is no "apply without saving": undo = restore a
  backup. That is why Ringdown backs up the full set before any write.
* C00/C01 gain objects are written with the drive disabled by default
  (``requires_disable``); the engine's ``live_writes`` option skips that.
* Raw digital inputs come from PDO 0x2040:05, bit N-1 = DI N (DI1..DI5).
* No startup SDOs are written. The Lemontart LinuxCNC config also clears the
  drive's DI functions and selects the speed observer at start-up; a tuning
  tool should measure the drive as its owner configured it, and those writes
  would be stored in EEPROM.
* Notch frequency 8000 Hz = that notch is off. The adaptive notch owns
  notches 1 and 2, so the engine only ever places notch 3.
"""

from __future__ import annotations

from typing import Any

from ..contracts import PdoEntry
from .base import DiInput, DriveProfile, ParamDef, TuningMap, standard_cia402_params

VENDOR_ID = 0x00400000
PRODUCT_CODE = 0x00000715
NOTCH_DISABLED_HZ = 8000.0


def _p(key: str, label: str, index: int, sub: int, **kw: Any) -> ParamDef:
    """16-bit unsigned vendor parameter, written with the drive disabled."""
    kw.setdefault("requires_disable", kw.get("writable", True))
    return ParamDef(key=key, label=label, index=index, sub=sub, size=2, **kw)


_PARAMS = [
    _p("stiffness_level", "C00.05 stiffness level", 0x2000, 0x06, group="Rigidity", min=1, max=31, default=12),
    _p("manual_mode", "C00.04 auto-tuning mode", 0x2000, 0x05, group="Rigidity", min=0, max=2, default=0, help="0=manual 1=standard 2=positioning"),
    _p("inertia_ratio_pct", "C00.06 load inertia ratio", 0x2000, 0x07, unit="%", group="Rigidity", min=0, max=12000, default=100),
    _p("pos_gain_rad_s", "C01.00 1st position loop gain", 0x2001, 0x01, scale=0.1, unit="rad/s", group="1st Gains", min=0.1, max=2000.0, default=30.0, decimals=1),
    _p("speed_gain_hz", "C01.01 1st speed loop gain", 0x2001, 0x02, scale=0.1, unit="Hz", group="1st Gains", min=0.1, max=2000.0, default=20.0, decimals=1),
    _p("integral_ms", "C01.02 1st speed integral time", 0x2001, 0x03, scale=0.01, unit="ms", group="1st Gains", min=0.15, max=512.0, default=31.84, decimals=2),
    _p("torque_filter_hz", "C01.03 1st torque filter", 0x2001, 0x04, unit="Hz", group="1st Gains", min=5, max=16000, default=200),
    _p("pos_gain_2_rad_s", "C01.08 2nd position loop gain", 0x2001, 0x09, scale=0.1, unit="rad/s", group="2nd Gains", min=0.1, max=2000.0, default=56.0, decimals=1),
    _p("speed_gain_2_hz", "C01.09 2nd speed loop gain", 0x2001, 0x0A, scale=0.1, unit="Hz", group="2nd Gains", min=0.1, max=2000.0, default=35.0, decimals=1),
    _p("integral_2_ms", "C01.0A 2nd speed integral time", 0x2001, 0x0B, scale=0.01, unit="ms", group="2nd Gains", min=0.15, max=512.0, default=22.74, decimals=2),
    _p("torque_filter_2_hz", "C01.0B 2nd torque filter", 0x2001, 0x0C, unit="Hz", group="2nd Gains", min=5, max=16000, default=280),
    _p("speed_ff_source", "C01.13 speed FF source", 0x2001, 0x14, group="Feed-forward", min=0, max=5, default=0, help="0=off (disabled). Non-zero enables speed FF (typical 1)."),
    _p("speed_ff_pct", "C01.14 speed FF percent", 0x2001, 0x15, scale=0.1, unit="%", group="Feed-forward", min=0.0, max=200.0, default=0.0, decimals=1),
    _p("speed_ff_filter_hz", "C01.15 speed FF filter", 0x2001, 0x16, unit="Hz", group="Feed-forward", min=5, max=16000, default=318),
    _p("torque_ff_source", "C01.16 torque FF source", 0x2001, 0x17, group="Feed-forward", min=0, max=5, default=0, help="0=off (disabled). Non-zero enables torque FF (typical 1)."),
    _p("torque_ff_pct", "C01.17 torque FF percent", 0x2001, 0x18, scale=0.1, unit="%", group="Feed-forward", min=0.0, max=200.0, default=0.0, decimals=1),
    _p("torque_ff_filter_hz", "C01.18 torque FF filter", 0x2001, 0x19, unit="Hz", group="Feed-forward", min=5, max=16000, default=318),
    _p("speed_fb_filter", "C01.10 speed feedback filter", 0x2001, 0x11, group="Advanced", min=0, max=4, default=0, writable=False, help="Read-only on this drive firmware — shown for reference only."),
    _p("speed_fb_lpf_hz", "C01.11 speed feedback LPF", 0x2001, 0x12, unit="Hz", group="Advanced", min=10, max=16000, default=8000),
    _p("pdff_pct", "C01.1B PDFF coefficient", 0x2001, 0x1C, scale=0.1, unit="%", group="Advanced", min=0.0, max=100.0, default=100.0, decimals=1),
    _p("damping_pct", "C01.1C damping coefficient", 0x2001, 0x1D, scale=0.1, unit="%", group="Advanced", min=0.0, max=100.0, default=0.0, decimals=1),
    _p("adaptive_notch", "C01.30 adaptive notch mode", 0x2001, 0x31, group="Notch", min=0, max=4, default=0, help="0=off 1=once 2=persistent 3=reset 4=resonance test only"),
    _p("adaptive_notch_times", "C01.31 adaptive notch test times", 0x2001, 0x32, group="Notch", min=0, max=65535, default=0),
    _p("adaptive_notch_freq_hz", "C01.32 adaptive notch test frequency", 0x2001, 0x33, unit="Hz", group="Notch", min=0, max=8000, default=0, writable=False, help="Read-only — result of C01.30 mode 4 / adaptive detection."),
    _p("adaptive_notch_amp_pct", "C01.33 adaptive notch test amplitude", 0x2001, 0x34, scale=0.1, unit="%", group="Notch", min=0.0, max=500.0, default=0.0, decimals=1, writable=False, help="Read-only adaptive test amplitude."),
    _p("notch1_freq_hz", "C01.40 1st notch frequency", 0x2001, 0x41, unit="Hz", group="Notch", min=10, max=8000, default=8000, help="8000 Hz disables this notch. Adaptive may overwrite 1st/2nd."),
    _p("notch1_width_pct", "C01.41 1st notch width", 0x2001, 0x42, scale=0.1, unit="%", group="Notch", min=0.0, max=400.0, default=0.0, decimals=1),
    _p("notch1_depth_pct", "C01.42 1st notch depth", 0x2001, 0x43, scale=0.1, unit="%", group="Notch", min=1.0, max=100.0, default=100.0, decimals=1, help="Lower % = deeper notch (stronger suppression)."),
    _p("notch2_freq_hz", "C01.43 2nd notch frequency", 0x2001, 0x44, unit="Hz", group="Notch", min=10, max=8000, default=8000),
    _p("notch2_width_pct", "C01.44 2nd notch width", 0x2001, 0x45, scale=0.1, unit="%", group="Notch", min=0.0, max=400.0, default=0.0, decimals=1),
    _p("notch2_depth_pct", "C01.45 2nd notch depth", 0x2001, 0x46, scale=0.1, unit="%", group="Notch", min=1.0, max=100.0, default=100.0, decimals=1),
    _p("notch3_freq_hz", "C01.46 3rd notch frequency", 0x2001, 0x47, unit="Hz", group="Notch", min=10, max=8000, default=8000, help="Preferred manual notch — adaptive uses 1st/2nd."),
    _p("notch3_width_pct", "C01.47 3rd notch width", 0x2001, 0x48, scale=0.1, unit="%", group="Notch", min=0.0, max=400.0, default=0.0, decimals=1),
    _p("notch3_depth_pct", "C01.48 3rd notch depth", 0x2001, 0x49, scale=0.1, unit="%", group="Notch", min=1.0, max=100.0, default=100.0, decimals=1),
    _p("notch4_freq_hz", "C01.49 4th notch frequency", 0x2001, 0x4A, unit="Hz", group="Notch", min=10, max=8000, default=8000),
    _p("notch4_width_pct", "C01.4A 4th notch width", 0x2001, 0x4B, scale=0.1, unit="%", group="Notch", min=0.0, max=400.0, default=0.0, decimals=1),
    _p("notch4_depth_pct", "C01.4B 4th notch depth", 0x2001, 0x4C, scale=0.1, unit="%", group="Notch", min=1.0, max=100.0, default=100.0, decimals=1),
    _p("notch5_freq_hz", "C01.4C 5th notch frequency", 0x2001, 0x4D, unit="Hz", group="Notch", min=10, max=8000, default=8000),
    _p("notch5_width_pct", "C01.4D 5th notch width", 0x2001, 0x4E, scale=0.1, unit="%", group="Notch", min=0.0, max=400.0, default=0.0, decimals=1),
    _p("notch5_depth_pct", "C01.4E 5th notch depth", 0x2001, 0x4F, scale=0.1, unit="%", group="Notch", min=1.0, max=100.0, default=100.0, decimals=1),
    _p("gain_sw_mode", "C01.38 gain switchover mode", 0x2001, 0x39, group="Advanced", min=0, max=8, default=0, writable=False, help="Read-only on this drive firmware — shown for reference only."),
    _p("gain_sw_time_ms", "C01.39 gain switchover time", 0x2001, 0x3A, scale=0.1, unit="ms", group="Advanced", min=1.0, max=1000.0, default=5.0, decimals=1),
    _p("gain_sw_thresh", "C01.3A gain switchover threshold", 0x2001, 0x3B, group="Advanced", min=0, max=65535, default=10),
    _p("gain_sw_width", "C01.3B gain switchover width", 0x2001, 0x3C, group="Advanced", min=0, max=65535, default=10),]


class A6EC(DriveProfile):
    id = "a6ec"
    name = "StepperOnline A6-EC"

    vendor_id = VENDOR_ID
    product_codes = (PRODUCT_CODE,)

    # Same objects the mill's ethercat-conf.xml maps (minus the homing
    # objects, which Ringdown does not use).
    rx_pdos = (
        PdoEntry(0x6040, 0, 16, "controlword"),
        PdoEntry(0x607A, 0, 32, "target_position"),
        PdoEntry(0x6060, 0, 8, "modes_of_operation"),
    )
    tx_pdos = (
        PdoEntry(0x6041, 0, 16, "statusword"),
        PdoEntry(0x6061, 0, 8, "modes_display"),
        PdoEntry(0x6064, 0, 32, "position_actual"),
        PdoEntry(0x606C, 0, 32, "velocity_actual"),
        PdoEntry(0x6077, 0, 16, "torque_actual"),
        PdoEntry(0x60F4, 0, 32, "following_error"),
        PdoEntry(0x2040, 5, 16, "digital_inputs"),
    )
    startup_sdos = ()

    params = tuple(_PARAMS + standard_cia402_params())

    tuning = TuningMap(
        speed_gain_hz="speed_gain_hz",
        pos_gain_rad_s="pos_gain_rad_s",
        integral_ms="integral_ms",
        torque_filter_hz="torque_filter_hz",
        manual_mode="manual_mode",
        manual_mode_value=0.0,
        notch_freq_hz="notch3_freq_hz",
        notch_width_pct="notch3_width_pct",
        notch_depth_pct="notch3_depth_pct",
        notch_disabled_hz=NOTCH_DISABLED_HZ,
        torque_ff_pct="torque_ff_pct",
        torque_ff_source="torque_ff_source",
    )

    di_inputs = tuple(DiInput(i, f"DI{i + 1}") for i in range(5))

    stores_writes_in_eeprom = True
    notes = (
        "Every SDO write is stored to drive EEPROM. Undo = restore a backup. "
        "DI1..DI5 are DB15/CN1 pins 10, 9, 8, 7, 11."
    )


PROFILE = A6EC()
