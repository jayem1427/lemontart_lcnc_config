"""Lockstep coordinator: shared plays, per-axis scoring, coupling, cancel."""

from __future__ import annotations

import numpy as np
import pytest

from ringdown.bus.fake import FakeCoupling, FakePlant
from ringdown.engine.io import POST_S, PRE_S
from ringdown.engine.simultaneous import Member, SimultaneousCoordinator


def members(r, names, **per_axis_options):
    out = []
    for name in names:
        engine = r.engine(name, options=per_axis_options.get(name))
        out.append(Member(engine, engine.io))
    return out


def test_axes_start_on_the_same_cycle_and_all_improve(rig):
    r = rig("XY")
    r.axes["Y"].stimulus = {"stroke": 4.0, "feed": 4000.0}  # shorter stimulus than X
    co = SimultaneousCoordinator(r.bus, members(r, "XY"))
    results = co.run()
    assert {a: res.status for a, res in results.items()} == {"X": "improved", "Y": "improved"}
    # While both engines are measuring, every play carries both drives: one
    # play() call = same start cycle.
    both = [p for p in r.bus.play_log if p["slaves"] == [0, 1]]
    solo = [p for p in r.bus.play_log if p["slaves"] != [0, 1]]
    assert len(both) >= 10
    lengths = {tuple(sorted(p["lengths"].values())) for p in both}
    assert all(a == b for a, b in lengths), "shorter stimulus is padded to the longer one"
    # rounds are shared: no engine got a private measurement while the other was active
    first_solo = r.bus.play_log.index(solo[0]) if solo else len(r.bus.play_log)
    assert all(p["slaves"] == [0, 1] for p in r.bus.play_log[:first_solo])
    assert co.round_log[0]["labels"] == {"X": "warmup_1", "Y": "warmup_1"}
    # the final all-axes check ran and was clean
    assert co.round_log[-1]["labels"] == {"X": "final_check", "Y": "final_check"}
    assert all("final all-axes check: stable" in " ".join(res.notes) for res in results.values())
    assert co.coupling == []


def test_each_axis_is_scored_on_its_own_window(rig):
    r = rig("XY")
    r.axes["Y"].stimulus = {"stroke": 2.0, "feed": 6000.0, "cycles": 1}
    ms = members(r, "XY")
    seen = {}
    for m in ms:
        m.engine._measurement_fn = lambda meas, d, _a=m.axis: seen.setdefault(_a, []).append(meas)
        m.engine.cfg.dry_run = True
    SimultaneousCoordinator(r.bus, ms, final_check=False).run()
    dt = 1e-3
    for m in ms:
        own = m.io.stimulus_counts(m.engine.cfg.stimulus, m.engine.signed_stroke).size
        assert seen[m.axis][0].n_samples == own + int(round((PRE_S + POST_S) / dt))
    assert seen["Y"][0].n_samples < seen["X"][0].n_samples


def test_solo_and_lockstep_give_the_same_tune_without_coupling(rig):
    solo = rig("X")
    alone = solo.engine("X").run()
    r = rig("XY")
    together = SimultaneousCoordinator(r.bus, members(r, "XY")).run()["X"]
    assert together.final_values == alone.final_values


def test_coupling_is_reported_for_an_axis_that_holds(rig):
    # X's speed gain above 90 Hz makes Y ring. Y finishes early and holds.
    r = rig("XY", couplings=[FakeCoupling(src=0, dst=1, threshold_hz=90.0, amp_units=0.004)])
    reported = []
    co = SimultaneousCoordinator(
        r.bus,
        members(r, "XY", Y={"max_steps_per_phase": 1}),
        on_coupling=reported.append,
    )
    results = co.run()
    holds = [c for c in co.coupling if c["kind"] == "hold"]
    assert holds, co.coupling
    event = holds[0]
    assert event["victim"] == "Y" and event["suspects"] == ["X"]
    assert event["after"] > event["before"]
    assert reported and reported[0] is co.coupling[0]
    assert any("cross-axis coupling" in n for n in results["Y"].notes)
    assert any("cross-axis coupling" in n for n in results["X"].notes)
    assert any(e["phase"] == "coupling" for e in co.tracks["Y"].member.engine.journal.events)
    # the final all-axes check also sees Y ringing with X's final gains
    assert any(c["kind"] == "final_check" and c["victim"] == "Y" for c in co.coupling)


def test_one_axis_tripping_does_not_condemn_the_other(rig):
    plants = {0: FakePlant(resonance_gain_threshold_hz=1e9, critical_speed_hz=30.0, instability_amp=3.0)}
    r = rig("XY", plants=plants)
    ms = members(r, "XY", X={"allow_notch": False})
    co = SimultaneousCoordinator(r.bus, ms)
    results = co.run()
    tripped = [row for row in co.round_log if row["aborted"]]
    assert tripped and all(row["culprits"] == ["X"] for row in tripped)
    y_engine = co.tracks["Y"].member.engine
    assert any(e["kind"] == "retry" for e in y_engine.journal.events)
    assert not any(
        e["kind"] == "measurement" and e["data"]["meta"]["aborted"] for e in y_engine.journal.events
    ), "Y never scored a move that X cut short"
    assert results["Y"].status == "improved"
    assert results["X"].status in ("improved", "margin_limited", "no_change")
    assert r.gain("X", "speed_gain_hz") < 30.0
    assert not r.bus.snapshot().stop_latched


def test_cancel_reverts_every_axis(rig):
    r = rig("XY")
    ms = members(r, "XY")
    before = {a: (r.gain(a, "speed_gain_hz"), r.gain(a, "pos_gain_rad_s")) for a in "XY"}
    co = SimultaneousCoordinator(r.bus, ms, on_round=lambda n, _l: n == 9 and co.cancel.set())
    results = co.run()
    assert {res.status for res in results.values()} == {"cancelled"}
    assert {a: (r.gain(a, "speed_gain_hz"), r.gain(a, "pos_gain_rad_s")) for a in "XY"} == before
    assert r.bus.raw(0, 0x6065, 0) == r.bus.raw(1, 0x6065, 0) == 6554
    assert co.rounds == 9  # nothing was played after the cancel


def test_one_failing_axis_does_not_stop_the_other(rig):
    r = rig("XY")
    ms = members(r, "XY")
    ms[1].io.origin_counts = None  # Y was never armed
    results = SimultaneousCoordinator(r.bus, ms).run()
    assert results["Y"].status == "failed" and "not armed" in results["Y"].reason
    assert results["X"].status == "improved"
    assert all(p["slaves"] == [0] for p in r.bus.play_log)


def test_duplicate_axes_are_refused(rig):
    r = rig("X")
    e1, e2 = r.engine("X"), r.engine("X")
    with pytest.raises(ValueError):
        SimultaneousCoordinator(r.bus, [Member(e1, e1.io), Member(e2, e2.io)])
    assert np.isfinite(1.0)
