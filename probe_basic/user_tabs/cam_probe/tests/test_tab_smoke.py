"""Builds the real tab class on fake Qt and drives it through
calibrate (fiducials) -> set table -> draw -> probe -> set, first in SIMULATE
mode and then as if on the machine."""
import os, sys, tempfile
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, os.pardir))
import fake_qt; fake_qt.install()
import cam_probe as tab
import cam_sequencer as sq
import cam_sim

class Untouchable(object):
    """Stands for the real machine: any command reaching it fails the test."""
    def __init__(self): self.polls = 0
    def poll(self): self.polls += 1; return {}
    def mdi(self, text): raise AssertionError("real machine was sent %r" % text)
    def abort(self): raise AssertionError("real machine was aborted")

def make(machine=None):
    tab.SETTINGS_FILE = os.path.join(tempfile.mkdtemp(), "cam_probe.json")
    save = tab.save_settings
    def _save(self):
        if self._sim(): return
        save(self.settings, self.model.d if self.model else None, self.last_surface_z, tab.SETTINGS_FILE)
    tab.UserTab._save = _save
    tab.cam_capture.cv2 = None                    # no real camera thread in the tests
    t = tab.UserTab()
    assert t.machine is None                      # fake linuxcnc refuses
    t.machine = machine
    return t

def status(t): return t.lblStatus.text(), t.lblStatus.property("state")

def run(t, n=600):
    for _ in range(n):
        t._tick()
        if not t._busy(): return
    raise AssertionError("still busy")

def calibrate(t, world, machine, jog=None):
    """Touch all nine marks, then click them in order (2 px off, as a person would)."""
    t.mode = tab.MODE_CAL
    for i, (x, y) in enumerate(world.marks):
        if jog: jog(x, y)
        t._tick(); t._on_cal_mark()
        assert len(t.cal_marks) == i + 1, status(t)
    t._tick()
    px = world.camera.project([(x, y, world.table_z) for x, y in world.marks])
    for i, p in enumerate(px):
        t._on_click(p[0] + (1.5 if i % 2 else -1.5), p[1] + 1.0)
    return px

def corners_px(world, grow=3.0):
    """The part's corners as a person would click them: a few mm off."""
    c = np.mean(world.part, 0)
    out = [c + (p - c) * (1 + grow / np.linalg.norm(p - c)) for p in world.part]
    return world.camera.project([(p[0], p[1], world.part_top) for p in out])

def click_corners(t, world, grow=3.0, order=(2, 0, 3, 1)):
    px = corners_px(world, grow)
    for i in order:                                   # any order
        t._on_click(px[i][0], px[i][1])

def box_around_part(world, grow=4.0):
    px = corners_px(world, grow)
    return px[:, 0].min(), px[:, 1].min(), px[:, 0].max(), px[:, 1].max()

