#!/usr/bin/env python3
"""End-to-end tests for the one-click auto-tuner against the simulated plant.

No LinuxCNC / Qt / hardware required — only numpy. Run directly:

    python3 probe_basic/python/test_a6_auto_tune.py

Each scenario exercises a different branch of the state machine, mirroring
the failure modes documented in docs/ONE_CLICK_TUNING.md.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.abspath(os.path.dirname(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from a6_auto_tune import (  # noqa: E402
    CORE_GAIN_KEYS,
    Measurement,
    OneClickConfig,
    OneClickTuner,
    StimulusSpec,
    estimate_campaign_seconds,
)
from a6_auto_tune_sim import SIM_BASELINE, SimPlant, SimTuneIO  # noqa: E402

# Short stimulus so each scenario runs in well under a second.
TEST_STIM = StimulusSpec("X", stroke=40.0, feed=3000.0, cycles=1,
                         dwell_s=0.05, settle_s=0.1)


def make_config(**overrides):
    defaults = dict(
        stimulus=TEST_STIM,
        max_steps_per_phase=10,
    )
    defaults.update(overrides)
    return OneClickConfig.for_axis("X", "balanced", **defaults)


def run_campaign(io, tmp, **cfg_overrides):
    cfg = make_config(**cfg_overrides)
    tuner = OneClickTuner(cfg, io=io, journal_root=tmp)
    result = tuner.run()
    return tuner, result


def _events(jdir):
    with open(os.path.join(jdir, "journal.json"), encoding="utf-8") as handle:
        return json.load(handle)["events"]


def _first_unstable(jdir, phase):
    for e in _events(jdir):
        if e["phase"] == phase and e["kind"] == "backoff":
            return (e.get("data") or {}).get("first_unstable")
    return None


def test_happy_path(tmp: str) -> None:
    """Ladder climbs, notch clears the resonance, verify passes, preset saved."""
    plant = SimPlant(instability_amp=1.2)  # force a FERR watchdog trip too
    io = SimTuneIO(plant=plant)
    _tuner, result = run_campaign(io, tmp)

    assert result.status == "improved", result.summary()
    assert result.final_score is not None and result.baseline_score is not None
    assert result.final_score < result.baseline_score * 0.5, result.summary()
    # Speed gain climbed past the resonance threshold (notch made that possible)
    speed = io.params["speed_gain_hz"]
    assert speed > SIM_BASELINE["speed_gain_hz"], speed
    # v2 margin rule: settle at margin_ratio x the first ringing speed gain
    first = _first_unstable(result.journal_dir, "speed")
    assert first is not None and first > plant.critical_speed_hz, first
    assert abs(speed - 0.55 * first) < 0.5, (speed, first)
    # Notch 3 landed on the plant resonance
    notch = io.params["notch3_freq_hz"]
    assert abs(notch - plant.resonance_hz) <= 0.15 * plant.resonance_hz, notch
    jdir = result.journal_dir
    assert jdir and os.path.isdir(jdir), jdir
    # Position followed; integral tightened or skipped when already ≥30% better
    assert io.params["pos_gain_rad_s"] > SIM_BASELINE["pos_gain_rad_s"]
    with open(os.path.join(jdir, "journal.json"), encoding="utf-8") as handle:
        integral_events = {
            (e["phase"], e["kind"])
            for e in json.load(handle)["events"]
            if e["phase"] == "integral"
        }
    if io.params["integral_ms"] < SIM_BASELINE["integral_ms"]:
        assert ("integral", "accept") in integral_events or (
            "integral",
            "done",
        ) in integral_events
    else:
        assert ("integral", "skip") in integral_events, integral_events
    # Backup + final presets saved
    names = [name for _axis, name, _params in io.presets_saved]
    assert any(n.startswith("pre_one_click_") for n in names), names
    assert any(n.startswith("one_click_") for n in names), names
    assert result.preset_name and result.preset_name.startswith("one_click_")

    # Journal artifacts exist and parse
    with open(os.path.join(jdir, "journal.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    kinds = {(e["phase"], e["kind"]) for e in data["events"]}
    assert ("speed", "notch") in kinds, sorted(kinds)
    assert ("finalize", "result") in kinds
    md = open(os.path.join(jdir, "journal.md"), encoding="utf-8").read()
    assert "FINAL STATUS: IMPROVED" in md
    csvs = glob.glob(os.path.join(jdir, "*.csv"))
    assert len(csvs) >= 5, csvs
    print(f"  happy path: {result.reason}; speed={speed:.1f}Hz "
          f"pos={io.params['pos_gain_rad_s']:.1f} "
          f"integral={io.params['integral_ms']:.2f}ms notch3={notch:.0f}Hz "
          f"({result.measurements} measurements)")


def test_low_critical_backoff(tmp: str) -> None:
    """Hard instability just above baseline: notch cannot help, engine backs
    off to the last stable gain and reverts the useless notch."""
    plant = SimPlant(critical_speed_hz=30.0, resonance_gain_threshold_hz=60.0)
    io = SimTuneIO(plant=plant)
    _tuner, result = run_campaign(io, tmp)

    # v2: baseline (20 Hz) is within 1.6x of instability (~31 Hz), so the
    # margin rule lowers the gain below baseline and says so.
    assert result.status in ("margin-limited", "improved"), result.summary()
    speed = io.params["speed_gain_hz"]
    first = _first_unstable(result.journal_dir, "speed")
    assert first is not None and first > plant.critical_speed_hz, first
    assert abs(speed - 0.55 * first) < 0.5, (speed, first)
    assert result.preset_name, result.summary()
    # The notch attempt against hard instability was reverted
    assert io.params["notch3_freq_hz"] == SIM_BASELINE["notch3_freq_hz"]
    print(f"  low critical: {result.status}, margin {speed:.1f}Hz "
          f"(first ring {first:.1f}Hz), notch reverted")


def test_rescue_unstable_baseline(tmp: str) -> None:
    """Baseline already rings: engine softens speed gain before laddering."""
    plant = SimPlant(resonance_gain_threshold_hz=90.0, critical_speed_hz=300.0)
    io = SimTuneIO(plant=plant, baseline={"speed_gain_hz": 120.0})
    _tuner, result = run_campaign(io, tmp, allow_notch=False)

    assert result.status == "improved", result.summary()
    speed = io.params["speed_gain_hz"]
    assert speed <= plant.resonance_gain_threshold_hz + 0.01, speed
    with open(os.path.join(result.journal_dir, "journal.json"),
              encoding="utf-8") as handle:
        data = json.load(handle)
    phases = {e["phase"] for e in data["events"]}
    assert "rescue" in phases, sorted(phases)
    print(f"  rescue: softened 120 -> {speed:.1f}Hz, then finished ladder")


def test_write_failure_reverts(tmp: str) -> None:
    """A single SDO write failure aborts the campaign and restores baseline."""
    io = SimTuneIO(fail_write_calls={2})  # backup preset is not a write; this
    # kills an early ladder write while later (revert) writes succeed.
    _tuner, result = run_campaign(io, tmp)

    assert result.status == "failed", result.summary()
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    with open(os.path.join(result.journal_dir, "journal.json"),
              encoding="utf-8") as handle:
        data = json.load(handle)
    kinds = {e["kind"] for e in data["events"]}
    assert "exception" in kinds
    assert "revert-ok" in kinds
    print(f"  write failure: {result.reason}; baseline restored")


def test_revert_failure_is_critical(tmp: str) -> None:
    """When even the revert write fails, the journal must scream CRITICAL."""
    io = SimTuneIO(fail_writes_from=2)  # every write after the first fails
    _tuner, result = run_campaign(io, tmp)

    assert result.status == "failed", result.summary()
    with open(os.path.join(result.journal_dir, "journal.json"),
              encoding="utf-8") as handle:
        data = json.load(handle)
    kinds = {e["kind"] for e in data["events"]}
    assert "CRITICAL" in kinds, sorted(kinds)
    critical = [e for e in data["events"] if e["kind"] == "CRITICAL"]
    assert "speed_gain_hz" in critical[0]["message"]
    print("  revert failure: CRITICAL journaled with hand-restore values")


def test_cancel_reverts(tmp: str) -> None:
    """Operator cancel mid-ladder restores the baseline."""
    io = SimTuneIO()
    cfg = make_config()
    tuner = OneClickTuner(cfg, io=io, journal_root=tmp)

    seen = []

    def progress(phase: str, message: str) -> None:
        seen.append((phase, message))
        if phase == "speed":
            tuner.cancel()

    tuner._progress_fn = progress
    result = tuner.run()

    assert result.status == "cancelled", result.summary()
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    assert any(phase == "speed" for phase, _m in seen)
    print("  cancel: baseline restored after operator cancel")


def test_dry_run_writes_nothing(tmp: str) -> None:
    io = SimTuneIO()
    _tuner, result = run_campaign(io, tmp, dry_run=True)

    assert result.status == "dry-run", result.summary()
    assert io.write_calls == 0, io.write_calls
    assert result.baseline_score is not None
    print(f"  dry run: measured baseline (score {result.baseline_score:.5f}), "
          "0 SDO writes")


def test_preflight_failure(tmp: str) -> None:
    """A not-ready machine fails before anything is written or moved."""

    class NotReadyIO(SimTuneIO):
        def machine_ready(self):
            return False, "machine is not ON (turn it on first)"

    io = NotReadyIO()
    _tuner, result = run_campaign(io, tmp)
    assert result.status == "failed", result.summary()
    assert "preflight" in result.reason, result.reason
    assert io.write_calls == 0
    assert io.measure_calls == 0
    print(f"  preflight: blocked cleanly ({result.reason})")


def test_short_stroke_gate_not_fooled(tmp: str) -> None:
    """Regression: short fast strokes (Y default: 0.09s legs) push stimulus
    harmonics into the 30-60 Hz band with huge FFT prominence. The gate must
    treat those as forced motion, not resonance, or the ladder never starts.
    Found via this simulator — see docs/ONE_CLICK_TUNING.md lessons learned."""
    from a6_auto_tune import DEFAULT_STIMULI

    for axis in ("Y", "Z"):
        io = SimTuneIO()
        cfg = OneClickConfig.for_axis(axis, "balanced",
                                      stimulus=DEFAULT_STIMULI[axis])
        tuner = OneClickTuner(cfg, io=io, journal_root=tmp)
        gate_hz = tuner._gate_min_hz()
        assert gate_hz > 40.0, (axis, gate_hz)  # above the harmonic band
        result = tuner.run()
        assert result.status == "improved", (axis, result.summary())
    print("  short-stroke gate: Y/Z default stimuli tune clean "
          f"(gate floor {gate_hz:.0f} Hz)")


def test_verify_fail_keeps_best(tmp: str) -> None:
    """Regression: ladder finds a strong stable step, verify/backoff fail —
    engine must keep the best gains, not restore baseline (20260712 X run)."""
    plant = SimPlant(instability_amp=1.2)
    io = SimTuneIO(plant=plant)
    cfg = make_config()
    tuner = OneClickTuner(cfg, io=io, journal_root=tmp)
    real_measure = tuner._measure

    def measure(label: str) -> Measurement:
        m = real_measure(label)
        if not label.startswith("verify"):
            return m
        return Measurement(
            label=m.label,
            n_samples=m.n_samples,
            peak=m.peak,
            rms=m.rms,
            score=m.score * 2.0,
            unstable=True,
            unstable_why="HF energy 45%",
            aborted=m.aborted,
            abort_reason=m.abort_reason,
            dominant_hz=m.dominant_hz,
            dominant_mag=m.dominant_mag,
            report=m.report,
        )

    tuner._measure = measure  # type: ignore[method-assign]
    result = tuner.run()

    assert result.status == "improved", result.summary()
    assert result.preset_name and result.preset_name.startswith("one_click_")
    assert io.params["speed_gain_hz"] > SIM_BASELINE["speed_gain_hz"]
    assert io.params["pos_gain_rad_s"] > SIM_BASELINE["pos_gain_rad_s"]
    first = _first_unstable(result.journal_dir, "speed")
    assert first is not None, "ladder should have found the ring"
    assert io.params["speed_gain_hz"] <= 0.55 * first + 0.5, (
        io.params["speed_gain_hz"], first)
    with open(os.path.join(result.journal_dir, "journal.json"),
              encoding="utf-8") as handle:
        data = json.load(handle)
    kinds = {(e["phase"], e["kind"]) for e in data["events"]}
    assert ("verify", "keep-best") in kinds, sorted(kinds)
    print(
        f"  verify keep-best: {result.reason}; "
        f"speed={io.params['speed_gain_hz']:.1f}Hz"
    )


# ---------------------------------------------------------------- v2 tests


def test_machine_fault_stops(tmp: str) -> None:
    """2026-07-16 Z run: after a fault every move returned RCS_ERROR but the
    engine kept writing gains. v2 must stop at the first fault and revert."""
    io = SimTuneIO(fault_on_measure=5)
    _tuner, result = run_campaign(io, tmp)
    assert result.status == "failed", result.summary()
    assert "machine fault" in result.reason, result.reason
    assert io.measure_calls == 5, io.measure_calls  # nothing measured after it
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    kinds = {e["kind"] for e in _events(result.journal_dir)}
    assert "fault" in kinds and "revert-ok" in kinds, sorted(kinds)
    print(f"  machine fault: stopped after measure #{io.measure_calls}, reverted")


def test_baseline_repeats_set_threshold(tmp: str) -> None:
    io = SimTuneIO()
    _tuner, result = run_campaign(io, tmp, dry_run=True)
    assert io.measure_calls == 4, io.measure_calls  # 1 warm-up + 3 repeats
    noise = [e for e in _events(result.journal_dir)
             if e["phase"] == "baseline" and e["kind"] == "noise"]
    assert noise, "noise event missing"
    data = noise[0]["data"]
    assert data["improve_pct"] >= 3.0, data
    print(f"  repeats: spread {data['spread_pct']:.1f}% -> threshold "
          f"{data['improve_pct']:.1f}%")


class _FirstMoveSpikeIO(SimTuneIO):
    """Z 2026-11-27: the campaign's first move carried a 10x transient."""

    def run_stimulus(self, *a, **kw):
        samples, meta = super().run_stimulus(*a, **kw)
        if self.measure_calls == 1:
            samples = [10.0 * v for v in samples]
        return samples, meta


