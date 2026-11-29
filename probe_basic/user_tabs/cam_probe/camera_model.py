"""Pixel <-> machine maths for camera-assisted probing.  Pure Python + numpy.

Everything is in machine (G53) millimetres.

Two camera mounts are supported:

HEAD camera (bolted to the Z axis, Datron style).  A pixel maps to an offset
from the spindle centreline:

    xy = spindle_xy + c + M1 @ (p - p0) * (D / D1)

    M1  2x2  mm per pixel at the first calibration height
    p0  nadir pixel: the point straight under the lens (parallax centre)
    c   camera-axis offset from the spindle, mm
    D   lens-to-surface distance.  It changes with head Z and surface height:
        D = D1 + (head_z - head_z1) - (surface_z - surface_z_cal)

    Calibrated by looking at ONE target of known machine XY from several head
    positions at TWO head heights (fit_head_camera).  Two heights are what
    make D1 and p0 observable.  No fiducials on the table.

FIXED camera (bolted to the enclosure, looking down at the table).  This is
what the CAMERA PROBE tab uses.  Marks on the table at known machine XY
(fiducials) are clicked once (fit_fixed_camera):

    undistort   u = centre + (p - centre) * (1 + k1 * r^2)     one lens term,
                fitted when there are 7 or more marks
    table XY    = H @ u                                         homography
    parallax    a surface h above the table is seen shifted away from the
                point under the lens; corrected with the camera position

    The camera position (point under the lens, and its height) is worked out
    from the homography itself when the camera is tilted enough to show it.
    The point under the lens is worked out from the homography when the camera
    is tilted enough to show it, else the middle of the picture is used.  The
    height is always the tape-measured one (see fit_fixed_camera).

"surface_z" is always the machine Z of the surface itself:
    surface_z = machine Z when a tool tip touches it - that tool's length.
"""

import json

import numpy as np

MIN_POINTS_PER_HEIGHT = 4
MAX_FIT_RESIDUAL_MM = 0.5     # calibration is refused above this RMS


class CalibrationError(ValueError):
    pass


def _as_pts(a, n=2):
    a = np.asarray(a, dtype=float)
    if a.ndim != 2 or a.shape[1] != n:
        raise CalibrationError("expected an N x %d list of points" % n)
    return a


def fit_affine(px, mm):
    """Least-squares mm = M @ px + t.  Returns M (2x2), t (2,), rms residual (mm)."""
    px, mm = _as_pts(px), _as_pts(mm)
    if len(px) != len(mm) or len(px) < 3:
        raise CalibrationError("need at least 3 point pairs")
    A = np.hstack([px, np.ones((len(px), 1))])
    if np.linalg.matrix_rank(A, tol=1e-6) < 3:
        raise CalibrationError("points are on one line: spread them out in both directions")
    sol, _, _, _ = np.linalg.lstsq(A, mm, rcond=None)
    M, t = sol[:2].T, sol[2]
    res = mm - (px @ M.T + t)
    return M, t, float(np.sqrt((res ** 2).sum(1).mean()))


def fit_homography(px, mm):
    """Normalised DLT.  Returns H (3x3, mm ~ H @ px) and rms residual (mm)."""
    px, mm = _as_pts(px), _as_pts(mm)
    if len(px) != len(mm) or len(px) < 4:
        raise CalibrationError("need at least 4 point pairs")

    def norm(p):
        c = p.mean(0)
        s = np.sqrt(2) / max(np.sqrt(((p - c) ** 2).sum(1)).mean(), 1e-9)
        T = np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1.0]])
        return (p - c) * s, T

    a, Ta = norm(px)
    b, Tb = norm(mm)
    rows = []
    for (x, y), (u, v) in zip(a, b):
        rows.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        rows.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    _, s, vt = np.linalg.svd(np.asarray(rows))
    if s[-2] < 1e-9:
        raise CalibrationError("points are degenerate (3 or more on one line?)")
    H = np.linalg.inv(Tb) @ vt[-1].reshape(3, 3) @ Ta
    H = H / H[2, 2]
    res = mm - _apply_h(H, px)
    return H, float(np.sqrt((res ** 2).sum(1).mean()))


def _apply_h(H, p):
    p = np.atleast_2d(np.asarray(p, dtype=float))
    q = np.hstack([p, np.ones((len(p), 1))]) @ np.asarray(H).T
    return q[:, :2] / q[:, 2:3]