def test_simulate_mode_end_to_end():
    real = Untouchable()
    t = make(real)
    t._tick()
    real_settings = dict(t.settings)
    t.btnSim.setChecked(True); t._on_sim()
    assert isinstance(t.machine, cam_sim.SimMachine) and t._sim() and "NOTHING MOVES" in t.view.banner
    world, sim = t.world, t.machine
    t._tick()
    assert t.view.image_wh == (1280, 720)

    # drawing before calibration is refused
    t._on_drag(100, 100, 500, 400); assert t.shape is None and "CALIBRATE" in status(t)[0]

    px = calibrate(t, world, sim)                  # the sim jogs to each mark for you
    assert all(m["pixel"] is not None for m in t.cal_marks)
    t._on_cal_solve()
    assert t.model is not None and status(t)[1] == "ok", status(t)
    assert abs(t.model.d["table_z"] - world.table_z) < 1e-6 and t.model.d["n_shots"] == 9
    t._on_click(px[4][0], px[4][1])
    assert "MARK 5" in t.lblCal.text() and status(t)[1] == "ok", t.lblCal.text()

    # table height: the probe "touches" bare table where the head is parked
    t.mode = tab.MODE_RECT
    t._tick(); t._on_set_table(); assert t._busy(), status(t)
    run(t)
    assert abs(t.settings["floor_z"] - (world.table_z + tab.TABLE_MARGIN)) < 1e-6, status(t)

    # the part sits at 7 degrees: a dragged box cannot hug it, so the probe finds nothing
    t._on_drag(*box_around_part(world)); t._on_probe(); run(t)
    assert t.seq.state == sq.FAILED and t.result is None, status(t)
    # click its four corners instead
    before = len(sim.calls)
    click_corners(t, world)
    assert len(t.shape["pixels"]) == 4 and t.corner_clicks == [] and status(t)[1] == "ok"
    t.cmbWcs.setCurrentIndex(1)
    t._tick(); assert t.btnProbe.isEnabled()
    t._on_probe(); assert t._busy(), status(t)
    run(t)
    assert t.seq.state == sq.DONE, (t.seq.message, status(t))
    r, truth = t.result, world.part_truth
    assert np.allclose(r["center"], truth["center"], atol=0.02), r["center"]
    assert abs(r["angle_deg"] - truth["angle_deg"]) < 0.05 and np.allclose(sorted(r["size"]), sorted(truth["size"]), atol=0.02)
    assert abs(r["surface_z"] - world.part_top) < 1e-6
    assert len([c for c in sim.calls[before:] if c.startswith("o<cam_probe_xy>")]) == 8
    t._tick(); assert t.btnSet.isEnabled()
    t._on_set_wcs()
    assert sim.offsets and sim.offsets[-1].startswith("G10 L2 P2") and "NOTHING WAS WRITTEN" in status(t)[0]

    # corners clicked well inside the part -> comes down on the part, job stops, nothing set
    click_corners(t, world, grow=-14.0); t._on_probe(); run(t)
    assert t.seq.state == sq.FAILED and t.result is None
    # three clicks then a silly fourth: refused, start again
    px = corners_px(world)
    for p in (px[0], px[1], px[2]): t._on_click(p[0], p[1])
    mid = (px[0] + px[1] + px[2]) / 3.0; t._on_click(mid[0], mid[1])
    assert t.shape is None and "CLICK THE CORNERS AGAIN" in status(t)[0]
    # a part sitting square can simply be boxed
    world.set_part((-80.0, 120.0), 100.0, 60.0, 0.0); t._tick()
    t._on_drag(*box_around_part(world)); t._on_probe(); run(t)
    assert t.seq.state == sq.DONE and np.allclose(t.result["center"], (-80.0, 120.0), atol=0.02), status(t)

    # leaving simulate restores everything; nothing was saved or sent
    t.btnSim.setChecked(False); t._on_sim()
    assert t.machine is real and not t._sim() and t.model is None and t.view.banner == ""
    assert t.settings == real_settings and not os.path.exists(tab.SETTINGS_FILE)

def test_simulate_cannot_be_toggled_mid_job():
    t = make(Untouchable()); t._tick()
    t.btnSim.setChecked(True); t._on_sim()
    world, sim = t.world, t.machine
    calibrate(t, world, sim); t._on_cal_solve(); t.mode = tab.MODE_RECT
    t._tick(); t._on_set_table(); assert t._busy()
    t.btnSim.setChecked(False); t._on_sim()
    assert t._sim() and t.btnSim.isChecked() and isinstance(t.machine, cam_sim.SimMachine)
    run(t)

