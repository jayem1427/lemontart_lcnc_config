"""A pretend overhead camera and a pretend machine, for practising the CAMERA
PROBE tab with nothing moving and no camera fitted.

TrueCamera   a pinhole camera with one lens-distortion term: world -> pixel
SimWorld     table, fiducial marks, one part
render()     the picture that camera would take (numpy only)
SimCapture   stands in for cam_capture.Capture
SimMachine   stands in for cam_machine.Machine: it answers the two probe
             macros by geometry against the pretend part.  It has no link to
             LinuxCNC at all, so nothing it is told can reach the mill.

The tests also use TrueCamera as the ground truth for camera_model.py.
"""

import math
import re
import time

import numpy as np

TOOL_LENGTH = 45.0422          # T99 in the tool table
TIP_DIAMETER = 2.0


class TrueCamera(object):
    def __init__(self, position, look_at, focal_px=1370.0, image_size=(1920, 1080), k1=-0.06):
        """position / look_at are machine XYZ.  Image up is machine +Y."""
        self.C = np.asarray(position, dtype=float)
        self.size = image_size
        self.f = float(focal_px)
        self.k1 = float(k1)
        self.center = np.array([image_size[0] / 2.0, image_size[1] / 2.0])
        self.norm = float(np.hypot(*self.center))
        z = np.asarray(look_at, dtype=float) - self.C
        z = z / np.linalg.norm(z)
        x = np.cross(z, np.array([0.0, 1.0, 0.0]))         # image right = machine +X
        x = x / np.linalg.norm(x)
        y = np.cross(z, x)                                  # image down
        self.R = np.vstack([x, y, z])

    def project(self, pts):
        """Machine XYZ (N x 3) -> camera pixels (N x 2), lens distortion included."""
        pts = np.atleast_2d(np.asarray(pts, dtype=float))
        cam = (pts - self.C) @ self.R.T
        ideal = self.center + self.f * cam[:, :2] / cam[:, 2:3]
        if not self.k1:
            return ideal
        target = ideal - self.center
        v = target.copy()
        for _ in range(30):                                 # invert u = c + v (1 + k1 r^2)
            r2 = (v ** 2).sum(1, keepdims=True) / self.norm ** 2
            v = target / (1.0 + self.k1 * r2)
        return self.center + v


class SimWorld(object):
    def __init__(self, table_z=-190.0, limits=((-254.0, 370.0), (-254.0, 308.0))):
        self.table_z = table_z
        self.limits = limits
        (x0, x1), (y0, y1) = limits
        self.table = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        self.marks = [(x, y) for y in (-200.0, 30.0, 260.0) for x in (-200.0, 60.0, 320.0)]
        self.part_height = 12.7
        self.set_part((190.0, 140.0), 150.0, 90.0, 7.0)
        # 1280 x 720 keeps a redraw quick; the lens is the same field of view as 1080p at f=1370
        self.camera = TrueCamera((60.0, -40.0, table_z + 760.0), (58.0, 45.0, table_z),
                                 focal_px=913.0, image_size=(1280, 720))

    def set_part(self, center, w, h, angle_deg):
        a = math.radians(angle_deg)
        u = np.array([math.cos(a), math.sin(a)])
        v = np.array([-u[1], u[0]])
        c = np.asarray(center, dtype=float)
        self.part = [c + u * sx * w / 2 + v * sy * h / 2
                     for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        self.part_truth = dict(center=c, size=(w, h), angle_deg=angle_deg)

    @property
    def part_top(self):
        return self.table_z + self.part_height

    def inside_part(self, xy, grow=0.0):
        c = np.asarray(self.part)
        mid = c.mean(0)
        for i in range(4):
            a, b = c[i], c[(i + 1) % 4]
            along = (b - a) / np.linalg.norm(b - a)
            n = np.array([along[1], -along[0]])
            if np.dot(n, (a + b) / 2 - mid) < 0:
                n = -n
            if np.dot(np.asarray(xy, dtype=float) - a, n) > grow:
                return False
        return True


# ---- drawing ------------------------------------------------------------------
def _fill(img, poly, colour):
    """Fill a convex polygon given in pixels."""
    poly = np.asarray(poly, dtype=float)
    h, w = img.shape[:2]
    x0, y0 = np.floor(poly.min(0)).astype(int)
    x1, y1 = np.ceil(poly.max(0)).astype(int)
    x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w - 1), min(y1, h - 1)
    if x1 < x0 or y1 < y0:
        return
    ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
    area = 0.0
    for i in range(len(poly)):
        (ax, ay), (bx, by) = poly[i], poly[(i + 1) % len(poly)]
        area += ax * by - bx * ay
    sign = 1.0 if area >= 0 else -1.0
    mask = np.ones(xs.shape, dtype=bool)
    for i in range(len(poly)):
        (ax, ay), (bx, by) = poly[i], poly[(i + 1) % len(poly)]
        mask &= sign * ((bx - ax) * (ys - ay) - (by - ay) * (xs - ax)) >= -0.5
    img[y0:y1 + 1, x0:x1 + 1][mask] = colour


