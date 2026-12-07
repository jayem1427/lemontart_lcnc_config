"""Tuning campaign configuration: stimulus, knobs, profiles.

Ported from the Lemontart one-click tuner (engine v2.1). The numbers are the
ones validated on the mill on 2026-11-27; the only changes are that axis
names are arbitrary and the default stimulus is derived from the axis setup
instead of a per-machine table.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Dict, List, Optional, Tuple

from ..contracts import AxisSetup
from .trajectory import plan_scurve

# Canonical parameter roles the engine may write (see drives.base.TuningMap).
CORE_GAIN_KEYS = ("speed_gain_hz", "pos_gain_rad_s", "integral_ms")
NOTCH_KEYS = ("notch_freq_hz", "notch_width_pct", "notch_depth_pct")
MODE_KEY = "manual_mode"
FF_KEYS = ("torque_ff_pct",)
TOUCHABLE_KEYS = CORE_GAIN_KEYS + NOTCH_KEYS + FF_KEYS + (MODE_KEY,)

# Score = peak + SCORE_RMS_WEIGHT * rms, both in axis units. Lower is better.
SCORE_RMS_WEIGHT = 2.0


@dataclass
class StimulusSpec:
    """One repeatable back-and-forth move used for every measurement.

    Relative strokes from wherever the axis sits when the campaign starts.
    The same spec is reused for every step: comparability matters more than
    the exact numbers.
    """

    axis: str
    stroke: float  # axis units, unsigned; direction picked in preflight
    feed: float  # axis units per minute
    cycles: int = 3
    dwell_s: float = 0.25
    settle_s: float = 0.5
    unit: str = "mm"

    def leg_time_s(self) -> float:
        if self.feed <= 0:
            return 1.0
        return abs(self.stroke) / (self.feed / 60.0)

    def total_time_s(self) -> float:
        per_leg = self.leg_time_s() + self.dwell_s
        return self.cycles * 2.0 * per_leg + self.settle_s

    def describe(self) -> str:
        return (
            f"{self.cycles}x 0<->{self.stroke:g} {self.unit} @ F{self.feed:g} "
            f"(~{self.total_time_s():.1f}s per measurement)"
        )


def default_stimulus(axis: AxisSetup) -> StimulusSpec:
    """Stimulus for an axis: derived from its travel and limits, then
    overridden by ``AxisSetup.stimulus`` (stroke, feed, cycles, dwell_s,
    settle_s).

    Derivation: stroke is 40 % of the travel window (80 % of the positive
    travel for a vertical axis, which only moves up first), capped at 40 mm /
    60 deg. Speed is 30 % of the axis maximum, lowered until accelerating and
    braking take at most half the stroke, so every leg has a cruise section.
    """
    over = dict(axis.stimulus or {})
    if axis.vertical:
        room = 0.8 * axis.travel_pos
    else:
        room = 0.4 * (axis.travel_neg + axis.travel_pos)
    cap = 40.0 if axis.unit == "mm" else 60.0
    stroke = abs(float(over.get("stroke", min(room, cap))))
    if stroke <= 0.0:
        raise ValueError(
            f"axis {axis.name}: no travel configured for a tuning stroke "
            "(set travel_neg / travel_pos)"
        )
    if "feed" in over:
        feed = abs(float(over["feed"]))
    else:
        v = 0.3 * axis.max_vel
        for _ in range(60):
            curve = plan_scurve(stroke, v, axis.max_accel, axis.max_jerk)
            if curve.v_peak * curve.t_accel <= 0.5 * stroke and curve.v_peak >= v * 0.999:
                break
            v *= 0.9
        feed = v * 60.0
    return StimulusSpec(
        axis=axis.name,
        stroke=stroke,
        feed=min(feed, axis.max_vel * 60.0),
        cycles=max(1, int(over.get("cycles", 3))),
        dwell_s=float(over.get("dwell_s", over.get("dwell", 0.25))),
        settle_s=float(over.get("settle_s", over.get("settle", 0.5))),
        unit=axis.unit,
    )


@dataclass
class OneClickConfig:
    axis: str
    profile: str = "balanced"
    stimulus: Optional[StimulusSpec] = None
    dry_run: bool = False

    # Ladder shape
    speed_step_ratio: float = 1.25
    speed_gain_max_hz: float = 200.0
    # Rule of thumb: speed gain above ~1/4 of the torque filter cutoff fights
    # the filter's phase lag. 0 disables the cap.
    speed_vs_filter_cap: float = 0.25
    pos_step_ratio: float = 1.2
    pos_to_speed_ratio: float = 2.0  # position gain rad/s ~ 2x speed gain Hz
    pos_gain_max_rad_s: float = 400.0
    integral_step_ratio: float = 0.7
    integral_min_ms: float = 2.0
    max_steps_per_phase: int = 8
    max_stall_steps: int = 2
    backoff_ratio: float = 0.75  # verify backoff / rescue softening step
    rescue_max_steps: int = 3
    # Stability margin: when a ladder step rings, the gain is set to
    # margin_ratio x the FIRST ringing gain, not to the last stable step.
    # 0.55 is ~5 dB of gain margin.
    margin_ratio: float = 0.55
    # Baseline is measured this many times; the run-to-run spread sets the
    # smallest score change that counts as a real improvement.
    baseline_repeats: int = 3
    # Unscored warm-up moves before the baseline repeats (the first move of a
    # campaign can carry a start-up transient). 0 = off.
    baseline_warmup: int = 1
    noise_k: float = 2.0  # improvement must beat noise_k x spread (%)
    max_noise_threshold_pct: float = 15.0
    # Torque guard (% rated). A clipped torque hides instability. Lowered at
    # preflight to torque_guard_drive_ratio x the drive's 0x6072.
    torque_guard_pct: float = 250.0
    torque_guard_drive_ratio: float = 0.8
    # Sensitivity |S| from commanded position vs following error. 0 = report
    # only; >0 marks a step unstable when the measured peak Ms exceeds it.
    ms_max: float = 0.0
    frf_nperseg: int = 256
    # Torque feedforward phase. Runs only when the drive's torque FF source
    # is already on; the tuner never switches it on.
    ff_enabled: bool = True
    ff_step_ratio: float = 1.15
    ff_min_pct: float = 50.0
    ff_max_pct: float = 200.0
    ff_improve_min_pct: float = 3.0
    # Extra verify points, axis units from the start position. A vertical
    # axis accepts only positive (upward) offsets. Empty = start only.
    verify_offsets: Tuple[float, ...] = ()
    # Standstill noise gate at verify.
    rest_capture_s: float = 1.0
    # Measured about the mean (AC rms): a vertical axis holds a steady
    # gravity torque that is not oscillation.
    rest_torque_rms_max_pct: float = 5.0
    rest_ferr_rms_max: float = 0.002  # axis units
    # Hardware behaviour
    live_writes: bool = False  # write gains with the drive enabled
    settle_ferr: float = 0.02  # after re-enable, |FERR| must stay below this...
    settle_hold_s: float = 0.3  # ...for this long...
    settle_timeout_s: float = 5.0  # ...within this time, or the run stops
    # 0x6065 is widened to this (axis units) for the run and restored after.
    # Never narrowed: a drive whose window is already wider keeps it.
    ferr_window_tuning: float = 1.0

    # Acceptance / stability gates
    improvement_min_pct: float = 3.0  # keep climbing only if score improves
    integral_improve_min_pct: float = 0.5  # RMS gate for the integral phase
    integral_peak_guard_pct: float = 10.0  # peak may not regress more
    integral_skip_improved_pct: float = 0.0
    keep_best_min_improve_pct: float = 1.0  # salvage best stable step after verify fail
    verify_hf_margin: float = 0.12  # verify HF fail needs baseline_hf + this margin
    hf_fail: float = 0.35
    ring_fail: float = 0.85
    min_prominence_ratio: float = 4.0
    # A spectral peak below this absolute amplitude (axis units) is noise.
    min_resonance_amplitude: float = 0.001
    # ...and it must stand out against the tracking error itself: forced
    # motion harmonics have huge prominence but little of the buffer RMS.
    resonance_vs_rms: float = 0.10
    # Ignore FFT peaks below ~gate_min_hz_factor / leg_time (capped): that
    # band is dominated by the stimulus pulse train, not mechanics.
    gate_min_hz_factor: float = 6.0
    gate_min_hz_floor: float = 25.0
    gate_min_hz_cap: float = 120.0
    min_meaningful_rms: float = 0.0005
    # The move is aborted when |FERR| crosses this fraction of the drive's
    # 0x6065 window (or ferr_abort_fallback when 0x6065 is unreadable).
    ferr_abort_ratio: float = 0.8
    ferr_abort_fallback: float = 0.8  # axis units
    # Upper bound on that abort limit, whatever the drive's window says: a
    # drive with 0x6065 set very wide (or switched off) must not leave a
    # tuning move without a following-error stop.
    ferr_abort_max: float = 5.0  # axis units

    # Notch handling
    allow_notch: bool = True
    notch_width_pct: float = 5.0
    notch_depth_pct: float = 10.0
    notch_min_hz: float = 40.0
    notch_max_hz: float = 500.0

    # Persistence
    save_presets: bool = True

    @classmethod
    def for_axis(
        cls,
        axis: str,
        profile: str = "balanced",
        stimulus: Optional[StimulusSpec] = None,
        **overrides: Any,
    ) -> "OneClickConfig":
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r} (have {sorted(PROFILES)})")
        kwargs: Dict[str, Any] = dict(PROFILES[profile])
        kwargs.update(overrides)
        return cls(axis=axis, profile=profile, stimulus=stimulus, **kwargs)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Profile knobs only: everything else stays at the dataclass defaults.
PROFILES: Dict[str, Dict[str, Any]] = {
    "conservative": dict(
        speed_step_ratio=1.15,
        speed_gain_max_hz=120.0,
        pos_gain_max_rad_s=250.0,
        max_steps_per_phase=6,
        improvement_min_pct=4.0,
        integral_min_ms=3.0,
        margin_ratio=0.5,
    ),
    "balanced": dict(integral_min_ms=3.0),
    "aggressive": dict(
        speed_step_ratio=1.4,
        speed_gain_max_hz=400.0,
        pos_gain_max_rad_s=800.0,
        max_steps_per_phase=10,
        improvement_min_pct=2.0,
        integral_min_ms=1.0,
        margin_ratio=0.65,
    ),
}

_RESERVED = {"axis", "profile", "stimulus", "dry_run"}


def config_for_axis(
    axis: AxisSetup,
    profile: str = "balanced",
    dry_run: bool = False,
    options: Optional[Dict[str, Any]] = None,
) -> Tuple[OneClickConfig, List[str]]:
    """Config for an AxisSetup. Returns (config, ignored option names).

    ``options`` are OneClickConfig field overrides (TuneRequest.options);
    unknown names are ignored and reported, never guessed at.
    """
    known = {f.name for f in fields(OneClickConfig)} - _RESERVED
    overrides: Dict[str, Any] = {}
    ignored: List[str] = []
    for key, value in (options or {}).items():
        if key not in known:
            ignored.append(key)
        elif key == "verify_offsets":
            overrides[key] = tuple(float(v) for v in value)
        else:
            overrides[key] = value
    cfg = OneClickConfig.for_axis(
        axis.name,
        profile=profile,
        stimulus=default_stimulus(axis),
        dry_run=dry_run,
        **overrides,
    )
    return cfg, ignored


def estimate_campaign_seconds(cfg: OneClickConfig) -> float:
    """Rough worst-case duration for the confirm dialog / CLI banner."""
    stim = cfg.stimulus
    stim_s = stim.total_time_s() if stim is not None else 3.0
    if cfg.dry_run:
        return (cfg.baseline_warmup + max(1, cfg.baseline_repeats)) * (stim_s + 0.5)
    measures = (
        cfg.baseline_warmup
        + max(1, cfg.baseline_repeats)
        + cfg.rescue_max_steps
        + (cfg.max_steps_per_phase + 1) * 2  # speed + position (+ notch retry)
        + cfg.max_steps_per_phase  # integral
        + (cfg.max_steps_per_phase if cfg.ff_enabled else 0)
        + 2  # verify (+ one backoff re-verify)
        + len(cfg.verify_offsets)
        + (1 if cfg.verify_offsets else 0)
    )
    write_overhead_s = 0.3 if cfg.live_writes else 1.5  # disable -> SDO -> enable
    return measures * (stim_s + write_overhead_s)
