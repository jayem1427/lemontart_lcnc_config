"""The one-click engine on the FakeBus: converges, guards, reverts."""

from __future__ import annotations

import json
import os

import pytest

from ringdown.bus.fake import FakePlant
from ringdown.contracts import AxisSetup
from ringdown.drives.generic_cia402 import PROFILE as GENERIC
from ringdown.engine import OneClickTuner, config_for_axis, estimate_campaign_seconds
from ringdown.engine.config import PROFILES

FE_COUNTS = 6554  # 0.5 mm: the fake drive's production 0x6065


def labels(engine):
    return [e["message"].split(":")[0] for e in engine.journal.events if e["kind"] == "measurement"]


def test_tune_converges_and_improves(rig, tmp_path):
    r = rig("X")
    progress, measured = [], []
    engine = r.engine(
        "X",
        journal_dir=str(tmp_path / "X"),
        progress=lambda phase, msg, step, of: progress.append((phase, step, of)),
        on_measurement=lambda m, detail: measured.append((m, detail)),
    )
    result = engine.run()
    assert result.status == "improved", result.reason
    assert result.improvement_pct > 50
    assert result.final_score < 0.5 * result.baseline_score
    # gains went up, integral got tighter, and the drive holds what the result says
    assert r.gain("X", "speed_gain_hz") > 60 and r.gain("X", "pos_gain_rad_s") > 60
    assert r.gain("X", "integral_ms") < 10
    assert result.final_values["speed_gain_hz"] == pytest.approx(r.gain("X", "speed_gain_hz"))
    # phases in the documented order
    seen = list(dict.fromkeys(p for p, _, _ in progress))
    assert seen == ["preflight", "baseline", "speed", "position", "integral", "verify", "done"]
    assert any(step == 3 and of == engine.cfg.max_steps_per_phase for _, step, of in progress)
    names = labels(engine)
    assert names[:4] == ["warmup_1", "baseline_1", "baseline_2", "baseline_3"]
    assert names[-1] == "verify"
    # resonance at 180 Hz was found and notched instead of giving up
    assert result.final_values["notch_freq_hz"] == pytest.approx(180, abs=3)
    # backups before and after, 6065 widened for the run and restored
    assert [label for _, label in r.backups] == ["pre_one_click", "one_click"]
    kinds = [e["kind"] for e in engine.journal.events]
    assert kinds.count("ferr-window") == 2 and "standstill" in kinds
    assert r.bus.raw(0, 0x6065, 0) == FE_COUNTS
    writes = [w for w in r.bus.sdo_write_log if w[1] == 0x6065]
    assert writes[0][3] == 13107 and writes[-1][3] == FE_COUNTS  # 1.0 mm, then back
    # measurement callback carries traces of equal length
    m, detail = measured[0]
    assert len(detail["samples"]) == len(detail["torque_pct"]) == len(detail["pos_cmd"]) == m.n_samples
    assert m.verdict() == "stable" and m.gains["speed_gain_hz"] == 20.0
    # journal on disk
    files = os.listdir(tmp_path / "X")
    assert "journal.md" in files and "journal.json" in files
    assert sum(f.endswith(".csv") for f in files) == result.measurements
    data = json.loads((tmp_path / "X" / "journal.json").read_text())
    assert data["events"][-1]["kind"] in ("ferr-window", "result")
    assert "FINAL STATUS: IMPROVED" in (tmp_path / "X" / "journal.md").read_text()


def test_axis_ends_where_it_started(rig):
    r = rig("X")
    start = r.bus.snapshot().axes[0].cmd_counts
    r.engine("X").run()
    assert r.bus.snapshot().axes[0].cmd_counts == pytest.approx(start, abs=1.0)


def test_dry_run_writes_nothing(rig):
    r = rig("X")
    result = r.engine("X", dry_run=True).run()
    assert result.status == "dry_run"
    assert result.measurements == 4  # warm-up + three baselines
    assert r.bus.sdo_write_log == []
    assert result.final_values == result.baseline_values


def test_cancel_restores_every_gain(rig):
    r = rig("X")
    before = {k: r.gain("X", k) for k in ("speed_gain_hz", "pos_gain_rad_s", "integral_ms", "notch3_freq_hz")}
    seen = []

    def on_measurement(m, _detail):
        seen.append(m.label)
        if m.label.startswith("pos_") and len([s for s in seen if s.startswith("pos_")]) == 2:
            engine.cancel()

    engine = r.engine("X", on_measurement=on_measurement)
    result = engine.run()
    assert result.status == "cancelled"
    assert any(s.startswith("speed_") for s in seen), "gains had been changed before the cancel"
    after = {k: r.gain("X", k) for k in before}
    assert after == before
    assert r.bus.raw(0, 0x6065, 0) == FE_COUNTS  # window restored in finally
    assert result.final_values == result.baseline_values
    assert not r.bus.snapshot().stop_latched


