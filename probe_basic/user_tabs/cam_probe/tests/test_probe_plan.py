import math, os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
import probe_plan as pp

R = 1.0   # stylus radius

def rect(center, w, h, deg):
    a = math.radians(deg); u = np.array([math.cos(a), math.sin(a)]); v = np.array([-u[1], u[0]])
    c = np.asarray(center, float)
    return [c + u * sx * w / 2 + v * sy * h / 2 for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]

def simulate_rect(moves, true_corners):
    """Spindle XY where a stylus of radius R first touches the true rectangle."""
    c = np.asarray(true_corners); mid = c.mean(0); trips = []
    for m in moves:
        best = None
        for i in range(4):
            a, b = c[i], c[(i + 1) % 4]
            along = (b - a) / np.linalg.norm(b - a); n = np.array([along[1], -along[0]])
            if np.dot(n, (a + b) / 2 - mid) < 0: n = -n
            denom = np.dot(m.direction, n)
            if denom >= -1e-9: continue
            t = (np.dot(a - m.start, n) + R) / denom          # centre is R off the face
            if t < 0 or t > m.travel: continue
            hit = m.start + m.direction * t
            s = np.dot(hit - a, along)
            if -1e-6 <= s <= np.linalg.norm(b - a) + 1e-6 and (best is None or t < best[0]):
                best = (t, hit)
        assert best is not None, "probe missed: %r" % m
        trips.append(best[1])
    return trips

def expect_error(fn, text):
    try: fn()
    except pp.PlanError as e:
        assert text in str(e), str(e); return
    raise AssertionError("no PlanError")

def test_plan_shape():
    moves = pp.plan_rectangle(rect((100, 50), 80, 40, 0), stylus_radius=R)
    assert len(moves) == 8
    for m in moves:
        assert abs(np.linalg.norm(m.direction) - 1) < 1e-9 and m.travel == 16.0
        # starts outside the outline, moves toward the centre
        assert np.dot(np.array([100, 50]) - m.start, m.direction) > 0
    small = pp.plan_rectangle(rect((0, 0), 80, 10, 0), stylus_radius=R)
    assert len(small) == 6                      # short sides get one hit each

def test_solve_exact_any_angle():
    for deg in (0, 7.5, -20, 44, 30):
        true = rect((120.3, 75.1), 90.0, 45.0, deg)
        moves = pp.plan_rectangle(true, stylus_radius=R)
        s = pp.solve_rectangle(moves, simulate_rect(moves, true), R)
        assert np.allclose(s["center"], (120.3, 75.1), atol=1e-6), s["center"]
        got = sorted(s["size"]); assert np.allclose(got, (45.0, 90.0), atol=1e-6)
        assert abs(((s["angle_deg"] - deg + 45) % 90) - 45) < 1e-6

def test_drawn_outline_can_be_sloppy():
    true = rect((50, 50), 100, 60, 3.0)
    drawn = rect((52.5, 48.0), 104, 57, 0.0)        # 2-3 mm off and not rotated
    moves = pp.plan_rectangle(drawn, stylus_radius=R)
    s = pp.solve_rectangle(moves, simulate_rect(moves, true), R)
    assert np.allclose(s["center"], (50, 50), atol=1e-6) and abs(s["angle_deg"] - 3.0) < 1e-6
    assert np.allclose(s["size"], (100, 60), atol=1e-6)

def test_origin_and_corners():
    true = rect((10, 20), 40, 30, 10.0)
    moves = pp.plan_rectangle(true, stylus_radius=R)
    s = pp.solve_rectangle(moves, simulate_rect(moves, true), R)
    assert np.allclose(pp.origin_point(s, "center"), (10, 20))
    assert np.allclose(pp.origin_point(s, "corner -X -Y"), true[0], atol=1e-6)
    assert np.allclose(pp.origin_point(s, "corner +X +Y"), true[2], atol=1e-6)

def test_bad_hit_detected():
    true = rect((0, 0), 80, 40, 0)
    moves = pp.plan_rectangle(true, stylus_radius=R)
    trips = simulate_rect(moves, true)
    trips[0] = trips[0] + moves[0].direction * -3.0      # one hit 3 mm early (a chip)
    expect_error(lambda: pp.solve_rectangle(moves, trips, R), "disagree")
    expect_error(lambda: pp.solve_rectangle(moves, trips[:-1], R), "hits for")

def test_plan_rejections():
    expect_error(lambda: pp.plan_rectangle(rect((0, 0), 80, 4, 0), stylus_radius=R), "too short")
    expect_error(lambda: pp.plan_rectangle([(0, 0), (10, 0), (5, 1), (5, 8)]), "convex")
    expect_error(lambda: pp.plan_rectangle(rect((0, 0), 80, 40, 0), clearance=1.0), "clearance")
    lim = ((-254.0, 370.0), (-254.0, 308.0))
    expect_error(lambda: pp.plan_rectangle(rect((360, 0), 40, 40, 0), limits=lim), "soft limits")
    pp.plan_rectangle(rect((100, 0), 40, 40, 0), limits=lim)

def test_circle():
    c, r = np.array([40.0, -12.0]), 25.0
    moves = pp.plan_circle((41.5, -10.0), 26.0, stylus_radius=R)     # sloppy drawing
    trips = []
    for m in moves:                                  # ray vs circle of radius r + R
        oc = m.start - c; b = np.dot(oc, m.direction)
        disc = b * b - (oc @ oc - (r + R) ** 2); assert disc > 0
        trips.append(m.start + m.direction * (-b - math.sqrt(disc)))
    s = pp.solve_circle(moves, trips, R)           # exact even though the drawing was off-centre
    assert np.linalg.norm(s["center"] - c) < 1e-6 and abs(s["diameter"] - 50.0) < 1e-6
    expect_error(lambda: pp.plan_circle((0, 0), 2.0), "too small")

def test_wcs_words():
    assert pp.wcs_z(-120.5, 45.0422) == -165.5422
    assert pp.g10_line(2, xy=(1.23456, -2.0), angle_deg=3.0) == "G10 L2 P2 X1.2346 Y-2.0000 R3.0000"
    assert pp.g10_line(1, z=-165.5422) == "G10 L2 P1 Z-165.5422"
    expect_error(lambda: pp.g10_line(10, xy=(0, 0)), "G54 to G59.3")
    expect_error(lambda: pp.g10_line(1), "nothing")

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
