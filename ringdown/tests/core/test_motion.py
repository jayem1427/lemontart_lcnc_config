"""Trajectory playback and capture."""

from __future__ import annotations

import time

import numpy as np
import pytest
from rt_helpers import CPR, a6_config, axis_of, cmd_of, settle, sleep_hb, smooth_move, stiffen, there_and_back

from ringdown.bus import rt
from ringdown.contracts import PdoEntry, SlaveConfig


def test_play_capture_length_is_exact_and_gapless(bus):
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 2 * CPR, 0.4)
    assert len(traj) == 401
    handle = bus.play({0: traj}, pre_s=0.1, post_s=0.3)
    cap = handle.wait(20)
    assert handle.done()
    assert handle.wait() is cap  # cached
    n = 100 + 401 + 300
    assert not cap.aborted and cap.abort_reason == ""
    assert len(cap.t) == n
    assert cap.last_cycle - cap.first_cycle + 1 == n  # one row per bus cycle, none dropped
    assert np.allclose(np.diff(cap.t), 0.001)
    assert set(cap.cmd) == {0, 1, 2, 3}  # default: every configured drive
    for field in (cap.cmd, cap.pos, cap.vel, cap.torque, cap.ferr, cap.di):
        assert all(len(v) == n for v in field.values())
    # the command column is the trajectory, bit for bit, framed by pre and post
    assert np.all(cap.cmd[0][:100] == x0)
    assert np.array_equal(cap.cmd[0][100:501], traj)
    assert np.all(cap.cmd[0][501:] == traj[-1])
    # the drive followed it
    assert abs(cap.pos[0][-1] - traj[-1]) < 20
    assert np.abs(cap.ferr[0]).max() < 2000
    assert cap.vel[0].max() > 0.5 * np.diff(traj).max() * 1000
    assert np.abs(cap.torque[0]).max() > 50
    # the idle drives are off: their command just follows the encoder (dither of a count)
    assert np.abs(cap.cmd[1] - cap.cmd[1][0]).max() <= 2
    assert np.array_equal(cap.cmd[1], cap.pos[1])
    a = axis_of(bus, 0)
    assert a.enabled and not a.busy and a.cmd_counts == traj[-1]


def test_multiple_drives_start_on_the_same_cycle(bus):
    for s in (0, 1, 3):
        bus.enable(s)
        stiffen(bus, s)
    starts = {s: cmd_of(bus, s) for s in (0, 1, 3)}
    trajs = {
        0: smooth_move(starts[0], 30000, 0.20),
        1: smooth_move(starts[1], -50000, 0.35),  # different lengths on purpose
        3: smooth_move(starts[3], 12000, 0.10),
    }
    cap = bus.play(trajs, pre_s=0.05, post_s=0.1, capture_slaves=[3, 0, 1]).wait(20)
    assert set(cap.cmd) == {0, 1, 3}
    assert len(cap.t) == 50 + 351 + 100  # the longest trajectory sets the length
    first_motion = {s: int(np.flatnonzero(cap.cmd[s] != starts[s])[0]) for s in trajs}
    assert first_motion == {0: 51, 1: 51, 3: 51}  # row 50 is sample 0 (= start), row 51 the first step
    for s, traj in trajs.items():
        assert np.array_equal(cap.cmd[s][50 : 50 + len(traj)], traj)
        assert np.all(cap.cmd[s][50 + len(traj) :] == traj[-1])  # shorter ones hold their last sample


def test_first_sample_must_match_the_command(bus):
    bus.enable(0)
    x0 = cmd_of(bus, 0)
    with pytest.raises(rt.MotionRefused, match="first trajectory sample"):
        bus.play({0: smooth_move(x0 + 3.0, 1000, 0.1)})
    with pytest.raises(rt.MotionRefused):
        bus.play({0: smooth_move(x0 - 1.5, 1000, 0.1)})
    cap = bus.play({0: smooth_move(x0 + 1.0, 1000, 0.1)}, pre_s=0, post_s=0.01).wait(5)  # 1 count is allowed
    assert not cap.aborted
    assert not bus.snapshot().stop_latched


def test_max_step_refusal(make_bus):
    bus = make_bus(1, configs=[a6_config(0, max_step_counts=300.0)])
    bus.enable(0)
    x0 = cmd_of(bus, 0)
    fast = smooth_move(x0, 2 * CPR, 0.3)  # peak step ~ 1600 counts per cycle
    assert np.abs(np.diff(fast)).max() > 300
    with pytest.raises(rt.MotionRefused, match="max_step_counts"):
        bus.play({0: fast})
    assert cmd_of(bus, 0) == x0 and not axis_of(bus, 0).busy
    slow = smooth_move(x0, 20000, 0.3)
    assert np.abs(np.diff(slow)).max() < 300
    assert not bus.play({0: slow}, pre_s=0, post_s=0.05).wait(5).aborted
    bus.set_max_step(0, 0.0)  # 0 = no check
    x1 = cmd_of(bus, 0)
    assert not bus.play({0: smooth_move(x1, 2 * CPR, 0.3)}, pre_s=0, post_s=0.05).wait(5).aborted