def test_warmup_absorbs_first_move_spike(tmp: str) -> None:
    def improve(warmup):
        io = _FirstMoveSpikeIO()
        _t, result = run_campaign(io, os.path.join(tmp, str(warmup)),
                                  dry_run=True, baseline_warmup=warmup)
        ev = [e for e in _events(result.journal_dir)
              if e["phase"] == "baseline" and e["kind"] == "noise"]
        return ev[0]["data"]["improve_pct"]
    without, with_ = improve(0), improve(1)
    assert without >= 15.0, without
    assert with_ < 10.0, with_
    print(f"  warm-up: improvement bar {without:.1f}% -> {with_:.1f}% with warm-up")


class _HoldingTorqueIO(SimTuneIO):
    """Vertical axis: steady +12 % gravity torque at rest, tiny ripple."""

    def capture_rest(self, axis, seconds):
        data = super().capture_rest(axis, seconds)
        data["torque_pct"] = [12.0 + v for v in data["torque_pct"]]
        return data


def test_rest_gate_ignores_holding_torque(tmp: str) -> None:
    io = _HoldingTorqueIO()
    _tuner, result = run_campaign(io, tmp)
    msgs = " ".join(e["message"] for e in _events(result.journal_dir))
    assert "standstill torque" not in msgs, msgs[:300]
    assert result.status == "improved", result.summary()
    print(f"  holding torque: 12 % DC at rest not flagged -> {result.status}")


