"""DemoService: a contracts.Service with believable synthetic behaviour.

Nothing here touches hardware or the C core. It exists so the UI and the HTTP
server can be built, tested and tried without a bus:

    python -m ringdown.server.demo

What it pretends to be: a four-drive A6-EC bus (X, Y, Z, A) on ``sim://a6x4``,
or the same four drives plus one unknown CiA402 drive on ``enp3s0``. It serves
live state at 20 Hz, arming, jogging inside the travel window, limit switches
(reachable by jogging, or pressed through ``demo_set_input``), a parameter
table with backups, and a tune run that walks the real engine's phases and
emits the same events the real service will.

The synthetic servo model is only a picture of the real thing. It is not used
for anything but drawing plausible traces.
"""

from __future__ import annotations

import copy
import math
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import numpy as np

from ..contracts import AxisSetup, Event, LimitInput, MachineSetup, TuneRequest

# ---------------------------------------------------------------------------
# Static demo data
# ---------------------------------------------------------------------------

A6_VENDOR = 0x00400000
A6_PRODUCT = 0x00000715

INTERFACES = [
    {"name": "sim://a6x4", "description": "Simulator: four A6-EC drives", "mac": "", "is_sim": True},
    {"name": "enp3s0", "description": "Intel I219-LM (onboard)", "mac": "8c:16:45:9a:20:1e", "is_sim": False},
    {"name": "enp4s0", "description": "Realtek RTL8111 (PCIe)", "mac": "00:e0:4c:68:03:b7", "is_sim": False},
]

# Speed gain (Hz) where each demo axis starts to ring, and where it resonates.
PLANT = {
    "X": {"crit": 165.0, "res": 187.0, "inertia": 34.0, "friction": 5.0},
    "Y": {"crit": 98.0, "res": 142.0, "inertia": 41.0, "friction": 6.5},
    "Z": {"crit": 41.0, "res": 412.0, "inertia": 28.0, "friction": 7.0},
    "A": {"crit": 240.0, "res": 96.0, "inertia": 12.0, "friction": 3.0},
}
DEFAULT_PLANT = {"crit": 150.0, "res": 160.0, "inertia": 30.0, "friction": 5.0}

DEFAULT_STIMULI = {
    "X": {"stroke": 40.0, "feed": 3000.0, "cycles": 3},
    "Y": {"stroke": 15.0, "feed": 10000.0, "cycles": 4},
    "Z": {"stroke": 10.0, "feed": 6000.0, "cycles": 4},
    "A": {"stroke": 60.0, "feed": 3600.0, "cycles": 3},
}

PROFILES = {
    "conservative": {"speed_cap": 120.0, "pos_cap": 250.0, "step": 1.15, "ti_floor": 3.0, "margin": 0.50},
    "balanced": {"speed_cap": 200.0, "pos_cap": 400.0, "step": 1.25, "ti_floor": 3.0, "margin": 0.55},
    "aggressive": {"speed_cap": 400.0, "pos_cap": 800.0, "step": 1.40, "ti_floor": 1.0, "margin": 0.65},
}

GAIN_KEYS = {
    "speed_gain_hz": "C01.01",
    "pos_gain_rad_s": "C01.00",
    "integral_ms": "C01.02",
    "torque_ff_pct": "C01.17",
    "notch3_hz": "C01.46",
}


GAIN_TEXT = {
    "speed_gain_hz": ("Speed gain", "Hz"),
    "pos_gain_rad_s": ("Position gain", "rad/s"),
    "integral_ms": ("Integral time", "ms"),
    "torque_ff_pct": ("Torque feedforward", "%"),
}


def _p(key, label, unit, lo, hi, group, writable=True, help=""):
    return {"key": key, "label": label, "unit": unit, "min": lo, "max": hi,
            "group": group, "writable": writable, "help": help}


A6_SCHEMA: List[Dict[str, Any]] = [
    _p("C00.04", "Gain mode", "", 0, 2, "Loop gains", help="0 = manual. A tune run forces manual so the drive's own tuner cannot fight it."),
    _p("C00.06", "Load inertia ratio", "%", 0, 12000, "Loop gains", help="Load inertia over rotor inertia. Scales every gain: set it first."),
    _p("C01.00", "Position loop gain", "rad/s", 1, 2000, "Loop gains", help="Outer loop. The main lever on following error."),
    _p("C01.01", "Speed loop gain", "Hz", 1, 2000, "Loop gains", help="Inner loop stiffness and damping."),
    _p("C01.02", "Speed integral time", "ms", 0.15, 512, "Loop gains", help="Removes steady lag. Lower is stronger."),
    _p("C01.03", "Torque filter", "Hz", 50, 5000, "Loop gains", help="Low-pass on the torque command. Speed gain is capped at a quarter of this."),
    _p("C01.10", "Speed feedback filter", "Hz", 100, 5000, "Loop gains"),
    _p("C01.14", "Speed feedforward", "%", 0, 100, "Feedforward"),
    _p("C01.15", "Speed feedforward filter", "ms", 0, 64, "Feedforward"),
    _p("C01.16", "Torque feedforward source", "", 0, 2, "Feedforward", help="0 = off, 1 = internal. The tuner never switches this on."),
    _p("C01.17", "Torque feedforward", "%", 0, 200, "Feedforward"),
    _p("C01.18", "Torque feedforward filter", "ms", 0, 64, "Feedforward"),
    _p("C01.30", "Adaptive notch mode", "", 0, 4, "Notch filters", help="0 = off. Leave off while tuning by hand."),
    _p("C01.40", "Notch 1 frequency", "Hz", 50, 5000, "Notch filters", help="5000 Hz = notch disabled."),
    _p("C01.41", "Notch 1 width", "", 0, 20, "Notch filters"),
    _p("C01.42", "Notch 1 depth", "", 0, 99, "Notch filters"),
    _p("C01.43", "Notch 2 frequency", "Hz", 50, 5000, "Notch filters"),
    _p("C01.44", "Notch 2 width", "", 0, 20, "Notch filters"),
    _p("C01.45", "Notch 2 depth", "", 0, 99, "Notch filters"),
    _p("C01.46", "Notch 3 frequency", "Hz", 50, 5000, "Notch filters", help="The tuner places this one."),
    _p("C01.47", "Notch 3 width", "", 0, 20, "Notch filters"),
    _p("C01.48", "Notch 3 depth", "", 0, 99, "Notch filters"),
    _p("0x6072", "Torque limit", "%", 0, 300, "Protection", help="Percent of rated torque. The tuner's torque guard is 80 % of this."),
    _p("0x6065", "Following error window", "counts", 0, 1073741824, "Protection", help="The drive faults (Er47.0) when exceeded for the time below."),
    _p("0x6066", "Following error time", "ms", 0, 65535, "Protection"),
    _p("C13.10", "Store SDO writes in EEPROM", "", 0, 1, "EtherCAT", help="1 = every write survives a power cycle. Undo by restoring a backup."),
    _p("C13.04", "Sync loss count", "", 0, 65535, "EtherCAT", writable=False),
    _p("C13.09", "Invalid frame count", "", 0, 65535, "EtherCAT", writable=False),
    _p("C13.12", "IRQ loss count", "", 0, 65535, "EtherCAT", writable=False),
    _p("C00.00", "Motor rated current", "A", 0, 100, "Motor and encoder", writable=False),
    _p("C00.01", "Encoder resolution", "counts/rev", 0, 8388608, "Motor and encoder", writable=False),
    _p("C00.02", "Firmware", "", 0, 9999, "Motor and encoder", writable=False),
]

