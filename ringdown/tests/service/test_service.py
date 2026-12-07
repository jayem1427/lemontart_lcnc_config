"""RingdownService on the FakeBus: connection, arming, jogging, limits,
parameters and backups, tuning runs, exports and persistence."""

from __future__ import annotations

import json
import os
import time

import pytest

from ringdown import service as service_mod
from ringdown.bus.fake import FakeBus
from ringdown.contracts import AxisSetup, LimitInput, MachineSetup, TuneRequest
from ringdown.service import (
    BadRequest,
    NotFound,
    RingdownService,
    ServiceError,
    default_paths,
    linuxcnc_conflicts,
    setup_from_dict,
    setup_to_dict,
    validate_setup,
)

from conftest import two_axis_setup

CPU = 13107.2


def wait_for(cond, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------------------ connection


def test_status_before_connect_has_the_documented_shape(harness):
    h = harness()
    st = h.svc.status()
    assert st["type"] == "state" and st["connected"] is False and st["axes"] == []
    assert set(st["bus"]) >= {"in_op", "cycle_us", "wkc_ok", "jitter_us_max", "stop_latched"}
    assert st["tune"]["running"] is False


def test_connect_scan_and_state_events(harness):
    h = harness().connect()
    st = h.svc.status()
    assert st["connected"] and st["sim"] and st["backend"] == "fake" and not st["fallback"]
    assert [a["name"] for a in st["axes"]] == ["X", "Y"]
    x = st["axes"][0]
    assert x["profile_id"] == "a6ec" and x["tunable"] and not x["armed"] and x["origin"] is None
    assert x["travel"] == [-10.0, 10.0] and set(x["limits"]) == {"neg", "pos"}
    assert wait_for(lambda: len(h.of("state")) >= 3), "state events are pushed without polling"
    rows = h.svc.scan("sim://a6x4")
    assert len(rows) == 4 and rows[0]["profile_id"] == "a6ec" and rows[0]["tunable"]
    with pytest.raises(ServiceError, match="already connected"):
        h.svc.connect(h.setup)
    h.svc.disconnect()
    assert h.svc.status()["connected"] is False


def test_connect_refuses_unusable_setups(harness):
    h = harness(MachineSetup(interface="sim://a6x4"))
    with pytest.raises(ServiceError, match="no axes"):
        h.svc.connect(h.setup)
    h2 = harness(MachineSetup(interface="sim://a6x4", axes=[AxisSetup("X", 9)]))
    with pytest.raises(ServiceError, match="no drive at bus position 9"):
        h2.svc.connect(h2.setup)


def test_heartbeat_keeps_running(harness):
    h = harness().connect()
    seen = []
    real = h.bus.heartbeat
    h.bus.heartbeat = lambda: (seen.append(time.monotonic()), real())[1]
    time.sleep(0.5)
    assert len(seen) >= 3  # >= 5 Hz with slack for a loaded test machine


def test_linuxcnc_coexistence_is_refused_with_the_exact_fix(harness, monkeypatch):
    h = harness(MachineSetup(interface="enp3s0", axes=[AxisSetup("X", 0)]))
    monkeypatch.setattr(service_mod.sys, "platform", "linux")
    monkeypatch.setattr(
        service_mod, "linuxcnc_conflicts", lambda *a, **k: ["process 'rtapi_app' is running (pid 7)"]
    )
    with pytest.raises(ServiceError) as err:
        h.svc.connect(h.setup)
    text = str(err.value)
    assert "rtapi_app" in text and "sudo systemctl stop ethercat" in text
    assert h.bus.snapshot().axes == [] or not h.svc.status()["connected"]
    with pytest.raises(ServiceError):
        h.svc.scan("enp3s0")
    # the simulator never needs the card
    h.svc.scan("sim://a6x4")


def test_linuxcnc_conflicts_reads_proc(tmp_path):
    proc = tmp_path / "proc"
    for pid, name in (("12", "bash"), ("40", "rtapi_app"), ("41", "linuxcncsvr")):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "comm").write_text(name + "\n")
    (proc / "self").mkdir()
    dev = tmp_path / "EtherCAT0"
    assert linuxcnc_conflicts(str(dev), str(proc)) != []
    found = " ".join(linuxcnc_conflicts(str(dev), str(proc)))
    assert "rtapi_app" in found and "bash" not in found and "EtherCAT0" not in found
    dev.write_text("")
    assert any("IgH" in line for line in linuxcnc_conflicts(str(dev), str(proc)))
    assert linuxcnc_conflicts(str(tmp_path / "none"), str(tmp_path / "empty")) == []