def test_torque_guard(tmp: str) -> None:
    """A clipped torque hides instability: over the guard counts as unstable."""
    plant = SimPlant(torque_motion_pct=150.0)
    io = SimTuneIO(plant=plant)
    _tuner, result = run_campaign(io, tmp, torque_guard_pct=100.0)
    assert result.status == "failed", result.summary()
    msgs = " ".join(e["message"] for e in _events(result.journal_dir))
    assert "torque" in msgs and "guard" in msgs, msgs[:300]
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    print("  torque guard: over-guard torque blocked the run, baseline kept")


def test_rest_noise_gate(tmp: str) -> None:
    """Standstill hiss above the limit fails verify (needs realtime capture)."""
    plant = SimPlant(rest_torque_per_hz=0.1)  # ~8.7% rms at 82 Hz
    io = SimTuneIO(plant=plant)
    _tuner, result = run_campaign(io, tmp)
    verify = [e for e in _events(result.journal_dir)
              if e["kind"] == "measurement" and e["message"].startswith("verify")]
    assert verify, "no verify measurement"
    assert "standstill torque" in verify[0]["message"], verify[0]["message"]
    assert io.rest_calls >= 2, io.rest_calls
    # No gain within the margin is quiet enough at rest -> baseline restored
    assert result.status == "reverted", result.summary()
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    print(f"  rest gate: verify flagged standstill hiss -> {result.status}")


