"""One-click per-axis tuning engine.

Port of the Lemontart mill's ``a6_auto_tune.OneClickTuner`` (engine v2.1,
run on the machine on 2026-11-27) with the LinuxCNC parts replaced by a
``TuneIO`` object (see ``engine.io``). The campaign for one axis:

    PREFLIGHT   drive enabled and healthy, stimulus fits the travel window,
                torque guard derived from the drive's 0x6072
    BASELINE    read the gains, save a ``pre_one_click`` backup, widen 0x6065
                for the run, one unscored warm-up move, then N repeats whose
                spread sets the smallest improvement that counts
    RESCUE      if the baseline already rings: notch or soften until stable
    SPEED       climb the speed loop gain until the stability gate trips or
                improvement stalls; on a ring, settle at margin_ratio x the
                first ringing gain. A clear resonance gets one notch attempt.
    POSITION    climb the position loop gain toward ~2x the speed gain
    INTEGRAL    tighten the speed integral while RMS improves
    FEEDFORWARD hill-climb torque FF (only if the drive already has it on)
    VERIFY      re-measure (plus a standstill noise check); back off once,
                salvage the best stable step, or restore the baseline
    FINALIZE    save a ``one_click`` backup, restore 0x6065, write the journal

The engine is a generator (``steps()``): every time it needs the machine to
do something that takes time (a stimulus move, a standstill capture, a move
to another position) it yields a request and is resumed with the result.
``run()`` serves those requests through the IO for a single axis; the
simultaneous coordinator serves several engines at once so their stimuli can
be played in the same bus cycle. SDO writes are done inline by the engine.

Safety model (unchanged from the original):

* only parameters that were read successfully at baseline are ever written
* every move is watched: it is aborted when |FERR| crosses
  ``ferr_abort_ratio`` x the drive's 0x6065 window
* cancel or any error restores every touched parameter to its baseline
* the widened 0x6065 is restored in a ``finally`` block
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

import numpy as np

from .config import (
    CORE_GAIN_KEYS,
    MODE_KEY,
    NOTCH_KEYS,
    SCORE_RMS_WEIGHT,
    TOUCHABLE_KEYS,
    OneClickConfig,
)
from .frf import SensitivityReport, sensitivity
from .journal import EventHook, TuneJournal
from .resonance import ResonanceReport, analyze_ferr_resonance, suggest_manual_notch

ProgressFn = Callable[[str, str, Optional[int], Optional[int]], None]
MeasurementFn = Callable[["Measurement", Dict[str, Any]], None]


class OneClickError(RuntimeError):
    """Campaign-fatal problem (preflight failure, SDO write failure, ...)."""


class OneClickCancelled(RuntimeError):
    """The operator cancelled: the engine reverts and finalizes."""


# ---------------------------------------------------------------------------
# Requests the engine yields. The driver answers each with ``gen.send(...)``.
# ---------------------------------------------------------------------------


@dataclass
class StimulusRequest:
    """Play the stimulus now. Answer: ``(samples, meta)``.

    ``samples``: following error in axis units, one per bus cycle.
    ``meta`` keys: aborted, abort_reason, tripped_ferr, position_drift, fs_hz,
    torque_pct (array or None), pos_cmd (array or None), machine_fault (bool),
    capture_error (str or None).
    """

    label: str


@dataclass
class RestRequest:
    """Capture at standstill. Answer: ``{"ferr", "torque_pct", "fs_hz"}`` or None."""

    label: str
    seconds: float


@dataclass
class MoveRequest:
    """Move the axis to ``target`` (axis units, session frame). Answer: None."""

    target: float
    feed: float


MeasureGen = Generator[Any, Any, "Measurement"]


# ---------------------------------------------------------------------------
# Measurement / result
# ---------------------------------------------------------------------------


@dataclass
class Measurement:
    label: str
    n_samples: int
    peak: float
    rms: float
    score: float
    unstable: bool
    unstable_why: str
    aborted: bool
    abort_reason: str
    dominant_hz: Optional[float]
    dominant_mag: Optional[float]
    report: Optional[ResonanceReport] = None
    torque_peak_pct: Optional[float] = None
    fs_hz: float = 1000.0
    ms: Optional[float] = None  # sensitivity peak
    f_ms_hz: Optional[float] = None
    gains: Dict[str, float] = field(default_factory=dict)

    def summary(self) -> str:
        gate = "UNSTABLE" if self.unstable else "stable"
        dom = f" dom={self.dominant_hz:.1f}Hz" if self.dominant_hz is not None else ""
        tq = f" tq={self.torque_peak_pct:.0f}%" if self.torque_peak_pct is not None else ""
        return (
            f"{self.label}: peak={self.peak:.5f} rms={self.rms:.5f} "
            f"score={self.score:.5f} {gate}{dom}{tq}"
            + (f" [{self.unstable_why}]" if self.unstable else "")
        )

    def verdict(self) -> str:
        """stable | ringing | hf | fault (the UI's four states)."""
        if not self.unstable:
            return "stable"
        if self.aborted:
            return "fault"
        reasons = [r.strip() for r in self.unstable_why.split(";") if r.strip()]
        if reasons and all(r.startswith("HF energy") for r in reasons):
            return "hf"
        return "ringing"

    def metrics(self) -> Dict[str, Any]:
        return {
            "ferr_rms": self.rms,
            "ferr_peak": self.peak,
            "torque_peak_pct": self.torque_peak_pct,
            "ms": self.ms,
            "score": self.score,
        }


def report_to_dict(report: Optional[ResonanceReport]) -> Dict[str, Any]:
    if report is None:
        return {}
    return {
        "n_samples": int(report.n_samples),
        "peak_abs": float(report.peak_abs),
        "rms": float(report.rms),
        "hf_energy_ratio": float(report.hf_energy_ratio),
        "ring_score": float(report.ring_score),
        "gate_stable": bool(report.stable),
        "gate_reason": str(report.reason),
        "peaks": [
            {
                "freq_hz": float(p.freq_hz),
                "magnitude": float(p.magnitude),
                "prominence": float(p.prominence),
            }
            for p in (report.peaks or [])[:5]
        ],
    }


@dataclass
class OneClickResult:
    axis: str
    # improved | margin_limited | no_change | reverted | dry_run | failed | cancelled
    status: str
    reason: str
    journal_dir: Optional[str]
    baseline_values: Dict[str, float] = field(default_factory=dict)
    final_values: Dict[str, float] = field(default_factory=dict)
    baseline_score: Optional[float] = None
    final_score: Optional[float] = None
    improvement_pct: Optional[float] = None
    preset_name: Optional[str] = None
    backup_name: Optional[str] = None
    measurements: int = 0
    baseline_metrics: Dict[str, Any] = field(default_factory=dict)
    final_metrics: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    def changed(self) -> Dict[str, Tuple[Optional[float], Optional[float]]]:
        return {
            k: (self.baseline_values.get(k), self.final_values.get(k))
            for k in sorted(set(self.baseline_values) | set(self.final_values))
            if self.baseline_values.get(k) != self.final_values.get(k)
        }

    def summary(self) -> str:
        bits = [f"{self.axis}: {self.status.upper()} - {self.reason}"]
        if self.baseline_score is not None and self.final_score is not None:
            bits.append(
                f"score {self.baseline_score:.5f} -> {self.final_score:.5f}"
                + (
                    f" ({self.improvement_pct:+.1f}%)"
                    if self.improvement_pct is not None
                    else ""
                )
            )
        for key, (old, new) in self.changed().items():
            bits.append(f"{key}: {_fmt(old)} -> {_fmt(new)}")
        if self.preset_name:
            bits.append(f"backup of the result: {self.preset_name}")
        if self.journal_dir:
            bits.append(f"journal: {self.journal_dir}")
        return "\n".join(bits)

    def to_dict(self) -> Dict[str, Any]:
        """Shape used by the ``tune.finished`` event's per-axis summary."""
        return {
            "status": self.status,
            "reason": self.reason,
            "before": {**self.baseline_values, "metrics": self.baseline_metrics},
            "after": {**self.final_values, "metrics": self.final_metrics},
            "improvement_pct": self.improvement_pct,
            "measurements": self.measurements,
            "backup_before": self.backup_name,
            "backup_after": self.preset_name,
            "journal_dir": self.journal_dir,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class OneClickTuner:
    """State machine that drives one axis campaign. One instance per run."""

    def __init__(
        self,
        config: OneClickConfig,
        io: Any,
        journal_dir: Optional[str] = None,
        progress: Optional[ProgressFn] = None,
        on_measurement: Optional[MeasurementFn] = None,
        journal_hook: Optional[EventHook] = None,
        cancel: Optional[threading.Event] = None,
    ) -> None:
        self.cfg = config
        if self.cfg.stimulus is None:
            raise ValueError(f"no stimulus for axis {config.axis!r}")
        self.io = io
        self.unit: str = getattr(io, "unit", "mm")
        self.journal = TuneJournal(
            journal_dir,
            config.axis,
            header={
                "profile": config.profile,
                "stimulus": config.stimulus.describe(),
                "dry run": config.dry_run,
                "io": getattr(io, "name", "?"),
            },
            hook=journal_hook,
        )
        self.journal.event("setup", "config", "campaign configuration", config=config.to_dict())
        self._progress_fn = progress
        self._measurement_fn = on_measurement
        self._cancel = cancel if cancel is not None else threading.Event()

        # Campaign state
        self._baseline: Dict[str, float] = {}
        self._ok_keys: List[str] = []
        self._current: Dict[str, float] = {}
        self._touched: set = set()
        self._best_values: Dict[str, float] = {}
        self._best_score: float = math.inf
        self._baseline_score: Optional[float] = None
        self._baseline_hf: Optional[float] = None
        self._abort_ferr: float = config.ferr_abort_fallback
        self._measure_count = 0
        self._notch_attempted = False
        self._notch_applied = False
        self._signed_stroke: float = abs(config.stimulus.stroke)
        self._ferr_relaxed = False
        self._improve_pct: float = config.improvement_min_pct
        self._torque_guard: float = config.torque_guard_pct
        self._first_unstable: Dict[str, float] = {}
        self._rest_baseline: Optional[Dict[str, float]] = None
        self._vertical = False
        self._notch_off: float = float(getattr(io, "notch_disabled_hz", 8000.0))
        self._last: Optional[Measurement] = None  # most recent own measurement
        self.result: Optional[OneClickResult] = None

    # -- public API ----------------------------------------------------------

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel

    @property
    def signed_stroke(self) -> float:
        return self._signed_stroke

    @property
    def abort_ferr(self) -> float:
        return self._abort_ferr

    @property
    def noise_bar_pct(self) -> float:
        """Smallest score change (%) that is not run-to-run noise."""
        return self._improve_pct

    def current_gains(self) -> Dict[str, float]:
        return {k: self._current[k] for k in TOUCHABLE_KEYS if k in self._current}

    def run(self) -> OneClickResult:
        """Run the whole campaign on one axis, serving requests via the IO."""
        gen = self.steps()
        try:
            request = next(gen)
            while True:
                try:
                    answer = self._serve(request)
                except BaseException as exc:  # noqa: BLE001 - engine decides
                    request = gen.throw(exc)
                    continue
                request = gen.send(answer)
        except StopIteration as stop:
            return stop.value

    def _serve(self, request: Any) -> Any:
        if isinstance(request, StimulusRequest):
            return self.io.run_stimulus(
                self.cfg.stimulus, self._signed_stroke, self._abort_ferr, self._cancel
            )
        if isinstance(request, RestRequest):
            return self.io.capture_rest(request.seconds)
        if isinstance(request, MoveRequest):
            return self.io.move_to(request.target, request.feed)
        raise OneClickError(f"unknown engine request {request!r}")

    def steps(self) -> Generator[Any, Any, OneClickResult]:
        """The campaign as a generator of requests; returns the result."""
        axis = self.cfg.axis
        result = OneClickResult(
            axis=axis,
            status="failed",
            reason="did not start",
            journal_dir=self.journal.dir,
        )
        self.result = result
        session_open = False
        try:
            self._progress("preflight", "checking drive state...")
            self._preflight()

            self._progress("baseline", "reading drive parameters...")
            self._read_baseline()
            result.baseline_values = {
                k: self._baseline[k] for k in TOUCHABLE_KEYS if k in self._baseline
            }
            result.backup_name = self._save_backup_preset()

            if not self.cfg.dry_run:
                prior_ferr, window = self.io.relax_ferr_window(self.cfg.ferr_window_tuning)
                self._ferr_relaxed = True
                self._abort_ferr = min(
                    window * self.cfg.ferr_abort_ratio, self.cfg.ferr_abort_max
                )
                self.journal.event(
                    "baseline",
                    "ferr-window",
                    f"6065 set to {window:g} {self.unit} for tuning "
                    f"(was {prior_ferr:g}); it is restored when the run ends",
                    prior=prior_ferr,
                    tuning=window,
                    abort_ferr=self._abort_ferr,
                )

            self.io.begin_session()
            session_open = True

            base_m = yield from self._measure_baseline()
            result.baseline_score = base_m.score
            result.baseline_metrics = base_m.metrics()
            self._baseline_score = base_m.score
            if base_m.report is not None:
                self._baseline_hf = float(base_m.report.hf_energy_ratio)
            self._update_best(base_m)
            baseline_unstable = base_m.unstable

            if self.cfg.dry_run:
                result.status = "dry_run"
                result.reason = "dry run: measured the baseline only, wrote nothing"
                result.final_values = dict(result.baseline_values)
                result.final_score = base_m.score
                result.final_metrics = base_m.metrics()
                self._finalize(result)
                return result

            self._ensure_manual_mode()

            ref = base_m
            if baseline_unstable:
                ref = yield from self._phase_rescue(base_m)

            ref = yield from self._phase_speed(ref)
            ref = yield from self._phase_position(ref)
            ref = yield from self._phase_integral(ref)
            ref = yield from self._phase_feedforward(ref)
            final_m, verify_outcome = yield from self._phase_verify(ref)
            if verify_outcome in ("pass", "keep_best") and self.cfg.verify_offsets:
                final_m, verify_outcome = yield from self._phase_verify_positions(
                    final_m, verify_outcome
                )

            result.measurements = self._measure_count
            result.final_values = {
                k: self._current[k] for k in TOUCHABLE_KEYS if k in self._current
            }
            if final_m is not None:
                result.final_metrics = final_m.metrics()

            if verify_outcome == "revert_baseline":
                result.final_score = final_m.score if final_m is not None else None
                result.status = "reverted"
                result.reason = "verify stayed unstable after backoff: baseline restored"
            elif verify_outcome == "keep_best":
                result.final_score = self._best_score
                improvement = None
                if self._baseline_score and self._best_score < math.inf:
                    improvement = (
                        (self._baseline_score - self._best_score)
                        / self._baseline_score
                        * 100.0
                    )
                result.improvement_pct = improvement
                result.status = "improved"
                result.reason = (
                    f"verify/backoff failed but best stable step kept "
                    f"({improvement:.1f}% better than baseline)"
                    if improvement is not None
                    else "verify/backoff failed but best stable step kept"
                )
                if self.cfg.save_presets:
                    result.preset_name = self._save_final_preset()
            else:
                result.final_score = final_m.score if final_m is not None else None
                improvement = None
                if result.baseline_score and result.final_score is not None:
                    improvement = (
                        (result.baseline_score - result.final_score)
                        / result.baseline_score
                        * 100.0
                    )
                result.improvement_pct = improvement
                if baseline_unstable and final_m is not None and not final_m.unstable:
                    result.status = "improved"
                    result.reason = "baseline was unstable; final tune is stable"
                elif improvement is not None and improvement >= 1.0:
                    result.status = "improved"
                    result.reason = f"score improved {improvement:.1f}%"
                elif self._first_unstable and any(
                    abs(result.final_values.get(k, 0.0) - result.baseline_values.get(k, 0.0))
                    > 1e-6
                    for k in CORE_GAIN_KEYS
                ):
                    # The baseline sat too close to instability; gains were
                    # lowered to the margin even though the air-move score
                    # got worse. Safer, so keep and save it.
                    result.status = "margin_limited"
                    result.reason = (
                        "baseline was within the stability margin; gains lowered "
                        "to "
                        + ", ".join(
                            f"{k}={self._current[k]:g} ({self.cfg.margin_ratio:g} x "
                            f"first ring {v:g})"
                            for k, v in self._first_unstable.items()
                        )
                    )
                else:
                    result.status = "no_change"
                    result.reason = "no meaningful improvement found beyond the baseline"
                if self.cfg.save_presets and result.status in ("improved", "margin_limited"):
                    result.preset_name = self._save_final_preset()

            self._finalize(result)
            return result

        except (OneClickCancelled, KeyboardInterrupt, GeneratorExit) as exc:
            self.journal.event("cancel", "cancelled", "cancelled: reverting")
            self._revert_to_baseline("cancel")
            result.status = "cancelled"
            result.reason = "cancelled by operator; baseline restored"
            result.final_values = dict(result.baseline_values)
            self._finalize(result)
            if isinstance(exc, GeneratorExit):
                raise
            return result
        except Exception as exc:  # noqa: BLE001 - report, revert, never re-raise
            self.journal.exception("error", exc)
            self._revert_to_baseline("error")
            result.status = "failed"
            result.reason = f"{type(exc).__name__}: {exc}"
            result.final_values = dict(result.baseline_values)
            self._finalize(result)
            return result
        finally:
            if self._ferr_relaxed:
                try:
                    self.io.restore_ferr_window()
                    self.journal.event(
                        "finalize", "ferr-window", "6065 restored to its value before the run"
                    )
                except Exception as exc:  # noqa: BLE001
                    self.journal.event(
                        "finalize",
                        "CRITICAL",
                        f"could not restore 6065 following error window: {exc}. "
                        "Restore it from the pre_one_click backup.",
                    )
                    result.notes.append(f"6065 NOT restored: {exc}")
                self._ferr_relaxed = False
            if session_open:
                try:
                    self.io.end_session()
                except Exception as exc:  # noqa: BLE001
                    self.journal.event("finalize", "warning", f"end_session failed: {exc}")

    # -- phases ---------------------------------------------------------------

    def _preflight(self) -> None:
        cfg = self.cfg
        ready, why = self.io.machine_ready()
        if not ready:
            raise OneClickError(f"preflight failed: {why}")
        if not cfg.dry_run and not getattr(self.io, "has_gain_map", True):
            raise OneClickError(
                "preflight failed: no gain map for this drive "
                f"({getattr(self.io, 'profile_name', 'unknown profile')}). "
                "Monitoring, jogging and dry runs work; tuning needs a drive "
                "profile (see docs/ADDING_A_DRIVE.md)"
            )

        state = self.io.axis_state()
        self.journal.event("preflight", "machine", "drive ready", **state)
        opmode = state.get("opmode")
        if opmode is not None and opmode != 8:
            raise OneClickError(
                f"preflight failed: drive opmode is {opmode}, not 8 (CSP)"
            )
        self._vertical = bool(state.get("vertical"))

        drive_lim = self.io.max_torque_pct()
        if drive_lim:
            guard = min(cfg.torque_guard_pct, cfg.torque_guard_drive_ratio * drive_lim)
            self._torque_guard = guard
            self.journal.event(
                "preflight",
                "info",
                f"drive torque limit 0x6072 = {drive_lim:g}% -> guard {guard:g}%",
            )
        else:
            self.journal.event(
                "preflight",
                "info",
                f"0x6072 not readable - torque guard stays {self._torque_guard:g}%",
            )

        stim = cfg.stimulus
        pos = state.get("position")
        lo = state.get("min_limit")
        hi = state.get("max_limit")
        if pos is None or lo is None or hi is None:
            raise OneClickError(
                "preflight failed: no travel window (arm the axis first)"
            )
        margin = abs(stim.stroke) * 0.05 + 0.1
        if pos + stim.stroke + margin <= hi:
            direction = 1.0
        elif not self._vertical and pos - stim.stroke - margin >= lo:
            direction = -1.0
        else:
            raise OneClickError(
                f"preflight failed: no room for a {stim.stroke:g} {self.unit} "
                f"stroke inside the travel window [{lo:g}, {hi:g}] from {pos:g}"
                + (" (a vertical axis only moves up first)" if self._vertical else "")
            )
        self._signed_stroke = direction * abs(stim.stroke)
        self.journal.event(
            "preflight",
            "stimulus",
            f"stimulus direction {'+' if direction > 0 else '-'}"
            f"{abs(stim.stroke):g} {self.unit}",
            direction=direction,
            spec=stim.describe(),
        )

    def _read_baseline(self) -> None:
        values, failed = self.io.read_params()
        self._ok_keys = sorted(values)
        if failed:
            self.journal.event(
                "baseline",
                "warning",
                f"{len(failed)} parameter reads failed (they will never be written)",
                failed=failed,
            )
        missing_core = [k for k in CORE_GAIN_KEYS if k not in values]
        if missing_core and not self.cfg.dry_run:
            raise OneClickError(
                "baseline read failed for core gain keys: " + ", ".join(missing_core)
            )
        self._baseline = {k: float(v) for k, v in values.items()}
        self._current = dict(self._baseline)

        window = self._baseline.get("following_error")
        if window is not None and window > 0:
            self._abort_ferr = min(
                window * self.cfg.ferr_abort_ratio, self.cfg.ferr_abort_max
            )
        else:
            self._abort_ferr = self.cfg.ferr_abort_fallback
            self.journal.event(
                "baseline",
                "warning",
                "drive 6065 window unreadable - using fallback FERR abort "
                f"limit {self._abort_ferr:g} {self.unit}",
            )

        notch_missing = [k for k in NOTCH_KEYS if k not in self._baseline]
        if notch_missing and self.cfg.allow_notch:
            self.cfg.allow_notch = False
            self.journal.event(
                "baseline",
                "warning",
                "notch objects unread or not mapped - automatic notch disabled",
                missing=notch_missing,
            )
        self.journal.event(
            "baseline",
            "params",
            f"baseline snapshot ({len(self._baseline)} keys)",
            values={k: self._baseline[k] for k in sorted(self._baseline)},
            abort_ferr=self._abort_ferr,
        )

    def _save_backup_preset(self) -> Optional[str]:
        if not self.cfg.save_presets:
            return None
        try:
            name = self.io.save_backup(
                "pre_one_click", "automatic backup before one-click tuning"
            )
            self.journal.event("baseline", "backup", f"baseline backup saved: {name}")
            return name
        except Exception as exc:  # noqa: BLE001
            # Not fatal (the journal holds the values), but say so.
            self.journal.event(
                "baseline",
                "warning",
                f"could not save the backup ({exc}) - the journal still has "
                "the baseline values",
            )
            return None

    def _ensure_manual_mode(self) -> None:
        """The drive's own auto-tuner must be off or it fights our writes."""
        mode = self._current.get(MODE_KEY)
        if mode is None:
            self.journal.event(
                "setup",
                "warning",
                "drive auto-tuning mode unread or not mapped - assuming manual; the drive "
                "may fight gain writes if its auto-tune is active",
            )
            return
        manual = float(self.io.manual_mode_value)
        if abs(float(mode) - manual) > 1e-9:
            self.journal.event(
                "setup",
                "write",
                f"drive auto-tuning mode {mode:g} -> {manual:g} (manual) so the "
                "drive does not overwrite our gains",
            )
            self._write_values("setup", {MODE_KEY: manual})

    def _phase_rescue(self, base_m: Measurement) -> MeasureGen:
        """Baseline already rings: soften speed gain / notch until stable."""
        self._progress("rescue", "baseline unstable - softening first...")
        self.journal.event(
            "rescue",
            "start",
            f"baseline unstable ({base_m.unstable_why}) - rescue before ladder",
        )
        m = base_m
        for attempt in range(1, self.cfg.rescue_max_steps + 1):
            self._check_cancel()
            if not m.unstable:
                break
            if self._try_notch("rescue", m):
                m = yield from self._measure(f"rescue_notch_{attempt}")
                if not m.unstable:
                    self.journal.event(
                        "rescue", "ok", "notch stabilized the baseline"
                    )
                    self._update_best(m)
                    return m
                self._revert_notch("rescue")
            new_speed = max(
                self._pmin("speed_gain_hz"),
                self._current["speed_gain_hz"] * self.cfg.backoff_ratio,
            )
            self.journal.event(
                "rescue",
                "backoff",
                f"speed gain {self._current['speed_gain_hz']:.1f} -> "
                f"{new_speed:.1f} Hz (attempt {attempt})",
            )
            self._write_values("rescue", {"speed_gain_hz": new_speed})
            m = yield from self._measure(f"rescue_soften_{attempt}")
        if m.unstable:
            raise OneClickError(
                "rescue failed: axis still unstable after "
                f"{self.cfg.rescue_max_steps} soften steps - check mechanics "
                "(coupling, notch on the drive panel) before auto-tuning"
            )
        self.journal.event("rescue", "ok", "baseline stabilized")
        self._update_best(m)
        return m

    def _phase_speed(self, ref: Measurement) -> MeasureGen:
        cfg = self.cfg
        key = "speed_gain_hz"
        cap = min(cfg.speed_gain_max_hz, self._pmax(key))
        filt = self._current.get("torque_filter_hz")
        if cfg.speed_vs_filter_cap > 0 and filt:
            filter_cap = filt * cfg.speed_vs_filter_cap
            if filter_cap < cap:
                cap = filter_cap
                self.journal.event(
                    "speed",
                    "cap",
                    f"speed gain capped at {cap:.1f} Hz "
                    f"({cfg.speed_vs_filter_cap:g} x torque filter "
                    f"{filt:g} Hz)",
                )
        cur = self._current[key]
        self.journal.event(
            "speed", "start", f"speed ladder from {cur:.1f} Hz, cap {cap:.1f} Hz"
        )
        if cur >= cap:
            self.journal.event(
                "speed", "skip", "already at/above cap - nothing to climb"
            )
            return ref

        stalls = 0
        for step in range(1, cfg.max_steps_per_phase + 1):
            self._check_cancel()
            cur = self._current[key]
            cand = min(cap, max(cur * cfg.speed_step_ratio, cur + 2.0))
            if cand <= cur + 0.05:
                self.journal.event("speed", "done", "reached cap")
                break
            self._progress(
                "speed", f"step {step}: trying {cand:.1f} Hz (was {cur:.1f})"
            )
            self._write_values("speed", {key: cand})
            m = yield from self._measure(f"speed_{cand:.1f}hz")

            if m.unstable:
                if self._try_notch("speed", m):
                    m2 = yield from self._measure(f"speed_{cand:.1f}hz_notched")
                    if not m2.unstable:
                        self.journal.event(
                            "speed",
                            "notch-ok",
                            "notch cleared the ring - continuing ladder",
                        )
                        if self._improved(m2, ref, self._improve_pct):
                            ref = m2
                        self._update_best(m2)
                        continue
                    self._revert_notch("speed")
                target = self._margin_target(key, cand, cur)
                self.journal.event(
                    "speed",
                    "backoff",
                    f"unstable at {cand:.1f} Hz ({m.unstable_why}) - margin "
                    f"backoff to {target:.1f} Hz ({cfg.margin_ratio:g} x first "
                    f"ringing gain)",
                    first_unstable=cand,
                    margin_ratio=cfg.margin_ratio,
                )
                self._write_values("speed", {key: target})
                if target < cur - 1e-6:
                    ref = yield from self._measure(f"speed_margin_{target:.1f}hz")
                    if ref.unstable:
                        raise OneClickError(
                            f"still unstable at the margin gain {target:.1f} Hz "
                            f"({ref.unstable_why}) - check mechanics"
                        )
                    self._update_best(ref)
                break

            if self._improved(m, ref, self._improve_pct):
                self.journal.event(
                    "speed",
                    "accept",
                    f"{cand:.1f} Hz accepted ({m.summary()})",
                )
                ref = m
                self._update_best(m)
                stalls = 0
            else:
                stalls += 1
                self.journal.event(
                    "speed",
                    "stall",
                    f"{cand:.1f} Hz stable but no {self._improve_pct:.1f}% "
                    f"improvement ({m.summary()}) - reverting to {cur:.1f} Hz "
                    f"(stall {stalls}/{cfg.max_stall_steps})",
                )
                self._write_values("speed", {key: cur})
                if stalls >= cfg.max_stall_steps:
                    break
        return ref

    def _phase_position(self, ref: Measurement) -> MeasureGen:
        cfg = self.cfg
        key = "pos_gain_rad_s"
        speed = self._current["speed_gain_hz"]
        target = speed * cfg.pos_to_speed_ratio
        cap = min(
            cfg.pos_gain_max_rad_s,
            self._pmax(key),
            target * 1.2,
        )
        cur = self._current[key]
        self.journal.event(
            "position",
            "start",
            f"position ladder from {cur:.1f} rad/s toward ~{target:.1f} "
            f"(cap {cap:.1f})",
        )
        if cur >= cap:
            self.journal.event(
                "position", "skip", "already at/above cap - leaving it alone"
            )
            return ref

        stalls = 0
        for step in range(1, cfg.max_steps_per_phase + 1):
            self._check_cancel()
            cur = self._current[key]
            cand = min(cap, max(cur * cfg.pos_step_ratio, cur + 2.0))
            if cand <= cur + 0.05:
                self.journal.event("position", "done", "reached cap")
                break
            self._progress(
                "position",
                f"step {step}: trying {cand:.1f} rad/s (was {cur:.1f})",
            )
            self._write_values("position", {key: cand})
            m = yield from self._measure(f"pos_{cand:.1f}rads")

            if m.unstable:
                target = self._margin_target(key, cand, cur)
                self.journal.event(
                    "position",
                    "backoff",
                    f"unstable at {cand:.1f} rad/s ({m.unstable_why}) - margin "
                    f"backoff to {target:.1f} ({cfg.margin_ratio:g} x first "
                    f"ringing gain)",
                    first_unstable=cand,
                    margin_ratio=cfg.margin_ratio,
                )
                self._write_values("position", {key: target})
                if target < cur - 1e-6:
                    ref = yield from self._measure(f"pos_margin_{target:.1f}rads")
                    if ref.unstable:
                        raise OneClickError(
                            f"still unstable at the margin gain {target:.1f} "
                            f"rad/s ({ref.unstable_why}) - check mechanics"
                        )
                    self._update_best(ref)
                break
            if self._improved(m, ref, self._improve_pct):
                self.journal.event(
                    "position", "accept", f"{cand:.1f} rad/s accepted ({m.summary()})"
                )
                ref = m
                self._update_best(m)
                stalls = 0
            else:
                stalls += 1
                self.journal.event(
                    "position",
                    "stall",
                    f"{cand:.1f} rad/s stable but no improvement "
                    f"({m.summary()}) - reverting to {cur:.1f} "
                    f"(stall {stalls}/{cfg.max_stall_steps})",
                )
                self._write_values("position", {key: cur})
                if stalls >= cfg.max_stall_steps:
                    break
        return ref

    def _phase_integral(self, ref: Measurement) -> MeasureGen:
        cfg = self.cfg
        key = "integral_ms"
        cur = self._current[key]
        floor = max(cfg.integral_min_ms, self._pmin(key))
        if (
            self._baseline_score is not None
            and self._best_score < math.inf
            and cfg.integral_skip_improved_pct > 0
        ):
            imp = (
                (self._baseline_score - self._best_score)
                / self._baseline_score
                * 100.0
            )
            if imp >= cfg.integral_skip_improved_pct:
                self.journal.event(
                    "integral",
                    "skip",
                    f"best already {imp:.1f}% better than baseline "
                    f"(>={cfg.integral_skip_improved_pct:g}%) - skipping integral tighten",
                )
                return ref
        self.journal.event(
            "integral",
            "start",
            f"integral tighten from {cur:.2f} ms toward {floor:.2f} ms "
            "(lower = stronger)",
        )
        if cur <= floor:
            self.journal.event("integral", "skip", "already at/below floor")
            return ref

        for step in range(1, cfg.max_steps_per_phase + 1):
            self._check_cancel()
            cur = self._current[key]
            cand = max(floor, cur * cfg.integral_step_ratio)
            if cand >= cur - 0.01:
                self.journal.event("integral", "done", "reached floor")
                break
            self._progress(
                "integral", f"step {step}: trying {cand:.2f} ms (was {cur:.2f})"
            )
            self._write_values("integral", {key: cand})
            m = yield from self._measure(f"integral_{cand:.2f}ms")

            rms_gain = (
                (ref.rms - m.rms) / ref.rms * 100.0 if ref.rms > 0 else 0.0
            )
            peak_regress = (
                (m.peak - ref.peak) / ref.peak * 100.0 if ref.peak > 0 else 0.0
            )
            if m.unstable:
                self.journal.event(
                    "integral",
                    "backoff",
                    f"unstable at {cand:.2f} ms ({m.unstable_why}) - "
                    f"returning to {cur:.2f} ms",
                )
                self._write_values("integral", {key: cur})
                break
            if (
                rms_gain >= cfg.integral_improve_min_pct
                and peak_regress <= cfg.integral_peak_guard_pct
            ):
                self.journal.event(
                    "integral",
                    "accept",
                    f"{cand:.2f} ms accepted (rms {rms_gain:+.1f}%, "
                    f"peak {peak_regress:+.1f}%)",
                )
                ref = m
                self._update_best(m)
            else:
                self.journal.event(
                    "integral",
                    "stall",
                    f"{cand:.2f} ms: rms {rms_gain:+.1f}% / peak "
                    f"{peak_regress:+.1f}% - not worth it, reverting to "
                    f"{cur:.2f} ms",
                )
                self._write_values("integral", {key: cur})
                break
        return ref

    def _phase_feedforward(self, ref: Measurement) -> MeasureGen:
        """Hill-climb torque FF % (up, then down if up did not help)."""
        cfg = self.cfg
        key = "torque_ff_pct"
        if not cfg.ff_enabled:
            return ref
        if not self._writable([key]) or not self._current.get("torque_ff_source"):
            self.journal.event(
                "feedforward",
                "skip",
                "torque FF source is off or torque_ff_pct unreadable - "
                "the tuner does not switch FF on",
            )
            return ref
        lo = max(cfg.ff_min_pct, self._pmin(key))
        hi = min(cfg.ff_max_pct, self._pmax(key))
        self.journal.event(
            "feedforward", "start",
            f"torque FF {self._current[key]:g}% (search {lo:g}-{hi:g}%)",
        )
        for ratio in (cfg.ff_step_ratio, 1.0 / cfg.ff_step_ratio):
            moved = False
            for step in range(1, cfg.max_steps_per_phase + 1):
                self._check_cancel()
                cur = self._current[key]
                cand = round(min(hi, max(lo, cur * ratio)), 1)
                if abs(cand - cur) < 0.5:
                    break
                self._progress(
                    "feedforward", f"step {step}: torque FF {cand:g}% (was {cur:g})"
                )
                self._write_values("feedforward", {key: cand})
                m = yield from self._measure(f"ff_{cand:g}pct")
                if m.unstable:
                    self.journal.event(
                        "feedforward", "backoff",
                        f"{cand:g}% unstable ({m.unstable_why}) - back to {cur:g}%",
                    )
                    self._write_values("feedforward", {key: cur})
                    break
                if self._improved(m, ref, max(cfg.ff_improve_min_pct, self._improve_pct)):
                    self.journal.event(
                        "feedforward", "accept",
                        f"{cand:g}% accepted ({m.summary()})",
                    )
                    ref = m
                    self._update_best(m)
                    moved = True
                else:
                    self.journal.event(
                        "feedforward", "stall",
                        f"{cand:g}% no better - back to {cur:g}%",
                    )
                    self._write_values("feedforward", {key: cur})
                    break
            if moved:
                break
        return ref

    def _phase_verify_positions(
        self, final_m: Optional[Measurement], outcome: str
    ) -> Tuple[Optional[Measurement], str]:
        """Re-verify at other points along travel; always return to start."""
        cfg = self.cfg
        state = self.io.axis_state()
        start = state.get("position")
        lo, hi = state.get("min_limit"), state.get("max_limit")
        if start is None or lo is None or hi is None:
            self.journal.event(
                "verify", "skip", "multi-position verify needs a travel window"
            )
            return final_m, outcome
        reach = abs(self._signed_stroke) + 1.0
        feed = max(cfg.stimulus.feed / 2.0, 1.0)
        failed: Optional[str] = None
        try:
            for off in cfg.verify_offsets:
                self._check_cancel()
                if self._vertical and off < 0:
                    self.journal.event(
                        "verify", "skip", f"offset {off:g} refused (down on a vertical axis)"
                    )
                    continue
                target = start + off
                if not (lo + reach <= target <= hi - reach):
                    self.journal.event(
                        "verify", "skip",
                        f"offset {off:+g} -> {target:.2f} outside limits "
                        f"less stroke [{lo + reach:.2f}, {hi - reach:.2f}]",
                    )
                    continue
                self._progress("verify", f"moving to {cfg.axis}{target:.2f}")
                yield MoveRequest(target, feed)
                m = yield from self._measure(f"verify_pos{off:+g}")
                self.journal.event("verify", "position", m.summary(), offset=off)
                if m.unstable:
                    failed = f"unstable at offset {off:+g}: {m.unstable_why}"
                    break
        finally:
            try:
                yield MoveRequest(start, feed)
            except (OneClickCancelled, GeneratorExit):
                raise
            except Exception as exc:
                self.journal.event("verify", "warning", f"return to start failed: {exc}")
        if failed is None:
            return final_m, outcome
        self.journal.event(
            "verify", "revert", failed + " - restoring baseline (tune only "
            "held at one spot)"
        )
        self._revert_to_baseline("verify")
        m3 = yield from self._measure("verify_baseline")
        return m3, "revert_baseline"

    def _phase_verify(
        self, ref: Measurement
    ) -> Tuple[Optional[Measurement], str]:
        """Final confirmation measure; one backoff attempt, else salvage best."""
        self._progress("verify", "verifying final tune...")
        m = yield from self._measure("verify")
        if not m.unstable:
            self.journal.event("verify", "ok", m.summary())
            self._update_best(m)
            return m, "pass"

        self.journal.event(
            "verify",
            "warning",
            f"final tune unstable on verify ({m.unstable_why}) - backing off "
            f"speed & position by {self.cfg.backoff_ratio:g}x",
        )
        soft = {
            "speed_gain_hz": max(
                self._pmin("speed_gain_hz"),
                self._current["speed_gain_hz"] * self.cfg.backoff_ratio,
            ),
            "pos_gain_rad_s": max(
                self._pmin("pos_gain_rad_s"),
                self._current["pos_gain_rad_s"] * self.cfg.backoff_ratio,
            ),
        }
        self._write_values("verify", soft)
        m2 = yield from self._measure("verify_backoff")
        if not m2.unstable:
            self.journal.event(
                "verify", "ok", f"stable after backoff ({m2.summary()})"
            )
            self._update_best(m2)
            return m2, "pass"

        if self._keep_best_after_verify_failure(verify_m=m, backoff_m=m2):
            salvage_m = yield from self._measure("verify_best")
            self.journal.event("verify", "best-check", salvage_m.summary())
            # Keep-best exists for the harmless-HF false positive (2026-07-12
            # X). Any other failure on the re-check (ring, resonance, torque,
            # standstill noise, abort) means the best step is not safe.
            hard = [
                r.strip()
                for r in (salvage_m.unstable_why or "").split(";")
                if r.strip() and not r.strip().startswith("HF energy")
            ]
            if not (salvage_m.unstable and hard):
                self._update_best(salvage_m)
                return salvage_m, "keep_best"
            self.journal.event(
                "verify",
                "best-rejected",
                "best step failed its re-check: " + "; ".join(hard),
            )

        self.journal.event(
            "verify",
            "revert",
            "still unstable after backoff and no salvageable best step - "
            "restoring baseline",
        )
        self._revert_to_baseline("verify")
        m3 = yield from self._measure("verify_baseline")
        self.journal.event("verify", "baseline-check", m3.summary())
        return m3, "revert_baseline"

    # -- primitives -----------------------------------------------------------

    def _measure_baseline(self) -> MeasureGen:
        """Measure the baseline N times; spread sets the improvement bar."""
        cfg = self.cfg
        n = max(1, int(cfg.baseline_repeats))
        for i in range(max(0, int(cfg.baseline_warmup))):
            w = yield from self._measure(f"warmup_{i + 1}")
            self.journal.event(
                "baseline", "warmup", f"warm-up move (not scored): {w.summary()}"
            )
        ms: List[Measurement] = []
        for i in range(n):
            m_i = yield from self._measure("baseline" if n == 1 else f"baseline_{i + 1}")
            ms.append(m_i)
        if any(m.unstable for m in ms):
            worst = next(m for m in ms if m.unstable)
            self.journal.event(
                "baseline", "unstable", f"baseline repeat unstable: {worst.summary()}"
            )
            base = worst
        else:
            ordered = sorted(ms, key=lambda m: m.score)
            base = ordered[len(ordered) // 2]  # median
        if n > 1:
            scores = [m.score for m in ms]
            med = base.score if base.score > 0 else max(scores)
            spread_pct = (max(scores) - min(scores)) / med * 100.0 if med > 0 else 0.0
            self._improve_pct = min(
                cfg.max_noise_threshold_pct,
                max(cfg.improvement_min_pct, cfg.noise_k * spread_pct),
            )
            self.journal.event(
                "baseline",
                "noise",
                f"baseline spread {spread_pct:.1f}% over {n} runs -> a step must "
                f"improve the score by >= {self._improve_pct:.1f}%",
                scores=scores,
                spread_pct=spread_pct,
                improve_pct=self._improve_pct,
            )
        if cfg.rest_capture_s > 0 and not cfg.dry_run:
            self._rest_baseline = yield from self._rest_stats("baseline")
        return base

    def _margin_target(self, key: str, unstable_value: float, cur: float) -> float:
        """Gain to settle on after `unstable_value` rang: margin x first ring."""
        self._first_unstable.setdefault(key, unstable_value)
        first = self._first_unstable[key]
        target = min(
            cur,
            max(self._pmin(key), self.cfg.margin_ratio * first),
        )
        # A "best" step remembered above the margin must never be restored.
        if self._best_values.get(key, -math.inf) > target + 1e-6:
            self.journal.event(
                "margin",
                "best-reset",
                f"best step had {key}={self._best_values[key]:g} above the "
                f"margin {target:g}; it can no longer be kept",
            )
            self._best_values = {}
            self._best_score = math.inf
        return target

    def _rest_stats(self, label: str) -> Generator[Any, Any, Optional[Dict[str, float]]]:
        try:
            data = yield RestRequest(label, self.cfg.rest_capture_s)
        except (OneClickCancelled, GeneratorExit):
            raise
        except Exception as exc:
            self.journal.event("rest", "warning", f"standstill capture failed: {exc}")
            return None
        if data is None:
            return None
        ferr = data.get("ferr") if data.get("ferr") is not None else []
        tq = data.get("torque_pct") if data.get("torque_pct") is not None else []
        stats = {
            "ferr_rms": _rms(ferr),
            "ferr_peak": _peak(ferr),
            # AC rms: steady holding torque (gravity on Z) is not hiss
            "torque_rms_pct": _ac_rms(tq),
            "torque_mean_pct": _mean(tq),
            "torque_peak_pct": _peak(tq),
            "n": float(len(ferr)),
        }
        self.journal.event(
            "rest",
            "standstill",
            f"{label}: rest FERR rms {stats['ferr_rms']:.5f} {self.unit}, "
            f"torque rms {stats['torque_rms_pct']:.2f}% "
            f"(about mean {stats['torque_mean_pct']:.1f}%)",
            **stats,
        )
        return stats

    def _rest_check(self, label: str) -> Generator[Any, Any, str]:
        """'' if standstill noise is acceptable, else the reason."""
        cfg = self.cfg
        if cfg.rest_capture_s <= 0 or cfg.dry_run:
            return ""
        stats = yield from self._rest_stats(label)
        if stats is None:
            return ""
        why = []
        if stats["torque_rms_pct"] > cfg.rest_torque_rms_max_pct:
            why.append(
                f"standstill torque rms {stats['torque_rms_pct']:.1f}% "
                f"> {cfg.rest_torque_rms_max_pct:g}%"
            )
        if stats["ferr_rms"] > cfg.rest_ferr_rms_max:
            why.append(
                f"standstill FERR rms {stats['ferr_rms']:.5f} {self.unit} "
                f"> {cfg.rest_ferr_rms_max:g}"
            )
        return "; ".join(why)

    def _gate_min_hz(self) -> float:
        """Lowest frequency the stability gate treats as a possible resonance.

        The stimulus pulse train forces FERR content up to roughly
        ``gate_min_hz_factor / leg_time`` - flagging those harmonics as
        "resonance" would block the ladder on short/fast strokes.
        """
        cfg = self.cfg
        leg = max(cfg.stimulus.leg_time_s(), 1e-3)
        return min(
            cfg.gate_min_hz_cap,
            max(cfg.gate_min_hz_floor, cfg.gate_min_hz_factor / leg),
        )

    def _classify(
        self,
        report: Optional[ResonanceReport],
        meta: Dict[str, Any],
        label: str = "",
    ) -> Tuple[bool, str]:
        """Engine's own stability gate (report.stable is too twitchy on
        near-silent buffers - tiny spectral peaks must not block the ladder)."""
        if label.startswith("verify"):
            return self._classify_verify(report, meta)
        cfg = self.cfg
        reasons: List[str] = []
        if meta.get("aborted"):
            reasons.append(f"move aborted: {meta.get('abort_reason')}")
        if report is not None:
            if report.n_samples < 64:
                reasons.append(f"short buffer ({int(report.n_samples)})")
            dom = report.dominant
            amp_floor = max(
                cfg.min_resonance_amplitude,
                cfg.resonance_vs_rms * float(report.rms),
            )
            if (
                dom is not None
                and dom.prominence >= cfg.min_prominence_ratio
                and dom.magnitude >= amp_floor
            ):
                reasons.append(
                    f"resonance peak {dom.freq_hz:.1f} Hz "
                    f"(mag {dom.magnitude:.4g}, x{dom.prominence:.1f} floor, "
                    f"amp floor {amp_floor:.4g})"
                )
            if (
                report.hf_energy_ratio >= cfg.hf_fail
                and report.rms >= cfg.min_meaningful_rms
            ):
                reasons.append(f"HF energy {report.hf_energy_ratio:.0%}")
            if (
                report.ring_score >= cfg.ring_fail
                and report.rms >= cfg.min_meaningful_rms
            ):
                reasons.append(f"ring score {report.ring_score:.2f}")
        elif not meta.get("aborted"):
            reasons.append("no FFT report")
        return (bool(reasons), "; ".join(reasons))

    def _classify_verify(
        self, report: Optional[ResonanceReport], meta: Dict[str, Any]
    ) -> Tuple[bool, str]:
        """Verify gate: hard-fail real resonance/ring/abort; HF is relative."""
        cfg = self.cfg
        reasons: List[str] = []
        if meta.get("aborted"):
            reasons.append(f"move aborted: {meta.get('abort_reason')}")
        if report is not None:
            if report.n_samples < 64:
                reasons.append(f"short buffer ({int(report.n_samples)})")
            dom = report.dominant
            amp_floor = max(
                cfg.min_resonance_amplitude,
                cfg.resonance_vs_rms * float(report.rms),
            )
            if (
                dom is not None
                and dom.prominence >= cfg.min_prominence_ratio
                and dom.magnitude >= amp_floor
            ):
                reasons.append(
                    f"resonance peak {dom.freq_hz:.1f} Hz "
                    f"(mag {dom.magnitude:.4g}, x{dom.prominence:.1f} floor, "
                    f"amp floor {amp_floor:.4g})"
                )
            if (
                report.ring_score >= cfg.ring_fail
                and report.rms >= cfg.min_meaningful_rms
            ):
                reasons.append(f"ring score {report.ring_score:.2f}")
            score = float(report.peak_abs) + SCORE_RMS_WEIGHT * float(report.rms)
            baseline_hf = self._baseline_hf if self._baseline_hf is not None else 0.0
            hf_limit = max(cfg.hf_fail, baseline_hf + cfg.verify_hf_margin)
            if (
                report.hf_energy_ratio >= hf_limit
                and report.rms >= cfg.min_meaningful_rms
            ):
                beats_baseline = (
                    self._baseline_score is not None
                    and score < self._baseline_score * 0.99
                )
                if not beats_baseline:
                    reasons.append(
                        f"HF energy {report.hf_energy_ratio:.0%} "
                        f"(verify limit {hf_limit:.0%})"
                    )
        elif not meta.get("aborted"):
            reasons.append("no FFT report")
        return (bool(reasons), "; ".join(reasons))

    def _improved(
        self, m: Measurement, ref: Measurement, min_pct: float
    ) -> bool:
        if ref.score <= 0:
            return m.score < ref.score
        return m.score <= ref.score * (1.0 - min_pct / 100.0)

    def _update_best(self, m: Measurement) -> None:
        if m.unstable:
            return
        for key, first in self._first_unstable.items():
            if self._current.get(key, 0.0) > self.cfg.margin_ratio * first + 1e-6:
                return  # above the margin: never a candidate
        if m.score < self._best_score:
            self._best_score = m.score
            self._best_values = {
                k: self._current[k] for k in TOUCHABLE_KEYS if k in self._current
            }

    def _restore_campaign_values(
        self, phase: str, target: Dict[str, float]
    ) -> None:
        keys = self._writable([k for k in TOUCHABLE_KEYS if k in target])
        updates = {
            k: float(target[k])
            for k in keys
            if abs(float(target[k]) - float(self._current.get(k, float("nan"))))
            > 1e-9
        }
        if updates:
            self._write_values(phase, updates)

    def _keep_best_after_verify_failure(
        self, verify_m: Measurement, backoff_m: Measurement
    ) -> bool:
        if not self._best_values or self._baseline_score is None:
            return False
        if self._best_score >= math.inf:
            return False
        improvement = (
            (self._baseline_score - self._best_score)
            / self._baseline_score
            * 100.0
        )
        if improvement < self.cfg.keep_best_min_improve_pct:
            self.journal.event(
                "verify",
                "no-salvage",
                f"verify failed but best only improved {improvement:.1f}% "
                f"(need >={self.cfg.keep_best_min_improve_pct:g}%) - reverting",
            )
            return False
        backoff_note = (
            backoff_m.abort_reason
            if backoff_m.aborted
            else backoff_m.unstable_why
        )
        self.journal.event(
            "verify",
            "keep-best",
            f"verify unstable ({verify_m.unstable_why}); "
            f"backoff failed ({backoff_note}) - restoring best stable step "
            f"({improvement:.1f}% better than baseline)",
            best_score=self._best_score,
            baseline_score=self._baseline_score,
            best_values={k: self._best_values[k] for k in sorted(self._best_values)},
            verify_score=verify_m.score,
            backoff_score=backoff_m.score,
        )
        self._restore_campaign_values("verify", self._best_values)
        return True

    def _try_notch(self, phase: str, m: Measurement) -> bool:
        """Write the 3rd manual notch at the dominant FFT peak, if sensible."""
        cfg = self.cfg
        if not cfg.allow_notch or self._notch_attempted:
            return False
        if m.dominant_hz is None or not (cfg.notch_min_hz <= m.dominant_hz <= cfg.notch_max_hz):
            return False
        current_freq = self._current.get("notch_freq_hz", self._notch_off)
        if current_freq < self._notch_off - 0.5:
            self.journal.event(
                phase,
                "notch-skip",
                f"the manual notch is already in use at {current_freq:g} Hz - "
                "not overwriting it",
            )
            self._notch_attempted = True
            return False
        self._notch_attempted = True
        suggestion = suggest_manual_notch(
            m.dominant_hz,
            width_pct=cfg.notch_width_pct,
            depth_pct=cfg.notch_depth_pct,
            disabled_hz=self._notch_off,
        )
        self.journal.event(
            phase,
            "notch",
            f"trying a notch at {m.dominant_hz:.0f} Hz "
            f"(width {cfg.notch_width_pct:g}%, depth {cfg.notch_depth_pct:g}%)",
            suggestion=suggestion,
        )
        self._write_values(phase, suggestion)
        self._notch_applied = True
        return True

    def _revert_notch(self, phase: str) -> None:
        if not self._notch_applied:
            return
        restore = {
            k: self._baseline[k] for k in NOTCH_KEYS if k in self._baseline
        }
        if restore:
            self.journal.event(
                phase, "notch-revert", "notch did not help - restoring", **restore
            )
            self._write_values(phase, restore)
        self._notch_applied = False

    def _revert_to_baseline(self, phase: str) -> None:
        """Best-effort restore of every touched SDO to its baseline value."""
        if self.cfg.dry_run or not self._touched:
            return
        restore = {
            k: self._baseline[k]
            for k in sorted(self._touched)
            if k in self._baseline
        }
        if not restore:
            return
        self.journal.event(
            phase,
            "revert",
            "restoring baseline values for touched keys",
            values=restore,
        )
        try:
            self._write_values(phase, restore)
            self.journal.event(phase, "revert-ok", "baseline restored")
        except Exception as exc:
            # This is the one place we must scream: drive may hold a mix.
            self.journal.event(
                phase,
                "CRITICAL",
                "REVERT FAILED - drive may hold a mixed tune. Restore these "
                "values by hand (Parameters page, or restore the "
                "pre_one_click backup): "
                + ", ".join(f"{k}={v:g}" for k, v in restore.items())
                + f" | error: {exc}",
            )

    def _save_final_preset(self) -> Optional[str]:
        try:
            name = self.io.save_backup(
                "one_click", f"one-click auto-tune result ({self.cfg.profile})"
            )
            self.journal.event("finalize", "preset", f"final tune saved as backup {name}")
            return name
        except Exception as exc:  # noqa: BLE001
            self.journal.event("finalize", "warning", f"could not save final backup: {exc}")
            return None

    def _finalize(self, result: OneClickResult) -> None:
        result.measurements = self._measure_count
        self.journal.finalize(
            result.status,
            {
                "reason": result.reason,
                "baseline_score": result.baseline_score,
                "final_score": result.final_score,
                "improvement_pct": result.improvement_pct,
                "baseline_values": result.baseline_values,
                "final_values": result.final_values,
                "measurements": result.measurements,
                "notch_applied": self._notch_applied,
                "preset": result.preset_name,
            },
        )
        self._progress("done", result.summary().splitlines()[0])

    # -- primitives -----------------------------------------------------------

    def _progress(self, phase: str, message: str) -> None:
        if self._progress_fn is None:
            return
        step = of = None
        found = re.match(r"step (\d+):", message)
        if found:
            step, of = int(found.group(1)), self.cfg.max_steps_per_phase
        try:
            self._progress_fn(phase, message, step, of)
        except Exception:  # noqa: BLE001 - UI problems never stop a campaign
            pass

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise OneClickCancelled()

    def _pmin(self, key: str) -> float:
        return float(self.io.param_limits(key)[0])

    def _pmax(self, key: str) -> float:
        return float(self.io.param_limits(key)[1])

    def _writable(self, keys: List[str]) -> List[str]:
        return [k for k in keys if k in self._ok_keys and self.io.is_writable(k)]

    def _write_values(self, phase: str, updates: Dict[str, float]) -> None:
        keys = self._writable(list(updates.keys()))
        dropped = [k for k in updates if k not in keys]
        if dropped:
            self.journal.event(
                phase,
                "warning",
                f"skipping non-writable / unread keys: {', '.join(dropped)}",
            )
        if not keys:
            raise OneClickError(f"nothing writable in update {sorted(updates)} - aborting")
        result = self.io.write_params({k: float(updates[k]) for k in keys})
        self.journal.event(
            phase,
            "write",
            "SDO write " + ", ".join(f"{k}={updates[k]:g}" for k in keys),
            written=result.get("written"),
            failed=result.get("failed"),
            skipped=result.get("skipped"),
        )
        failed = result.get("failed") or []
        if failed:
            raise OneClickError(
                "SDO write failed: " + "; ".join(f"{k}: {err}" for k, err in failed)
            )
        stored = result.get("values") or {}
        for key in keys:
            self._current[key] = float(stored.get(key, updates[key]))
            self._touched.add(key)

    def _measure(self, label: str) -> MeasureGen:
        """One stimulus move -> a scored, journaled Measurement."""
        self._check_cancel()
        self._measure_count += 1
        samples, meta = yield StimulusRequest(label)
        if meta.get("abort_reason") == "cancelled" or self._cancel.is_set():
            raise OneClickCancelled()
        m, context = self._score(label, samples, meta)
        if label.startswith("verify"):
            rest_why = yield from self._rest_check(label)
            if rest_why:
                m.unstable = True
                m.unstable_why = "; ".join(r for r in (m.unstable_why, rest_why) if r)
        self._publish(m, context)
        return m

    def score_external(
        self, label: str, samples: Any, meta: Dict[str, Any]
    ) -> Measurement:
        """Score a capture the engine did not ask for (coordinator's final
        all-axes check). Journaled and published like any measurement, but it
        does not change the campaign state."""
        m, context = self._score(label, samples, meta, fatal=False)
        self._publish(m, context, remember=False)
        return m

    def _score(
        self, label: str, samples: Any, meta: Dict[str, Any], fatal: bool = True
    ) -> Tuple[Measurement, Dict[str, Any]]:
        cfg = self.cfg
        samples = np.asarray(samples, dtype=float)
        fs = float(meta.get("fs_hz") or 1000.0)
        torque = meta.get("torque_pct")
        pos_cmd = meta.get("pos_cmd")
        columns = {"ferr": samples, "torque_pct": torque, "cmd": pos_cmd}
        meta_journal = {k: v for k, v in meta.items() if k not in ("torque_pct", "pos_cmd")}
        if fatal and meta.get("capture_error"):
            self.journal.record_samples(label + "_INVALID", columns, fs)
            raise OneClickError(f"measurement {label!r} invalid: {meta['capture_error']}")
        if fatal and meta.get("machine_fault"):
            self.journal.record_samples(label + "_FAULT", columns, fs)
            self.journal.event(
                "measure", "fault", f"drive fault / bus stop during {label}", meta=meta_journal
            )
            raise OneClickError(
                f"drive fault or bus stop during {label!r} "
                f"({meta.get('machine_state') or meta.get('abort_reason')}) - "
                "stopping the campaign; clear the fault before retrying"
            )
        torque_peak = (
            float(np.max(np.abs(torque))) if torque is not None and len(torque) else None
        )
        sens: Optional[SensitivityReport] = None
        if pos_cmd is not None and len(pos_cmd) == len(samples):
            try:
                sens = sensitivity(pos_cmd, samples, fs, nperseg=cfg.frf_nperseg)
            except Exception as exc:  # noqa: BLE001
                self.journal.event("measure", "warning", f"|S| failed: {exc}")

        report: Optional[ResonanceReport] = None
        gate_min_hz = self._gate_min_hz()
        try:
            report = analyze_ferr_resonance(
                samples,
                axis=cfg.axis,
                fs_hz=fs,
                min_hz=gate_min_hz,
                hf_fail=cfg.hf_fail,
                ring_fail=cfg.ring_fail,
                min_prominence_ratio=cfg.min_prominence_ratio,
            )
        except Exception as exc:  # noqa: BLE001
            self.journal.event("measure", "warning", f"FFT analysis failed: {exc}")

        peak = float(report.peak_abs) if report is not None else _peak(samples)
        rms = float(report.rms) if report is not None else _rms(samples)
        score = peak + SCORE_RMS_WEIGHT * rms
        unstable, why = self._classify(report, meta, label=label)
        reasons = [why] if unstable else []
        if torque_peak is not None and torque_peak >= self._torque_guard:
            reasons.append(f"torque {torque_peak:.0f}% >= guard {self._torque_guard:g}%")
        if sens is not None and sens.ok() and cfg.ms_max > 0 and sens.ms > cfg.ms_max:
            reasons.append(f"Ms {sens.ms:.2f} @ {sens.f_ms_hz:.0f} Hz > {cfg.ms_max:g}")
        dominant = report.dominant if report is not None else None

        m = Measurement(
            label=label,
            n_samples=int(samples.size),
            peak=peak,
            rms=rms,
            score=score,
            unstable=bool(reasons),
            unstable_why="; ".join(r for r in reasons if r),
            aborted=bool(meta.get("aborted")),
            abort_reason=str(meta.get("abort_reason") or ""),
            dominant_hz=float(dominant.freq_hz) if dominant else None,
            dominant_mag=float(dominant.magnitude) if dominant else None,
            report=report,
            torque_peak_pct=torque_peak,
            fs_hz=fs,
            ms=sens.ms if sens is not None else None,
            f_ms_hz=sens.f_ms_hz if sens is not None else None,
            gains=self.current_gains(),
        )
        fft_info = report_to_dict(report)
        fft_info["gate_min_hz"] = gate_min_hz
        fft_info["fs_hz"] = fs
        if sens is not None:
            fft_info["sensitivity"] = sens.summary()
            fft_info["ms"] = sens.ms
        context = {
            "columns": columns,
            "fs_hz": fs,
            "meta": meta_journal,
            "fft": fft_info,
        }
        return m, context

    def _publish(self, m: Measurement, context: Dict[str, Any], remember: bool = True) -> None:
        if remember:
            self._last = m
        columns = context["columns"]
        csv_path = self.journal.record_samples(m.label, columns, context["fs_hz"])
        self.journal.event(
            "measure",
            "measurement",
            m.summary(),
            meta=context["meta"],
            csv=csv_path,
            gains=m.gains,
            fft=context["fft"],
        )
        if self._measurement_fn is not None:
            try:
                self._measurement_fn(
                    m,
                    {
                        "samples": columns["ferr"],
                        "torque_pct": columns["torque_pct"],
                        "pos_cmd": columns["cmd"],
                        "fs_hz": context["fs_hz"],
                        "meta": context["meta"],
                    },
                )
            except Exception:  # noqa: BLE001 - UI problems never stop a campaign
                pass


def _fmt(value: Any) -> str:
    if value is None:
        return "?"
    try:
        return f"{round(float(value), 4):g}"
    except (TypeError, ValueError):
        return str(value)


def _finite(samples: Any) -> np.ndarray:
    x = np.asarray(samples, dtype=float).ravel()
    return x[np.isfinite(x)]


def _peak(samples: Any) -> float:
    x = _finite(samples)
    return float(np.max(np.abs(x))) if x.size else 0.0


def _mean(samples: Any) -> float:
    x = _finite(samples)
    return float(np.mean(x)) if x.size else 0.0


def _ac_rms(samples: Any) -> float:
    """RMS about the mean (the DC holding torque removed)."""
    x = _finite(samples)
    return float(np.sqrt(np.mean((x - np.mean(x)) ** 2))) if x.size else 0.0


def _rms(samples: Any) -> float:
    x = _finite(samples)
    return float(np.sqrt(np.mean(x * x))) if x.size else 0.0