def undistort(p, d):
    """Camera pixel -> ideal (straight-line) pixel.  d holds k1, image_center, norm."""
    k1 = d.get("k1", 0.0)
    p = np.asarray(p, dtype=float)
    if not k1:
        return p
    c = np.asarray(d["image_center"], dtype=float)
    v = p - c
    r2 = (v ** 2).sum(-1, keepdims=True) / d["norm"] ** 2
    return c + v * (1.0 + k1 * r2)


def distort(u, d):
    """Ideal pixel -> camera pixel (inverse of undistort, by iteration)."""
    k1 = d.get("k1", 0.0)
    u = np.asarray(u, dtype=float)
    if not k1:
        return u
    c = np.asarray(d["image_center"], dtype=float)
    target = u - c
    v = target.copy()
    for _ in range(30):
        r2 = (v ** 2).sum(-1, keepdims=True) / d["norm"] ** 2
        v = target / (1.0 + k1 * r2)
    return c + v


def camera_position(H, image_center):
    """Where the lens is, from a pixel->table homography.

    Returns (xy under the lens, height above the table, tilt in degrees), or None
    when the view is too close to straight-down for the homography to say.
    Assumes square pixels and the lens axis through the image centre.
    """
    c = np.asarray(image_center, dtype=float)
    shift = np.array([[1, 0, -c[0]], [0, 1, -c[1]], [0, 0, 1.0]])
    G = shift @ np.linalg.inv(np.asarray(H, dtype=float))        # table -> centred pixel
    G = G / np.linalg.norm(G[:2, 0])
    (a1, a2, _), (b1, b2, _), (c1, c2, _) = G
    n = np.array([-(a1 * a2 + b1 * b2), (a2 * a2 + b2 * b2) - (a1 * a1 + b1 * b1)])
    den = np.array([c1 * c2, c1 * c1 - c2 * c2])
    if (den ** 2).sum() < 1e-18:
        return None
    f2 = float(n @ den / (den @ den))
    if not np.isfinite(f2) or f2 <= 0:
        return None
    f = np.sqrt(f2)
    Kinv = np.diag([1.0 / f, 1.0 / f, 1.0])
    B = Kinv @ G
    lam = (np.linalg.norm(B[:, 0]) + np.linalg.norm(B[:, 1])) / 2.0
    if B[2, 2] < 0:                       # table origin must be in front of the lens
        lam = -lam
    r1, r2, t = B[:, 0] / lam, B[:, 1] / lam, B[:, 2] / lam
    r3 = np.cross(r1, r2)
    R = np.column_stack([r1, r2, r3])
    C = -R.T @ t
    tilt = float(np.degrees(np.arccos(min(1.0, abs(r3[2]) / np.linalg.norm(r3)))))
    width = 2.0 * c[0]
    if tilt < 3.0 or not 0.3 * width < f < 5.0 * width or abs(C[2]) < 50.0:
        return None
    return C[:2], float(abs(C[2])), tilt