def _disc(center, radius, z, n=20):
    return [(center[0] + radius * math.cos(2 * math.pi * k / n),
             center[1] + radius * math.sin(2 * math.pi * k / n), z) for k in range(n)]


def render(world, head_pos=None):
    """RGB picture (uint8, H x W x 3) of the table from the pretend camera.

    head_pos is the spindle nose in machine XYZ; the head is drawn so you can see
    it hiding whatever is under it, as the real one will.
    """
    cam = world.camera
    w, h = cam.size
    img = np.empty((h, w, 3), dtype=np.uint8)
    img[:] = (38, 41, 43)
    tz = world.table_z

    def px(points3):
        return cam.project(points3)

    def flat(points2, z=tz):
        return px([(x, y, z) for x, y in points2])

    _fill(img, flat(world.table), (118, 122, 120))
    (x0, x1), (y0, y1) = world.limits
    for gx in np.arange(math.ceil(x0 / 50.0) * 50.0, x1, 50.0):
        _fill(img, flat([(gx - 0.4, y0), (gx + 0.4, y0), (gx + 0.4, y1), (gx - 0.4, y1)]), (104, 108, 106))
    for gy in np.arange(math.ceil(y0 / 50.0) * 50.0, y1, 50.0):
        _fill(img, flat([(x0, gy - 0.4), (x1, gy - 0.4), (x1, gy + 0.4), (x0, gy + 0.4)]), (104, 108, 106))
    for mx, my in world.marks:
        _fill(img, px(_disc((mx, my), 7.0, tz)), (245, 245, 240))
        _fill(img, px(_disc((mx, my), 4.5, tz)), (20, 20, 20))
        _fill(img, px(_disc((mx, my), 1.6, tz)), (245, 245, 240))
    part = [tuple(p) for p in world.part]
    top = world.part_top
    for i in range(4):                                       # walls, then the top face
        a, b = part[i], part[(i + 1) % 4]
        _fill(img, px([(a[0], a[1], tz), (b[0], b[1], tz), (b[0], b[1], top), (a[0], a[1], top)]),
              (120, 128, 138))
    _fill(img, flat(part, top), (196, 202, 208))
    if head_pos is not None:
        hx, hy, hz = head_pos
        tip = hz - TOOL_LENGTH
        _fill(img, px(_disc((hx, hy), 2.0, tip, 8)), (200, 40, 40))          # stylus ball
        _fill(img, px(_disc((hx, hy), 32.0, hz)), (52, 56, 60))              # spindle nose
        _fill(img, px(_disc((hx, hy + 30.0), 85.0, hz + 120.0)), (64, 70, 76))   # head casting
    return img


class SimCapture(object):
    """Same shape as cam_capture.Capture, fed by render()."""

    def __init__(self, world, machine):
        self.world, self.machine = world, machine
        self._run = False
        self.error = ""
        self._key = None
        self._frame = None
        self._stamp = 0.0

    def start(self):
        self._run = True
        return True

    def stop(self):
        self._run = False

    def latest(self):
        pos = tuple(round(v, 1) for v in self.machine.pos)
        key = (pos, tuple(map(tuple, self.world.part)))
        if key != self._key:
            self._key = key
            self._frame = render(self.world, self.machine.pos)
            self._stamp = time.monotonic()
        return self._frame, self._stamp


