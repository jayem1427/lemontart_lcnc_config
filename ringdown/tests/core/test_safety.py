"""Per-cycle safety: limit inputs, following error, heartbeat, comms."""

from __future__ import annotations

import time

import numpy as np
import pytest
from rt_helpers import CPR, a6_config, axis_of, cmd_of, settle, sleep_hb, smooth_move, stiffen, wr32

from ringdown.bus import rt
from ringdown.contracts import LimitInput

DI5 = 4  # bit of DI5 in 0x2040:05


def _controlled_stop(cmd: np.ndarray, traj: np.ndarray) -> None:
    """The command came to rest with a bounded deceleration and stayed there."""
    step = np.diff(cmd)
    assert np.all(step[-50:] == 0)
    k = int(np.flatnonzero(np.abs(step) == np.abs(step).max())[-1])
    decel = np.abs(np.diff(step[k:]))
    bound = max(np.abs(np.diff(np.diff(traj))).max(), np.abs(step).max() / 100.0)
    assert decel.max() <= bound * 1.001
    assert np.all(np.sign(step[k:][step[k:] != 0]) == np.sign(step[k]))  # no reversal


def test_limit_switch_trips_mid_move_with_a_controlled_stop(make_bus):
    cfg = a6_config(0, limit_inputs=[LimitInput(bit=DI5, active_high=True, side="pos", label="X+")])
    bus = make_bus(1, configs=[cfg])
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    switch_at = x0 + 0.5 * CPR
    bus.sim_set_limit_switch(0, DI5, switch_at, 1e12, active_level=True)
    traj = smooth_move(x0, 2 * CPR, 0.5)
    cap = bus.play({0: traj}, pre_s=0.05, post_s=0.2).wait(20)

    assert cap.aborted and "limit slave 0 pos" in cap.abort_reason
    snap = bus.snapshot()
    a = axis_of(bus, 0)
    assert snap.stop_latched and "limit slave 0 pos" in snap.stop_reason
    assert a.limit_active == {"neg": False, "pos": True}
    assert a.enabled and not a.fault and not a.busy  # holding position, not dropped
    assert (a.di_word >> DI5) & 1
    # tripped within a few cycles of the switch closing (2 cycle debounce + 1 cycle of bus latency)
    closed = int(np.flatnonzero((cap.di[0] >> DI5) & 1)[0])
    last_fast = int(np.flatnonzero(np.diff(cap.cmd[0]) == np.diff(cap.cmd[0]).max())[-1])
    assert 0 <= last_fast + 1 - closed <= 4
    _controlled_stop(cap.cmd[0], traj)
    assert switch_at < cap.cmd[0][-1] < traj[-1]
    assert np.abs(cap.ferr[0]).max() < 3000  # the drive followed the ramp, no fault
    assert abs(cap.pos[0][-1] - cap.cmd[0][-1]) < 30

    # latched: nothing moves until clear_stop
    with pytest.raises(rt.StopLatched, match="limit"):
        bus.play({0: smooth_move(cmd_of(bus, 0), -1000, 0.1)})
    bus.clear_stop()
    # still on the switch: further positive is refused, backing off is allowed
    with pytest.raises(rt.MotionRefused, match="limit slave 0 pos"):
        bus.play({0: smooth_move(cmd_of(bus, 0), 2000, 0.1)})
    back = bus.play({0: smooth_move(cmd_of(bus, 0), -CPR, 0.4)}, pre_s=0, post_s=0.1).wait(20)
    assert not back.aborted
    assert axis_of(bus, 0).limit_active == {"neg": False, "pos": False}
    assert not bus.snapshot().stop_latched