class CameraModel(object):
    """One calibrated camera.  Build with fit_head_camera / fit_fixed_camera / load."""

    def __init__(self, d):
        self.d = dict(d)
        self.kind = d["kind"]
        if self.kind not in ("head", "fixed"):
            raise CalibrationError("unknown camera kind %r" % self.kind)

    # -- persistence ---------------------------------------------------------
    def save(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.d, fh, indent=1, sort_keys=True)

    @staticmethod
    def load(path):
        with open(path, "r", encoding="utf-8") as fh:
            return CameraModel(json.load(fh))

    # -- geometry ------------------------------------------------------------
    def distance(self, head_z, surface_z):
        """Lens-to-surface distance in mm (head camera)."""
        d = self.d
        return d["D1"] + (head_z - d["head_z1"]) - (surface_z - d["surface_z_cal"])

    def pixel_to_machine(self, pixel, spindle_xy=(0.0, 0.0), head_z=None, surface_z=None):
        """Machine XY of the surface point seen at `pixel`."""
        d = self.d
        p = np.asarray(pixel, dtype=float)
        if self.kind == "head":
            if head_z is None or surface_z is None:
                raise CalibrationError("head camera needs head_z and surface_z")
            D = self.distance(head_z, surface_z)
            if D <= 1.0:
                raise CalibrationError("surface is at or above the lens (distance %.1f mm)" % D)
            off = np.asarray(d["c"]) + np.asarray(d["M1"]) @ (p - np.asarray(d["p0"])) * (D / d["D1"])
            return np.asarray(spindle_xy, dtype=float) + off
        xy = _apply_h(d["H"], undistort(p, d))[0]
        h = (surface_z - d["table_z"]) if surface_z is not None else 0.0
        if h >= d["cam_height"] - 1.0:
            raise CalibrationError("surface is at or above the camera")
        if abs(h) > 1e-9:
            cam = np.asarray(d["cam_xy"])
            xy = cam + (xy - cam) * (d["cam_height"] - h) / d["cam_height"]
        return xy

    def machine_to_pixel(self, xy, spindle_xy=(0.0, 0.0), head_z=None, surface_z=None):
        """Inverse of pixel_to_machine (for drawing overlays)."""
        d = self.d
        xy = np.asarray(xy, dtype=float)
        if self.kind == "head":
            D = self.distance(head_z, surface_z)
            off = xy - np.asarray(spindle_xy, dtype=float) - np.asarray(d["c"])
            return np.asarray(d["p0"]) + np.linalg.solve(np.asarray(d["M1"]), off) * (d["D1"] / D)
        h = (surface_z - d["table_z"]) if surface_z is not None else 0.0
        if abs(h) > 1e-9:
            cam = np.asarray(d["cam_xy"])
            xy = cam + (xy - cam) * d["cam_height"] / (d["cam_height"] - h)
        return distort(_apply_h(np.linalg.inv(np.asarray(d["H"])), xy)[0], d)

    def spindle_xy_to_center(self, target_xy, pixel, head_z, surface_z):
        """Where the spindle must be so `target_xy` appears at `pixel` (head camera)."""
        zero = self.pixel_to_machine(pixel, (0.0, 0.0), head_z, surface_z)
        return np.asarray(target_xy, dtype=float) - zero

    def mm_per_pixel(self, head_z=None, surface_z=None):
        d = self.d
        if self.kind == "head":
            M = np.asarray(d["M1"]) * (self.distance(head_z, surface_z) / d["D1"])
        else:
            c = np.asarray(d.get("image_center", [960.0, 540.0]))
            M = np.array([_apply_h(d["H"], c + np.asarray(e, float))[0] - _apply_h(d["H"], c)[0]
                          for e in ((1, 0), (0, 1))]).T
        return float(np.sqrt(abs(np.linalg.det(M))))


def fit_head_camera(target_xy, target_surface_z, shots):
    """Calibrate a head-mounted camera from one target seen at two head heights.

    target_xy          machine XY of the target (e.g. where a spot drill made its dimple)
    target_surface_z   machine Z of the surface the target is on
    shots              list of dicts: spindle_xy (x, y), head_z, pixel (u, v)
                       at least 4 per height, exactly two distinct heights
    """
    heights = sorted(set(round(float(s["head_z"]), 3) for s in shots))
    if len(heights) != 2:
        raise CalibrationError("need shots at exactly two head heights, got %d" % len(heights))
    if heights[1] - heights[0] < 5.0:
        raise CalibrationError("the two heights must be at least 5 mm apart")
    target = np.asarray(target_xy, dtype=float)
    fits = []
    for h in heights:
        grp = [s for s in shots if abs(s["head_z"] - h) < 1e-3]
        if len(grp) < MIN_POINTS_PER_HEIGHT:
            raise CalibrationError("need at least %d shots at head Z %.3f" % (MIN_POINTS_PER_HEIGHT, h))
        px = [s["pixel"] for s in grp]
        mm = [target - np.asarray(s["spindle_xy"], dtype=float) for s in grp]
        M, t, rms = fit_affine(px, mm)
        if rms > MAX_FIT_RESIDUAL_MM:
            raise CalibrationError("clicks at head Z %.1f disagree by %.2f mm rms: redo them" % (h, rms))
        fits.append((M, t, rms))
    (M1, t1, r1), (M2, t2, r2) = fits
    if np.linalg.det(M1) * np.linalg.det(M2) <= 0:
        raise CalibrationError("image flipped between heights: bad clicks")
    ratio = float((M1 * M2).sum() / (M1 * M1).sum())       # D2 / D1
    if ratio <= 1.02:
        raise CalibrationError("no scale change between the two heights (ratio %.3f): "
                               "is the camera really on the head?" % ratio)
    D1 = (heights[1] - heights[0]) / (ratio - 1.0)
    dM = M2 - M1
    if abs(np.linalg.det(dM)) < 1e-12:
        raise CalibrationError("cannot find the lens axis: heights too close")
    p0 = np.linalg.solve(dM, t1 - t2)
    c = t1 + M1 @ p0
    return CameraModel(dict(
        kind="head", M1=M1.tolist(), p0=p0.tolist(), c=c.tolist(), D1=float(D1),
        head_z1=float(heights[0]), surface_z_cal=float(target_surface_z),
        rms_mm=[r1, r2], n_shots=len(shots)))


