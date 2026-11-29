import os, sys, tempfile
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
import camera_model as cm

rng = np.random.default_rng(1)

def truth_head(pixel_noise=0.0):
    """Synthetic head camera: 0.06 mm/px at D=150, rotated 3 deg, y flipped, axis 42/-7 mm off."""
    a = np.radians(3.0)
    M = 0.06 * np.array([[np.cos(a), np.sin(a)], [np.sin(a), -np.cos(a)]])
    p0 = np.array([930.0, 560.0]); c = np.array([42.0, -7.0]); D1 = 150.0
    target = np.array([120.0, 80.0]); zs = -150.0; z1 = -60.0
    shots = []
    for hz in (z1, z1 + 30.0):
        D = D1 + (hz - z1)
        for dx, dy in ((0, 0), (20, 0), (-20, 0), (0, 12), (0, -12), (15, 10)):
            s = target - c + np.array([dx, dy], float)
            p = p0 + np.linalg.solve(M, (target - s - c)) * (D1 / D)
            shots.append(dict(spindle_xy=s.tolist(), head_z=hz,
                              pixel=(p + rng.normal(0, pixel_noise, 2)).tolist()))
    return M, p0, c, D1, target, zs, z1, shots

def test_head_exact():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    m = cm.fit_head_camera(target, zs, shots)
    assert np.allclose(m.d["M1"], M, atol=1e-9) and np.allclose(m.d["p0"], p0, atol=1e-5)
    assert np.allclose(m.d["c"], c, atol=1e-6) and abs(m.d["D1"] - D1) < 1e-5

def test_head_roundtrip_and_parallax():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    m = cm.fit_head_camera(target, zs, shots)
    s = (100.0, 50.0)
    for hz, surf in ((z1, zs), (z1 + 10, zs + 25), (z1 - 20, zs)):
        xy = m.pixel_to_machine((400, 900), s, hz, surf)
        assert np.allclose(m.machine_to_pixel(xy, s, hz, surf), (400, 900), atol=1e-6)
    # a surface 25 mm closer to the lens: same pixel is nearer the axis by 25/150
    far = m.pixel_to_machine((1500, 200), s, z1, zs) - (np.array(s) + c)
    near = m.pixel_to_machine((1500, 200), s, z1, zs + 25) - (np.array(s) + c)
    assert np.allclose(near, far * (125.0 / 150.0), atol=1e-6)
    # nadir pixel never moves with height
    assert np.allclose(m.pixel_to_machine(p0, s, z1, zs), m.pixel_to_machine(p0, s, z1 + 40, zs + 9))

def test_head_center_move():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    m = cm.fit_head_camera(target, zs, shots)
    s = m.spindle_xy_to_center((33.0, 44.0), (960, 540), z1, zs)
    assert np.allclose(m.pixel_to_machine((960, 540), s, z1, zs), (33.0, 44.0))

def test_head_noise_tolerance():
    M, p0, c, D1, target, zs, z1, shots = truth_head(pixel_noise=1.0)   # 1 px click error
    m = cm.fit_head_camera(target, zs, shots)
    err = np.linalg.norm(m.pixel_to_machine((300, 300), (0, 0), z1, zs)
                         - (c + M @ (np.array([300, 300]) - p0)))
    assert err < 1.5, err          # aiming error stays far below the 8 mm probe clearance

def expect_error(fn, text):
    try:
        fn()
    except cm.CalibrationError as e:
        assert text in str(e), str(e)
        return
    raise AssertionError("no CalibrationError")

def test_head_rejects_bad_input():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    expect_error(lambda: cm.fit_head_camera(target, zs, shots[:6]), "two head heights")
    expect_error(lambda: cm.fit_head_camera(target, zs, shots[:6] + shots[6:8]), "at least 4")
    bad = [dict(s) for s in shots]; bad[2]["pixel"] = [0.0, 0.0]
    expect_error(lambda: cm.fit_head_camera(target, zs, bad), "disagree")
    same = [dict(s, pixel=shots[i % 6]["pixel"]) for i, s in enumerate(shots)]
    expect_error(lambda: cm.fit_head_camera(target, zs, same), "no scale change")
    line = [dict(s) for s in shots if abs(s["spindle_xy"][1] - (target - c)[1]) < 1e-9]
    expect_error(lambda: cm.fit_head_camera(target, zs, line), "at least 4")
    m = cm.fit_head_camera(target, zs, shots)
    expect_error(lambda: m.pixel_to_machine((1, 1), (0, 0), z1, zs + 200), "above the lens")

def fixed_setup(look_at=(58.0, 45.0), k1=-0.06):
    import cam_sim
    w = cam_sim.SimWorld()                 # only its marks and table height are used here
    cam = cam_sim.TrueCamera((60.0, -40.0, w.table_z + 760.0), (look_at[0], look_at[1], w.table_z), k1=k1)
    px = cam.project([(x, y, w.table_z) for x, y in w.marks])
    return w, cam, px