def test_fake_fallback_only_opens_the_simulator(tmp_path, monkeypatch):
    def broken():
        raise OSError("libringdown_core.so not found")

    monkeypatch.setattr(service_mod, "default_bus_factory", broken)
    monkeypatch.setattr(service_mod, "linuxcnc_conflicts", lambda *a, **k: [])
    svc = RingdownService(home=str(tmp_path), fake_time_scale=0.0)
    try:
        with pytest.raises(ServiceError, match="real-time core not available"):
            svc.connect(MachineSetup(interface="enp3s0", axes=[AxisSetup("X", 0)]))
        svc.connect(two_axis_setup())
        st = svc.status()
        assert st["backend"] == "fake" and st["fallback"] and "libringdown_core" in st["fallback_reason"]
    finally:
        svc.close()


# ----------------------------------------------------------------- arm and jog


def test_arm_sets_origin_limits_and_jog_moves(harness):
    h = harness().connect()
    with pytest.raises(ServiceError, match="not armed"):
        h.svc.jog("X", 1.0)
    h.svc.arm("X")
    x = h.axis("X")
    assert x["armed"] and x["enabled"] and x["origin"] == 0.0 and abs(x["pos"]) < 0.01
    h.svc.jog("X", 2.5)
    assert h.svc.wait_idle(5.0)
    assert h.axis("X")["cmd"] == pytest.approx(2.5, abs=1e-3)
    h.svc.jog("X", -4.0, speed=20.0)
    assert h.svc.wait_idle(5.0)
    assert h.axis("X")["cmd"] == pytest.approx(-1.5, abs=1e-3)
    assert not h.axis("Y")["armed"]


def test_jog_outside_the_travel_window_is_refused(harness):
    h = harness().connect()
    h.svc.arm("X")
    with pytest.raises(ServiceError, match="outside the travel window"):
        h.svc.jog("X", 10.5)
    h.svc.jog("X", 9.0)
    assert h.svc.wait_idle(5.0)
    with pytest.raises(ServiceError, match="outside the travel window"):
        h.svc.jog("X", 1.5)
    with pytest.raises(BadRequest):
        h.svc.jog("X", 0.0)
    with pytest.raises(NotFound):
        h.svc.jog("Q", 1.0)
    assert h.bus.play_log and all(p["slaves"] == [0] for p in h.bus.play_log)


def test_direction_reverses_counts_not_units(harness):
    setup = two_axis_setup()
    setup.axes[0].direction = -1
    h = harness(setup).connect()
    h.svc.arm("X")
    start = h.bus.snapshot().axes[0].cmd_counts
    h.svc.jog("X", 1.0)
    assert h.svc.wait_idle(5.0)
    assert h.bus.snapshot().axes[0].cmd_counts - start == pytest.approx(-CPU, abs=2)
    assert h.axis("X")["cmd"] == pytest.approx(1.0, abs=1e-3)


def test_stop_latches_and_must_be_cleared(harness):
    h = harness().connect()
    h.svc.arm("X")
    h.svc.stop()
    st = h.svc.status()
    assert st["bus"]["stop_latched"] and st["bus"]["stop_reason"] == "user stop"
    assert h.of("stop") and h.of("stop")[-1]["reason"] == "user stop"
    with pytest.raises(ServiceError, match="stop is latched"):
        h.svc.jog("X", 1.0)
    h.svc.clear_stop()
    h.svc.jog("X", 1.0)
    assert h.svc.wait_idle(5.0)


def test_own_limit_input_blocks_the_jog_and_emits_an_event(harness):
    setup = two_axis_setup()
    setup.axes[0].limit_inputs = [LimitInput(bit=4, active_high=False, side="pos", label="X limit")]
    h = harness(setup).connect()
    h.bus.set_di(0, 1 << 4)  # active low: high = clear
    h.svc.arm("X")
    assert h.axis("X")["limits"] == {"neg": False, "pos": False}
    h.bus.set_di(0, 0)
    assert h.axis("X")["limits"]["pos"] is True
    assert any(e["axis"] == "X" and e["side"] == "pos" and e["active"] for e in h.of("limit"))
    with pytest.raises(ServiceError, match="positive limit input is active"):
        h.svc.jog("X", 1.0)
    h.svc.jog("X", -1.0)  # away from the switch is allowed
    assert h.svc.wait_idle(5.0)