def test_true_fs_used(tmp: str) -> None:
    """FFT uses the capture's real rate: a 180 Hz resonance sampled at 500 Hz
    is still notched at ~180 Hz (the legacy bug put it at the wrong place)."""
    plant = SimPlant(instability_amp=1.2)
    io = SimTuneIO(plant=plant, sample_hz=500.0)
    _tuner, result = run_campaign(io, tmp)
    fs = {(e.get("data") or {}).get("fft", {}).get("fs_hz")
          for e in _events(result.journal_dir) if e["kind"] == "measurement"}
    assert fs == {500.0}, fs
    notch = io.params["notch3_freq_hz"]
    assert abs(notch - plant.resonance_hz) <= 0.15 * plant.resonance_hz, notch
    print(f"  true fs: 500 Hz capture, notch at {notch:.0f} Hz")


def test_ferr_window_via_io(tmp: str) -> None:
    io = SimTuneIO()
    _tuner, result = run_campaign(io, tmp)
    assert io.ferr_window_calls == ["relax", "restore"], io.ferr_window_calls
    print("  6065 window: relaxed and restored through the IO layer")


# -- FIX 2026-12-31: motion / drive-write guards ------------------------------


class _At(SimTuneIO):
    """Sim axis parked at ``pos`` with the real Z soft limits."""

    def __init__(self, pos=0.0, homed=True, **kw):
        super().__init__(**kw)
        self.position, self.homed = pos, homed

    def axis_state(self, axis):
        return {"homed": self.homed, "position": self.position,
                "min_limit": -203.2, "max_limit": 400.0,
                "feed_override": 1.0, "opmode": 8}


def test_z_never_above_home(tmp: str) -> None:
    def preflight(**kw):
        tuner = OneClickTuner(OneClickConfig.for_axis("Z"), io=_At(**kw),
                              journal_root=tmp)
        tuner._preflight()
        return tuner._signed_stroke

    assert preflight(pos=0.0) < 0, "Z at home must stroke DOWN"
    for kw in (dict(homed=False), dict(pos=5.0), dict(pos=-200.0)):
        try:
            got = preflight(**kw)
        except RuntimeError:
            continue
        if kw.get("pos") == -200.0 and got > 0:
            continue  # room above but still below G53 Z0
        raise AssertionError(f"Z {kw} not refused (stroke {got})")
    print("  Z: strokes down from home; unhomed / above home refused")


class _FakeLC:
    STATE_ON, RCS_ERROR, MODE_MDI, MODE_MANUAL, INTERP_IDLE = 4, 3, 3, 1, 1
    STATE_ESTOP = 1


