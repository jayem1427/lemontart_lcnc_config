"""The simulated drive and plant respond to gains the way a real axis does."""

from __future__ import annotations

import numpy as np
import pytest
from rt_helpers import CPR, a6_config, axis_of, cmd_of, rd16, smooth_move, wr16

CYCLE_US = 250  # 4 kHz capture: the simulated resonances (700-1100 Hz) do not alias
FS = 1e6 / CYCLE_US

POS_GAIN, SPEED_GAIN, SPEED_TI, TORQUE_FILTER = 0x01, 0x02, 0x03, 0x04
NOTCH1_HZ, NOTCH1_WIDTH, NOTCH1_DEPTH = 0x41, 0x42, 0x43


def _open(make_bus, n: int = 1, noise: bool = False):
    return make_bus(
        n,
        configs=[a6_config(i) for i in range(n)],
        url_extra="" if noise else "?noise=0",
        cycle_us=CYCLE_US,
    )


def _gains(bus, ax: int, pos: float, speed: float, ti_ms: float = 5.0) -> None:
    wr16(bus, ax, 0x2001, POS_GAIN, round(pos * 10))
    wr16(bus, ax, 0x2001, SPEED_GAIN, round(speed * 10))
    wr16(bus, ax, 0x2001, SPEED_TI, round(ti_ms * 100))


