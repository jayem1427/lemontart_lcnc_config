"""Base class for drive profiles.

A profile is a declarative description of one drive family plus the SDO
plumbing shared by all of them:

* which slaves it matches (vendor / product / revision)
* the PDO map the real-time core should configure (with roles)
* startup SDOs (never loop gains: see ARCHITECTURE.md, safety rule 6)
* a parameter schema: every object the UI may show or write, with scaling
* which parameters are the loop gains the tuning engine works on
* the following-error window and torque-limit objects, torque scaling,
  and the layout of the digital-input word

Units: values passed to and returned from ``read_params`` / ``write_params``
are display values (Hz, rad/s, ms, %, or axis units for parameters whose
``scale`` is ``AXIS_UNIT``). Raw drive integers never leave this module.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from ..contracts import MotionBus, PdoEntry

AXIS_UNIT = "axis_unit"
"""``ParamDef.scale`` marker: raw value is encoder counts, display is mm/deg."""

Scale = Union[float, str]


@dataclass(frozen=True)
class SdoRef:
    """Address and wire type of one object-dictionary entry."""

    index: int
    sub: int = 0
    size: int = 2  # bytes
    signed: bool = False

    def decode(self, data: bytes) -> int:
        return int.from_bytes(bytes(data)[: self.size], "little", signed=self.signed)

    def encode(self, raw: int) -> bytes:
        return int(raw).to_bytes(self.size, "little", signed=self.signed)


@dataclass(frozen=True)
class ParamDef:
    """One drive parameter the app can show and (maybe) write."""

    key: str
    label: str
    index: int
    sub: int = 0
    size: int = 2  # bytes on the wire
    signed: bool = False
    scale: Scale = 1.0  # display = raw * scale, or AXIS_UNIT
    unit: str = ""
    group: str = "General"
    min: float = 0.0
    max: float = 65535.0
    default: Optional[float] = None
    decimals: int = 0
    writable: bool = True
    requires_disable: bool = False  # drive must be disabled for the write
    help: str = ""

    @property
    def sdo(self) -> SdoRef:
        return SdoRef(self.index, self.sub, self.size, self.signed)

    def to_display(self, raw: int, counts_per_unit: float) -> float:
        if self.scale == AXIS_UNIT:
            return float(raw) / counts_per_unit if counts_per_unit else float("nan")
        return float(raw) * float(self.scale)

    def to_raw(self, value: float, counts_per_unit: float) -> int:
        """Display value -> clamped raw integer."""
        value = min(float(self.max), max(float(self.min), float(value)))
        if self.scale == AXIS_UNIT:
            raw = max(1, int(round(value * counts_per_unit)))
        else:
            raw = int(round(value / float(self.scale)))
        lo, hi = _int_range(self.size, self.signed)
        return max(lo, min(hi, raw))

    def schema(self, axis_unit: str) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "unit": axis_unit if self.scale == AXIS_UNIT else self.unit,
            "group": self.group,
            "index": self.index,
            "sub": self.sub,
            "size": self.size,
            "signed": self.signed,
            "scale": self.scale,
            "min": self.min,
            "max": self.max,
            "decimals": self.decimals,
            "writable": self.writable,
            "requires_disable": self.requires_disable,
            "help": self.help,
        }


def _int_range(size: int, signed: bool) -> Tuple[int, int]:
    bits = 8 * size
    if signed:
        return -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    return 0, (1 << bits) - 1


@dataclass(frozen=True)
class TuningMap:
    """Which parameter keys play which role for the tuning engine.

    The engine works on canonical roles (left-hand names); a profile says
    which of its parameter keys implements each. Units are fixed per role so
    the ladder rules of thumb hold: speed gain in Hz, position gain in rad/s,
    integral time in ms (lower = stronger), notch frequency in Hz, notch
    width/depth and torque FF in %. A profile whose drive uses other units
    converts with ``ParamDef.scale``. Roles left as "" are simply not tuned.
    """

    speed_gain_hz: str
    pos_gain_rad_s: str
    integral_ms: str
    torque_filter_hz: str = ""
    # Mode switch that must be set so the drive's own auto-tuner does not
    # fight gain writes ("" = drive has none).
    manual_mode: str = ""
    manual_mode_value: float = 0.0
    # One manual notch the engine may place.
    notch_freq_hz: str = ""
    notch_width_pct: str = ""
    notch_depth_pct: str = ""
    notch_disabled_hz: float = 8000.0
    torque_ff_pct: str = ""
    torque_ff_source: str = ""  # nonzero = FF active; engine never turns it on

    def as_dict(self) -> Dict[str, str]:
        """Canonical role -> profile key, skipping unmapped roles."""
        roles = (
            "speed_gain_hz",
            "pos_gain_rad_s",
            "integral_ms",
            "torque_filter_hz",
            "manual_mode",
            "notch_freq_hz",
            "notch_width_pct",
            "notch_depth_pct",
            "torque_ff_pct",
            "torque_ff_source",
        )
        return {r: getattr(self, r) for r in roles if getattr(self, r)}


@dataclass(frozen=True)
class DiInput:
    """One physical digital input inside the ``digital_inputs`` PDO word."""

    bit: int
    label: str


class DriveProfile:
    """Subclass, fill in the class attributes, register. See a6ec.py."""

    id: str = ""
    name: str = ""

    # --- identity -----------------------------------------------------------
    vendor_id: Optional[int] = None  # None = any
    product_codes: Tuple[int, ...] = ()  # empty = any

    # --- process data (roles: contracts.PDO_ROLES_RX / PDO_ROLES_TX) --------
    rx_pdos: Tuple[PdoEntry, ...] = ()
    tx_pdos: Tuple[PdoEntry, ...] = ()
    # (index, sub, 0, little-endian bytes) written in PREOP. NEVER loop gains.
    startup_sdos: Tuple[Tuple[int, int, int, bytes], ...] = ()

    # --- parameters ---------------------------------------------------------
    params: Tuple[ParamDef, ...] = ()
    tuning: Optional[TuningMap] = None  # None = "no gain map for this drive"

    # --- standard objects the app and engine rely on ------------------------
    ferr_window_key: str = "following_error"  # 0x6065, AXIS_UNIT scaled
    torque_limit: Optional[SdoRef] = SdoRef(0x6072, 0, 2)
    torque_pct_per_raw: float = 0.1  # 0x6077 / 0x6072: 0.1 % rated per count

    # --- digital inputs -----------------------------------------------------
    di_inputs: Tuple[DiInput, ...] = ()

    # --- behaviour notes ----------------------------------------------------
    stores_writes_in_eeprom: bool = False  # True: every SDO write persists
    notes: str = ""

    # ------------------------------------------------------------------ match

    def match(self, vendor_id: int, product_code: int, revision: int = 0) -> int:
        """Score how well this profile fits a slave. 0 = not this drive."""
        if self.vendor_id is not None and vendor_id != self.vendor_id:
            return 0
        if self.product_codes and product_code not in self.product_codes:
            return 0
        score = 1
        if self.vendor_id is not None:
            score += 50
        if self.product_codes:
            score += 50
        return score

    # ------------------------------------------------------------- parameters

    @property
    def param_by_key(self) -> Dict[str, ParamDef]:
        cache = self.__dict__.get("_by_key")
        if cache is None:
            cache = {p.key: p for p in self.params}
            self.__dict__["_by_key"] = cache
        return cache

    def schema(self, axis_unit: str = "mm") -> List[Dict[str, Any]]:
        return [p.schema(axis_unit) for p in self.params]

    def has_gain_map(self) -> bool:
        return self.tuning is not None

    def read_params(
        self,
        bus: MotionBus,
        slave: int,
        counts_per_unit: float,
        keys: Optional[Iterable[str]] = None,
    ) -> Tuple[Dict[str, float], Dict[str, str]]:
        """Upload parameters. Returns (values, {failed key: error}).

        Failed keys are left out of ``values`` so nothing can later write a
        guessed default over a value that was never read.
        """
        wanted = list(keys) if keys is not None else [p.key for p in self.params]
        values: Dict[str, float] = {}
        failed: Dict[str, str] = {}
        for key in wanted:
            defn = self.param_by_key.get(key)
            if defn is None:
                failed[key] = "unknown parameter"
                continue
            try:
                raw = defn.sdo.decode(bus.sdo_read(slave, defn.index, defn.sub, defn.size))
                values[key] = defn.to_display(raw, counts_per_unit)
            except Exception as exc:  # noqa: BLE001 - per-key report
                failed[key] = str(exc).strip() or type(exc).__name__
        return values, failed

    def write_params(
        self,
        bus: MotionBus,
        slave: int,
        values: Dict[str, float],
        counts_per_unit: float,
        *,
        retries: int = 3,
        verify: bool = True,
    ) -> Dict[str, Any]:
        """Download parameters with per-key retry and read-back verify.

        Never aborts the batch on one failure. Returns
        ``{"written": [keys], "failed": [(key, error)], "skipped": [keys]}``.
        Values are clamped to the schema's min/max. The caller is responsible
        for disabling the drive first when a key has ``requires_disable``.
        """
        written: List[str] = []
        failed: List[Tuple[str, str]] = []
        skipped: List[str] = []
        for key, value in values.items():
            defn = self.param_by_key.get(key)
            if defn is None or not defn.writable:
                skipped.append(key)
                continue
            raw = defn.to_raw(float(value), counts_per_unit)
            data = defn.sdo.encode(raw)
            last_err = ""
            ok = False
            for attempt in range(1, max(1, retries) + 1):
                try:
                    bus.sdo_write(slave, defn.index, defn.sub, data)
                    if not verify:
                        ok = True
                        break
                    got = defn.sdo.decode(
                        bus.sdo_read(slave, defn.index, defn.sub, defn.size)
                    )
                    if got == raw:
                        ok = True
                        break
                    last_err = f"verify mismatch wrote={raw} read={got}"
                except Exception as exc:  # noqa: BLE001 - per-key report
                    last_err = str(exc).strip() or type(exc).__name__
                    low = last_err.lower()
                    if "0x06010002" in low or "read-only" in low or "read only" in low:
                        break  # not allowed: retrying will not help
                    time.sleep(0.02 * attempt)
            if ok:
                written.append(key)
            else:
                failed.append((key, last_err or "unknown error"))
        return {"written": written, "failed": failed, "skipped": skipped}

    def needs_disable(self, keys: Iterable[str]) -> bool:
        by_key = self.param_by_key
        return any(by_key[k].requires_disable for k in keys if k in by_key)

    # ------------------------------------------------------ standard objects

    def read_torque_limit_pct(self, bus: MotionBus, slave: int) -> Optional[float]:
        """Drive torque limit (0x6072) in % rated, or None when unreadable."""
        ref = self.torque_limit
        if ref is None:
            return None
        try:
            raw = ref.decode(bus.sdo_read(slave, ref.index, ref.sub, ref.size))
        except Exception:  # noqa: BLE001
            return None
        return raw * self.torque_pct_per_raw if raw > 0 else None

    def torque_pct(self, raw: Any) -> Any:
        """Raw 0x6077 (scalar or array) -> % rated torque."""
        return raw * self.torque_pct_per_raw

    # --------------------------------------------------------- digital inputs

    def di_states(self, di_word: int) -> List[bool]:
        return [bool((int(di_word) >> d.bit) & 1) for d in self.di_inputs]

    def di_labels(self) -> List[str]:
        return [d.label for d in self.di_inputs]

    def describe(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "tunable": self.has_gain_map(),
            "di_labels": self.di_labels(),
            "stores_writes_in_eeprom": self.stores_writes_in_eeprom,
            "notes": self.notes,
        }


def u16(value: int) -> bytes:
    """Little-endian helper for startup SDO tables."""
    return int(value).to_bytes(2, "little")


def u32(value: int) -> bytes:
    return int(value).to_bytes(4, "little")


def standard_cia402_params() -> List[ParamDef]:
    """Objects every CiA402 servo drive is expected to have."""
    return [
        ParamDef(
            key="following_error",
            label="6065 following error window",
            index=0x6065,
            size=4,
            scale=AXIS_UNIT,
            unit="mm|deg",
            group="Limits",
            min=0.001,
            max=50.0,
            default=0.5,
            decimals=3,
            requires_disable=True,
            help="Drive faults when the position error stays above this for "
            "the 6066 time. Ringdown widens it for a tuning run and restores it.",
        ),
        ParamDef(
            key="following_error_time_ms",
            label="6066 following error timeout",
            index=0x6066,
            size=2,
            unit="ms",
            group="Limits",
            min=0,
            max=1000,
            default=250,
            requires_disable=True,
            help="How long the error must exceed the 6065 window before the drive faults.",
        ),
        ParamDef(
            key="max_torque_pct",
            label="6072 max torque",
            index=0x6072,
            size=2,
            scale=0.1,
            unit="%",
            group="Limits",
            min=0.0,
            max=500.0,
            default=300.0,
            decimals=1,
            requires_disable=True,
            help="Torque limit in % of rated. The tuner sets its torque guard "
            "to 80 % of this.",
        ),
    ]