class _FakeMachine:
    """cmd + stat: each G91 move advances per wait_complete call."""

    def __init__(self, override=1.0, stop_after=None):
        self.override, self.stop_after = override, stop_after
        self.task_state, self.task_mode, self.interp_state = 4, 3, 1
        self.inpos, self.rotation_xy, self.program_units = True, 0.0, 2
        self.position = [0.0] * 9
        self.actual_position = [0.0] * 9
        self.joint = [{"homed": True}] * 9
        self.spindle, self.spindles = [{"enabled": 0}], 1
        self.moves, self.aborts, self._goal = [], 0, None

    def poll(self):
        pass

    def mdi(self, code):
        import re
        m = re.search(r"G1 ([XYZA])(-?[0-9.]+)", code)
        if m:
            self.moves.append(float(m.group(2)))
            self._goal = self.position["XYZA".index(m.group(1))] + float(m.group(2))
            self._steps = 0
            self.interp_state, self.inpos = 2, False

    def wait_complete(self, timeout=5.0):
        import time as _t
        if self._goal is not None and self.override > 0:
            self._steps += 1
            step = 2.0 * self.override
            delta = self._goal - self.position[0]
            self.position[0] += max(-step, min(step, delta))
            self.actual_position[0] = self.position[0]
            stopped = self.stop_after is not None and self._steps >= self.stop_after
            if stopped or abs(self._goal - self.position[0]) < 1e-9:
                self._goal, self.interp_state, self.inpos = None, 1, True
        _t.sleep(0.001)
        return 1  # RCS_DONE even mid-move: another client's command does this

    def mode(self, m):
        pass

    def abort(self):
        self.aborts += 1
        self._goal, self.interp_state, self.inpos = None, 1, True


def _hw_leg(machine, stroke=10.0, spec=None):
    import threading
    import a6_auto_tune as t
    io = t.HardwareTuneIO.__new__(t.HardwareTuneIO)
    io._cfg = OneClickConfig.for_axis("X", allow_python_sampler=True)
    io._cmd = io._stat = machine
    io.capture_available = lambda: False
    io.machine_ready = lambda: (True, "ok")
    spec = spec or StimulusSpec("X", stroke=stroke, feed=60000.0, cycles=2,
                                dwell_s=0.0, settle_s=0.0)
    old = t.linuxcnc
    t.linuxcnc = _FakeLC
    try:
        return io.run_stimulus(spec, stroke, 1.0, 1000.0, threading.Event())[1]
    finally:
        t.linuxcnc = old


def test_stopped_leg_ends_motion(tmp: str) -> None:
    ok = _FakeMachine(override=0.05)  # slow but moving: not a stop
    meta = _hw_leg(ok)
    assert not meta["aborted"] and len(ok.moves) == 4, (meta, ok.moves)
    stop = _FakeMachine(stop_after=2)
    meta = _hw_leg(stop)
    assert meta["operator_stop"] and stop.moves == [10.0], (meta, stop.moves)
    frozen = _FakeMachine(override=0.0)
    meta = _hw_leg(frozen, spec=StimulusSpec(
        "X", stroke=10.0, feed=600000.0, cycles=1, dwell_s=0.0, settle_s=0.0))
    assert meta["operator_stop"] and "timeout" in meta["abort_reason"], meta
    assert frozen.aborts == 1 and frozen.moves == [10.0], frozen.moves

    class Stops(SimTuneIO):
        def run_stimulus(self, *a, **kw):
            samples, meta = super().run_stimulus(*a, **kw)
            if self.measure_calls == 6:
                meta.update(aborted=True, operator_stop=True, abort_reason="stop")
            return samples, meta

    io = Stops()
    _t, result = run_campaign(io, tmp, verify_offsets=(-50.0,))
    assert result.status == "cancelled" and "STOPPED" in result.reason, result.reason
    assert io.measure_calls == 6 and io.moves == [], (io.measure_calls, io.moves)
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    print("  stop: no further legs; zero override times out; slow leg is fine")


def test_window_restore_failure_is_loud(tmp: str) -> None:
    class NoRestore(SimTuneIO):
        def restore_ferr_window(self, axis):
            raise RuntimeError("bus down")

    class LateFail(SimTuneIO):
        def relax_ferr_window(self, axis):
            raise RuntimeError("machine ON timed out after the 6065 write")

    _t, result = run_campaign(NoRestore(), tmp)
    assert result.status == "failed" and "6065" in result.reason, result.reason
    io = LateFail()
    run_campaign(io, os.path.join(tmp, "late"))
    assert io.ferr_window_calls == ["restore"], io.ferr_window_calls

    import a6_servo_tune as st
    saved = (st.ethercat_download_u32, st.ethercat_upload_u32, st.machine_is_on)
    sent = []
    try:
        st.machine_is_on = lambda: False

        def boom(*a):
            raise RuntimeError("SDO abort")

        st.ethercat_download_u32 = boom
        try:
            st.restore_following_error_run("X", attempts=2)
        except RuntimeError:
            pass
        else:
            raise AssertionError("failed 6065 restore did not raise")
        st.ethercat_download_u32 = lambda sl, i, su, v: sent.append(v)
        st.ethercat_upload_u32 = lambda *a: sent[-1]
        st.restore_following_error_run("A", 10.0)
        assert sent[-1] == st.unit_to_counts("A", 10.0), sent
        st.restore_following_error_run("X", 1.0)
        assert sent[-1] == st.unit_to_counts("X", 0.5), sent
    finally:
        st.ethercat_download_u32, st.ethercat_upload_u32, st.machine_is_on = saved
    print("  6065: failed restore reported; A keeps its wide window")