_COMMON_PARAMS = {
    "C00.04": 0, "C01.03": 1200, "C01.10": 2000, "C01.14": 30, "C01.15": 0.5,
    "C01.18": 0.5, "C01.30": 0, "C01.40": 5000, "C01.41": 2, "C01.42": 0,
    "C01.43": 5000, "C01.44": 2, "C01.45": 0, "C01.46": 5000, "C01.47": 2, "C01.48": 0,
    "0x6072": 80.0, "0x6065": 6554, "0x6066": 250, "C13.10": 1, "C13.04": 0,
    "C13.09": 0, "C13.12": 0, "C00.00": 4.6, "C00.01": 131072, "C00.02": 715,
}
_AXIS_PARAMS = {
    "X": {"C00.06": 110, "C01.00": 90.0, "C01.01": 37.5, "C01.02": 12.0, "C01.16": 1, "C01.17": 100, "C13.09": 24064},
    "Y": {"C00.06": 120, "C01.00": 48.0, "C01.01": 26.0, "C01.02": 15.0, "C01.16": 1, "C01.17": 100},
    "Z": {"C00.06": 100, "C01.00": 50.0, "C01.01": 26.0, "C01.02": 3.0, "C01.16": 0, "C01.17": 0},
    "A": {"C00.06": 60, "C01.00": 40.0, "C01.01": 30.0, "C01.02": 10.0, "C01.16": 0, "C01.17": 0,
          "0x6065": 3641},
}


def default_setup() -> MachineSetup:
    """The demo machine: a small three-axis mill with a rotary."""

    def lim(bit, side, label):
        return LimitInput(bit=bit, active_high=True, side=side, label=label)

    return MachineSetup(
        name="Demo mill",
        interface="sim://a6x4",
        cycle_us=1000,
        source="manual",
        axes=[
            AxisSetup("X", 0, "mm", 13107.2, 1, 5.0, 60.0, 500.0, 6865.0, 30000.0, False,
                      [lim(4, "both", "X end stops")], 0.5, dict(DEFAULT_STIMULI["X"])),
            AxisSetup("Y", 1, "mm", 13107.2, 1, 5.0, 30.0, 500.0, 6865.0, 30000.0, False,
                      [lim(0, "both", "Y end stops")], 0.5, dict(DEFAULT_STIMULI["Y"])),
            AxisSetup("Z", 2, "mm", 13107.2, -1, 2.0, 20.0, 166.7, 6865.0, 30000.0, True,
                      [lim(1, "pos", "Z top")], 0.5, dict(DEFAULT_STIMULI["Z"])),
            AxisSetup("A", 3, "deg", 364.0889, 1, 90.0, 90.0, 180.0, 3600.0, 30000.0, False, [], 2.0, dict(DEFAULT_STIMULI["A"])),
        ],
    )


# ---------------------------------------------------------------------------
# Synthetic servo response
# ---------------------------------------------------------------------------


def _stimulus_profile(stroke: float, feed: float, cycles: int, accel: float, dt: float = 0.001):
    """Back-and-forth move with a smoothed trapezoid. Returns (pos, vel, acc)."""
    v = max(feed / 60.0, 1e-6)
    cycles = max(1, int(cycles))
    t_acc = v / accel
    d_acc = 0.5 * accel * t_acc * t_acc
    if 2 * d_acc > stroke:  # triangular
        t_acc = math.sqrt(stroke / accel)
        v = accel * t_acc
        t_cruise = 0.0
    else:
        t_cruise = (stroke - 2 * d_acc) / v
    n_acc = max(2, int(round(t_acc / dt)))
    n_cruise = int(round(t_cruise / dt))
    one = np.concatenate([np.linspace(0, v, n_acc), np.full(n_cruise, v), np.linspace(v, 0, n_acc)])
    dwell = np.zeros(int(0.06 / dt))
    leg = np.concatenate([one, dwell, -one, dwell])
    vel = np.concatenate([np.zeros(int(0.05 / dt))] + [leg] * cycles + [np.zeros(int(0.15 / dt))])
    k = max(3, int(0.008 / dt))  # jerk limit: boxcar smoothing
    vel = np.convolve(vel, np.ones(k) / k, mode="same")
    pos = np.cumsum(vel) * dt
    acc = np.gradient(vel, dt)
    return pos, vel, acc