def test_margin_backoff_when_no_notch_helps(rig):
    plant = FakePlant(resonance_gain_threshold_hz=60.0, critical_speed_hz=75.0)
    r = rig("X", plants={0: plant})
    engine = r.engine("X", options={"allow_notch": False})
    result = engine.run()
    assert result.status in ("improved", "margin_limited")
    first_ring = engine._first_unstable["speed_gain_hz"]
    assert first_ring > 60
    final = r.gain("X", "speed_gain_hz")
    assert final <= engine.cfg.margin_ratio * first_ring + 0.1  # margin x first ring, not last stable
    assert final < 60
    assert any(e["kind"] == "backoff" for e in engine.journal.events)


def test_violent_instability_trips_the_watchdog_and_recovers(rig):
    plant = FakePlant(resonance_gain_threshold_hz=1e9, critical_speed_hz=30.0, instability_amp=3.0)
    r = rig("X", plants={0: plant})
    start = r.bus.snapshot().axes[0].cmd_counts
    engine = r.engine("X", options={"allow_notch": False})
    result = engine.run()
    aborted = [e for e in engine.journal.events
               if e["kind"] == "measurement" and e["data"]["meta"]["aborted"]]
    assert aborted and "FERR watchdog" in aborted[0]["data"]["meta"]["abort_reason"]
    assert aborted[0]["data"]["meta"]["position_drift"] is not None  # stopped mid-stroke
    assert result.status in ("improved", "margin_limited", "no_change")
    assert r.gain("X", "speed_gain_hz") < 30.0
    assert not r.bus.snapshot().stop_latched
    assert r.bus.snapshot().axes[0].cmd_counts == pytest.approx(start, abs=1.0)


def test_torque_guard_follows_the_drive_limit(rig):
    r = rig("X")
    r.bus.set_raw(0, 0x6072, 0, 100)  # 10 % rated: far below what the move needs
    engine = r.engine("X")
    result = engine.run()
    assert engine._torque_guard == pytest.approx(8.0)  # 0.8 x 0x6072
    assert result.status == "failed" and "rescue failed" in result.reason
    assert r.gain("X", "pos_gain_rad_s") == 30.0  # reverted


def test_sdo_failure_fails_the_run_and_reports_the_revert(rig):
    r = rig("X")
    engine = r.engine("X")
    r.bus.fail_sdo_writes_from = 8  # the bus dies a few writes in
    result = engine.run()
    assert result.status == "failed" and "SDO" in result.reason
    kinds = [e["kind"] for e in engine.journal.events]
    assert "CRITICAL" in kinds  # the revert could not be written either: say so loudly


def test_generic_drive_reports_no_gain_map(rig):
    r = rig("X")
    result = r.engine("X", drive_profile=GENERIC).run()
    assert result.status == "failed" and "no gain map for this drive" in result.reason
    assert r.bus.sdo_write_log == []
    # ...but a dry run (measure only) works on any CiA402 drive
    assert r.engine("X", drive_profile=GENERIC, dry_run=True).run().status == "dry_run"


def test_not_armed_is_refused(rig):
    r = rig("X")
    engine = r.engine("X")
    engine.io.origin_counts = None
    result = engine.run()
    assert result.status == "failed" and "not armed" in result.reason


def test_vertical_axis_only_moves_up_first(rig):
    r = rig("Z")
    r.axes["Z"].vertical = True
    r.axes["Z"].travel_pos = 1.0  # no room above, plenty below
    r.axes["Z"].stimulus = {"stroke": 5.0}
    result = r.engine("Z", dry_run=True).run()
    assert result.status == "failed" and "only moves up first" in result.reason
    r.axes["Z"].vertical = False
    engine = r.engine("Z", dry_run=True)
    assert engine.run().status == "dry_run"
    assert engine.signed_stroke == -5.0  # a horizontal axis may go the other way


def test_gain_writes_cycle_the_enable_unless_live(rig):
    r = rig("X", enforce_disable_for_gains=True)
    result = r.engine("X", options={"max_steps_per_phase": 2}).run()
    assert result.status == "improved"  # every write was done with the drive disabled
    assert r.bus.snapshot().axes[0].enabled

    r2 = rig("X", enforce_disable_for_gains=True)
    result = r2.engine("X", options={"live_writes": True}).run()
    assert result.status == "failed"  # this fake drive refuses live writes
    assert "not writable while the drive is enabled" in result.reason


def test_direction_and_scale_do_not_change_the_result(rig):
    r = rig("X")
    r.axes["X"].direction = -1
    engine = r.engine("X", dry_run=True)
    engine.run()
    assert engine.signed_stroke > 0  # + in axis units...
    played = r.bus.play_log[0]
    assert played["slaves"] == [0]
    assert r.bus.snapshot().axes[0].cmd_counts == pytest.approx(0, abs=1)


def test_profiles_and_options():
    axis = AxisSetup("X", 0)
    cons, _ = config_for_axis(axis, "conservative")
    aggr, _ = config_for_axis(axis, "aggressive")
    assert cons.margin_ratio < aggr.margin_ratio and cons.speed_gain_max_hz < aggr.speed_gain_max_hz
    assert set(PROFILES) == {"conservative", "balanced", "aggressive"}
    cfg, ignored = config_for_axis(axis, "balanced", options={"margin_ratio": 0.4, "nonsense": 1})
    assert cfg.margin_ratio == 0.4 and ignored == ["nonsense"]
    assert estimate_campaign_seconds(cfg) > 30
    with pytest.raises(ValueError):
        config_for_axis(axis, "reckless")