def test_apply_and_preset_guards(tmp: str) -> None:
    import a6_servo_tune as st

    machine = _FakeMachine()
    machine.interp_state = 2  # a program is running
    lc = _FakeLC()
    lc.stat = lambda: machine
    saved = (st.linuxcnc, st.machine_is_on, st.set_machine_enabled, st.preset_dir)
    toggled = []
    try:
        st.linuxcnc, st.machine_is_on = lc, lambda: True
        st.set_machine_enabled = toggled.append
        try:
            st.apply_axis_params("X", st._following_error_params(0.5),
                                 keys=["following_error"])
        except RuntimeError:
            pass
        assert toggled == [], f"cycled a running machine: {toggled}"

        st.preset_dir = lambda axis: tmp
        os.makedirs(tmp, exist_ok=True)
        with open(os.path.join(tmp, "old.json"), "w") as handle:
            json.dump({"name": "old", "axis": "X", "params": {
                "speed_gain_hz": 30.0, "following_error": 1.0}}, handle)
        assert list(st.load_preset("X", "old").params.values) == ["speed_gain_hz"]
    finally:
        st.linuxcnc, st.machine_is_on, st.set_machine_enabled, st.preset_dir = saved
    print("  apply refused while running; preset leaves 6065 alone")


class _NmlMachine(_FakeMachine):
    """Adds the NML serial: every command from any client takes the next one."""

    def __init__(self):
        super().__init__()
        self.serial = self.echo_serial_number = 100

    def _own(self):
        self.echo_serial_number += 1
        self.serial = self.echo_serial_number

    def mdi(self, code):
        self._own()
        super().mdi(code)

    def mode(self, m):
        self._own()

    def abort(self):
        self._own()
        super().abort()

    def someone_else(self):
        self.echo_serial_number += 1


def _watched_run(dwell=None, watch_dog=None):
    import threading
    import a6_auto_tune as t
    import a6_servo_tune as st
    machine = _NmlMachine()
    io = t.HardwareTuneIO.__new__(t.HardwareTuneIO)
    io._cfg = OneClickConfig.for_axis("X", allow_python_sampler=True)
    io._stat = machine
    io._cmd = st.GuardedCommand(machine, machine, io._watch())
    io.capture_available = lambda: False
    io.machine_ready = lambda: (True, "ok")
    pauses = []

    def sleep(seconds, watch):
        pauses.append(seconds)
        if dwell:
            dwell(machine, len(pauses))

    io._sleep_watching = sleep
    spec = StimulusSpec("X", stroke=10.0, feed=60000.0, cycles=2,
                        dwell_s=0.1, settle_s=0.2)
    old = t.linuxcnc
    t.linuxcnc = _FakeLC
    try:
        io._watch().arm(machine)
        meta = io.run_stimulus(spec, 10.0, 1.0, 1000.0, threading.Event())[1]
        again = io.run_stimulus(spec, 10.0, 1.0, 1000.0, threading.Event())[1]
    finally:
        t.linuxcnc = old
    return machine, io, meta, again


def test_command_between_moves_stops(tmp: str) -> None:
    import a6_servo_tune as st
    saved, st.own_serial = st.own_serial, None
    try:
        machine, io, meta, again = _watched_run()
        assert not meta["operator_stop"] and not again["operator_stop"], (meta, again)
        assert len(machine.moves) == 8, machine.moves

        def press(n_at, what):
            return lambda m, n: what(m) if n == n_at else None

        for n_at, legs in ((2, 2), (5, 4)):  # a dwell; the settle after the last leg
            machine, io, meta, again = _watched_run(
                press(n_at, lambda m: m.someone_else()))
            assert meta["operator_stop"] and again["operator_stop"], (meta, again)
            assert len(machine.moves) == legs, (n_at, machine.moves)

        def jog(m):
            m.position[0] += 1.0

        machine, io, meta, _again = _watched_run(press(2, jog))
        assert meta["operator_stop"] and "not where" in meta["abort_reason"], meta
        assert len(machine.moves) == 2, machine.moves

        # Our own ON after a gain write is not somebody else.
        machine = _NmlMachine()
        guard = st.OperatorGuard()
        guard.arm(machine)
        machine.echo_serial_number += 2  # OFF, ON from set_machine_enabled
        st.own_serial = machine.echo_serial_number
        assert not guard.acted(machine)
        machine.someone_else()
        assert guard.acted(machine)
    finally:
        st.own_serial = saved
    print("  a command or a jog between moves ends the run; our own do not")


def test_command_before_a_write_stops(tmp: str) -> None:
    class Pressed(SimTuneIO):
        restoring = False
        writes_after = 0

        def operator_acted(self):
            return "operator stop: pressed" if self.measure_calls >= 6 else ""

        def write_params(self, axis, params, keys):
            if self.measure_calls >= 6:
                assert self.restoring, "gain write after the operator stop"
            return super().write_params(axis, params, keys)

    io = Pressed()
    _t, result = run_campaign(io, tmp)
    assert result.status == "cancelled" and "STOPPED" in result.reason, result.reason
    assert io.measure_calls == 6, io.measure_calls
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    print("  a press between a measurement and the next write: no write, reverted")