def test_soft_limit_refusal(make_bus):
    bus = make_bus(1, configs=[a6_config(0, soft_min_counts=-5000.0, soft_max_counts=40000.0)])
    bus.enable(0)
    x0 = cmd_of(bus, 0)
    with pytest.raises(rt.MotionRefused, match="soft limits"):
        bus.play({0: smooth_move(x0, 40500, 0.3)})
    with pytest.raises(rt.MotionRefused, match="soft limits"):
        bus.play({0: there_and_back(x0, -5001, 0.2)})  # leaves and comes back: still refused
    assert cmd_of(bus, 0) == x0
    assert not bus.play({0: smooth_move(x0, 39000, 0.3)}, pre_s=0, post_s=0.05).wait(5).aborted
    # limits can be moved at run time, None removes one side
    bus.set_soft_limits(0, None, 100000.0)
    x1 = cmd_of(bus, 0)
    assert not bus.play({0: smooth_move(x1, -60000, 0.3)}, pre_s=0, post_s=0.05).wait(5).aborted
    with pytest.raises(rt.MotionRefused, match="soft limits"):
        bus.play({0: smooth_move(cmd_of(bus, 0), 200000, 0.3)})
    with pytest.raises(rt.RtBusError):
        bus.set_soft_limits(0, 10.0, -10.0)


def test_play_refused_for_disabled_or_unknown_drives(bus):
    with pytest.raises(rt.RtBusError, match="not enabled"):
        bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)})
    with pytest.raises(rt.RtBusError):
        bus.play({7: np.zeros(10)})
    with pytest.raises(ValueError):
        bus.play({})
    bus.enable(0)
    with pytest.raises(rt.MotionRefused, match="not a valid position"):
        bus.play({0: np.array([cmd_of(bus, 0), np.nan])})
    with pytest.raises(ValueError):
        bus.play({0: np.zeros((2, 2))})


def test_only_one_play_at_a_time(make_bus):
    bus = make_bus(2, fast=False)
    bus.enable(0)
    bus.enable(1)
    h = bus.play({0: smooth_move(cmd_of(bus, 0), 5000, 0.4)}, pre_s=0, post_s=0)
    with pytest.raises(rt.RtBusError, match="another move"):
        bus.play({1: smooth_move(cmd_of(bus, 1), 5000, 0.2)})
    with pytest.raises(rt.RtBusError, match="moving"):
        bus.disable(0)
    assert axis_of(bus, 0).busy
    assert not h.wait(5).aborted


def test_capture_at_rest(bus):
    cap = bus.capture(0.25)
    assert len(cap.t) == 250 and set(cap.pos) == {0, 1, 2, 3}
    assert cap.t[0] == 0.0 and abs(cap.t[-1] - 0.249) < 1e-9
    assert not cap.aborted
    cap = bus.capture(0.1, slaves=[1, 3])
    assert set(cap.pos) == {1, 3} and len(cap.t) == 100
    with pytest.raises(ValueError):
        bus.capture(0)
    with pytest.raises(rt.RtBusError):
        bus.capture(0.1, slaves=[9])


def test_capture_while_enabled_shows_standstill_noise(bus):
    bus.enable(0)
    stiffen(bus, 0)
    settle(bus, 0.3)
    cap = bus.capture(0.5, slaves=[0])
    assert np.all(cap.cmd[0] == cap.cmd[0][0])
    assert 0 < cap.torque[0].std() < 50  # hiss, not silence and not ringing
    assert np.abs(cap.ferr[0]).max() < 30


def test_capture_buffer_holds_120_s_of_8_drives(make_bus):
    bus = make_bus(8)
    t0 = time.monotonic()
    cap = bus.capture(120.0)
    assert len(cap.t) == 120_000 and len(cap.pos) == 8
    assert cap.last_cycle - cap.first_cycle + 1 == 120_000
    assert time.monotonic() - t0 < 60  # fast mode: far quicker than real time


def test_other_cycle_times(make_bus):
    for cycle_us in (500, 2000):
        bus = make_bus(1, cycle_us=cycle_us)
        dt = cycle_us * 1e-6
        assert bus.snapshot().cycle_us == cycle_us
        bus.enable(0)
        stiffen(bus, 0)
        x0 = cmd_of(bus, 0)
        traj = smooth_move(x0, CPR, 0.3, cycle_s=dt)
        cap = bus.play({0: traj}, pre_s=0.1, post_s=0.2).wait(20)
        assert len(cap.t) == round(0.1 / dt) + len(traj) + round(0.2 / dt)
        assert np.allclose(np.diff(cap.t), dt)
        assert abs(cap.pos[0][-1] - traj[-1]) < 30
        bus.close()