def _kick(bus, ax: int, post_s: float = 0.3):
    """A short trapezoid-velocity move (its acceleration steps excite the resonance)."""
    x0 = cmd_of(bus, ax)
    n = int(0.02 * FS)
    v = np.concatenate([np.linspace(0, 40, n // 4), np.full(n, 40.0), np.linspace(40, 0, n // 4)])
    out = np.concatenate([[x0], x0 + np.cumsum(v)])
    traj = np.concatenate([out, out[-1] - np.cumsum(v)])
    return bus.play({ax: traj}, pre_s=0, post_s=post_s).wait(30)


def _spectrum(x: np.ndarray):
    x = x - x.mean()
    amp = np.abs(np.fft.rfft(x * np.hanning(len(x)))) / len(x)
    return np.fft.rfftfreq(len(x), 1 / FS), amp


def _ring(cap, ax: int):
    """(torque RMS, dominant frequency) over the last 200 ms, at rest."""
    tq = cap.torque[ax][-int(0.2 * FS) :]
    freq, amp = _spectrum(tq)
    return float(tq.std()), float(freq[int(np.argmax(amp))])


def test_position_gain_sets_the_following_error(make_bus):
    """Without feed-forward the lag is velocity / Kp: three times the gain, a third of the lag."""
    bus = _open(make_bus)
    bus.enable(0)
    lag = {}
    for kp in (30.0, 90.0):
        _gains(bus, 0, kp, 150.0)
        x0 = cmd_of(bus, 0)
        cap = bus.play({0: smooth_move(x0, CPR, 0.4, cycle_s=CYCLE_US * 1e-6)}, pre_s=0, post_s=0.3).wait(30)
        assert not cap.aborted
        lag[kp] = np.abs(cap.ferr[0]).max()
        v_peak = np.abs(np.diff(cap.cmd[0])).max() * FS  # counts/s
        assert lag[kp] == pytest.approx(v_peak / kp, rel=0.1)
    assert lag[30.0] / lag[90.0] == pytest.approx(3.0, rel=0.1)


def test_speed_feed_forward_removes_the_velocity_lag(make_bus):
    bus = _open(make_bus)
    bus.enable(0)
    _gains(bus, 0, 60.0, 150.0)
    lag = []
    for ff in (0, 1000):  # 0.1 %
        wr16(bus, 0, 0x2001, 0x14, 1)
        wr16(bus, 0, 0x2001, 0x15, ff)
        x0 = cmd_of(bus, 0)
        cap = bus.play({0: smooth_move(x0, CPR, 0.4, cycle_s=CYCLE_US * 1e-6)}, pre_s=0, post_s=0.3).wait(30)
        lag.append(np.abs(cap.ferr[0]).max())
    assert lag[1] < 0.1 * lag[0]


def test_higher_speed_gain_tightens_the_loop_until_it_rings(make_bus):
    """With full speed feed-forward the lag left is the speed loop's: more gain, less lag."""
    bus = _open(make_bus)
    bus.enable(0)
    res = bus.sim_get_param(0, "resonance_hz")
    wr16(bus, 0, 0x2001, 0x14, 1)
    wr16(bus, 0, 0x2001, 0x15, 1000)
    lag = {}
    for sg in (40.0, 160.0):
        _gains(bus, 0, 40.0, sg)
        x0 = cmd_of(bus, 0)
        cap = bus.play({0: smooth_move(x0, CPR, 0.15, cycle_s=CYCLE_US * 1e-6)}, pre_s=0, post_s=0.3).wait(30)
        lag[sg] = np.sqrt(np.mean(cap.ferr[0] ** 2))
    assert lag[160.0] < 0.6 * lag[40.0]
    _gains(bus, 0, 40.0, 160.0)
    rms_ok, _ = _ring(_kick(bus, 0), 0)
    _gains(bus, 0, 40.0, 500.0)
    cap = _kick(bus, 0)
    rms_ring, f_ring = _ring(cap, 0)
    assert rms_ok < 30  # 0.1 % of rated torque
    assert rms_ring > 20 * rms_ok and rms_ring > 500
    assert res < f_ring < 1.25 * res  # it rings just above the mechanical resonance
    assert np.abs(cap.torque[0]).max() <= 3000  # and the torque is clipped at 0x6072


def test_notch_at_the_resonance_stops_the_ringing(make_bus):
    bus = _open(make_bus)
    bus.enable(0)
    res = bus.sim_get_param(0, "resonance_hz")
    _gains(bus, 0, 40.0, 400.0)
    rms_before, f_before = _ring(_kick(bus, 0), 0)
    assert rms_before > 500 and abs(f_before - res) < 0.25 * res
    # back off, set the notch, and go to the same gain again
    _gains(bus, 0, 40.0, 100.0)
    bus.capture(0.3)
    wr16(bus, 0, 0x2001, NOTCH1_HZ, round(res))
    wr16(bus, 0, 0x2001, NOTCH1_WIDTH, 100)
    wr16(bus, 0, 0x2001, NOTCH1_DEPTH, 100)
    assert rd16(bus, 0, 0x2001, NOTCH1_HZ) == round(res)
    _gains(bus, 0, 40.0, 400.0)
    cap = _kick(bus, 0)
    rms_after, _ = _ring(cap, 0)
    assert rms_after < 0.02 * rms_before
    assert not axis_of(bus, 0).fault
    # a notch in the wrong place does not help
    wr16(bus, 0, 0x2001, NOTCH1_HZ, round(res * 2.5))
    rms_wrong, _ = _ring(_kick(bus, 0), 0)
    assert rms_wrong > 500


def test_each_axis_has_its_own_resonance(make_bus):
    bus = _open(make_bus, n=4)
    rings = []
    for ax in range(4):
        res = bus.sim_get_param(ax, "resonance_hz")
        bus.enable(ax)
        _gains(bus, ax, 40.0, 650.0)
        _, f = _ring(_kick(bus, ax), ax)
        assert res < f < 1.3 * res, (ax, res, f)
        _gains(bus, ax, 40.0, 60.0)
        bus.capture(0.3)
        bus.disable(ax)
        rings.append(f)
    assert len({round(f / 40) for f in rings}) == 4  # four clearly different frequencies


def test_torque_is_limited_by_0x6072(make_bus):
    bus = _open(make_bus)
    bus.enable(0)
    _gains(bus, 0, 100.0, 150.0)
    wr16(bus, 0, 0x6072, 0, 400)  # 40 % of rated
    x0 = cmd_of(bus, 0)
    cap = bus.play({0: smooth_move(x0, CPR, 0.03, cycle_s=CYCLE_US * 1e-6)}, pre_s=0, post_s=0.4).wait(30)
    tq = np.abs(cap.torque[0])
    assert 395 <= tq.max() <= 400
    assert (tq >= 395).sum() > 20  # it sat on the limit for a while
    wr16(bus, 0, 0x6072, 0, 3000)


def test_load_inertia_changes_the_torque_needed(make_bus):
    peak = {}
    for ratio in (0.5, 3.0):
        bus = _open(make_bus)
        bus.sim_set_param(0, "load_ratio", ratio)
        bus.sim_set_param(0, "coulomb", 0.0)
        bus.sim_set_param(0, "viscous", 0.0)
        bus.enable(0)
        _gains(bus, 0, 60.0, 100.0)
        x0 = cmd_of(bus, 0)
        cap = bus.play({0: smooth_move(x0, 2 * CPR, 0.25, cycle_s=CYCLE_US * 1e-6)}, pre_s=0, post_s=0.2).wait(30)
        peak[ratio] = np.abs(cap.torque[0]).max()
    assert peak[3.0] / peak[0.5] == pytest.approx(4.0 / 1.5, rel=0.15)  # torque ~ (1 + ratio)