def test_limit_input_on_another_drive_stops_motion(harness):
    setup = two_axis_setup()
    setup.axes[1].limit_inputs = [
        LimitInput(bit=0, active_high=False, side="both", label="Y limit @slave0")
    ]
    assert any("watched by the app" in w for w in validate_setup(setup))
    h = harness(setup, time_scale=1.0).connect()
    h.bus.set_di(0, 1)
    h.svc.arm("Y")
    h.svc.jog("Y", 8.0, speed=4.0)  # two seconds of motion in real time
    time.sleep(0.3)
    h.bus.set_di(0, 0)  # the switch on the X drive closes
    assert wait_for(lambda: h.svc.status()["bus"]["stop_latched"], 2.0)
    assert "limit" in h.svc.status()["bus"]["stop_reason"]
    assert h.svc.wait_idle(5.0)
    assert h.axis("Y")["cmd"] < 7.0
    assert h.axis("Y")["limits"] == {"neg": True, "pos": True}


# ---------------------------------------------------------- params and backups


def test_read_params_has_values_and_schema(harness):
    h = harness().connect()
    out = h.svc.read_params("X")
    keys = {row["key"] for row in out["schema"]}
    assert "C00.01" in keys or len(keys) > 20
    assert set(out["params"]) <= keys and out["failed"] == {}
    assert out["profile"]["id"] == "a6ec"


def _speed_key(h) -> str:
    rt = h.svc._rt["X"]
    return rt.profile.tuning.speed_gain_hz


def test_write_params_backs_up_first_and_restore_puts_it_back(harness):
    h = harness().connect()
    key = _speed_key(h)
    before = h.svc.read_params("X")["params"][key]
    out = h.svc.write_params("X", {key: before + 7.5})
    assert out["written"] == [key] and out["failed"] == []
    assert out["params"][key] == pytest.approx(before + 7.5)
    backups = h.svc.list_backups("X")
    assert [b["id"] for b in backups] == [out["backup_id"]] and backups[0]["label"] == "pre_write"
    path = os.path.join(h.svc.paths.backups_dir, "X", out["backup_id"] + ".json")
    assert json.load(open(path))["params"][key] == pytest.approx(before)

    restored = h.svc.restore_backup("X", out["backup_id"])
    assert restored["restored"] == [key]
    assert h.svc.read_params("X")["params"][key] == pytest.approx(before)
    assert len(h.svc.list_backups("X")) == 2  # the restore made its own backup
    assert h.svc.list_backups("Y") == []


def test_write_params_validates(harness):
    h = harness().connect()
    key = _speed_key(h)
    with pytest.raises(BadRequest, match="unknown parameter"):
        h.svc.write_params("X", {"nope": 1})
    with pytest.raises(BadRequest, match="outside the allowed range"):
        h.svc.write_params("X", {key: 1e9})
    with pytest.raises(BadRequest):
        h.svc.write_params("X", {})
    with pytest.raises(NotFound):
        h.svc.restore_backup("X", "20000101_000000_none")
    with pytest.raises(BadRequest):
        h.svc.restore_backup("X", "../../etc/passwd")
    assert h.bus.sdo_write_log == [] and h.svc.list_backups("X") == []


def test_writing_while_armed_cycles_the_enable_and_stays_armed(harness):
    h = harness(enforce_disable_for_gains=True).connect()
    h.svc.arm("X")
    key = _speed_key(h)
    h.svc.write_params("X", {key: 33.0})
    x = h.axis("X")
    assert x["armed"] and x["enabled"] and x["error"] == ""
    assert h.svc.read_params("X")["params"][key] == pytest.approx(33.0)


# ------------------------------------------------------------------------ tune


def test_tune_must_be_armed(harness):
    h = harness().connect()
    with pytest.raises(ServiceError):
        h.svc.start_tune(TuneRequest(axes=["X"]))
    with pytest.raises((ServiceError, KeyError, ValueError)):
        h.svc.start_tune(TuneRequest(axes=["Q"]))
    assert h.of("tune.started") == []