def test_limit_polarity_and_side(make_bus):
    """Active-low input on the negative side; set at run time with set_limit_inputs."""
    bus = make_bus(2)
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    # the input reads 1 away from the switch and 0 on it (active low), switch below x0 - 20000
    bus.sim_set_limit_switch(0, 1, -1e12, x0 - 20000, active_level=False)
    settle(bus, 0.02)
    assert (axis_of(bus, 0).di_word >> 1) & 1 == 1
    bus.set_limit_inputs(0, [LimitInput(bit=1, active_high=False, side="neg")])
    settle(bus, 0.02)
    assert axis_of(bus, 0).limit_active == {"neg": False, "pos": False}
    # moving positive is fine
    assert not bus.play({0: smooth_move(x0, 30000, 0.2)}, pre_s=0, post_s=0.05).wait(10).aborted
    # moving negative into it trips
    cap = bus.play({0: smooth_move(cmd_of(bus, 0), -90000, 0.4)}, pre_s=0, post_s=0.1).wait(10)
    assert cap.aborted and "limit slave 0 neg" in cap.abort_reason
    assert axis_of(bus, 0).limit_active == {"neg": True, "pos": False}
    # the other drive has no limit configured and is not affected by its own DI
    assert axis_of(bus, 1).limit_active == {"neg": False, "pos": False}
    bus.clear_stop()
    bus.set_limit_inputs(0, [])  # removing the input removes the block
    assert not bus.play({0: smooth_move(cmd_of(bus, 0), -5000, 0.2)}, pre_s=0, post_s=0.05).wait(10).aborted


def test_limit_on_one_drive_stops_all(make_bus):
    cfgs = [a6_config(0, limit_inputs=[LimitInput(bit=DI5, side="pos")]), a6_config(1)]
    bus = make_bus(2, configs=cfgs)
    for s in (0, 1):
        bus.enable(s)
        stiffen(bus, s)
    x0, x1 = cmd_of(bus, 0), cmd_of(bus, 1)
    bus.sim_set_limit_switch(0, DI5, x0 + 40000, 1e12)
    t0, t1 = smooth_move(x0, CPR, 0.4), smooth_move(x1, -CPR, 0.4)
    cap = bus.play({0: t0, 1: t1}, pre_s=0.02, post_s=0.2).wait(20)
    assert cap.aborted
    _controlled_stop(cap.cmd[0], t0)
    _controlled_stop(cap.cmd[1], t1)
    assert cap.cmd[1][-1] > t1[-1]  # drive 1 stopped short too
    assert all(a.enabled for a in bus.snapshot().axes)


def test_both_sided_limit_blocks_everything_except_a_creep_move(make_bus):
    cfg = a6_config(0, limit_inputs=[LimitInput(bit=2, active_high=True, side="both")])
    bus = make_bus(1, configs=[cfg])
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    bus.sim_set_limit_switch(0, 2, x0 - 3000, x0 + 3000)  # sitting on the switch
    settle(bus, 0.02)
    assert axis_of(bus, 0).limit_active == {"neg": True, "pos": True}
    for dist in (20000, -20000):
        with pytest.raises(rt.MotionRefused, match="limit slave 0 both"):
            bus.play({0: smooth_move(x0, dist, 0.3)})
    # creep: at most 8 counts per cycle, and off the switch within 6000 counts
    bus.set_limit_creep(0, 8.0, 6000.0)
    with pytest.raises(rt.MotionRefused, match="limit"):
        bus.play({0: smooth_move(x0, 20000, 0.3)})  # too fast to be a creep move
    slow = smooth_move(x0, 5000, 2.0)  # peak ~4.7 counts per cycle
    assert np.abs(np.diff(slow)).max() < 8
    cap = bus.play({0: slow}, pre_s=0, post_s=0.1).wait(20)
    assert not cap.aborted
    assert axis_of(bus, 0).limit_active == {"neg": False, "pos": False}
    # running onto a both-sided switch at speed always trips, creep or not
    cap = bus.play({0: smooth_move(cmd_of(bus, 0), -20000, 0.3)}, pre_s=0, post_s=0.1).wait(20)
    assert cap.aborted and "limit slave 0 both" in cap.abort_reason
    bus.clear_stop()
    # a creep move that does not get off the switch within the allowed distance trips again
    bus.sim_set_limit_switch(0, 2, -1e12, 1e12)
    bus.set_limit_creep(0, 8.0, 1000.0)
    cap = bus.play({0: smooth_move(cmd_of(bus, 0), 4000, 2.0)}, pre_s=0, post_s=0.1).wait(20)
    assert cap.aborted and abs(cap.cmd[0][-1] - cap.cmd[0][0]) < 1300  # 1000 + the stop ramp