class SimMachine(object):
    """Pretend mill.  Understands exactly what the tab sends and nothing else."""

    HIT_TICKS = 4

    def __init__(self, world):
        self.world = world
        self.pos = (world.limits[0][1] - 20.0, world.limits[1][1] - 20.0, 0.0)   # parked back right
        self.calls = []
        self.offsets = []                    # G10 lines the tab "wrote"
        self.aborted = False
        self._busy = 0
        self._result = {}
        self._after = None
        self._next_mark = 0
        self._tapped = False
        self.state = dict(estop=False, enabled=True, homed=(1, 1, 1, 1), idle=True, tool=99,
                          tool_length=TOOL_LENGTH, tool_diameter=TIP_DIAMETER, probe_val=0,
                          probed=(0.0, 0.0, 0.0), probe_tripped=False, aout7=0.0, g5x_index=1,
                          mailbox=True)

    # -- what the tab calls -----------------------------------------------------
    def poll(self):
        if self._busy > 0:
            self._busy -= 1
            if self._busy == 0:
                self.state.update(self._result)
                self.state["idle"] = True
                if self._after is not None:
                    self.pos = self._after
        snap = dict(self.state, pos=tuple(self.pos))
        if not self._tapped:                 # the pretend operator taps the stylus once
            self._tapped = True
            snap["probe_val"] = 1
        return snap

    def abort(self):
        self.aborted = True
        self._busy = 0
        self.state["idle"] = True

    def mdi(self, text):
        self.calls.append(text)
        args = [float(v) for v in re.findall(r"\[([-\d.]+)\]", text)]
        if text.startswith("o<cam_probe_z>"):
            self._probe_z(*args)
        elif text.startswith("o<cam_probe_xy>"):
            self._probe_xy(*args)
        elif text.startswith("G53 G0"):
            words = dict((m[0], float(m[1])) for m in re.findall(r"([XY])([-\d.]+)", text))
            self.pos = (words.get("X", self.pos[0]), words.get("Y", self.pos[1]), self.pos[2])
        elif text.startswith("G10 L2"):
            self.offsets.append(text)
        else:
            raise ValueError("SimMachine was sent something it does not know: %r" % text)

    # -- helpers for the tab's simulate mode --------------------------------------
    def jog_to_next_mark(self):
        """Put the pretend tool tip on the next fiducial, as if you had jogged there."""
        marks = self.world.marks
        x, y = marks[self._next_mark % len(marks)]
        self._next_mark += 1
        self.pos = (x, y, self.world.table_z + TOOL_LENGTH)
        return self.pos

    def park(self):
        self.pos = (self.world.limits[0][1] - 20.0, self.world.limits[1][1] - 20.0, 0.0)

    # -- the two macros, as geometry ----------------------------------------------
    def _begin(self, result, show, after):
        self._result = result
        self._after = after
        self.pos = show
        self.state.update(idle=False, aout7=0.0)
        self._busy = self.HIT_TICKS

    def _probe_z(self, x, y, z_floor, z_clear, f_fast, f_slow, backoff, token):
        w = self.world
        surface = w.part_top if w.inside_part((x, y)) else w.table_z
        nose = surface + TOOL_LENGTH
        result = dict(aout7=0.0, probe_tripped=False)
        if nose >= z_floor - 1e-9:
            result = dict(aout7=token, probe_tripped=True, probed=(x, y, nose))
        self._begin(result, (x, y, max(nose, z_floor)), (x, y, z_clear))

    def _probe_xy(self, sx, sy, dx, dy, travel, z_probe, z_clear, f_fast, f_slow, backoff, token):
        w = self.world
        r = TIP_DIAMETER / 2.0
        start, d = np.array([sx, sy]), np.array([dx, dy])
        result = dict(aout7=0.0, probe_tripped=False)
        show = (sx, sy, z_probe)
        if w.inside_part(start, grow=r):                     # came down on top of the part
            result = dict(aout7=0.0, probe_tripped=True, probed=(sx, sy, w.part_top + TOOL_LENGTH))
        elif z_probe - TOOL_LENGTH < w.part_top:
            for t in np.arange(0.0, travel + 1e-9, 0.002):
                if w.inside_part(start + d * t, grow=r):
                    hit = start + d * t
                    result = dict(aout7=token, probe_tripped=True, probed=(hit[0], hit[1], z_probe))
                    show = (hit[0], hit[1], z_probe)
                    break
        self._begin(result, show, (sx, sy, z_clear))