def test_sequential_tune_events_files_and_export(harness):
    h = harness().connect()
    h.svc.arm("X")
    key = _speed_key(h)
    before = h.svc.read_params("X")["params"][key]
    run_id = h.svc.start_tune(TuneRequest(axes=["X"]))
    with pytest.raises(ServiceError, match="already in progress"):
        h.svc.start_tune(TuneRequest(axes=["X"]))
    assert h.svc.wait_tune(30.0)

    started, finished = h.of("tune.started"), h.of("tune.finished")
    assert len(started) == 1 and started[0]["run_id"] == run_id and started[0]["estimate_s"] > 0
    assert len(finished) == 1 and finished[0]["run_id"] == run_id
    assert finished[0]["status"] == "improved"
    phases = [e["phase"] for e in h.of("tune.progress")]
    assert "baseline" in phases and "verify" in phases
    ms = h.of("tune.measurement")
    assert len(ms) > 5 and all(m["run_id"] == run_id and m["axis"] == "X" for m in ms)
    assert {"dt", "cmd", "ferr", "torque_pct"} <= set(ms[0]["trace"])
    assert ms[0]["verdict"] and ms[0]["metrics"] and "gains" in ms[0]

    after = h.svc.read_params("X")["params"][key]
    assert after > before
    assert h.axis("X")["armed"] and not h.svc.status()["tune"]["running"]
    assert h.bus.raw(0, 0x6065, 0) == 6554  # the drive window is back

    run = h.svc.get_run(run_id)
    assert run["measurements"] and run["events"][0]["type"] == "tune.started"
    assert "X" in run["journals"]
    script = run["script_text"]
    assert "ethercat download" in script and "0x2000" in script and "-p 0" in script.replace("-p0", "-p 0")
    assert "X" in run["summary_text"] and "improved" in run["summary_text"]
    assert [r["run_id"] if "run_id" in r else r["id"] for r in h.svc.list_runs()] == [run_id]
    assert any(b["label"].startswith("pre") for b in h.svc.list_backups("X"))
    with pytest.raises(NotFound):
        h.svc.get_run("19990101_000000_X")
    with pytest.raises(BadRequest):
        h.svc.get_run("../x")


def test_simultaneous_tune_improves_both_axes(harness):
    h = harness().connect()
    h.svc.arm("X")
    h.svc.arm("Y")
    run_id = h.svc.start_tune(TuneRequest(axes=["X", "Y"], mode="simultaneous"))
    assert h.svc.wait_tune(30.0)
    done = h.of("tune.finished")[-1]
    assert done["run_id"] == run_id and done["status"] == "improved"
    assert {m["axis"] for m in h.of("tune.measurement")} == {"X", "Y"}
    both = [p for p in h.bus.play_log if sorted(p["slaves"]) == [0, 1]]
    assert len(both) > 5, "the axes moved in the same play() calls"
    script = h.svc.get_run(run_id)["script_text"]
    assert "-p 0" in script.replace("-p0", "-p 0") and "-p 1" in script.replace("-p1", "-p 1")


def test_dry_run_writes_nothing(harness):
    h = harness().connect()
    h.svc.arm("X")
    h.svc.start_tune(TuneRequest(axes=["X"], dry_run=True))
    assert h.svc.wait_tune(30.0)
    assert h.of("tune.finished")[-1]["status"] == "dry_run"
    assert h.bus.sdo_write_log == []


def test_cancel_reverts_and_leaves_the_axis_armed(harness):
    h = harness(time_scale=50.0).connect()
    h.svc.arm("X")
    key = _speed_key(h)
    before = h.svc.read_params("X")["params"][key]
    h.svc.start_tune(TuneRequest(axes=["X"]))
    assert wait_for(lambda: len(h.of("tune.measurement")) >= 6, 20.0)
    h.svc.cancel_tune()
    assert h.svc.wait_tune(20.0)
    assert h.of("tune.finished")[-1]["status"] == "cancelled"
    assert h.svc.read_params("X")["params"][key] == pytest.approx(before)
    assert h.bus.raw(0, 0x6065, 0) == 6554
    assert not h.svc.status()["bus"]["stop_latched"]


def test_no_jog_or_param_write_during_a_tune(harness):
    h = harness(time_scale=50.0).connect()
    h.svc.arm("X")
    h.svc.arm("Y")
    h.svc.start_tune(TuneRequest(axes=["X"]))
    try:
        with pytest.raises(ServiceError):
            h.svc.jog("Y", 1.0)
        with pytest.raises(ServiceError):
            h.svc.write_params("Y", {_speed_key(h): 30.0})
        with pytest.raises(ServiceError):
            h.svc.put_setup(h.setup)
    finally:
        h.svc.cancel_tune()
        assert h.svc.wait_tune(20.0)