def test_abort_is_a_controlled_stop_and_does_not_latch(make_bus):
    bus = make_bus(1, fast=False)  # real-time pacing so there is time to abort
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 4 * CPR, 1.0)
    h = bus.play({0: traj}, pre_s=0.0, post_s=0.1)
    sleep_hb(bus, 0.45)
    assert not h.done()
    h.abort("operator")
    cap = h.wait(5)
    assert cap.aborted and cap.abort_reason == "operator"
    assert len(cap.t) < len(traj)
    cmd = cap.cmd[0]
    step = np.diff(cmd)
    assert step.min() >= 0  # never reverses
    assert np.all(step[-100:] == 0)  # at rest for the whole post time
    assert x0 < cmd[-1] < traj[-1]
    # bounded deceleration: no harder than the trajectory's own peak accel (plus the 100 ms rule)
    k = int(np.flatnonzero(step == step.max())[-1])
    decel = np.abs(np.diff(step[k:]))
    bound = max(np.abs(np.diff(np.diff(traj))).max(), step.max() / 100.0)
    assert decel.max() <= bound * 1.001
    assert np.abs(cap.ferr[0]).max() < 3000  # the drive followed the ramp
    s = bus.snapshot()
    assert not s.stop_latched and axis_of(bus, 0).enabled and not axis_of(bus, 0).busy
    # carries on from where it stopped, no clear_stop needed
    assert not bus.play({0: smooth_move(cmd_of(bus, 0), -20000, 0.2)}, pre_s=0, post_s=0.05).wait(5).aborted
    h.abort()  # after the fact: harmless


def test_stop_all_during_a_move_latches(make_bus):
    bus = make_bus(2, fast=False)
    bus.enable(0)
    bus.enable(1)
    stiffen(bus, 0)
    stiffen(bus, 1)
    h = bus.play(
        {0: smooth_move(cmd_of(bus, 0), 3 * CPR, 1.0), 1: smooth_move(cmd_of(bus, 1), -2 * CPR, 1.0)},
        pre_s=0.0,
        post_s=0.1,
    )
    sleep_hb(bus, 0.4)
    bus.stop_all("e-stop button")
    cap = h.wait(5)
    assert cap.aborted and cap.abort_reason == "e-stop button"
    for s in (0, 1):
        assert np.all(np.diff(cap.cmd[s])[-100:] == 0)
    snap = bus.snapshot()
    assert snap.stop_latched and snap.stop_reason == "e-stop button"
    assert all(a.enabled and not a.busy for a in snap.axes)  # held, not dropped
    with pytest.raises(rt.StopLatched, match="e-stop button"):
        bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)})
    bus.clear_stop()
    assert not bus.snapshot().stop_latched
    assert not bus.play({0: smooth_move(cmd_of(bus, 0), 1000, 0.1)}, pre_s=0, post_s=0.02).wait(5).aborted


def test_set_stop_decel_is_used_for_the_ramp(make_bus):
    bus = make_bus(1, fast=False)
    bus.enable(0)
    stiffen(bus, 0)
    decel = 2.0e6  # counts/s^2 = 2 counts/cycle^2 at 1 ms
    bus.set_stop_decel(0, decel)
    h = bus.play({0: smooth_move(cmd_of(bus, 0), 4 * CPR, 1.0)}, pre_s=0.0, post_s=0.05)
    sleep_hb(bus, 0.3)  # still accelerating: the fastest step is the one before the abort
    h.abort()
    cap = h.wait(10)
    step = np.diff(cap.cmd[0])
    k = int(np.flatnonzero(step == step.max())[-1])
    ramp = np.diff(step[k:])
    ramp = ramp[ramp != 0]
    assert len(ramp) > 50
    assert np.allclose(ramp[:-1], -2.0, atol=1e-6)  # constant deceleration at the configured value
    assert -2.0 <= ramp[-1] <= 0.0  # the last partial step


def test_capture_without_velocity_and_ferr_pdos(make_bus):
    """Minimal mapping: velocity is derived from position, ferr is delayed command - position."""
    cfg = SlaveConfig(
        position=0,
        rx_pdos=[PdoEntry(0x6040, 0, 16, "controlword"), PdoEntry(0x607A, 0, 32, "target_position")],
        tx_pdos=[PdoEntry(0x6041, 0, 16, "statusword"), PdoEntry(0x6064, 0, 32, "position_actual")],
    )
    bus = make_bus(1, configs=[cfg], options={"ferr_delay_cycles": 1})
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 2 * CPR, 0.4)
    cap = bus.play({0: traj}, pre_s=0.05, post_s=0.2).wait(10)
    assert not cap.aborted
    assert np.allclose(cap.vel[0][1:], np.diff(cap.pos[0]) * 1000.0)
    # in the simulator the feedback lags the command by exactly one cycle
    assert np.array_equal(cap.ferr[0][1:], np.round(cap.cmd[0][:-1] - cap.pos[0][1:]))
    assert np.abs(cap.ferr[0]).max() < 2000 and np.abs(cap.ferr[0][-50:]).max() < 30
    assert np.all(cap.torque[0] == 0) and np.all(cap.di[0] == 0)  # not mapped