def test_fixed_exact_with_lens_term_and_tilt():
    w, cam, px = fixed_setup()
    m = cm.fit_fixed_camera(px, w.marks, w.table_z, cam_height=760.0)
    assert abs(m.d["k1"] + 0.06) < 1e-4 and m.d["rms_mm"][0] < 1e-4 and m.d["position_from"] == "tilt"
    assert np.allclose(m.d["cam_xy"], (60.0, -40.0), atol=0.05)
    # points on the table and on top of parts of different heights, anywhere in view
    for pt in ((100, 100, 0.0), (250, -150, 25.0), (-180, 220, 12.7), (330, 280, 3.2)):
        z = w.table_z + pt[2]
        p = cam.project([(pt[0], pt[1], z)])[0]
        assert np.linalg.norm(m.pixel_to_machine(p, surface_z=z) - pt[:2]) < 0.01
        assert np.linalg.norm(m.machine_to_pixel(pt[:2], surface_z=z) - p) < 0.01
    assert 0.4 < m.mm_per_pixel() < 0.7

def test_fixed_parallax_matters():
    w, cam, px = fixed_setup()
    m = cm.fit_fixed_camera(px, w.marks, w.table_z, cam_height=760.0)
    p = cam.project([(300.0, 250.0, w.table_z + 25.0)])[0]            # top of a 25 mm part, far corner
    wrong = m.pixel_to_machine(p)                                      # treated as if on the table
    assert np.linalg.norm(wrong - (300.0, 250.0)) > 5.0                # that is why the top is touched first

def test_fixed_straight_down_uses_centre():
    w, cam, px = fixed_setup(look_at=(60.0, -39.9))
    m = cm.fit_fixed_camera(px, w.marks, w.table_z, cam_height=760.0)
    assert m.d["position_from"] == "centre" and np.allclose(m.d["cam_xy"], (60.0, -40.0), atol=1.0)

def test_fixed_click_noise_stays_inside_probe_clearance():
    w, cam, px = fixed_setup()
    worst = 0.0
    for trial in range(60):
        m = cm.fit_fixed_camera(px + rng.normal(0, 1.0, px.shape), w.marks, w.table_z, cam_height=740.0)
        for pt in ((250, -150, 25.0), (-180, 220, 12.7), (70, 40, 3.2)):
            z = w.table_z + pt[2]
            worst = max(worst, np.linalg.norm(m.pixel_to_machine(cam.project([(pt[0], pt[1], z)])[0],
                                                                  surface_z=z) - pt[:2]))
    assert worst < 4.0, worst            # 1 px clicks, tape 20 mm off: still half the 8 mm clearance

def test_fixed_four_marks_and_rejections():
    w, cam, px = fixed_setup(k1=0.0)
    idx = [0, 2, 6, 8]
    m = cm.fit_fixed_camera(px[idx], [w.marks[i] for i in idx], w.table_z, cam_height=760.0)
    assert m.d["k1"] == 0.0 and m.d["n_shots"] == 4
    assert np.linalg.norm(m.pixel_to_machine(cam.project([(60, 30, w.table_z)])[0]) - (60, 30)) < 0.01
    expect_error(lambda: cm.fit_fixed_camera(px[:3], w.marks[:3], w.table_z, 760.0), "at least 4")
    expect_error(lambda: cm.fit_fixed_camera(px, w.marks, w.table_z, None), "camera height")
    expect_error(lambda: cm.fit_fixed_camera(px, w.marks, w.table_z, 7.6), "camera height")
    near = [(x * 0.1, y * 0.1) for x, y in w.marks]
    expect_error(lambda: cm.fit_fixed_camera(px, near, w.table_z, 760.0), "too close together")
    bad = px.copy(); bad[4] += (60.0, -45.0)                           # one mark clicked in the wrong place
    expect_error(lambda: cm.fit_fixed_camera(bad, w.marks, w.table_z, 760.0), "disagree")
    swapped = px.copy(); swapped[[0, 1]] = swapped[[1, 0]]             # two marks clicked in the wrong order
    expect_error(lambda: cm.fit_fixed_camera(swapped, w.marks, w.table_z, 760.0), "disagree")
    expect_error(lambda: m.pixel_to_machine((900, 500), surface_z=w.table_z + 800.0), "above the camera")

def test_save_load():
    M, p0, c, D1, target, zs, z1, shots = truth_head()
    m = cm.fit_head_camera(target, zs, shots)
    path = os.path.join(tempfile.mkdtemp(), "cam.json")
    m.save(path)
    m2 = cm.CameraModel.load(path)
    assert np.allclose(m2.pixel_to_machine((5, 5), (1, 2), z1, zs), m.pixel_to_machine((5, 5), (1, 2), z1, zs))
    assert 0.05 < m2.mm_per_pixel(z1, zs) < 0.07

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