def test_limit_debounce_ignores_a_short_glitch(make_bus):
    cfg = a6_config(0, limit_inputs=[LimitInput(bit=DI5, side="both")])
    bus = make_bus(1, configs=[cfg], options={"limit_debounce_cycles": 5})
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    # a switch region the axis crosses in about two cycles at mid-move (EMI-like blip)
    traj = smooth_move(x0, CPR, 0.3)  # peak ~819 counts per cycle
    bus.sim_set_limit_switch(0, DI5, x0 + CPR / 2 - 800, x0 + CPR / 2 + 800)
    cap = bus.play({0: traj}, pre_s=0, post_s=0.05).wait(10)
    seen = int(((cap.di[0] >> DI5) & 1).sum())
    assert 1 <= seen < 5  # it was seen, for fewer cycles than the debounce
    assert not cap.aborted and not bus.snapshot().stop_latched
    # the same blip with the default debounce (2 cycles) trips
    bus2 = make_bus(1, configs=[cfg])
    bus2.enable(0)
    stiffen(bus2, 0)
    x0 = cmd_of(bus2, 0)
    bus2.sim_set_limit_switch(0, DI5, x0 + CPR / 2 - 800, x0 + CPR / 2 + 800)
    cap = bus2.play({0: smooth_move(x0, CPR, 0.3)}, pre_s=0, post_s=0.05).wait(10)
    assert cap.aborted and "limit slave 0 both" in cap.abort_reason


def test_host_following_error_trip(make_bus):
    bus = make_bus(1, configs=[a6_config(0, ferr_trip_counts=3000.0)])
    bus.enable(0)  # default gains are soft: position gain 30 rad/s, no feed-forward
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 2 * CPR, 0.4)
    cap = bus.play({0: traj}, pre_s=0.02, post_s=0.3).wait(20)
    assert cap.aborted and "following error slave 0" in cap.abort_reason
    snap = bus.snapshot()
    assert snap.stop_latched and "following error" in snap.stop_reason
    # tripped at the threshold, not later
    first_over = int(np.flatnonzero(np.abs(cap.ferr[0]) > 3000)[0])
    step = np.diff(cap.cmd[0])
    assert step[first_over] < step[first_over - 1]  # already decelerating on the cycle after
    _controlled_stop(cap.cmd[0], traj)
    a = axis_of(bus, 0)
    assert a.enabled and not a.fault  # the drive's own 0x6065 window was not reached
    assert "following error" in a.last_error
    with pytest.raises(rt.StopLatched):
        bus.play({0: smooth_move(cmd_of(bus, 0), 100, 0.1)})
    bus.clear_stop()
    bus.set_ferr_trip(0, 0.0)  # off
    settle(bus, 1.0)
    cap = bus.play({0: smooth_move(cmd_of(bus, 0), -2 * CPR, 0.4)}, pre_s=0, post_s=0.3).wait(20)
    assert not cap.aborted and np.abs(cap.ferr[0]).max() > 3000


def test_drive_following_error_fault_like_er47(bus):
    """0x6065 (window, counts) held for 0x6066 (ms) makes the drive fault; the core latches."""
    bus.enable(0)
    wr32(bus, 0, 0x6065, 0, 6554)  # 0.5 mm on the mill
    bus.sdo_write(0, 0x6066, 0, (30).to_bytes(2, "little"))
    x0 = cmd_of(bus, 0)
    cap = bus.play({0: smooth_move(x0, 3 * CPR, 0.4)}, pre_s=0.02, post_s=0.2).wait(20)
    assert cap.aborted and "drive fault slave 0" in cap.abort_reason
    over = np.flatnonzero(np.abs(cap.ferr[0]) > 6554)
    sw_fault = np.abs(cap.torque[0]).max() > 0 and np.all(cap.torque[0][-20:] == 0)
    assert len(over) >= 30  # it was over the window for the full 30 ms before the fault
    a = axis_of(bus, 0)
    assert a.fault and not a.enabled and (a.statusword & 0x4F) == 0x08
    assert int.from_bytes(bus.sdo_read(0, 0x603F, 0, 2), "little") == 0x8611
    assert sw_fault  # torque is zero at the end: the drive switched off
    # a short excursion (shorter than 0x6066) does not fault
    bus.fault_reset(0)
    bus.clear_stop()
    bus.sdo_write(0, 0x6066, 0, (400).to_bytes(2, "little"))
    bus.enable(0)
    cap = bus.play({0: smooth_move(cmd_of(bus, 0), CPR, 0.25)}, pre_s=0.02, post_s=0.5).wait(20)
    assert not cap.aborted and np.abs(cap.ferr[0]).max() > 6554
    assert not axis_of(bus, 0).fault