def synth_measurement(
    axis: str,
    setup: AxisSetup,
    gains: Dict[str, float],
    rng: np.random.Generator,
    label: str = "",
    max_points: int = 2000,
) -> Dict[str, Any]:
    """One stimulus move's worth of fake capture, scored like the real engine."""
    plant = PLANT.get(axis, DEFAULT_PLANT)
    stim = dict(DEFAULT_STIMULI.get(axis, {"stroke": 10.0, "feed": 3000.0, "cycles": 3}))
    stim.update({k: v for k, v in (setup.stimulus or {}).items() if v})
    accel = min(setup.max_accel, 2500.0 if setup.unit == "mm" else 3600.0)
    dt = 0.001
    cycles = int(stim["cycles"])
    while True:  # keep the trace a sensible length
        pos, vel, acc = _stimulus_profile(stim["stroke"], stim["feed"], cycles, accel, dt)
        if len(pos) <= 4000 or cycles <= 1:
            break
        cycles -= 1
    n = len(pos)
    t = np.arange(n) * dt

    ks = float(gains.get("speed_gain_hz", 30.0))
    kp = float(gains.get("pos_gain_rad_s", 50.0))
    ti = float(gains.get("integral_ms", 10.0))
    ff = float(gains.get("torque_ff_pct", 0.0))
    notch = float(gains.get("notch3_hz", 5000.0))
    unit_scale = 1.0 if setup.unit == "mm" else 1.5

    crit = plant["crit"]
    notched = abs(notch - plant["res"]) < 0.12 * plant["res"]
    if notched:
        crit *= 1.45
    r = ks / crit  # 1.0 = sustained ringing
    rp = kp / (2.6 * ks)  # position loop too close to the speed loop

    ff_help = 1.0 - 0.35 * math.exp(-((ff - 115.0) / 40.0) ** 2) if ff > 0 else 1.0
    lag = 0.008 * vel / kp
    acc_err = 0.0045 * acc / (2 * math.pi * ks) * ff_help
    ti_tail = 0.00004 * ti * np.convolve(acc, np.exp(-np.arange(200) * dt / 0.03), mode="same") * dt / 0.03 / ks
    ferr = (lag + acc_err + ti_tail) * unit_scale

    # Ringing launched by every acceleration edge.
    jerk = np.abs(np.gradient(acc, dt))
    kick = jerk / (jerk.max() + 1e-9)
    ring_amp = 0.0
    wave = np.zeros(n)
    if r > 0.55 or rp > 0.8:
        f_ring = plant["res"] if r > 0.55 and r >= rp * 0.9 else max(18.0, kp / (2 * math.pi) * 1.6)
        sev = max(r, rp if rp > 0.8 else 0.0)
        zeta = max(0.004, (1.0 - sev) * 0.35)
        tau = 1.0 / (2 * math.pi * f_ring * zeta)
        m = min(n, int(6 * tau / dt) + 1)
        kernel = np.exp(-np.arange(m) * dt / tau) * np.sin(2 * math.pi * f_ring * np.arange(m) * dt)
        wave = np.convolve(kick, kernel)[:n]
        wave /= np.abs(wave).max() + 1e-9
        ring_amp = 0.0008 * max(0.0, (sev - 0.55) / 0.45) ** 3
        if sev >= 1.0:
            ring_amp = 0.006 * (1 + 3 * (sev - 1.0))
            wave = 0.55 * wave + 0.45 * np.sin(2 * math.pi * f_ring * t + 0.4)
        ring_amp *= unit_scale
    else:
        f_ring = plant["res"]
    hf_noise = 0.0
    if ti < 2.0:  # integral too tight: broadband hash
        hf_noise = 0.0012 * (2.0 - ti) * unit_scale
    ferr = ferr + ring_amp * wave + rng.normal(0, 0.00028 * unit_scale + hf_noise, n)

    gravity = 12.0 if setup.vertical else 0.0
    torque = (
        plant["inertia"] * acc / accel
        + plant["friction"] * np.tanh(vel / (0.02 * max(stim["feed"] / 60.0, 1e-6)))
        + gravity
        + ring_amp / unit_scale * wave * 2500.0 * (ks / 60.0)
        + rng.normal(0, 0.35 + hf_noise * 2500, n)
    )

    ferr_rms = float(np.sqrt(np.mean(ferr ** 2)))
    ferr_peak = float(np.max(np.abs(ferr)))
    torque_peak = float(np.max(np.abs(torque)))
    ms = 1.12 + 0.95 * r ** 3 + 0.5 * max(0.0, rp - 0.5) ** 2 + float(rng.normal(0, 0.015))
    score = ferr_peak + 2 * ferr_rms

    # Spectrum of the following error.
    win = np.hanning(n)
    spec = np.abs(np.fft.rfft((ferr - ferr.mean()) * win)) * 2.0 / win.sum()
    freq = np.fft.rfftfreq(n, dt)
    keep = (freq >= 2.0) & (freq <= 500.0)
    freq, spec = freq[keep], spec[keep]
    if len(freq) > 600:
        k = int(math.ceil(len(freq) / 600))
        m = len(freq) // k * k
        freq = freq[:m].reshape(-1, k).mean(axis=1)
        spec = spec[:m].reshape(-1, k).max(axis=1)

    resonance = None
    band = freq >= 40.0
    if band.any():
        i = int(np.argmax(np.where(band, spec, 0)))
        floor = float(np.median(spec[band])) + 1e-12
        prom = float(spec[i] / floor)
        if prom >= 6.0 and ring_amp > 0 and abs(float(freq[i]) - f_ring) < 0.2 * f_ring:
            resonance = {"freq_hz": round(float(freq[i]), 1), "prominence": round(prom, 1)}

    hf_energy = float(np.sum(spec[freq >= 40.0] ** 2) / (np.sum(spec ** 2) + 1e-18))
    if torque_peak >= 150.0:
        verdict = "fault"
    elif max(r, rp) >= 1.0:
        verdict = "hf" if f_ring >= 300.0 else "ringing"
    elif hf_noise > 0 and hf_energy > 0.35:
        verdict = "hf"
    else:
        verdict = "stable"

    step = max(1, int(math.ceil(n / max_points)))
    cmd = pos * setup.direction

    def dec(a, nd):
        return [round(float(x), nd) for x in a[::step]]

    return {
        "axis": axis,
        "label": label,
        "verdict": verdict,
        "gains": {k: round(float(v), 3) for k, v in gains.items()},
        "metrics": {
            "ferr_rms": round(ferr_rms, 6),
            "ferr_peak": round(ferr_peak, 6),
            "torque_peak_pct": round(torque_peak, 2),
            "ms": round(float(ms), 3),
            "score": round(score, 6),
        },
        "resonance": resonance,
        "trace": {"dt": dt * step, "cmd": dec(cmd, 4), "ferr": dec(ferr, 6), "torque_pct": dec(torque, 2)},
        "spectrum": {"freq_hz": [round(float(f), 2) for f in freq], "amp": [float(f"{a:.3e}") for a in spec]},
    }


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------


class _Axis:
    def __init__(self, setup: AxisSetup, pos: float):
        self.setup = setup
        self.pos = pos
        self.cmd = pos
        self.origin = pos
        self.armed = False
        self.fault = False
        self.error = ""
        self.target: Optional[float] = None
        self.speed = 0.0
        self.vel = 0.0
        self.di = [False] * 5
        self.forced_di = [False] * 5
        self.limits = {"neg": False, "pos": False}
        self.busy = False
        self.stroke_until = 0.0
        self.stroke: Tuple[float, float, float] = (0.0, 0.0, 1.0)  # start time, stroke, period