def _fit_k1(px, mm, center, norm):
    """Best single radial term: the one that makes the marks fit a homography."""
    def cost(k1):
        d = dict(k1=k1, image_center=center, norm=norm)
        try:
            return fit_homography(undistort(px, d), mm)[1]
        except CalibrationError:
            return 1e9
    lo, hi = -0.4, 0.4
    g = (np.sqrt(5.0) - 1.0) / 2.0
    a, b = hi - g * (hi - lo), lo + g * (hi - lo)
    fa, fb = cost(a), cost(b)
    for _ in range(48):
        if fa < fb:
            hi, b, fb = b, a, fa
            a = hi - g * (hi - lo)
            fa = cost(a)
        else:
            lo, a, fa = a, b, fb
            b = lo + g * (hi - lo)
            fb = cost(b)
    return float((lo + hi) / 2.0)


MIN_MARKS = 4
MARKS_FOR_LENS_TERM = 7
MIN_MARK_SPAN_MM = 80.0


def fit_fixed_camera(pixels, table_xy, table_z, cam_height, image_size=(1920, 1080)):
    """Calibrate a fixed overhead camera from marks of known machine XY on the table.

    pixels      where each mark was clicked in the picture
    table_xy    machine XY of each mark (tool tip touched to it)
    table_z     machine Z of the table surface the marks are on
    cam_height  tape-measured lens height above the table, mm.  10 mm either
                way is fine: it only corrects for the part being above the table.
    """
    px, mm = _as_pts(pixels), _as_pts(table_xy)
    if len(px) != len(mm) or len(px) < MIN_MARKS:
        raise CalibrationError("need at least %d marks, 9 in a 3 x 3 grid is best" % MIN_MARKS)
    span = mm.max(0) - mm.min(0)
    if span.min() < MIN_MARK_SPAN_MM:
        raise CalibrationError("marks are too close together: spread them at least %d mm in X "
                               "and in Y" % MIN_MARK_SPAN_MM)
    center = [image_size[0] / 2.0, image_size[1] / 2.0]
    norm = float(np.hypot(center[0], center[1]))
    k1 = _fit_k1(px, mm, center, norm) if len(px) >= MARKS_FOR_LENS_TERM else 0.0
    lens = dict(k1=k1, image_center=center, norm=norm)
    H, rms = fit_homography(undistort(px, lens), mm)
    # How well can a person click?  About 2 pixels.  So the limit follows the
    # picture scale; a mark clicked out of order misses by tens of millimetres.
    c0 = np.asarray(center)
    scale = float(np.sqrt(abs(np.linalg.det(np.array(
        [_apply_h(H, c0 + e)[0] - _apply_h(H, c0)[0] for e in (np.array([1.0, 0.0]), np.array([0.0, 1.0]))])))))
    limit = max(2 * MAX_FIT_RESIDUAL_MM, 2.5 * scale)
    if rms > limit:
        raise CalibrationError("marks disagree by %.1f mm rms (limit %.1f): one was clicked or "
                               "touched wrongly" % (rms, limit))
    worst = float(np.abs(mm - _apply_h(H, undistort(px, lens))).max())
    if cam_height is None or cam_height <= 50:
        raise CalibrationError("enter the camera height above the table in mm (tape measure)")
    # Height: always the tape.  The homography can work it out too, but a 1 pixel
    # click error moves that answer by 10 % when the camera is nearly level.
    # Point under the lens: from the homography when the tilt is big enough to
    # show it, otherwise the middle of the picture.
    height = float(cam_height)
    pos = camera_position(H, center)
    if pos is not None:
        cam_xy, tilt, source = pos[0], pos[2], "tilt"
    else:
        cam_xy, tilt, source = _apply_h(H, center)[0], 0.0, "centre"
    return CameraModel(dict(
        kind="fixed", H=H.tolist(), k1=k1, image_center=center, norm=norm,
        table_z=float(table_z), cam_height=float(height), cam_xy=np.asarray(cam_xy).tolist(),
        tilt_deg=tilt, position_from=source, rms_mm=[rms], worst_mm=worst, n_shots=len(px),
        marks=mm.tolist()))
