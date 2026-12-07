"""S-curve and stimulus math: exact endpoints, limits, continuity."""

from __future__ import annotations

import numpy as np
import pytest

from ringdown.contracts import AxisSetup
from ringdown.engine.config import default_stimulus
from ringdown.engine.trajectory import (
    build_stimulus,
    derivative_peaks,
    move_duration,
    plan_scurve,
    scurve_move,
)

DT = 0.001
CASES = [
    # distance, v, a, j
    (40.0, 50.0, 2000.0, 50000.0),  # cruise, accel limit not reached
    (100.0, 166.0, 6865.0, 30000.0),  # mill Z-like
    (5.0, 500.0, 6865.0, 30000.0),  # too short to reach v
    (0.01, 50.0, 2000.0, 50000.0),  # tiny: jerk limited triangle
    (1.0, 1.0, 2000.0, 50000.0),  # creep
    (300.0, 500.0, 500.0, 50000.0),  # trapezoid: accel limit reached
    (2.0, 100.0, 300.0, 1e5),  # accel limit reached, v not
]


@pytest.mark.parametrize("dist,v,a,j", CASES)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_scurve_endpoints_and_limits(dist, v, a, j, sign):
    start = 12.345
    x = scurve_move(start, start + sign * dist, v, a, j, DT)
    assert x[0] == start
    assert x[-1] == start + sign * dist  # exact, not approximately
    vp, ap, jp = derivative_peaks(x, DT)
    assert vp <= v * (1 + 1e-6)
    assert ap <= a * (1 + 1e-3)
    assert jp <= j * (1 + 2e-2)  # finite differences of a sampled cubic
    steps = np.diff(x) * sign
    assert np.all(steps >= -1e-12), "monotonic: never backs up"
    assert np.max(np.abs(np.diff(x))) <= v * DT * (1 + 1e-9), "no step above v_max*dt"


def test_scurve_starts_and_ends_at_rest():
    x = scurve_move(0.0, 40.0, 50.0, 2000.0, 50000.0, DT)
    v = np.diff(x) / DT
    assert abs(v[0]) < 0.05 * 50.0
    assert abs(v[-1]) < 0.05 * 50.0


def test_scurve_reaches_cruise_velocity_when_there_is_room():
    curve = plan_scurve(40.0, 50.0, 2000.0, 50000.0)
    assert curve.v_peak == pytest.approx(50.0)
    assert curve.t_cruise > 0
    short = plan_scurve(0.5, 50.0, 2000.0, 50000.0)
    assert short.v_peak < 50.0
    assert short.t_cruise == pytest.approx(0.0, abs=1e-9)


def test_scurve_distance_matches_plan():
    for dist, v, a, j in CASES:
        curve = plan_scurve(dist, v, a, j)
        assert float(curve.position(np.array([curve.duration]))[0]) == pytest.approx(dist, rel=1e-9)
        assert move_duration(dist, v, a, j) == pytest.approx(curve.duration)


def test_zero_distance_and_bad_input():
    assert scurve_move(3.0, 3.0, 1, 1, 1, DT).tolist() == [3.0]
    with pytest.raises(ValueError):
        scurve_move(0, 1, 0, 1, 1, DT)
    with pytest.raises(ValueError):
        scurve_move(0, 1, 1, 1, 1, 0)


@pytest.mark.parametrize("stroke", [8.0, -8.0])
def test_stimulus_shape(stroke):
    cycles, dwell, settle = 3, 0.25, 0.5
    s = build_stimulus(stroke, 3000.0, cycles, dwell, settle,
                       v_max=100.0, a_max=2000.0, j_max=50000.0, dt=DT)
    assert s[0] == 0.0 and s[-1] == 0.0
    assert (s.max() if stroke > 0 else s.min()) == stroke  # exact stroke
    assert (s.min() if stroke > 0 else s.max()) == 0.0  # never overshoots the start
    vp, ap, jp = derivative_peaks(s, DT)
    assert vp <= 50.0 * (1 + 1e-6)  # feed 3000/min = 50/s
    assert ap <= 2000.0 * (1 + 1e-3)
    assert jp <= 50000.0 * 1.02
    at_stroke = np.isclose(s, stroke)
    assert at_stroke.sum() >= cycles * int(dwell / DT)  # dwells at the far end
    assert np.all(s[-int(settle / DT):] == 0.0)  # settle at the end
    # one leg out and one back per cycle
    moving = np.abs(np.diff(s)) > 0
    legs = np.count_nonzero(np.diff(moving.astype(int)) == 1) + int(moving[0])
    assert legs == 2 * cycles


def test_stimulus_feed_is_capped_by_axis_speed():
    s = build_stimulus(20.0, 1e9, 1, 0.1, 0.1, v_max=30.0, a_max=2000.0, j_max=50000.0, dt=DT)
    assert derivative_peaks(s, DT)[0] <= 30.0 * (1 + 1e-6)


def test_default_stimulus_from_axis_limits():
    axis = AxisSetup("X", 0, travel_neg=10, travel_pos=10, max_vel=100, max_accel=2000, max_jerk=50000)
    spec = default_stimulus(axis)
    assert spec.stroke == pytest.approx(8.0)  # 40 % of the 20 mm window
    assert 0 < spec.feed <= 0.3 * axis.max_vel * 60 + 1e-9
    curve = plan_scurve(spec.stroke, spec.feed / 60, axis.max_accel, axis.max_jerk)
    assert curve.t_cruise > 0, "every leg has a constant-speed section"

    big = AxisSetup("X", 0, travel_neg=300, travel_pos=300)
    assert default_stimulus(big).stroke == 40.0  # capped
    rotary = AxisSetup("A", 3, unit="deg", travel_neg=500, travel_pos=500, max_vel=360)
    assert default_stimulus(rotary).stroke == 60.0

    vertical = AxisSetup("Z", 2, travel_neg=50, travel_pos=5, vertical=True)
    assert default_stimulus(vertical).stroke == pytest.approx(4.0)  # 80 % of the room above

    custom = AxisSetup("Y", 1, stimulus={"stroke": 15, "feed": 10000, "cycles": 4, "dwell_s": 0.1})
    spec = default_stimulus(custom)
    assert (spec.stroke, spec.cycles, spec.dwell_s) == (15, 4, 0.1)
    assert spec.feed == pytest.approx(min(10000, custom.max_vel * 60))

    with pytest.raises(ValueError):
        default_stimulus(AxisSetup("X", 0, travel_neg=0, travel_pos=0))
