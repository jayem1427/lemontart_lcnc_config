"""Builds the real tab class on fake Qt and drives it through calibrate -> draw ->
probe -> set, against the simulated machine from test_sequencer."""
import os, sys, tempfile
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, os.pardir))
import fake_qt; fake_qt.install()
import cam_probe as tab
import cam_sequencer as sq
from test_sequencer import Sim, TABLE, L
from test_probe_plan import rect
from test_camera_model import truth_head

def make(sim):
    tab.SETTINGS_FILE = os.path.join(tempfile.mkdtemp(), "cam_probe.json")
    save, load = tab.save_settings, tab.load_settings
    tab.UserTab._save = lambda self: save(self.settings, self.model.d if self.model else None,
                                          self.last_surface_z, tab.SETTINGS_FILE)
    t = tab.UserTab()
    assert t.machine is None                      # fake linuxcnc refuses
    t.machine = sim
    sim.snap["mailbox"] = True
    return t

def status(t): return t.lblStatus.text(), t.lblStatus.property("state")

def test_whole_flow():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    true = rect((120, 80), 90, 50, 5.0); top = TABLE + 18.0
    sim = Sim(true, top)
    t = make(sim)
    t._tick()
    assert not t.btnProbe.isEnabled()

    # drawing before calibration is refused
    t._on_drag(100, 100, 500, 400)
    assert t.shape is None and "CALIBRATE" in status(t)[0]

    # --- calibration: mark, clicks at two heights, solve, check ---
    t.mode = tab.MODE_CAL
    cal_surface = TABLE + 18.0
    sim.snap["pos"] = (target[0], target[1], cal_surface + L)       # tool tip on the mark
    t._tick(); t._on_cal_mark()
    assert t.cal_target is not None and abs(t.cal_target["surface_z"] - cal_surface) < 1e-9
    # the synthetic shots were made for surface zs / heights z1, z1+30: shift them to this setup
    dz = cal_surface - zs
    for s in shots:
        sim.snap["pos"] = (s["spindle_xy"][0], s["spindle_xy"][1], s["head_z"] + dz + 0.01 * (hash(str(s)) % 3))
        t._tick(); t._on_click(*s["pixel"])
    assert len(t.cal_shots) == 12
    t._on_cal_undo(); assert len(t.cal_shots) == 11
    t._tick(); t._on_click(*shots[-1]["pixel"])
    t._on_cal_solve()
    assert t.model is not None and status(t)[1] == "ok", status(t)
    assert np.allclose(t.model.d["c"], c, atol=0.05) and abs(t.model.d["D1"] - D1) < 1.0
    t._on_click(*shots[-1]["pixel"])                                # check click
    assert "CHECK" in t.lblCal.text() and len(t.cal_shots) == 0
    assert os.path.exists(tab.SETTINGS_FILE)
    view_z = shots[0]["head_z"] + dz

    # --- table not taught yet: drawing is refused, then teach it ---
    t.mode = tab.MODE_RECT
    sim.snap["pos"] = (300.0, 200.0, 0.0); t._tick()
    t._on_drag(100, 100, 500, 400)
    assert t.shape is None and "TABLE" in status(t)[0]
    t._on_set_table()
    assert not t._busy() and "TAP THE PROBE" in status(t)[0]      # probe not proven alive yet
    sim.snap["probe_val"] = 1; t._tick(); sim.snap["probe_val"] = 0; t._tick()   # finger tap
    t._on_set_table()
    assert t._busy(), status(t)
    for _ in range(50):
        t._tick()
        if not t._busy(): break
    assert abs(t.settings["floor_z"] - (TABLE + tab.TABLE_MARGIN)) < 1e-6, status(t)

    # --- draw a sloppy box around the part, probe, set ---
    spindle = (120.0 - c[0], 80.0 - c[1]); sim.snap["pos"] = (spindle[0], spindle[1], view_z)
    t._tick()
    drawn = rect((121.5, 79.0), 93, 48, 0.0)
    px = [t.model.machine_to_pixel(p, spindle, view_z, top) for p in drawn]
    # the tab only knows the table height so far, so its outline has parallax error until the Z touch
    t._on_drag(px[0][0], px[0][1], px[2][0], px[2][1])
    assert t.shape is not None and status(t)[1] == "ok"
    t.cmbWcs.setCurrentIndex(2); t.cmbOrigin.setCurrentIndex(1)
    t._tick(); assert t.btnProbe.isEnabled()
    t._on_probe()
    assert t._busy(), status(t)
    for _ in range(500):
        t._tick()
        if not t._busy(): break
    assert t.seq.state == sq.DONE, (t.seq.message, status(t))
    r = t.result
    assert np.allclose(r["center"], (120, 80), atol=0.02) and abs(r["angle_deg"] - 5.0) < 0.05
    assert abs(r["surface_z"] - top) < 1e-6 and abs(t.last_surface_z - top) < 1e-6
    assert r["g10"].startswith("G10 L2 P3 X") and " Z" in r["g10"] and " R" in r["g10"]
    assert "G10 L2 P3" in t.lblResult.text()
    t._tick(); assert t.btnSet.isEnabled()
    n = len(sim.calls)
    sim.snap["idle"] = True
    sim.mdi = lambda text: sim.calls.append(text)
    t._on_set_wcs()
    assert len(sim.calls) == n + 1 and sim.calls[-1].startswith("G10 L2 P3")
    t._on_set_wcs(); assert len(sim.calls) == n + 1          # second press does nothing

    # --- the tap expires, and a tool change cancels it ---
    assert t._probe_alive()
    real = t._clock; t._clock = lambda: real() + tab.ARM_SECONDS + 1
    assert not t._probe_alive() and "TAP" in status(t)[0]
    t._clock = real
    sim.snap["tool"] = 3; t._tick(); sim.snap["tool"] = 99; t._tick()
    assert not t._probe_alive()

    # --- move here: only at the view height, only inside travel ---
    t.mode = tab.MODE_MOVE
    t._on_set_view_z()
    sim.snap["pos"] = (spindle[0], spindle[1], view_z - 30); t._tick()
    t._on_click(200, 200); assert len(sim.calls) == n + 1 and "RAISE Z" in status(t)[0]
    sim.snap["pos"] = (spindle[0], spindle[1], view_z); t._tick()
    t._on_click(200, 200)
    assert sim.calls[-1].startswith("G53 G0 X") and " Z" not in sim.calls[-1]
    sim.snap["homed"] = (1, 0, 1); t._tick(); t._on_click(300, 300)
    assert len(sim.calls) == n + 2

    # --- settings survive a restart ---
    s2, cam2, last2 = tab.load_settings(tab.SETTINGS_FILE)
    assert cam2["kind"] == "head" and s2["wcs"] == 3 and abs(last2 - top) < 1e-6
    assert isinstance(s2["limits"], tuple)

def test_stop_button_and_failure_text():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    true = rect((120, 80), 90, 50, 0.0); top = TABLE + 18.0
    sim = Sim(true, top); t = make(sim)
    import camera_model as cm
    t.model = cm.fit_head_camera(target, zs, shots)
    t.settings["floor_z"] = TABLE + 0.3
    sim.snap["pos"] = (120.0 - c[0], 80.0 - c[1], z1); t._tick()
    t._probe_ok_at = t._clock()
    t.shape = dict(kind=tab.MODE_RECT, pixels=[(1, 1)] * 4, pose_xy=(0, 0), pose_z=z1)   # degenerate box
    t.btnTouchZ.setChecked(False); t.last_surface_z = top
    t._on_probe()
    assert not t._busy() and status(t)[1] == "bad"
    t.shape = None; t.btnTouchZ.setChecked(True)
    px = [t.model.machine_to_pixel(p, (120.0 - c[0], 80.0 - c[1]), z1, top) for p in true]
    t._on_drag(px[0][0], px[0][1], px[2][0], px[2][1])
    t._on_probe(); assert t._busy()
    t._tick(); t._on_stop()
    assert not t._busy() and sim.aborted and status(t)[1] == "bad" and t.result is None

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
