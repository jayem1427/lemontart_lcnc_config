"""Paced (wall-clock) mode: cycle rate, jitter statistics, distributed-clock follower."""

from __future__ import annotations

import time

import numpy as np
from rt_helpers import cmd_of, sleep_hb, smooth_move


def test_cycle_counter_runs_at_the_cycle_rate(make_bus):
    bus = make_bus(2, fast=False)
    time.sleep(0.2)
    a = bus.snapshot()
    t0 = time.monotonic()
    time.sleep(1.0)
    b = bus.snapshot()
    dt = time.monotonic() - t0
    rate = (b.cycle_count - a.cycle_count) / dt
    assert 950 < rate < 1050
    assert b.cycle_us == 1000 and b.sim and b.in_op and b.wkc_ok


def test_jitter_statistics_are_reported(make_bus):
    bus = make_bus(2, fast=False)
    time.sleep(1.2)
    snap = bus.snapshot()
    extra = bus.snapshot_extra()
    assert 0 < snap.jitter_us_rms <= snap.jitter_us_max
    assert snap.jitter_us_max <= extra["jitter_us_max_ever"]
    # this is a shared, non-real-time test machine: only catch nonsense
    assert snap.jitter_us_rms < 5000
    assert extra["exec_us_max"] > 0
    assert extra["overruns"] >= 0
    assert extra["wkc_errors"] == 0


def test_dc_follower_locks_to_the_reference_clock(make_bus):
    """The simulated reference clock runs 40 ppm fast; the host loop follows it."""
    bus = make_bus(2, fast=False)
    time.sleep(1.0)
    assert bus.snapshot_extra()["dc_active"] is True
    # typical phase error over a second, not one sample: a single late wake-up
    # on a busy test machine says nothing about the follower
    errors = []
    for _ in range(50):
        errors.append(abs(bus.snapshot_extra()["dc_error_ns"]))
        time.sleep(0.02)
    assert np.median(errors) < 200_000  # well inside the cycle
    a = bus.snapshot().cycle_count
    t0 = time.monotonic()
    time.sleep(1.0)
    rate = (bus.snapshot().cycle_count - a) / (time.monotonic() - t0)
    assert 950 < rate < 1050


def test_dc_can_be_switched_off(make_bus):
    bus = make_bus(1, fast=False, url_extra="?dc=0")
    time.sleep(0.3)
    assert bus.snapshot_extra()["dc_active"] is False
    assert bus.snapshot().in_op


def test_paced_move_takes_real_time_and_capture_time_base_is_exact(make_bus):
    bus = make_bus(1, fast=False)
    bus.enable(0)
    x0 = cmd_of(bus, 0)
    traj = smooth_move(x0, 20000, 0.5)
    t0 = time.monotonic()
    cap = bus.play({0: traj}, pre_s=0.1, post_s=0.1).wait(10)
    took = time.monotonic() - t0
    assert 0.65 < took < 1.5
    assert len(cap.t) == 100 + len(traj) + 100
    assert np.allclose(np.diff(cap.t), 0.001)
    assert cap.last_cycle - cap.first_cycle == len(cap.t) - 1  # no cycle was dropped


def test_fast_mode_idles_at_the_cycle_rate(make_bus):
    """Fast mode only runs flat out while something is being played or captured."""
    bus = make_bus(1, fast=True)
    a = bus.snapshot().cycle_count
    sleep_hb(bus, 0.5)
    n = bus.snapshot().cycle_count - a
    assert n < 1500
