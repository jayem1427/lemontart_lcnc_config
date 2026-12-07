"""Jerk-limited motion for the bus: one absolute target per cycle.

Two builders:

* ``scurve_move``: point-to-point 7-segment S-curve (jerk, acceleration and
  velocity limited), sampled once per bus cycle.
* ``build_stimulus``: the back-and-forth tuning move (StimulusSpec
  semantics: stroke, feed, cycles, dwell, settle) made of S-curve legs.

Guarantees, relied on by the real-time core's pre-flight checks:

* the first sample is exactly the start and the last exactly the target
* the sampled profile never exceeds the velocity / acceleration / jerk
  limits: the continuous profile is computed first, then *slowed down* just
  enough for its duration to be a whole number of cycles
* consecutive samples never differ by more than ``v_max * dt``

Everything here is in axis units (mm or deg) and seconds; conversion to
encoder counts happens in ``engine.io``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Tuple

import numpy as np


@dataclass(frozen=True)
class SCurve:
    """Continuous S-curve for a positive distance (see ``plan_scurve``)."""

    distance: float
    v_peak: float
    a_peak: float
    jerk: float
    t_jerk: float  # duration of each jerk segment
    t_accel: float  # whole acceleration phase (jerk up, hold, jerk down)
    t_cruise: float

    @property
    def duration(self) -> float:
        return 2.0 * self.t_accel + self.t_cruise

    def segments(self) -> List[Tuple[float, float]]:
        """(duration, jerk) for the seven segments."""
        tj, ta, j = self.t_jerk, self.t_accel, self.jerk
        hold = max(0.0, ta - 2.0 * tj)
        return [
            (tj, j),
            (hold, 0.0),
            (tj, -j),
            (self.t_cruise, 0.0),
            (tj, -j),
            (hold, 0.0),
            (tj, j),
        ]

    def position(self, t: np.ndarray) -> np.ndarray:
        """Position at times ``t`` (clamped to [0, duration])."""
        t = np.clip(np.asarray(t, dtype=float), 0.0, self.duration)
        out = np.zeros_like(t)
        t0 = p0 = v0 = a0 = 0.0
        for dur, jerk in self.segments():
            if dur <= 0.0:
                continue
            mask = t >= t0
            tau = np.minimum(t[mask] - t0, dur)
            out[mask] = p0 + v0 * tau + 0.5 * a0 * tau**2 + jerk * tau**3 / 6.0
            p0 += v0 * dur + 0.5 * a0 * dur**2 + jerk * dur**3 / 6.0
            v0 += a0 * dur + 0.5 * jerk * dur**2
            a0 += jerk * dur
            t0 += dur
        return out


def plan_scurve(distance: float, v_max: float, a_max: float, j_max: float) -> SCurve:
    """Time-optimal symmetric S-curve for ``distance`` > 0 within the limits."""
    if distance <= 0.0:
        raise ValueError("distance must be positive")
    if v_max <= 0.0 or a_max <= 0.0 or j_max <= 0.0:
        raise ValueError("velocity, acceleration and jerk limits must be positive")
    v = float(v_max)
    a = float(a_max)
    j = float(j_max)

    def accel_time(v_peak: float) -> Tuple[float, float, float]:
        """(a_peak, t_jerk, t_accel) to reach v_peak from rest."""
        if v_peak * j < a * a:  # acceleration limit never reached
            a_pk = math.sqrt(v_peak * j)
            tj = a_pk / j
            return a_pk, tj, 2.0 * tj
        tj = a / j
        return a, tj, tj + v_peak / a

    a_pk, tj, ta = accel_time(v)
    if v * ta > distance:  # cannot reach v_max: lower the peak velocity
        v_tri = (distance / 2.0) ** (2.0 / 3.0) * j ** (1.0 / 3.0)
        if v_tri * j < a * a:
            v = v_tri
        else:
            v = 0.5 * a * (-a / j + math.sqrt((a / j) ** 2 + 4.0 * distance / a))
        a_pk, tj, ta = accel_time(v)
    t_cruise = max(0.0, (distance - v * ta) / v)
    return SCurve(distance, v, a_pk, j, tj, ta, t_cruise)


def scurve_move(
    start: float,
    target: float,
    v_max: float,
    a_max: float,
    j_max: float,
    dt: float,
) -> np.ndarray:
    """Per-cycle absolute positions from ``start`` to ``target``.

    Sample 0 is ``start``, the last sample is exactly ``target``. A zero
    distance returns the single sample ``[start]``.
    """
    if dt <= 0.0:
        raise ValueError("dt must be positive")
    distance = float(target) - float(start)
    if distance == 0.0:
        return np.array([float(start)])
    curve = plan_scurve(abs(distance), v_max, a_max, j_max)
    n = max(1, int(math.ceil(curve.duration / dt - 1e-9)))
    # Stretch time so the move ends on a cycle boundary. Slower only, so all
    # derivative limits still hold.
    t = np.arange(n + 1, dtype=float) * (curve.duration / n)
    pos = curve.position(t)
    pos[0] = 0.0
    pos[-1] = curve.distance
    out = float(start) + math.copysign(1.0, distance) * pos
    out[-1] = float(target)
    return out


def move_duration(distance: float, v_max: float, a_max: float, j_max: float) -> float:
    """Seconds an S-curve move of ``distance`` takes (0 for no distance)."""
    if distance == 0.0:
        return 0.0
    return plan_scurve(abs(distance), v_max, a_max, j_max).duration


def reachable_velocity(distance: float, v_max: float, a_max: float, j_max: float) -> float:
    """Peak velocity an S-curve over ``distance`` actually reaches."""
    return plan_scurve(abs(distance), v_max, a_max, j_max).v_peak


def build_stimulus(
    stroke: float,
    feed_per_min: float,
    cycles: int,
    dwell_s: float,
    settle_s: float,
    *,
    v_max: float,
    a_max: float,
    j_max: float,
    dt: float,
) -> np.ndarray:
    """Back-and-forth tuning move as offsets from the start position.

    ``stroke`` is signed: the first leg goes to ``+stroke``, then back to 0,
    ``cycles`` times, with ``dwell_s`` after every leg and ``settle_s`` at
    the end. The leg speed is ``feed_per_min / 60`` capped at ``v_max``.
    Starts and ends at exactly 0.0.
    """
    if cycles < 1:
        raise ValueError("cycles must be >= 1")
    if stroke == 0.0:
        raise ValueError("stroke must not be zero")
    v = min(abs(feed_per_min) / 60.0, v_max)
    if v <= 0.0:
        raise ValueError("feed must be positive")
    out_leg = scurve_move(0.0, stroke, v, a_max, j_max, dt)
    back_leg = scurve_move(stroke, 0.0, v, a_max, j_max, dt)
    dwell_n = int(round(max(0.0, dwell_s) / dt))
    settle_n = int(round(max(0.0, settle_s) / dt))
    parts: List[np.ndarray] = [np.array([0.0])]
    for _ in range(cycles):
        parts.append(out_leg[1:])
        parts.append(np.full(dwell_n, float(stroke)))
        parts.append(back_leg[1:])
        parts.append(np.zeros(dwell_n))
    parts.append(np.zeros(settle_n))
    return np.concatenate(parts)


def derivative_peaks(samples: np.ndarray, dt: float) -> Tuple[float, float, float]:
    """(max |velocity|, max |acceleration|, max |jerk|) by finite differences."""
    x = np.asarray(samples, dtype=float)
    if x.size < 2:
        return 0.0, 0.0, 0.0
    v = np.diff(x) / dt
    a = np.diff(v) / dt if v.size > 1 else np.zeros(1)
    j = np.diff(a) / dt if a.size > 1 else np.zeros(1)
    return float(np.max(np.abs(v))), float(np.max(np.abs(a))), float(np.max(np.abs(j)))