def test_revert_covers_a_failed_write(tmp: str) -> None:
    """The SDOs landed, then the re-enable failed / one key of two failed."""

    class Drive:
        def __init__(self):
            self.drive = {"speed_gain_hz": 25.0, "pos_gain_rad_s": 50.0}

        def write_params(self, axis, params, keys):
            self.drive.update(params.values)
            if params.values.get("speed_gain_hz") == 99:
                raise RuntimeError("timed out waiting for machine ON")
            if params.values.get("speed_gain_hz") == 77:
                return {"written": ["speed_gain_hz"],
                        "failed": [("pos_gain_rad_s", "x")]}
            return {"written": keys, "failed": []}

    for gain in (99, 77):
        io = Drive()
        tuner = OneClickTuner(make_config(), io=io, journal_root=tmp)
        tuner._baseline, tuner._current = dict(io.drive), dict(io.drive)
        tuner._writable = list
        try:
            tuner._write_values("speed", {"speed_gain_hz": gain,
                                          "pos_gain_rad_s": 200})
        except RuntimeError:
            pass
        tuner._revert_to_baseline("error")
        assert io.drive == {"speed_gain_hz": 25.0, "pos_gain_rad_s": 50.0}, io.drive
    print("  revert restores keys from a write that failed part way")


def test_restore_waits_for_idle(tmp: str) -> None:
    import a6_servo_tune as st

    class Machine(_FakeMachine):
        def __init__(self, spindle_polls=0, jogging=False):
            super().__init__()
            self.spindle_polls, self.jogging = spindle_polls, jogging

        def poll(self):
            self.spindle = [{"enabled": int(self.spindle_polls > 0)}]
            self.spindle_polls -= 1
            if self.jogging:
                self.position = [self.position[0] + 0.1] + [0.0] * 8

    lc = _FakeLC()
    lc.command = lambda: None
    saved = (st.linuxcnc, st.machine_is_on, st.set_machine_enabled,
             st.wait_for_axis_disabled, st.write_axis_sdos, st.RESTORE_WAIT_S)
    writes, cycles = [], []
    try:
        st.linuxcnc, st.machine_is_on = lc, lambda: True
        st.set_machine_enabled = cycles.append
        st.wait_for_axis_disabled = lambda *a, **k: True
        st.write_axis_sdos = lambda axis, p, keys=None: (
            writes.append(p.values) or {"written": keys, "failed": [], "skipped": []})

        machine = Machine(spindle_polls=40)  # M5 after about 2 s
        lc.stat = lambda: machine
        st.restore_following_error_run("X")
        assert writes and cycles == [False, True], (writes, cycles)

        st.RESTORE_WAIT_S = 1.2
        for machine, word in ((Machine(spindle_polls=10 ** 6), "M5"),
                              (Machine(jogging=True), "jog")):
            del writes[:], cycles[:]
            lc.stat = lambda: machine
            for cycle in (True, False):  # also with live writes
                try:
                    st.apply_axis_params(
                        "X", st._following_error_params(0.5), cycle_enable=cycle,
                        keys=["following_error"], wait_idle_s=1.2)
                except st.MachineBusy as exc:
                    assert word in str(exc), exc
                else:
                    raise AssertionError("wrote on a busy machine")
            assert not writes and not cycles, (writes, cycles)
    finally:
        (st.linuxcnc, st.machine_is_on, st.set_machine_enabled,
         st.wait_for_axis_disabled, st.write_axis_sdos, st.RESTORE_WAIT_S) = saved
    print("  restores wait for idle, then say which command; no write while busy")


def test_estimate_and_config() -> None:
    cfg = OneClickConfig.for_axis("Z", "conservative")
    est = estimate_campaign_seconds(cfg)
    assert 30.0 < est < 3600.0, est
    for profile in ("conservative", "balanced", "aggressive"):
        OneClickConfig.for_axis("A", profile)
    try:
        OneClickConfig.for_axis("Q")
    except ValueError:
        pass
    else:
        raise AssertionError("axis Q should be rejected")
    print(f"  config: Z/conservative estimate ~{est / 60.0:.1f} min")


def test_feedforward_phase(tmp: str) -> None:
    """Torque FF climbs toward the plant's ideal when the source is on."""
    plant = SimPlant(torque_ff_ideal_pct=150.0)
    io = SimTuneIO(plant=plant, baseline={"torque_ff_source": 1.0,
                                          "torque_ff_pct": 100.0})
    _tuner, result = run_campaign(io, tmp)
    assert result.status in ("improved", "margin-limited"), result.summary()
    ff = io.params["torque_ff_pct"]
    assert 130.0 <= ff <= 175.0, ff
    accepts = [e for e in _events(result.journal_dir)
               if e["phase"] == "feedforward" and e["kind"] == "accept"]
    assert accepts, "no FF accept events"
    print(f"  feedforward: torque FF 100 -> {ff:g}% (ideal 150)")