def test_real_mode_calibration_rules_and_files():
    world = cam_sim.SimWorld()
    m = cam_sim.SimMachine(world)                  # plays the real machine here: SIMULATE is off
    t = make(m)
    frame = cam_sim.render(world, None)
    t.capture = type("Cam", (), dict(_run=True, error="", start=lambda s: True, stop=lambda s: None,
                                     latest=lambda s: (frame, 1.0)))()
    t._tick(); assert t.view.image_wh == (1280, 720) and not t._sim()
    L = cam_sim.TOOL_LENGTH
    def jog(x, y, z=None): m.pos = (x, y, world.table_z + L if z is None else z)
    t.mode = tab.MODE_CAL

    t._on_click(10, 10); assert "TOUCH A MARK" in status(t)[0]
    jog(*world.marks[0]); t._tick(); t._on_cal_mark()
    t._tick(); t._on_cal_mark()                                   # same spot again
    assert len(t.cal_marks) == 1 and "ALREADY HERE" in status(t)[0]
    t._on_cal_undo(); assert t.cal_marks == []
    m.state["homed"] = (1, 0, 1, 1); t._tick(); t._on_cal_mark(); assert t.cal_marks == [] and "HOME" in status(t)[0]
    m.state["homed"] = (1, 1, 1, 1)

    px = calibrate(t, world, m, jog=jog)
    t._on_cal_undo(); assert t.cal_marks[-1]["pixel"] is None
    t._on_cal_solve(); assert t.model is None and "CLICK EVERY MARK" in status(t)[0]
    t._on_click(px[8][0], px[8][1])
    t.spnCamHeight.setValue(0); t._on_cal_solve(); assert t.model is None and "CAMERA HEIGHT" in status(t)[0], status(t)
    t.spnCamHeight.setValue(750)
    t.cal_marks[3]["z"] += 20.0; t._on_cal_solve(); assert t.model is None and "ONE HEIGHT" in status(t)[0]
    t.cal_marks[3]["z"] -= 20.0
    t._on_cal_solve(); assert t.model is not None, status(t)
    assert os.path.exists(tab.SETTINGS_FILE)
    s2, cam2, _ = tab.load_settings(tab.SETTINGS_FILE)
    assert cam2["kind"] == "fixed" and s2["cam_height"] == 750 and isinstance(s2["limits"], tuple)
    assert tab.UserTab._model_from(cam2) is not None
    assert tab.UserTab._model_from(dict(kind="head", M1=[[1, 0], [0, 1]], p0=[0, 0], c=[0, 0], D1=1,
                                        head_z1=0, surface_z_cal=0)) is None   # old head calibration is ignored

    # table, stylus tap, probe
    t.mode = tab.MODE_RECT
    jog(-150.0, -100.0, 0.0); t._tick()
    t._probe_ok_at = None; t._on_set_table(); assert not t._busy() and "TAP THE PROBE" in status(t)[0]
    m.state["probe_val"] = 1; t._tick(); m.state["probe_val"] = 0; t._tick()
    t._on_set_table(); assert t._busy(); run(t)
    click_corners(t, world); t._on_probe(); assert t._busy(), status(t)
    t._tick(); t._on_stop()
    assert not t._busy() and m.aborted and t.result is None and status(t)[1] == "bad"
    t._on_probe(); run(t)
    assert t.seq is not None and t.seq.state == sq.DONE, (t.seq and t.seq.message, status(t))
    assert np.allclose(t.result["center"], world.part_truth["center"], atol=0.02)
    n = len(m.offsets); t._tick(); t._on_set_wcs(); t._on_set_wcs()
    assert len(m.offsets) == n + 1 and status(t)[0].endswith("SET")

    # the tap expires, and a tool change cancels it
    assert t._probe_alive()
    real_clock = t._clock; t._clock = lambda: real_clock() + tab.ARM_SECONDS + 1
    assert not t._probe_alive(); t._clock = real_clock
    m.state["tool"] = 3; t._tick(); m.state["tool"] = 99; t._tick(); assert not t._probe_alive()

    # move here: only from the safe height, only inside travel, X and Y only
    t.mode = tab.MODE_MOVE
    jog(0.0, 0.0, -20.0); t._tick(); t._on_set_view_z()
    jog(0.0, 0.0, -60.0); t._tick(); calls = len(m.calls)
    t._on_click(640, 360); assert len(m.calls) == calls and "RAISE Z" in status(t)[0]
    jog(0.0, 0.0, -20.0); t._tick(); t._on_click(640, 360)
    assert m.calls[-1].startswith("G53 G0 X") and " Z" not in m.calls[-1]
    want = t.model.pixel_to_machine((640, 360), surface_z=t._surface_guess())
    assert np.allclose(m.pos[:2], want, atol=0.01)
    t._on_click(5, 5); assert "OUTSIDE" in status(t)[0]             # corner of the picture is off the table

    # a different picture size means the calibration no longer applies
    t.view.image_wh = (1920, 1080); t.mode = tab.MODE_RECT
    t.shape = None; t._on_drag(100, 100, 400, 300); assert t.shape is None and "PICTURE SIZE" in status(t)[0]

def test_sim_machine_refuses_unknown_commands():
    m = cam_sim.SimMachine(cam_sim.SimWorld())
    try: m.mdi("G0 Z-100")
    except ValueError: pass
    else: raise AssertionError

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
