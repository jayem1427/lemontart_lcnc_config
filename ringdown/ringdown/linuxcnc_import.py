"""Read a LinuxCNC configuration into a Ringdown MachineSetup.

Input: the machine's INI file. The HAL files it lists and the
``ethercat-conf.xml`` next to it are read when present. Nothing is written
and LinuxCNC does not need to be installed.

What is taken from where:

* axis names      ``[TRAJ]COORDINATES`` / ``[KINS]KINEMATICS coordinates=``
* units           ``[JOINT_n]TYPE`` (LINEAR -> mm, ANGULAR -> deg);
                  inch machines are converted to mm
* counts per unit ``[JOINT_n]SCALE``; if the INI has none, ``setp`` lines in
                  HAL that carry a scale (``cia402.N.pos-scale``,
                  ``lcec.0.N.*scale``, or the ``mult2`` / ``div2`` gain of
                  configs that scale in HAL). A negative scale becomes
                  ``direction = -1``.
* limits          ``MAX_VELOCITY``, ``MAX_ACCELERATION``, ``MAX_JERK`` from
                  ``[JOINT_n]`` (``[AXIS_L]`` as fallback)
* drive per joint HAL nets that tie ``joint.N`` / ``cia402.N`` pins to
                  ``lcec.M.S`` pins; otherwise joint N = slave N
* limit inputs    HAL nets traced back from ``joint.N.neg-lim-sw-in`` /
                  ``pos-lim-sw-in`` through ``not`` / ``and2`` / ``or2`` /
                  ``debounce`` to ``lcec.M.S.di-K`` pins
* cycle time, drive identity, 0x6065 window: ``ethercat-conf.xml``

What is deliberately NOT taken: ``MIN_LIMIT`` / ``MAX_LIMIT`` as travel.
They are machine coordinates and only mean something after homing; Ringdown
does not home, its travel window is relative to where the axis is armed. The
window is set small and the INI limits are reported so the user can widen it.

Everything uncertain is reported in ``ImportResult.warnings``.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from .contracts import AxisSetup, LimitInput, MachineSetup

DEFAULT_TRAVEL = {"mm": 10.0, "deg": 30.0}
SCALE_KEYS = ("SCALE", "INPUT_SCALE", "ENCODER_SCALE", "POS_SCALE", "OUTPUT_SCALE")
_DI_PIN = re.compile(r"^lcec\.(\d+)\.(\d+)\.di-(\d+)$")
_INVERTERS = ("not",)


@dataclass
class ImportResult:
    setup: MachineSetup
    warnings: List[str] = field(default_factory=list)
    hints: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# INI
# ---------------------------------------------------------------------------

Ini = Dict[str, Dict[str, List[str]]]


def parse_ini(text: str) -> Ini:
    """LinuxCNC-style INI: repeated keys are kept, in order."""
    sections: Ini = {}
    current: Optional[Dict[str, List[str]]] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and "]" in line:
            current = sections.setdefault(line[1 : line.index("]")].strip().upper(), {})
            continue
        if current is None or "=" not in line:
            continue
        key, value = line.split("=", 1)
        current.setdefault(key.strip().upper(), []).append(value.strip())
    return sections


def _get(ini: Ini, section: str, key: str) -> Optional[str]:
    values = ini.get(section.upper(), {}).get(key.upper())
    return values[-1] if values else None


def _num(text: Optional[str]) -> Optional[float]:
    if text is None:
        return None
    try:
        return float(text.split()[0])
    except (ValueError, IndexError):
        return None


def _coordinates(ini: Ini) -> List[str]:
    kins = _get(ini, "KINS", "KINEMATICS") or ""
    found = re.search(r"coordinates\s*=\s*(\S+)", kins, re.IGNORECASE)
    text = found.group(1) if found else (_get(ini, "TRAJ", "COORDINATES") or "")
    return [c for c in text.upper() if c in "XYZABCUVW"]


# ---------------------------------------------------------------------------
# HAL
# ---------------------------------------------------------------------------


@dataclass
class Hal:
    signals: Dict[str, List[str]] = field(default_factory=dict)  # signal -> pins, in order
    setp: Dict[str, str] = field(default_factory=dict)  # pin -> raw value text
    raw_refs: Set[str] = field(default_factory=set)  # "[SECTION]KEY" tokens seen
    lcec_conf: Optional[str] = None

    def signal_of(self, pin: str) -> Optional[str]:
        for name, pins in self.signals.items():
            if pin in pins:
                return name
        return None


_REF = re.compile(r"\[([A-Za-z0-9_]+)\]\(?([A-Za-z0-9_]+)\)?")


def parse_hal(text: str, ini: Ini, hal: Optional[Hal] = None) -> Hal:
    hal = hal or Hal()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        for ref in _REF.finditer(line):
            hal.raw_refs.add(f"[{ref.group(1).upper()}]{ref.group(2).upper()}")
        line = _REF.sub(lambda m: _get(ini, m.group(1), m.group(2)) or m.group(0), line)
        tokens = line.split()
        word = tokens[0].lower()
        if word == "net" and len(tokens) >= 3:
            pins = [t for t in tokens[2:] if t not in ("=>", "<=", "<=>")]
            hal.signals.setdefault(tokens[1], []).extend(pins)
        elif word == "setp" and len(tokens) >= 3:
            hal.setp[tokens[1]] = tokens[2]
        elif word == "loadusr" and "lcec_conf" in line:
            hal.lcec_conf = tokens[-1]
    return hal


def _is_output(pin: str) -> bool:
    return bool(_DI_PIN.match(pin)) or pin.endswith(".out") or pin.endswith("-out")


def _source(hal: Hal, signal: str) -> Optional[str]:
    pins = hal.signals.get(signal) or []
    for pin in pins:
        if _is_output(pin):
            return pin
    return pins[0] if pins else None


def trace_inputs(hal: Hal, target: str) -> List[Tuple[int, int, int, bool]]:
    """Digital inputs feeding ``target``: [(master, slave, di number, inverted)].

    Walks back through logic components: an ``X.out`` pin is fed by every
    other netted pin of the same component instance; ``not`` flips the sense.
    """
    found: List[Tuple[int, int, int, bool]] = []
    seen: Set[str] = set()

    def walk(pin: str, inverted: bool, depth: int) -> None:
        if depth > 12 or pin in seen:
            return
        seen.add(pin)
        signal = hal.signal_of(pin)
        if signal is None:
            return
        src = _source(hal, signal)
        if src is None or src == pin:
            return
        di = _DI_PIN.match(src)
        if di:
            entry = (int(di.group(1)), int(di.group(2)), int(di.group(3)), inverted)
            if entry not in found:
                found.append(entry)
            return
        if not src.endswith(".out"):
            return
        prefix = src[: -len("out")]
        flips = src.split(".", 1)[0] in _INVERTERS
        for pins in hal.signals.values():
            for other in pins:
                if other.startswith(prefix) and other != src:
                    walk(other, inverted != flips, depth + 1)

    walk(target, False, 0)
    return found


def joint_slave_votes(hal: Hal) -> Dict[int, Dict[int, int]]:
    """joint index -> {slave position: number of nets linking them}."""
    cia_to_slave: Dict[int, Dict[int, int]] = {}
    joint_to_cia: Dict[int, Set[int]] = {}
    direct: Dict[int, Dict[int, int]] = {}
    for pins in hal.signals.values():
        joints = {int(m.group(1)) for p in pins for m in [re.match(r"joint\.(\d+)\.", p)] if m}
        cias = {int(m.group(1)) for p in pins for m in [re.match(r"cia402\.(\d+)\.", p)] if m}
        slaves = {
            int(m.group(2))
            for p in pins
            for m in [re.match(r"lcec\.(\d+)\.(\d+)\.(?!di-)", p)]
            if m
        }
        if len(slaves) == 1:
            slave = next(iter(slaves))
            for j in joints if len(joints) == 1 else ():
                direct.setdefault(j, {}).setdefault(slave, 0)
                direct[j][slave] += 1
            for c in cias if len(cias) == 1 else ():
                cia_to_slave.setdefault(c, {}).setdefault(slave, 0)
                cia_to_slave[c][slave] += 1
        if len(joints) == 1 and len(cias) == 1:
            joint_to_cia.setdefault(next(iter(joints)), set()).add(next(iter(cias)))
    for joint, cias in joint_to_cia.items():
        for cia in cias:
            for slave, votes in cia_to_slave.get(cia, {}).items():
                direct.setdefault(joint, {}).setdefault(slave, 0)
                direct[joint][slave] += votes
    return direct


def hal_scale(hal: Hal, joint: int, slave: int) -> Optional[Tuple[float, str]]:
    """A position scale for a joint found in HAL ``setp`` lines, with its source."""
    candidates = [
        f"cia402.{joint}.pos-scale",
        f"lcec.0.{slave}.pos-scale",
        f"lcec.0.{slave}.scale",
        f"lcec.0.{slave}.enc-scale",
        f"lcec.0.{slave}.srv-scale",
        # configs that scale in HAL: joint N uses mult2.N (command) / div2.N (feedback)
        f"mult2.{joint}.in1",
        f"div2.{joint}.in1",
    ]
    for pin in candidates:
        value = _num(hal.setp.get(pin))
        if value is not None and abs(value) > 1.0:
            return value, pin
    return None


# ---------------------------------------------------------------------------
# ethercat-conf.xml
# ---------------------------------------------------------------------------


def parse_ethercat_conf(path: str) -> Dict[str, Any]:
    """{"cycle_us", "slaves": {idx: {"vid", "pid", "ferr_window_counts"}}}."""
    out: Dict[str, Any] = {"cycle_us": None, "slaves": {}, "ref_clock_sync_cycles": None}
    root = ET.parse(path).getroot()
    master = root.find("master") if root.tag != "master" else root
    if master is None:
        return out
    period = _num(master.get("appTimePeriod"))
    if period:
        out["cycle_us"] = int(round(period / 1000.0))
    out["ref_clock_sync_cycles"] = master.get("refClockSyncCycles")
    for slave in master.findall("slave"):
        try:
            idx = int(slave.get("idx", ""))
        except ValueError:
            continue
        info: Dict[str, Any] = {"type": slave.get("type", "")}
        for key in ("vid", "pid"):
            try:
                info[key] = int(slave.get(key, ""), 16)
            except ValueError:
                info[key] = None
        for sdo in slave.findall("sdoConfig"):
            if (sdo.get("idx") or "").lower() != "6065":
                continue
            data = sdo.find("sdoDataRaw")
            if data is not None and data.get("data"):
                try:
                    raw = bytes(int(b, 16) for b in data.get("data", "").split())
                    info["ferr_window_counts"] = int.from_bytes(raw, "little")
                except ValueError:
                    pass
        out["slaves"][idx] = info
    return out


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def import_ini(ini_path: str) -> ImportResult:
    ini_path = os.path.abspath(os.path.expanduser(ini_path))
    with open(ini_path, "r", encoding="utf-8", errors="replace") as fh:
        ini = parse_ini(fh.read())
    base = os.path.dirname(ini_path)
    warnings: List[str] = []
    hints: Dict[str, Any] = {"axes": {}, "hal_files": [], "ethercat_conf": None}

    n_joints = int(_num(_get(ini, "KINS", "JOINTS")) or 0)
    if n_joints <= 0:
        n_joints = sum(1 for s in ini if re.fullmatch(r"JOINT_\d+", s))
    if n_joints <= 0:
        raise ValueError("no joints found ([KINS]JOINTS or [JOINT_n] sections)")
    letters = _coordinates(ini)
    if len(letters) < n_joints:
        warnings.append(
            f"[TRAJ]COORDINATES names {len(letters)} axes for {n_joints} joints: "
            "unnamed joints are called J<n>"
        )

    hal = Hal()
    for name in ini.get("HAL", {}).get("HALFILE", []):
        fname = name.split()[0]
        path = fname if os.path.isabs(fname) else os.path.join(base, fname)
        if not fname.lower().endswith(".hal"):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                parse_hal(fh.read(), ini, hal)
            hints["hal_files"].append(path)
        except OSError:
            warnings.append(f"HAL file {fname} not found: skipped")
    if not hints["hal_files"]:
        warnings.append("no HAL files read: drive order and limit inputs are guesses")

    conf: Dict[str, Any] = {"cycle_us": None, "slaves": {}}
    conf_name = hal.lcec_conf or "ethercat-conf.xml"
    conf_path = conf_name if os.path.isabs(conf_name) else os.path.join(base, conf_name)
    if os.path.exists(conf_path):
        try:
            conf = parse_ethercat_conf(conf_path)
            hints["ethercat_conf"] = conf_path
        except ET.ParseError as exc:
            warnings.append(f"{os.path.basename(conf_path)} could not be parsed: {exc}")
    else:
        warnings.append("ethercat-conf.xml not found: cycle time left at 1000 us")
    if conf.get("ref_clock_sync_cycles") not in (None, "-1"):
        warnings.append(
            "ethercat-conf.xml drives the slave clocks from the host "
            f"(refClockSyncCycles={conf['ref_clock_sync_cycles']}); Ringdown always "
            "follows the reference clock"
        )

    inch = (_get(ini, "TRAJ", "LINEAR_UNITS") or "mm").lower().startswith("in")
    if inch:
        warnings.append("machine units are inches: lengths converted to mm")
    votes = joint_slave_votes(hal)
    used_names: Set[str] = set()
    axes: List[AxisSetup] = []

    for joint in range(n_joints):
        letter = letters[joint] if joint < len(letters) else f"J{joint}"
        name, n = letter, 2
        while name in used_names:  # gantry: second Y joint becomes Y2
            name = f"{letter}{n}"
            n += 1
        used_names.add(name)
        jsec, asec = f"JOINT_{joint}", f"AXIS_{letter}"
        if jsec not in ini:
            warnings.append(f"{name}: section [{jsec}] missing, defaults used")
        angular = (_get(ini, jsec, "TYPE") or "LINEAR").upper().startswith("ANG")
        unit = "deg" if angular else "mm"
        to_mm = 25.4 if inch and not angular else 1.0

        # --- which drive ---------------------------------------------------
        slave = joint
        tally = votes.get(joint)
        if tally:
            slave = max(tally.items(), key=lambda kv: kv[1])[0]
        elif hints["hal_files"]:
            warnings.append(f"{name}: no HAL net ties joint {joint} to a drive; assumed slave {joint}")

        # --- scale ---------------------------------------------------------
        scale: Optional[float] = None
        scale_from = ""
        for key in SCALE_KEYS:
            scale = _num(_get(ini, jsec, key))
            if scale:
                scale_from = f"[{jsec}]{key}"
                break
        if scale and hints["hal_files"] and f"[{jsec}]{scale_from.split(']')[1]}" not in hal.raw_refs:
            in_hal = hal_scale(hal, joint, slave)
            if in_hal and abs(abs(in_hal[0]) - abs(scale)) > 1e-6 * abs(scale):
                warnings.append(
                    f"{name}: {scale_from} = {scale:g} but HAL sets {in_hal[1]} = {in_hal[0]:g}; "
                    f"used the HAL value (the INI one is not referenced by HAL)"
                )
                scale, scale_from = in_hal
            elif not in_hal:
                warnings.append(
                    f"{name}: {scale_from} = {scale:g} is not referenced in HAL: "
                    "check it is really the drive's counts per unit"
                )
        if not scale:
            in_hal = hal_scale(hal, joint, slave)
            if in_hal:
                scale, scale_from = in_hal
                warnings.append(f"{name}: no SCALE in the INI; took {scale:g} from HAL ({scale_from})")
        direction = 1
        if scale:
            if scale < 0:
                direction = -1
            counts_per_unit = abs(scale) / to_mm
        else:
            counts_per_unit = AxisSetup(name, slave).counts_per_unit
            warnings.append(
                f"{name}: counts per unit NOT found in INI or HAL. It is left at "
                f"{counts_per_unit:g}: set the real value before arming this axis"
            )

        # --- limits --------------------------------------------------------
        def value(key: str) -> Optional[float]:
            got = _num(_get(ini, jsec, key))
            return got if got is not None else _num(_get(ini, asec, key))

        defaults = AxisSetup(name, slave, unit=unit)  # type: ignore[arg-type]
        max_vel = value("MAX_VELOCITY")
        max_accel = value("MAX_ACCELERATION")
        max_jerk = value("MAX_JERK")
        if max_vel is None or max_accel is None:
            warnings.append(f"{name}: MAX_VELOCITY / MAX_ACCELERATION missing, defaults used")
        if max_jerk is None:
            warnings.append(
                f"{name}: no MAX_JERK in the INI; using {defaults.max_jerk:g} {unit}/s^3"
            )
        lo, hi = value("MIN_LIMIT"), value("MAX_LIMIT")
        span = (hi - lo) * to_mm if lo is not None and hi is not None else None
        travel = DEFAULT_TRAVEL[unit]
        if span is not None and span > 0:
            travel = min(travel, span / 2.0)
        if lo is not None and hi is not None:
            warnings.append(
                f"{name}: INI soft limits {lo:g}..{hi:g} are machine coordinates (after "
                f"homing). Ringdown does not home: travel is set to +/-{travel:g} {unit} "
                "around the position where the axis is armed. Widen it if you have room."
            )

        # --- limit inputs --------------------------------------------------
        limit_inputs: List[LimitInput] = []
        by_input: Dict[Tuple[int, int, bool], Set[str]] = {}
        for side, pin in (("neg", f"joint.{joint}.neg-lim-sw-in"), ("pos", f"joint.{joint}.pos-lim-sw-in")):
            for _master, di_slave, di_num, inverted in trace_inputs(hal, pin):
                by_input.setdefault((di_slave, di_num, inverted), set()).add(side)
        for (di_slave, di_num, inverted), sides in sorted(by_input.items()):
            side = "both" if len(sides) == 2 else next(iter(sides))
            label = f"{name} limit (DI{di_num})"
            if di_slave != slave:
                label += f" @slave{di_slave}"
                warnings.append(
                    f"{name}: limit switch is wired to drive {di_slave} input DI{di_num}, not "
                    f"to its own drive {slave}. It is watched by the app (100 Hz), not by "
                    "the real-time core"
                )
            limit_inputs.append(
                LimitInput(bit=di_num - 1, active_high=not inverted, side=side, label=label)  # type: ignore[arg-type]
            )
        homes = [
            {"slave": s, "di": d, "active_high": not inv}
            for _m, s, d, inv in trace_inputs(hal, f"joint.{joint}.home-sw-in")
        ]
        if not limit_inputs and hints["hal_files"]:
            warnings.append(
                f"{name}: no limit switch input found in HAL: only the travel window "
                "protects this axis"
            )

        # --- following error trip -----------------------------------------
        ferr_trip = defaults.ferr_trip
        window = (conf["slaves"].get(slave) or {}).get("ferr_window_counts")
        if window and counts_per_unit:
            ferr_trip = round(window / counts_per_unit, 4)

        vertical = letter == "Z"
        if vertical:
            warnings.append(
                f"{name}: assumed to be a vertical (gravity-loaded) axis because it is "
                "called Z: it only moves up first. Untick 'vertical' if that is wrong."
            )

        axes.append(
            AxisSetup(
                name=name,
                slave=slave,
                unit=unit,  # type: ignore[arg-type]
                counts_per_unit=counts_per_unit,
                direction=direction,
                travel_neg=travel,
                travel_pos=travel,
                max_vel=(max_vel * to_mm) if max_vel is not None else defaults.max_vel,
                max_accel=(max_accel * to_mm) if max_accel is not None else defaults.max_accel,
                max_jerk=(max_jerk * to_mm) if max_jerk is not None else defaults.max_jerk,
                vertical=vertical,
                limit_inputs=limit_inputs,
                ferr_trip=ferr_trip,
            )
        )
        hints["axes"][name] = {
            "joint": joint,
            "slave": slave,
            "scale_source": scale_from,
            "ini_limits": [lo, hi],
            "home_inputs": homes,
            "drive": conf["slaves"].get(slave),
        }

    slaves = [a.slave for a in axes]
    if len(set(slaves)) != len(slaves):
        warnings.append("two joints map to the same drive: fix the slave numbers by hand")
    setup = MachineSetup(
        name=_get(ini, "EMC", "MACHINE") or os.path.splitext(os.path.basename(ini_path))[0],
        interface="",
        cycle_us=int(conf.get("cycle_us") or 1000),
        axes=axes,
        source=ini_path,
    )
    warnings.append(
        "choose the network interface the drives are on (the importer cannot know it)"
    )
    return ImportResult(setup=setup, warnings=warnings, hints=hints)