def test_feedforward_skipped_when_source_off(tmp: str) -> None:
    io = SimTuneIO(plant=SimPlant(torque_ff_ideal_pct=150.0))
    _tuner, result = run_campaign(io, tmp)
    assert io.params["torque_ff_pct"] == SIM_BASELINE["torque_ff_pct"]
    skips = [e for e in _events(result.journal_dir)
             if e["phase"] == "feedforward" and e["kind"] == "skip"]
    assert skips, "FF phase should log a skip"
    print("  feedforward: source off -> untouched")


def test_drive_torque_limit_guard(tmp: str) -> None:
    """Guard = min(config, 0.8 x 0x6072)."""
    plant = SimPlant(torque_motion_pct=150.0)
    io = SimTuneIO(plant=plant)
    io.max_torque = 150.0  # -> guard 120 %, below the 150 % motion torque
    _tuner, result = run_campaign(io, tmp)
    assert result.status == "failed", result.summary()
    msgs = " ".join(e["message"] for e in _events(result.journal_dir))
    assert "0x6072 = 150% -> guard 120%" in msgs, msgs[:400]
    assert "guard 120%" in msgs
    print("  torque limit: 0x6072 150% -> guard 120%, run blocked")


def test_multi_position_verify(tmp: str) -> None:
    """A ring at another spot along travel reverts; start position restored."""
    plant = SimPlant(ring_at_offset={50.0: 0.02})
    io = SimTuneIO(plant=plant)
    _tuner, result = run_campaign(io, tmp, verify_offsets=(-50.0, 50.0))
    assert io.moves[-1] == 0.0, io.moves
    assert -50.0 in io.moves and 50.0 in io.moves, io.moves
    assert result.status == "reverted", result.summary()
    for key in CORE_GAIN_KEYS:
        assert io.params[key] == SIM_BASELINE[key], (key, io.params[key])
    ok_dir = tmp + "_ok"
    io2 = SimTuneIO(plant=SimPlant())
    _t, r2 = run_campaign(io2, ok_dir, verify_offsets=(-50.0, 50.0))
    assert r2.status in ("improved", "margin-limited"), r2.summary()
    assert io2.moves == [-50.0, 50.0, 0.0], io2.moves
    print("  multi-position: ring at +50 reverted; clean plant kept tune")


def test_sensitivity_estimator() -> None:
    """|S| from cmd vs ferr matches a sine sweep of the same discrete loop."""
    import math
    import numpy as np
    from frf_analysis import margins_from_ms, sensitivity
    fs, dt = 1000.0, 1e-3

    def run(r, kp=60.0, kv=150.0, ki=3000.0, m=1.0, b=0.5, delay=2):
        x = v = integ = 0.0
        buf = [0.0] * delay
        out = np.zeros(len(r))
        for i, ri in enumerate(r):
            e = ri - x
            out[i] = e
            ev = kp * e - v
            integ += ki * ev * dt
            buf.append(kv * ev + integ)
            u = buf.pop(0)
            v += (u - b * v) / m * dt
            x += v * dt
        return out

    rng = np.random.default_rng(1)
    r = np.cumsum(np.cumsum(np.repeat(rng.normal(0, 1, 600), 15))) * 5e-5
    rep = sensitivity(r, run(r), fs)
    assert rep.ok(), rep.reason
    assert abs(rep.ms - 1.39) < 0.1 and abs(rep.f_ms_hz - 25) < 6, rep.summary()
    gm, pm = margins_from_ms(2.0)
    assert abs(gm - 6.02) < 0.05 and abs(pm - 28.96) < 0.1, (gm, pm)
    flat = sensitivity([0.0] * 4000, [0.0] * 4000, fs)
    assert not flat.ok()
    print(f"  sensitivity: {rep.summary()} (true 1.39 @ 25 Hz)")


def main() -> int:
    tests = [
        test_happy_path,
        test_low_critical_backoff,
        test_rescue_unstable_baseline,
        test_write_failure_reverts,
        test_revert_failure_is_critical,
        test_cancel_reverts,
        test_dry_run_writes_nothing,
        test_preflight_failure,
        test_short_stroke_gate_not_fooled,
        test_verify_fail_keeps_best,
        test_machine_fault_stops,
        test_baseline_repeats_set_threshold,
        test_warmup_absorbs_first_move_spike,
        test_rest_gate_ignores_holding_torque,
        test_torque_guard,
        test_rest_noise_gate,
        test_true_fs_used,
        test_ferr_window_via_io,
        test_feedforward_phase,
        test_feedforward_skipped_when_source_off,
        test_drive_torque_limit_guard,
        test_multi_position_verify,
        test_z_never_above_home,
        test_stopped_leg_ends_motion,
        test_window_restore_failure_is_loud,
        test_apply_and_preset_guards,
        test_command_between_moves_stops,
        test_command_before_a_write_stops,
        test_revert_covers_a_failed_write,
        test_restore_waits_for_idle,
    ]
    tmp_root = tempfile.mkdtemp(prefix="one_click_test_")
    try:
        for test in tests:
            print(f"{test.__name__}:")
            test(os.path.join(tmp_root, test.__name__))
        print(f"{test_estimate_and_config.__name__}:")
        test_estimate_and_config()
        print("test_sensitivity_estimator:")
        test_sensitivity_estimator()
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