class DemoService:
    """Implements ringdown.contracts.Service with synthetic data."""

    is_demo = True

    def __init__(self, step_s: float = 0.55, tick_hz: float = 20.0, seed: int = 7, autostart: bool = True):
        self._lock = threading.RLock()
        self._subs: List[Callable[[Event], None]] = []
        self._setup = default_setup()
        self._connected = False
        self._interface = ""
        self._t0 = time.monotonic()
        self._rng = np.random.default_rng(seed)
        self._axes: Dict[str, _Axis] = {}
        self._stop_latched = False
        self._stop_reason = ""
        self._params: Dict[str, Dict[str, float]] = {}
        self._backups: Dict[str, List[Dict[str, Any]]] = {}
        self._runs: List[Dict[str, Any]] = []
        self._tune = {"running": False, "run_id": "", "phase": "", "axis": ""}
        self._tune_thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._step_s = step_s
        self._tick = 1.0 / tick_hz
        self._jitter_bump = 0.0
        self._closed = False
        self._seed_params()
        self._seed_runs()
        self._thread = threading.Thread(target=self._loop, name="demo-ticker", daemon=True)
        if autostart:
            self._thread.start()

    # -- plumbing ----------------------------------------------------------

    def close(self) -> None:
        self._closed = True
        self._cancel.set()

    def subscribe(self, cb: Callable[[Event], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append(cb)

        def unsubscribe() -> None:
            with self._lock:
                if cb in self._subs:
                    self._subs.remove(cb)

        return unsubscribe

    def _emit(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for cb in subs:
            try:
                cb(event)
            except Exception:  # a bad subscriber must not kill the ticker
                pass

    def _now(self) -> float:
        return round(time.monotonic() - self._t0, 3)

    def _log(self, level: str, message: str) -> None:
        self._emit({"type": "log", "level": level, "message": message, "t": self._now()})

    def _axis(self, name: str) -> _Axis:
        ax = self._axes.get(name)
        if ax is None:
            if not self._connected:
                raise RuntimeError("Not connected to a bus")
            raise KeyError(f"No axis named {name}")
        return ax

    # -- bus ---------------------------------------------------------------

    def interfaces(self) -> List[Dict[str, Any]]:
        return copy.deepcopy(INTERFACES)

    def scan(self, interface: str) -> List[Dict[str, Any]]:
        time.sleep(min(0.5, self._step_s))
        if interface not in [i["name"] for i in INTERFACES]:
            raise ValueError(f"No network interface named {interface}")
        if interface == "enp4s0":
            return []
        n = 4
        slaves = []
        for i in range(n):
            slaves.append({
                "position": i, "name": "A6-EC servo drive", "vendor_id": A6_VENDOR,
                "product_code": A6_PRODUCT, "revision": 0x00010003, "serial": 0x2411_0380 + i * 17,
                "has_dc": True, "state": "PREOP", "profile_id": "a6ec",
                "profile_name": "StepperOnline A6-EC",
            })
        if interface == "enp3s0":
            slaves.append({
                "position": 4, "name": "EL7-EC400F", "vendor_id": 0x00004321,
                "product_code": 0x00008100, "revision": 0x00000002, "serial": 0,
                "has_dc": True, "state": "PREOP", "profile_id": "generic-cia402",
                "profile_name": "Generic CiA402",
            })
        return slaves

    def connect(self, setup: MachineSetup) -> None:
        with self._lock:
            if self._connected:
                raise RuntimeError("Already connected. Disconnect first.")
            if not setup.interface:
                raise ValueError("Pick a network interface before connecting")
            if setup.interface not in [i["name"] for i in INTERFACES]:
                raise ValueError(f"No network interface named {setup.interface}")
            if setup.interface == "enp4s0":
                raise RuntimeError("No slaves answered on enp4s0. Check the cable and drive power.")
            if not setup.axes:
                setup = copy.deepcopy(setup)
                setup.axes = default_setup().axes
        time.sleep(min(0.4, self._step_s))
        with self._lock:
            self._setup = copy.deepcopy(setup)
            self._interface = setup.interface
            start = {"X": 112.4310, "Y": 86.0275, "Z": -41.2060, "A": 0.0}
            self._axes = {a.name: _Axis(a, start.get(a.name, 0.0)) for a in setup.axes}
            for a in setup.axes:
                self._params.setdefault(a.name, self._default_params(a.name))
            self._stop_latched = False
            self._stop_reason = ""
            self._connected = True
        self._log("info", f"Connected to {setup.interface}: {len(setup.axes)} drives in OP")

    def disconnect(self) -> None:
        self.cancel_tune()
        with self._lock:
            was = self._connected
            self._connected = False
            self._axes = {}
            self._stop_latched = False
            self._stop_reason = ""
        if was:
            self._log("info", "Disconnected. Drives disabled.")

    def status(self) -> Dict[str, Any]:
        with self._lock:
            sim = self._interface.startswith("sim://")
            jit = 6.0 + abs(float(self._rng.normal(0, 2.2))) + self._jitter_bump
            if self._rng.random() < 0.012:
                jit += float(self._rng.uniform(15, 45))
            self._jitter_bump *= 0.6
            axes = []
            for ax in self._axes.values():
                s = ax.setup
                noise = 0.00008 if s.unit == "mm" else 0.0004
                ferr = float(self._rng.normal(0, noise)) if ax.armed else 0.0
                if ax.busy:
                    ferr += 0.004 * ax.vel / max(s.max_vel, 1e-6) * (1 if s.unit == "mm" else 6)
                torque = 0.0
                if ax.armed:
                    torque = (12.0 if s.vertical else 0.0) + float(self._rng.normal(0, 0.3))
                    if ax.busy:
                        torque += 6.0 * math.copysign(1.0, ax.vel) if ax.vel else 0.0
                axes.append({
                    "name": s.name, "slave": s.slave, "unit": s.unit, "armed": ax.armed,
                    "enabled": ax.armed, "fault": ax.fault,
                    "pos": round(ax.pos + (float(self._rng.normal(0, noise * 0.5)) if ax.armed else 0.0), 5),
                    "origin": round(ax.origin, 5), "cmd": round(ax.cmd, 5), "vel": round(ax.vel, 4),
                    "torque_pct": round(torque, 2), "ferr": round(ferr, 6),
                    "di": list(ax.di), "limits": dict(ax.limits),
                    "travel": [-s.travel_neg, s.travel_pos], "busy": ax.busy, "error": ax.error,
                })
            return {
                "type": "state", "t": self._now(), "connected": self._connected, "sim": sim and self._connected,
                "demo": True, "interface": self._interface if self._connected else "",
                "bus": {
                    "in_op": self._connected, "cycle_us": self._setup.cycle_us, "wkc_ok": self._connected,
                    "jitter_us_max": round(jit, 1) if self._connected else 0.0,
                    "jitter_us_rms": round(jit * 0.21, 1) if self._connected else 0.0,
                    "stop_latched": self._stop_latched, "stop_reason": self._stop_reason,
                },
                "axes": axes,
                "tune": dict(self._tune),
            }

    # -- setup -------------------------------------------------------------

    def get_setup(self) -> MachineSetup:
        with self._lock:
            return copy.deepcopy(self._setup)

    def put_setup(self, setup: MachineSetup) -> List[str]:
        warnings: List[str] = []
        names = [a.name for a in setup.axes]
        if len(set(names)) != len(names):
            raise ValueError("Axis names must be unique")
        slaves = [a.slave for a in setup.axes]
        if len(set(slaves)) != len(slaves):
            raise ValueError("Two axes point at the same drive")
        for a in setup.axes:
            if not a.name.strip():
                raise ValueError("Every axis needs a name")
            if a.counts_per_unit <= 0:
                raise ValueError(f"{a.name}: scale must be greater than zero")
            if a.travel_neg < 0 or a.travel_pos < 0:
                raise ValueError(f"{a.name}: travel distances cannot be negative")
            if a.direction not in (1, -1):
                raise ValueError(f"{a.name}: direction must be +1 or -1")
            stim = DEFAULT_STIMULI.get(a.name, {"stroke": 10.0})
            stroke = (a.stimulus or {}).get("stroke") or stim["stroke"]
            if a.travel_pos < stroke:
                warnings.append(
                    f"{a.name}: positive travel {a.travel_pos:g} {a.unit} is shorter than the tuning stroke "
                    f"{stroke:g} {a.unit}. The stroke will be shortened to fit."
                )
            if not a.limit_inputs:
                warnings.append(f"{a.name}: no limit input assigned. Only the travel window protects this axis.")
            if a.vertical and a.travel_neg > 5:
                warnings.append(f"{a.name}: vertical axis with {a.travel_neg:g} {a.unit} of downward travel. Check the clearance below the tool.")
            if a.ferr_trip > (1.0 if a.unit == "mm" else 5.0):
                warnings.append(f"{a.name}: following error trip {a.ferr_trip:g} {a.unit} is wide. The drive's own window (0x6065) still applies.")
            if a.unit == "mm" and a.max_vel > 600:
                warnings.append(f"{a.name}: max velocity {a.max_vel:g} mm/s is {a.max_vel * 0.06:.0f} m/min. Check this is right.")
        with self._lock:
            self._setup = copy.deepcopy(setup)
            for a in setup.axes:
                ax = self._axes.get(a.name)
                if ax is not None:
                    ax.setup = copy.deepcopy(a)
        return warnings

    def import_linuxcnc(self, ini_path: str) -> MachineSetup:
        path = (ini_path or "").strip()
        if not path:
            raise ValueError("Give the path of a LinuxCNC INI file")
        if not path.lower().endswith(".ini"):
            raise ValueError(f"{path} is not an INI file")
        setup = default_setup()
        setup.name = path.replace("\\", "/").split("/")[-1].rsplit(".", 1)[0]
        setup.source = path
        setup.axes[0].travel_neg, setup.axes[0].travel_pos = 10.0, 60.0
        self._log("warn", "Import: [JOINT_3] has no limit input in HAL. A is left without one.")
        self._log("warn", "Import: Y and Z home switches share one input. It was not imported as a limit.")
        return setup

    # -- manual control ----------------------------------------------------

    def arm(self, axis: str) -> None:
        with self._lock:
            ax = self._axis(axis)
            if self._stop_latched:
                raise RuntimeError(f"Stop is latched ({self._stop_reason}). Clear it first.")
            if ax.fault:
                raise RuntimeError(f"{axis} drive is in fault")
            ax.armed = True
            ax.origin = ax.pos
            ax.cmd = ax.pos
            ax.error = ""
        self._log("info", f"{axis} armed. Origin set at the current position.")

    def disarm(self, axis: str) -> None:
        with self._lock:
            ax = self._axis(axis)
            if self._tune["running"] and self._tune.get("axis") == axis:
                raise RuntimeError(f"{axis} is being tuned. Cancel the run first.")
            ax.armed = False
            ax.target = None
            ax.busy = False
            ax.vel = 0.0
        self._log("info", f"{axis} disarmed.")

    def jog(self, axis: str, distance: float, speed: Optional[float] = None) -> None:
        with self._lock:
            ax = self._axis(axis)
            s = ax.setup
            if self._stop_latched:
                raise RuntimeError(f"Stop is latched ({self._stop_reason}). Clear it first.")
            if not ax.armed:
                raise RuntimeError(f"{axis} is not armed")
            if self._tune["running"]:
                raise RuntimeError("A tune run is in progress")
            if not math.isfinite(distance) or distance == 0:
                raise ValueError("Jog distance must be a non-zero number")
            base = ax.target if ax.target is not None else ax.cmd
            target = base + distance
            lo, hi = ax.origin - s.travel_neg, ax.origin + s.travel_pos
            if target < lo - 1e-9 or target > hi + 1e-9:
                room = (hi - base) if distance > 0 else (base - lo)
                raise ValueError(
                    f"{axis} jog {distance:+g} {s.unit} would leave the travel window. "
                    f"{max(room, 0):.3f} {s.unit} left in that direction."
                )
            side = "pos" if distance > 0 else "neg"
            if ax.limits[side]:
                raise RuntimeError(f"{axis} {side} limit input is active. Jog the other way.")
            ax.target = target
            ax.speed = min(abs(speed) if speed else s.max_vel * 0.1, s.max_vel)
            ax.busy = True

    def stop(self) -> None:
        self._latch_stop("user stop")

    def _latch_stop(self, reason: str) -> None:
        with self._lock:
            already = self._stop_latched
            self._stop_latched = True
            if not already:
                self._stop_reason = reason
            for ax in self._axes.values():
                ax.target = None
                ax.busy = False
                ax.vel = 0.0
                ax.stroke_until = 0.0
        self._cancel.set()
        if not already:
            self._emit({"type": "stop", "reason": reason, "t": self._now()})
            self._log("warn", f"Stop latched: {reason}")

    def clear_stop(self) -> None:
        with self._lock:
            for ax in self._axes.values():
                if ax.armed and (ax.limits["neg"] and ax.limits["pos"]):
                    pass  # a 'both' switch still held: allowed to clear, jog off it
            self._stop_latched = False
            self._stop_reason = ""
        self._log("info", "Stop cleared.")

    # -- demo-only hooks (not part of contracts.Service) -------------------

    def demo_set_input(self, axis: str, bit: int, active: bool) -> None:
        """Press or release a drive digital input, as if by hand."""
        with self._lock:
            ax = self._axis(axis)
            if not 0 <= bit < len(ax.forced_di):
                raise ValueError(f"Input bit {bit} does not exist on this drive")
            ax.forced_di[bit] = bool(active)

    def demo_jitter_spike(self, us: float = 180.0) -> None:
        self._jitter_bump = float(us)

    # -- parameters --------------------------------------------------------

    def _default_params(self, axis: str) -> Dict[str, float]:
        p = dict(_COMMON_PARAMS)
        p.update(_AXIS_PARAMS.get(axis, _AXIS_PARAMS["A"]))
        return p

    def _seed_params(self) -> None:
        base = datetime.now().replace(microsecond=0)
        for a in self._setup.axes:
            self._params[a.name] = self._default_params(a.name)
            old = dict(self._params[a.name])
            old["C01.01"] = round(old["C01.01"] * 0.8, 1)
            self._backups[a.name] = [
                {"id": f"{a.name}-first-read", "created": (base - timedelta(days=9, hours=3)).isoformat(),
                 "label": "First read from the drive", "params": old},
                {"id": f"{a.name}-pre-write-1", "created": (base - timedelta(days=2, hours=5)).isoformat(),
                 "label": "Before manual write (C01.01)", "params": dict(self._params[a.name])},
            ]

    def read_params(self, axis: str) -> Dict[str, Any]:
        with self._lock:
            self._axis(axis)
            return {"params": dict(self._params[axis]), "schema": copy.deepcopy(A6_SCHEMA)}

    def _add_backup(self, axis: str, label: str) -> str:
        stamp = datetime.now()
        bid = f"{axis}-{stamp.strftime('%Y%m%d-%H%M%S')}-{len(self._backups.setdefault(axis, []))}"
        self._backups[axis].append({"id": bid, "created": stamp.replace(microsecond=0).isoformat(),
                                    "label": label, "params": dict(self._params[axis])})
        return bid

    def write_params(self, axis: str, values: Dict[str, float]) -> Dict[str, Any]:
        schema = {s["key"]: s for s in A6_SCHEMA}
        with self._lock:
            self._axis(axis)
            if self._tune["running"]:
                raise RuntimeError("A tune run is in progress")
            if not values:
                raise ValueError("Nothing to write")
            for key, val in values.items():
                s = schema.get(key)
                if s is None:
                    raise ValueError(f"Unknown parameter {key}")
                if not s["writable"]:
                    raise ValueError(f"{key} ({s['label']}) is read only")
                if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val):
                    raise ValueError(f"{key}: value must be a number")
                if val < s["min"] or val > s["max"]:
                    raise ValueError(f"{key}: {val:g} is outside {s['min']:g} to {s['max']:g} {s['unit']}".rstrip())
            bid = self._add_backup(axis, "Before manual write (" + ", ".join(sorted(values)) + ")")
            self._params[axis].update(values)
            params = dict(self._params[axis])
        self._log("info", f"{axis}: wrote {len(values)} parameter(s). Backup {bid}.")
        return {"params": params, "backup_id": bid}

    def list_backups(self, axis: str) -> List[Dict[str, Any]]:
        with self._lock:
            self._axis(axis)
            out = [{"id": b["id"], "created": b["created"], "label": b["label"]} for b in self._backups.get(axis, [])]
        return list(reversed(out))

    def restore_backup(self, axis: str, backup_id: str) -> Dict[str, Any]:
        with self._lock:
            self._axis(axis)
            if self._tune["running"]:
                raise RuntimeError("A tune run is in progress")
            found = next((b for b in self._backups.get(axis, []) if b["id"] == backup_id), None)
            if found is None:
                raise KeyError(f"No backup {backup_id} for {axis}")
            bid = self._add_backup(axis, f"Before restore of {found['label']}")
            self._params[axis] = dict(found["params"])
            params = dict(self._params[axis])
        self._log("info", f"{axis}: restored backup {backup_id}.")
        return {"params": params, "backup_id": bid}

    # -- tuning ------------------------------------------------------------

    def _gains_of(self, axis: str) -> Dict[str, float]:
        p = self._params[axis]
        return {name: float(p[key]) for name, key in GAIN_KEYS.items()}

    def _tune_request(self, req: TuneRequest) -> None:
        if not req.axes:
            raise ValueError("Choose at least one axis to tune")
        if req.mode not in ("sequential", "simultaneous"):
            raise ValueError(f"Unknown mode {req.mode}")
        if req.profile not in PROFILES:
            raise ValueError(f"Unknown profile {req.profile}")
        if len(set(req.axes)) != len(req.axes):
            raise ValueError("An axis is listed twice")

    def start_tune(self, req: TuneRequest) -> str:
        self._tune_request(req)
        with self._lock:
            if not self._connected:
                raise RuntimeError("Not connected to a bus")
            if self._tune["running"]:
                raise RuntimeError("A tune run is already in progress")
            if self._stop_latched:
                raise RuntimeError(f"Stop is latched ({self._stop_reason}). Clear it first.")
            for name in req.axes:
                ax = self._axis(name)
                if not ax.armed:
                    raise RuntimeError(f"{name} is not armed. Arm it on the Jog screen first.")
                if ax.busy:
                    raise RuntimeError(f"{name} is still moving")
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + "".join(req.axes)
            self._tune = {"running": True, "run_id": run_id, "phase": "preflight", "axis": req.axes[0]}
            self._cancel.clear()
            self._tune_thread = threading.Thread(target=self._run_tune, args=(run_id, req), name="demo-tune", daemon=True)
            self._tune_thread.start()
        return run_id

    def cancel_tune(self) -> None:
        with self._lock:
            running = self._tune["running"]
        if running:
            self._cancel.set()
            t = self._tune_thread
            if t is not None and t is not threading.current_thread():
                t.join(timeout=5.0)

    def list_runs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {k: v for k, v in run.items() if k not in ("events", "measurements", "_seed")}
                for run in reversed(self._runs)
            ]

    def get_run(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            run = next((r for r in self._runs if r["run_id"] == run_id), None)
            if run is None:
                raise KeyError(f"No run {run_id}")
            if run.get("_seed") is not None and not run.get("measurements"):
                self._materialise_seed(run)
            return {k: copy.copy(v) for k, v in run.items() if k != "_seed"}

    def test_move(self, axes: List[str]) -> Dict[str, Any]:
        if not axes:
            raise ValueError("Choose at least one axis")
        with self._lock:
            if self._stop_latched:
                raise RuntimeError(f"Stop is latched ({self._stop_reason}). Clear it first.")
            if self._tune["running"]:
                raise RuntimeError("A tune run is in progress")
            for name in axes:
                if not self._axis(name).armed:
                    raise RuntimeError(f"{name} is not armed")
            self._cancel.clear()
            for name in axes:
                self._start_stroke(name, max(self._step_s * 2.5, 0.05))
        self._sleep(max(self._step_s * 2.5, 0.02))
        out = []
        with self._lock:
            if self._stop_latched:
                raise RuntimeError(f"Test move stopped: {self._stop_reason}")
            for name in axes:
                ax = self._axis(name)
                out.append(synth_measurement(name, ax.setup, self._gains_of(name), self._rng, label="test_move"))
        return {"measurements": out}

    # -- tune internals ----------------------------------------------------

    def _sleep(self, seconds: float) -> bool:
        """Sleep unless cancelled. True = cancelled."""
        return self._cancel.wait(seconds)

    def _start_stroke(self, axis: str, seconds: float) -> None:
        ax = self._axes.get(axis)
        if ax is None:
            return
        stim = dict(DEFAULT_STIMULI.get(axis, {"stroke": 10.0}))
        stim.update({k: v for k, v in (ax.setup.stimulus or {}).items() if v})
        stroke = min(stim["stroke"], ax.setup.travel_pos)
        ax.stroke = (time.monotonic(), stroke, max(seconds, 0.05))
        ax.stroke_until = time.monotonic() + seconds

    def _axis_plan(self, axis: str, req: TuneRequest, summary: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        """Yields events for one axis. A 'tune.measurement' costs one step of time."""
        prof = dict(PROFILES[req.profile])
        opts = req.options or {}
        margin = float(opts.get("margin", prof["margin"]))
        use_notch = not opts.get("no_notch", False)
        use_ff = not opts.get("no_ff", False)
        repeats = int(opts.get("repeats", 3))
        setup = self._axes[axis].setup
        gains = self._gains_of(axis)
        start_gains = dict(gains)
        notes: List[str] = []

        def progress(phase, message, step=0, of=0):
            return {"type": "tune.progress", "axis": axis, "phase": phase, "message": message, "step": step, "of": of}

        def measure(label, g=None):
            m = synth_measurement(axis, setup, g or gains, self._rng, label=label)
            m["type"] = "tune.measurement"
            return m

        def log(level, message):
            return {"type": "log", "level": level, "message": f"{axis}: {message}"}

        # preflight
        yield progress("preflight", "Checking the drive is in CSP and the stroke fits the travel window", 1, 2)
        yield log("info", "drive torque limit 0x6072 = 80.0 % -> guard 64.0 %")
        yield progress("preflight", "Parameters read. Backup saved before any write", 2, 2)

        # baseline
        yield progress("baseline", "Warm-up move (not scored)", 0, repeats)
        yield measure("baseline_warmup")
        base = []
        for i in range(repeats):
            yield progress("baseline", f"Baseline move {i + 1} of {repeats}", i + 1, repeats)
            m = measure(f"baseline_{i + 1}")
            base.append(m)
            yield m
        scores = [m["metrics"]["score"] for m in base]
        best_score = float(np.mean(scores))
        spread = float(np.std(scores) / (best_score + 1e-12))
        bar = min(0.15, max(0.03, 2 * spread))
        before = {"gains": dict(start_gains), "metrics": {k: round(float(np.mean([m["metrics"][k] for m in base])), 6) for k in base[0]["metrics"]}}
        yield log("info", f"baseline score {best_score * 1000:.2f}, run-to-run spread {spread * 100:.1f} % -> improvement bar {bar * 100:.0f} %")

        counters: Dict[str, int] = {}

        def ladder(phase, key, factor, cap, max_steps=8, lower=False):
            """Step one gain until it rings, stops helping, or hits the cap."""
            nonlocal best_score
            best = gains[key]
            first = counters.get(phase, 0)
            ring_at = None
            ring_meas = None
            stale = 0
            for i in range(1, max_steps + 1):
                cand = gains[key] * factor
                if (not lower and cand > cap) or (lower and cand < cap):
                    yield log("info", f"{phase}: profile cap {cap:g} reached")
                    break
                trial = dict(gains, **{key: round(cand, 2)})
                name, unit = GAIN_TEXT[key]
                yield progress(phase, f"{name} from {gains[key]:g} to {trial[key]:g} {unit}", i, max_steps)
                counters[phase] = first + i
                m = measure(f"{phase}_{first + i}", trial)
                yield m
                if m["verdict"] != "stable":
                    ring_at, ring_meas = trial[key], m
                    break
                gains[key] = trial[key]
                if m["metrics"]["score"] < best_score * (1 - bar):
                    best_score = m["metrics"]["score"]
                    best = trial[key]
                    stale = 0
                else:
                    stale += 1
                    if stale >= 2:
                        yield log("info", f"{phase}: no longer improving, keeping {best:g}")
                        break
            if ring_at is None:
                gains[key] = best
            return best, ring_at, ring_meas

        # speed
        best, ring_at, ring_meas = yield from ladder("speed", "speed_gain_hz", prof["step"], prof["speed_cap"])
        if ring_at is not None and use_notch and ring_meas["resonance"] and 40 <= ring_meas["resonance"]["freq_hz"] <= 500 \
                and ring_meas["verdict"] == "ringing":
            f = ring_meas["resonance"]["freq_hz"]
            yield progress("notch", f"Resonance at {f:g} Hz. Placing notch 3 there and retrying", 1, 1)
            trial = dict(gains, speed_gain_hz=ring_at, notch3_hz=f)
            m = measure("notch_1", trial)
            yield m
            if m["verdict"] == "stable":
                gains.update(speed_gain_hz=ring_at, notch3_hz=f)
                notes.append(f"Notch 3 placed at {f:g} Hz")
                if m["metrics"]["score"] < best_score:
                    best_score = m["metrics"]["score"]
                best, ring_at, ring_meas = yield from ladder("speed", "speed_gain_hz", prof["step"], prof["speed_cap"], 4)
                if ring_at is None:
                    best = gains["speed_gain_hz"]
            else:
                yield log("warn", "notch did not help, removed")
        if ring_at is not None:
            settle = round(ring_at * margin, 1)
            kind = "whined (high frequency)" if ring_meas["verdict"] == "hf" else "rang"
            yield progress("speed", f"{kind.capitalize()} at {ring_at:g} Hz. Settling at {margin:g} x = {settle:g} Hz", 0, 0)
            gains["speed_gain_hz"] = settle
            m = measure("speed_settle")
            yield m
            notes.append(f"Speed gain {kind} at {ring_at:g} Hz, settled at {gains['speed_gain_hz']:g} Hz")
            best_score = min(best_score, m["metrics"]["score"])

        # position
        best, ring_at, ring_meas = yield from ladder("position", "pos_gain_rad_s", 1.2, prof["pos_cap"])
        if ring_at is not None:
            settle = round(ring_at * margin, 1)
            yield progress("position", f"Rang at {ring_at:g} rad/s. Settling at {settle:g} rad/s", 0, 0)
            gains["pos_gain_rad_s"] = settle
            yield measure("position_settle")
            notes.append(f"Position gain rang at {ring_at:g} rad/s, settled at {settle:g} rad/s")

        # integral
        if gains["integral_ms"] > prof["ti_floor"]:
            yield from ladder("integral", "integral_ms", 0.75, prof["ti_floor"], 4, lower=True)
        else:
            yield progress("integral", f"Integral already at the profile floor ({prof['ti_floor']:g} ms)", 0, 0)

        # feedforward
        if not use_ff:
            yield progress("feedforward", "Skipped (switched off in the options)", 0, 0)
        elif self._params[axis].get("C01.16", 0) == 0:
            yield progress("feedforward", "Skipped: torque feedforward source (C01.16) is off on this drive", 0, 0)
            notes.append("Feedforward skipped: source is off on the drive")
        else:
            yield from ladder("feedforward", "torque_ff_pct", 1.15, 200.0, 3)

        # verify
        yield progress("verify", "Measuring the final gains, then 1 s at standstill", 1, 1)
        final = measure("verify")
        yield final
        if final["verdict"] != "stable":
            gains["speed_gain_hz"] = round(gains["speed_gain_hz"] * 0.75, 1)
            yield progress("verify", "Not clean. Backing off speed gain 25 % and checking again", 1, 1)
            final = measure("verify_backoff")
            yield final

        # finalize
        after = {"gains": dict(gains), "metrics": final["metrics"]}
        gain_pct = (1 - after["metrics"]["score"] / before["metrics"]["score"]) * 100
        if final["verdict"] != "stable":
            status = "failed"
            notes.append("Final check failed. Original gains restored")
        elif gain_pct >= bar * 100:
            status = "improved"
            notes.append(f"Score improved {gain_pct:.0f} %")
        elif any("settled" in n for n in notes):
            status = "margin_limited"
            notes.append("Already at the stability margin. Gains set to the margin, score about the same")
        else:
            status = "no_change"
            notes.append("No step beat the improvement bar")
        if req.dry_run:
            notes.append("Dry run: nothing was written to the drive")
        yield progress("finalize", "Dry run: nothing written" if req.dry_run else "Gains written and stored by the drive", 1, 1)
        summary[axis] = {"before": before, "after": after, "notes": notes, "status": status}

    def _apply_gains(self, axis: str, gains: Dict[str, float]) -> None:
        for name, key in GAIN_KEYS.items():
            if name in gains:
                self._params[axis][key] = gains[name]

    def _run_tune(self, run_id: str, req: TuneRequest) -> None:
        started = datetime.now().replace(microsecond=0)
        journal: List[Dict[str, Any]] = []
        summary: Dict[str, Any] = {}
        status = "failed"
        error = ""

        def emit(ev: Dict[str, Any]) -> None:
            ev = dict(ev)
            ev["run_id"] = run_id
            ev.setdefault("t", self._now())
            journal.append(ev)
            self._emit(ev)

        request = asdict(req)
        with self._lock:
            n_meas = 26 * len(req.axes) if req.mode == "sequential" else 26
        emit({"type": "tune.started", "request": request, "estimate_s": round(n_meas * max(self._step_s, 0.01) * 1.1, 1)})
        try:
            with self._lock:
                for name in req.axes:
                    self._add_backup(name, f"Before tune run {run_id}")
            plans = {name: self._axis_plan(name, req, summary) for name in req.axes}
            order = list(req.axes)
            cancelled = False

            def advance(name: str) -> bool:
                """Run one axis up to and including its next measurement. False = plan done."""
                for ev in plans[name]:
                    if ev["type"] == "tune.progress":
                        with self._lock:
                            self._tune.update(phase=ev["phase"], axis=name)
                    if ev["type"] == "tune.measurement":
                        with self._lock:
                            self._start_stroke(name, self._step_s)
                        return_ev = ev
                        pending.append(return_ev)
                        return True
                    emit(ev)
                return False

            if req.mode == "sequential":
                for name in order:
                    while True:
                        pending: List[Dict[str, Any]] = []
                        more = advance(name)
                        if pending:
                            cancelled = self._sleep(self._step_s)
                            if cancelled:
                                break
                            for ev in pending:
                                emit(ev)
                        if not more:
                            break
                    if cancelled:
                        break
            else:
                live = list(order)
                while live and not cancelled:
                    pending = []
                    for name in list(live):
                        if not advance(name):
                            live.remove(name)
                    if pending:
                        cancelled = self._sleep(self._step_s)
                        if cancelled:
                            break
                        for ev in pending:
                            emit(ev)
            with self._lock:
                stopped = self._stop_latched
                reason = self._stop_reason
            if cancelled:
                status = "failed" if stopped and reason != "user stop" else "cancelled"
                for name in req.axes:
                    summary.setdefault(name, {"before": {"gains": self._gains_of(name), "metrics": {}},
                                              "after": {"gains": self._gains_of(name), "metrics": {}},
                                              "notes": [], "status": status})
                    summary[name]["notes"] = [
                        (f"Stopped: {reason}. " if stopped else "Cancelled. ") + "Original gains restored"
                    ]
                    summary[name]["after"] = copy.deepcopy(summary[name]["before"])
                    summary[name]["status"] = status
                emit({"type": "log", "level": "warn", "message": "Run cancelled. Original gains restored on every axis."})
            else:
                sts = [summary[n]["status"] for n in req.axes]
                if req.dry_run:
                    status = "dry_run"
                elif "failed" in sts:
                    status = "failed"
                elif "improved" in sts:
                    status = "improved"
                elif "margin_limited" in sts:
                    status = "margin_limited"
                else:
                    status = "no_change"
                if not req.dry_run:
                    with self._lock:
                        for name in req.axes:
                            if summary[name]["status"] in ("improved", "margin_limited"):
                                self._apply_gains(name, summary[name]["after"]["gains"])
        except Exception as exc:  # pragma: no cover - demo safety net
            error = str(exc)
            status = "failed"
            emit({"type": "log", "level": "error", "message": f"Run failed: {exc}"})
        finally:
            finished = {"type": "tune.finished", "status": status, "summary": summary}
            if error:
                finished["error"] = error
            run = {
                "run_id": run_id, "started": started.isoformat(),
                "finished": datetime.now().replace(microsecond=0).isoformat(),
                "status": status, "axes": list(req.axes), "mode": req.mode, "profile": req.profile,
                "dry_run": req.dry_run, "request": request, "summary": summary,
                "machine": self._setup.name, "interface": self._interface,
            }
            with self._lock:
                for ax in self._axes.values():
                    ax.stroke_until = 0.0
                self._tune = {"running": False, "run_id": "", "phase": "", "axis": ""}
            emit(finished)
            run["events"] = journal
            run["measurements"] = [e for e in journal if e["type"] == "tune.measurement"]
            with self._lock:
                self._runs.append(run)

    # -- seeded history ----------------------------------------------------

    def _seed_runs(self) -> None:
        now = datetime.now().replace(microsecond=0)
        for days, axes, profile, mode, dry in ((6, ["Y"], "balanced", "sequential", False),
                                               (2, ["X", "Y"], "conservative", "simultaneous", True)):
            started = now - timedelta(days=days, hours=2, minutes=13)
            self._runs.append({
                "run_id": started.strftime("%Y%m%d-%H%M%S") + "-" + "".join(axes),
                "started": started.isoformat(), "finished": (started + timedelta(minutes=4, seconds=38)).isoformat(),
                "status": "", "axes": axes, "mode": mode, "profile": profile, "dry_run": dry,
                "request": {"axes": axes, "mode": mode, "profile": profile, "dry_run": dry, "options": {}},
                "summary": {}, "machine": self._setup.name, "interface": "sim://a6x4",
                "_seed": days, "events": [], "measurements": [],
            })
        for run in self._runs:
            self._materialise_seed(run)

    def _materialise_seed(self, run: Dict[str, Any]) -> None:
        """Replay the tune plan instantly to fill a historical run."""
        req = TuneRequest(**run["request"])
        saved_params = copy.deepcopy(self._params)
        saved_axes = self._axes
        saved_rng = self._rng
        self._rng = np.random.default_rng(100 + int(run["_seed"]))
        self._axes = {a.name: _Axis(a, 0.0) for a in self._setup.axes}
        try:
            summary: Dict[str, Any] = {}
            events: List[Dict[str, Any]] = []
            t = 0.0
            for name in req.axes:
                for ev in self._axis_plan(name, req, summary):
                    ev = dict(ev, run_id=run["run_id"], t=round(t, 2))
                    if ev["type"] == "tune.measurement":
                        t += 9.5
                    events.append(ev)
            sts = [summary[n]["status"] for n in req.axes]
            status = "dry_run" if req.dry_run else ("improved" if "improved" in sts else
                                                    "margin_limited" if "margin_limited" in sts else "no_change")
            events.append({"type": "tune.finished", "run_id": run["run_id"], "status": status, "summary": summary, "t": t})
            run.update(status=status, summary=summary, events=events,
                       measurements=[e for e in events if e["type"] == "tune.measurement"])
        finally:
            self._params = saved_params
            self._axes = saved_axes
            self._rng = saved_rng
            run["_seed"] = None

    # -- ticker ------------------------------------------------------------

    def _switch_inputs(self, ax: _Axis) -> List[bool]:
        """Physical end stops: just outside the default travel window."""
        s = ax.setup
        rel = ax.pos - ax.origin if ax.armed else 0.0
        di = list(ax.forced_di)
        for li in s.limit_inputs:
            if not 0 <= li.bit < len(di):
                continue
            hit = False
            if li.side in ("neg", "both") and rel <= -(s.travel_neg - 0.5) and s.travel_neg > 0.5:
                hit = True
            if li.side in ("pos", "both") and rel >= (s.travel_pos - 0.5) and s.travel_pos > 0.5:
                hit = True
            if hit:
                di[li.bit] = li.active_high
        return di

    def _step(self, dt: float) -> List[Event]:
        events: List[Event] = []
        stop_reason = ""
        now = time.monotonic()
        with self._lock:
            if not self._connected:
                return events
            for ax in self._axes.values():
                s = ax.setup
                prev = ax.pos
                if ax.stroke_until > now and ax.armed:
                    t0, stroke, period = ax.stroke
                    phase = ((now - t0) / period) % 1.0
                    ax.pos = ax.origin + stroke * 0.5 * (1 - math.cos(2 * math.pi * phase * 2))
                    ax.cmd = ax.pos
                    ax.busy = True
                elif ax.target is not None:
                    d = ax.target - ax.pos
                    step = ax.speed * dt
                    if abs(d) <= step:
                        ax.pos = ax.target
                        ax.target = None
                        ax.busy = False
                    else:
                        ax.pos += math.copysign(step, d)
                    ax.cmd = ax.pos
                elif ax.busy:
                    ax.busy = False
                    if ax.armed and ax.stroke_until:
                        ax.pos = ax.origin
                        ax.cmd = ax.pos
                    ax.stroke_until = 0.0
                ax.vel = (ax.pos - prev) / dt
                ax.di = self._switch_inputs(ax)
                new = {"neg": False, "pos": False}
                for li in s.limit_inputs:
                    if 0 <= li.bit < len(ax.di) and ax.di[li.bit] == li.active_high:
                        if li.side in ("neg", "both"):
                            new["neg"] = True
                        if li.side in ("pos", "both"):
                            new["pos"] = True
                for side in ("neg", "pos"):
                    if new[side] != ax.limits[side]:
                        events.append({"type": "limit", "axis": s.name, "side": side, "active": new[side], "t": self._now()})
                        if new[side] and ax.armed and not self._stop_latched and not stop_reason:
                            stop_reason = f"limit {s.name} {side}"
                ax.limits = new
        if stop_reason:
            for ev in events:
                self._emit(ev)
            self._latch_stop(stop_reason)
            return []
        return events

    def _scope(self) -> Optional[Event]:
        with self._lock:
            if not self._connected or not self._axes:
                return None
            n, dt = 20, 0.005
            axes = {}
            for ax in self._axes.values():
                s = ax.setup
                k = 1.0 if s.unit == "mm" else 5.0
                base_t = (12.0 if s.vertical else 0.0) if ax.armed else 0.0
                moving = 1.0 if ax.busy else 0.0
                ferr = self._rng.normal(0, 0.00009 * k, n) * (1.0 if ax.armed else 0.0) \
                    + moving * 0.004 * k * ax.vel / max(s.max_vel, 1e-6)
                tq = base_t + self._rng.normal(0, 0.3, n) * (1.0 if ax.armed else 0.0) \
                    + moving * 7.0 * math.copysign(1.0, ax.vel or 1.0)
                vel = np.full(n, ax.vel) + self._rng.normal(0, 0.002, n) * (1.0 if ax.armed else 0.0)
                axes[s.name] = {
                    "ferr": [round(float(x), 6) for x in ferr],
                    "torque_pct": [round(float(x), 2) for x in tq],
                    "vel": [round(float(x), 4) for x in vel],
                }
            return {"type": "scope", "t0": round(self._now() - n * dt, 3), "dt": dt, "axes": axes}

    def _loop(self) -> None:
        i = 0
        nxt = time.monotonic()
        while not self._closed:
            nxt += self._tick
            delay = nxt - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.monotonic()
            try:
                for ev in self._step(self._tick):
                    self._emit(ev)
                self._emit(self.status())
                i += 1
                if i % 2 == 0:
                    sc = self._scope()
                    if sc:
                        self._emit(sc)
            except Exception:  # pragma: no cover - keep the demo alive
                pass