def test_heartbeat_timeout_stops_and_disables(make_bus):
    bus = make_bus(2, fast=False, heartbeat_timeout_ms=250)
    bus.enable(0)
    bus.enable(1)
    sleep_hb(bus, 0.4)  # fed: nothing happens
    snap = bus.snapshot()
    assert not snap.stop_latched and all(a.enabled for a in snap.axes)
    time.sleep(0.7)  # host goes quiet: 250 ms timeout + 200 ms hold before the disable
    snap = bus.snapshot()
    assert snap.stop_latched and "heartbeat" in snap.stop_reason
    assert all(not a.enabled for a in snap.axes)
    with pytest.raises(rt.StopLatched):
        bus.enable(0)
    bus.clear_stop()
    bus.enable(0)
    assert axis_of(bus, 0).enabled


def test_heartbeat_timeout_during_a_move_ramps_down_first(make_bus):
    bus = make_bus(1, fast=False)  # default 500 ms
    bus.enable(0)
    stiffen(bus, 0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 6 * CPR, 2.0)
    h = bus.play({0: traj}, pre_s=0.0, post_s=0.1)
    t0 = time.monotonic()
    while not h.done() and time.monotonic() - t0 < 3.0:  # done() does not feed the watchdog
        time.sleep(0.02)
    waited = time.monotonic() - t0
    cap = h.wait(5)
    assert cap.aborted and "heartbeat" in cap.abort_reason
    assert 0.45 < waited < 1.4  # 500 ms + ramp + hold + post
    # ramped down, then held for 200 ms while still enabled, and only then disabled
    step = np.diff(cap.cmd[0])
    k = int(np.argmax(np.abs(step)))
    rest = k + int(np.flatnonzero(step[k:] == 0)[0])
    _controlled_stop(cap.cmd[0], traj)  # the capture (post 100 ms) ends inside the hold
    assert len(cap.cmd[0]) - rest >= 100
    assert axis_of(bus, 0).enabled  # still holding
    time.sleep(0.4)
    snap = bus.snapshot()
    assert snap.stop_latched and not axis_of(bus, 0).enabled
    assert x0 < axis_of(bus, 0).pos_counts < traj[-1]


def test_no_heartbeat_needed_while_nothing_is_enabled(make_bus):
    bus = make_bus(1, fast=False, heartbeat_timeout_ms=100)
    time.sleep(0.3)
    assert not bus.snapshot().stop_latched


def test_working_counter_loss_latches_a_comms_stop(make_bus):
    bus = make_bus(2, fast=False)
    bus.enable(0)
    stiffen(bus, 0)
    bus.sim_drop_frames(1)  # a single lost frame is tolerated
    sleep_hb(bus, 0.05)
    snap = bus.snapshot()
    assert not snap.stop_latched and snap.wkc_ok
    assert bus.snapshot_extra()["wkc_errors"] == 1

    h = bus.play({0: smooth_move(cmd_of(bus, 0), 3 * CPR, 1.0)}, pre_s=0, post_s=0.1)
    sleep_hb(bus, 0.3)
    bus.sim_drop_frames(40)
    cap = h.wait(5)
    assert cap.aborted and "working counter" in cap.abort_reason
    snap = bus.snapshot()
    assert snap.stop_latched and "working counter" in snap.stop_reason
    step = np.diff(cap.cmd[0])
    assert np.all(step[-50:] == 0)
    sleep_hb(bus, 0.1)
    assert bus.snapshot().wkc_ok  # frames are back
    bus.clear_stop()
    assert not bus.snapshot().stop_latched


def test_clear_stop_refused_while_frames_are_missing(make_bus):
    bus = make_bus(1, fast=False)
    bus.sim_drop_frames(400)
    time.sleep(0.05)
    assert bus.snapshot().stop_latched and not bus.snapshot().wkc_ok
    with pytest.raises(rt.RtBusError, match="not operational"):
        bus.clear_stop()
    with pytest.raises(rt.RtBusError):
        bus.enable(0)
    time.sleep(0.5)
    bus.clear_stop()
    bus.enable(0)
