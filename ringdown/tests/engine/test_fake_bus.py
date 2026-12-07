"""FakeBus enforces the same checks as the real-time core."""

from __future__ import annotations

import numpy as np
import pytest

from ringdown.bus.fake import BusError, FakeBus
from ringdown.contracts import LimitInput
from ringdown.engine.trajectory import scurve_move

CPU = 13107.2


def move(bus, slave, dist_mm, v=20.0):
    start = bus.snapshot().axes[slave].cmd_counts
    return scurve_move(start, start + dist_mm * CPU, v * CPU, 2000 * CPU, 50000 * CPU, 1e-3)


def test_play_preflight_refusals(rig):
    bus = rig("XY").bus
    good = move(bus, 0, 2.0)
    with pytest.raises(BusError, match="first sample"):
        bus.play({0: good + 5.0})
    jump = good.copy()
    jump[10:] += 4000.0
    with pytest.raises(BusError, match="step"):
        bus.play({0: jump})
    bus.set_soft_limits(0, -1000.0, 1.0 * CPU)
    with pytest.raises(BusError, match="soft limit"):
        bus.play({0: good})
    bus.set_soft_limits(0, None, None)
    bus.disable(1)
    with pytest.raises(BusError, match="not enabled"):
        bus.play({1: move(bus, 1, 1.0)})
    with pytest.raises(BusError, match="only open"):
        FakeBus().open("eth0", [])


def test_play_captures_every_cycle_and_ends_on_target(rig):
    bus = rig("XY").bus
    traj = move(bus, 0, 3.0)
    cap = bus.play({0: traj}, pre_s=0.05, post_s=0.05).wait()
    assert not cap.aborted
    assert set(cap.cmd) == {0, 1}  # every configured slave by default
    assert len(cap.t) == 50 + traj.size + 50
    assert np.allclose(np.diff(cap.t), 1e-3)
    assert cap.cmd[0][-1] == traj[-1]
    assert np.all(cap.cmd[1] == cap.cmd[1][0])  # the other axis holds
    snap = bus.snapshot().axes[0]
    assert snap.cmd_counts == traj[-1] and not snap.busy


def test_gains_change_the_response(rig):
    r = rig("X")
    before = np.abs(r.bus.play({0: move(r.bus, 0, 5.0, v=50)}).wait().ferr[0]).max()
    r.bus.set_raw(0, 0x2001, 0x02, 800)  # speed gain 80 Hz
    r.bus.set_raw(0, 0x2001, 0x01, 900)  # position gain 90 rad/s
    after = np.abs(r.bus.play({0: move(r.bus, 0, -5.0, v=50)}).wait().ferr[0]).max()
    assert after < 0.5 * before


def test_ferr_trip_latches_and_refuses_new_motion(rig):
    bus = rig("X").bus
    bus.set_ferr_trip(0, 0.01 * CPU)  # far below the tracking error
    cap = bus.play({0: move(bus, 0, 5.0, v=50)}).wait()
    assert cap.aborted and "following error" in cap.abort_reason
    snap = bus.snapshot()
    assert snap.stop_latched and snap.axes[0].enabled
    assert abs(snap.axes[0].cmd_counts) < 5.0 * CPU  # stopped short
    with pytest.raises(BusError, match="latched"):
        bus.play({0: move(bus, 0, 0.1)})
    bus.clear_stop()
    bus.set_ferr_trip(0, 0.0)
    assert not bus.play({0: move(bus, 0, 0.1)}).wait().aborted


def test_limit_input_stops_motion_toward_it_only(rig):
    bus = rig("X").bus
    bus.set_limit_inputs(0, [LimitInput(bit=4, active_high=False, side="neg")])
    bus.set_di(0, 0b10000)  # NC switch closed: not active
    assert bus.snapshot().axes[0].limit_active == {"neg": False, "pos": False}
    assert not bus.play({0: move(bus, 0, -1.0)}).wait().aborted
    bus.set_di(0, 0)  # switch opens: active
    assert bus.snapshot().axes[0].limit_active["neg"]
    cap = bus.play({0: move(bus, 0, -1.0)}).wait()
    assert cap.aborted and "limit" in cap.abort_reason
    bus.clear_stop()
    assert not bus.play({0: move(bus, 0, +1.0)}).wait().aborted  # away is allowed


def test_position_dependent_switch_trips_mid_move(rig):
    bus = rig("X").bus
    bus.set_limit_inputs(0, [LimitInput(bit=0, side="pos")])
    bus.di_fn = lambda slave, pos: (np.asarray(pos) > 2.0 * CPU).astype(np.int64)
    cap = bus.play({0: move(bus, 0, 5.0)}).wait()
    assert cap.aborted
    stopped = bus.snapshot().axes[0].cmd_counts / CPU
    assert 2.0 < stopped < 2.6  # ramped down just past the switch


def test_real_time_mode_can_be_aborted_and_watches_the_heartbeat():
    from ringdown.contracts import SlaveConfig

    bus = FakeBus(time_scale=1.0)
    bus.open("sim://a6x1", [SlaveConfig(0, [], [], max_step_counts=5000)])
    bus.enable(0)
    handle = bus.play({0: move(bus, 0, 20.0, v=20.0)})  # one second
    assert not handle.done() and bus.snapshot().axes[0].busy
    handle.abort("test")
    cap = handle.wait(1.0)
    assert cap.aborted and cap.abort_reason == "test"
    assert not bus.snapshot().stop_latched  # an abort does not latch
    assert bus.snapshot().axes[0].cmd_counts < 20.0 * CPU
    import time

    time.sleep(0.6)  # no heartbeat for more than 500 ms
    snap = bus.snapshot()
    assert snap.stop_latched and "heartbeat" in snap.stop_reason and not snap.axes[0].enabled