def test_test_move_measures_without_writing(harness):
    h = harness().connect()
    h.svc.arm("X")
    h.svc.arm("Y")
    out = h.svc.test_move(["X", "Y"])
    assert [m["axis"] for m in out["measurements"]] == ["X", "Y"]
    assert out["measurements"][0]["metrics"]
    assert h.bus.sdo_write_log == [] or all(idx == 0x6065 for _, idx, _, _ in h.bus.sdo_write_log)
    assert h.bus.raw(0, 0x6065, 0) == 6554
    assert h.axis("X")["cmd"] == pytest.approx(0.0, abs=0.01)
    single = h.svc.test_move(["X"])
    assert single["axis"] == "X"


def test_interrupted_run_restores_the_following_error_window(harness, tmp_path):
    h = harness().connect()
    state = h.svc.paths.state_dir
    os.makedirs(state, exist_ok=True)
    h.bus.set_raw(0, 0x6065, 0, 13107)  # a crashed run left it at 1 mm
    with open(os.path.join(state, "ferr_window_X.json"), "w") as fh:
        json.dump({"axis": "X", "slave": 0, "prior": 0.5, "tuning": 1.0}, fh)
    h.svc.disconnect()
    h.svc.connect()
    assert h.bus.raw(0, 0x6065, 0) == 6554
    assert not os.path.exists(os.path.join(state, "ferr_window_X.json"))


# ----------------------------------------------------------------- persistence


def test_setup_round_trip_and_persistence(tmp_path):
    setup = two_axis_setup()
    setup.axes[1].limit_inputs = [LimitInput(bit=2, active_high=False, side="neg", label="Y-")]
    setup.axes[1].stimulus = {"stroke": 4.0}
    assert setup_from_dict(json.loads(json.dumps(setup_to_dict(setup)))) == setup
    # unknown keys from a newer version are ignored, not fatal
    data = setup_to_dict(setup)
    data["future"] = 1
    data["axes"][0]["future"] = 2
    assert setup_from_dict(data) == setup

    home = str(tmp_path / "h")
    a = RingdownService(bus_factory=lambda: FakeBus(), home=home)
    assert a.get_setup().axes == []
    warnings = a.put_setup(setup)
    assert any("no limit inputs" in w for w in warnings)
    b = RingdownService(bus_factory=lambda: FakeBus(), home=home)
    assert b.get_setup() == setup
    assert os.path.isfile(os.path.join(home, "config", "setup.json"))


def test_ringdown_home_env_and_sim_subfolder(tmp_path, monkeypatch):
    monkeypatch.setenv("RINGDOWN_HOME", str(tmp_path / "env"))
    paths = default_paths()
    assert paths.setup_file.startswith(str(tmp_path / "env"))
    sim = default_paths(sim=True)
    assert sim.setup_file != paths.setup_file and os.sep + "sim" in sim.setup_file
    svc = RingdownService(bus_factory=lambda: FakeBus(), force_sim=True)
    assert [a.name for a in svc.get_setup().axes] == ["X", "Y", "Z", "A"]
    assert svc.get_setup().axes[2].vertical


@pytest.mark.parametrize(
    "mutate, text",
    [
        (lambda s: s.axes.append(AxisSetup("X", 2)), "unique"),
        (lambda s: setattr(s.axes[1], "slave", 0), "same drive"),
        (lambda s: setattr(s.axes[0], "counts_per_unit", 0.0), "counts per unit"),
        (lambda s: setattr(s.axes[0], "direction", 0), "direction"),
        (lambda s: setattr(s.axes[0], "travel_neg", -1.0), "travel"),
        (lambda s: setattr(s.axes[0], "max_accel", 0.0), "positive"),
        (lambda s: setattr(s, "cycle_us", 50), "cycle time"),
        (lambda s: setattr(s.axes[0], "limit_inputs", [LimitInput(bit=40)]), "out of range"),
    ],
)
def test_invalid_setups_are_rejected(mutate, text):
    setup = two_axis_setup()
    mutate(setup)
    with pytest.raises(BadRequest, match=text):
        validate_setup(setup)


def test_structural_setup_change_needs_a_disconnect(harness):
    h = harness().connect()
    changed = two_axis_setup()
    changed.axes[0].slave = 2
    with pytest.raises(ServiceError, match="disconnect before"):
        h.svc.put_setup(changed)
    softer = two_axis_setup()
    softer.axes[0].travel_pos = 3.0
    h.svc.put_setup(softer)
    h.svc.arm("X")
    assert h.axis("X")["travel"] == [-10.0, 3.0]
    with pytest.raises(ServiceError, match="disarm"):
        h.svc.put_setup(two_axis_setup())
