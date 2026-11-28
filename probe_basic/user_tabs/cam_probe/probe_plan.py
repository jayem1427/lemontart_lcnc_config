"""Turn a shape drawn on the camera image into probe moves, and probe hits
into a work offset.  Pure Python + numpy, machine (G53) millimetres.

The camera only AIMS the probe.  Accuracy comes from the hits, so the drawn
shape may be a few millimetres off: `clearance` is how far outside the drawn
edge each probe starts, `overtravel` how far past it the probe may search.

A ProbeMove starts outside the part and moves toward it.  The solver gets the
spindle position at each trip.  The stylus centre is then one effective radius
(Probe Basic's: tool-table diameter / 2 - calibration offset #3032) away from
the face along the face's TRUE normal, which is only known after the fit.  So
the fit is done on the stylus centres and the radius is taken off afterwards;
compensating along the probing direction would add a cosine error on a
rotated part.
"""

import math

import numpy as np

MIN_SIDE_MM = 6.0             # shorter than this cannot be probed reliably
TWO_POINT_SIDE_MM = 16.0      # sides at least this long get two hits
MAX_SQUARENESS_DEG = 2.0      # opposite/adjacent sides disagreeing more = bad hit
MIN_CLEARANCE_MM = 3.0


class PlanError(ValueError):
    pass


class ProbeMove(object):
    def __init__(self, start, direction, travel, group, label):
        self.start = np.asarray(start, dtype=float)       # spindle XY to start from
        self.direction = np.asarray(direction, dtype=float)   # unit vector toward the part
        self.travel = float(travel)                       # max search distance
        self.group = group                                # side index, or 0 for a circle
        self.label = label

    @property
    def end(self):
        return self.start + self.direction * self.travel

    def __repr__(self):
        return "ProbeMove(%s start=(%.2f, %.2f) dir=(%.2f, %.2f) travel=%.1f)" % (
            self.label, self.start[0], self.start[1], self.direction[0], self.direction[1], self.travel)


def _check_reach(moves, limits, margin=2.0):
    """limits = ((xmin, xmax), (ymin, ymax)) soft limits.  Every start and end must be inside."""
    if limits is None:
        return
    for m in moves:
        for p in (m.start, m.end):
            for k, name in ((0, "X"), (1, "Y")):
                lo, hi = limits[k]
                if not (lo + margin <= p[k] <= hi - margin):
                    raise PlanError("%s would take %s to %.1f, outside the soft limits "
                                    "(%.0f to %.0f)" % (m.label, name, p[k], lo, hi))


def _check_distances(clearance, overtravel, stylus_radius):
    if clearance < max(MIN_CLEARANCE_MM, stylus_radius + 1.0):
        raise PlanError("clearance must be at least %.1f mm" % max(MIN_CLEARANCE_MM, stylus_radius + 1.0))
    if overtravel < 1.0:
        raise PlanError("overtravel must be at least 1 mm")


def order_quad(corners):
    """Four corner points in any order -> counter-clockwise, convexity checked."""
    c = np.asarray(corners, dtype=float)
    if c.shape != (4, 2):
        raise PlanError("a rectangle needs four corners")
    mid = c.mean(0)
    c = c[np.argsort(np.arctan2(c[:, 1] - mid[1], c[:, 0] - mid[0]))]
    cross = []
    for i in range(4):
        a, b, d = c[i], c[(i + 1) % 4], c[(i + 2) % 4]
        cross.append((b[0] - a[0]) * (d[1] - b[1]) - (b[1] - a[1]) * (d[0] - b[0]))
    if min(cross) <= 1e-9:
        raise PlanError("the drawn shape is not a convex four-sided outline")
    return c


def plan_rectangle(corners, clearance=8.0, overtravel=8.0, stylus_radius=1.0, limits=None):
    """Probe moves for a four-sided part outline (any rotation)."""
    _check_distances(clearance, overtravel, stylus_radius)
    c = order_quad(corners)
    mid = c.mean(0)
    moves = []
    for i in range(4):
        a, b = c[i], c[(i + 1) % 4]
        length = float(np.linalg.norm(b - a))
        if length < MIN_SIDE_MM:
            raise PlanError("side %d is only %.1f mm long: too short to probe" % (i + 1, length))
        along = (b - a) / length
        normal = np.array([along[1], -along[0]])            # outward for a CCW outline
        if np.dot(normal, (a + b) / 2 - mid) < 0:
            normal = -normal
        fractions = (0.25, 0.75) if length >= TWO_POINT_SIDE_MM else (0.5,)
        for k, f in enumerate(fractions):
            edge_pt = a + along * length * f
            moves.append(ProbeMove(edge_pt + normal * clearance, -normal, clearance + overtravel,
                                   i, "side %d hit %d" % (i + 1, k + 1)))
    _check_reach(moves, limits)
    return moves


def plan_circle(center, radius, n=4, clearance=8.0, overtravel=8.0, stylus_radius=1.0,
                start_angle_deg=45.0, limits=None):
    """Probe moves around the outside of a round boss.  Default angles miss the X/Y extremes
    so a round part in a vise is not probed where the jaws are."""
    _check_distances(clearance, overtravel, stylus_radius)
    if radius < MIN_SIDE_MM / 2:
        raise PlanError("circle is too small to probe")
    if n < 3:
        raise PlanError("a circle needs at least 3 hits")
    center = np.asarray(center, dtype=float)
    moves = []
    for k in range(n):
        a = math.radians(start_angle_deg + 360.0 * k / n)
        out = np.array([math.cos(a), math.sin(a)])
        moves.append(ProbeMove(center + out * (radius + clearance), -out, clearance + overtravel,
                               0, "hit %d" % (k + 1)))
    _check_reach(moves, limits)
    return moves


def _centres(moves, trips):
    """Stylus-centre XY at each trip."""
    if len(moves) != len(trips):
        raise PlanError("got %d hits for %d probe moves" % (len(trips), len(moves)))
    return [np.asarray(t, dtype=float)[:2] for t in trips]


def solve_rectangle(moves, trips, stylus_radius):
    """Returns dict: center, angle_deg (-45..45, of the side nearest +X), size (along, across),
    corners (CCW from the one nearest the -X -Y end in the part frame), squareness_deg."""
    pts = _centres(moves, trips)
    sides = {}
    for m, p in zip(moves, pts):
        sides.setdefault(m.group, []).append((m, p))
    if sorted(sides) != [0, 1, 2, 3]:
        raise PlanError("need hits on all four sides")
    # each two-hit side gives a direction; fold all onto one 90 degree period
    votes = []
    for g, lst in sides.items():
        if len(lst) == 2:
            d = lst[1][1] - lst[0][1]
            base = float(np.linalg.norm(d))
            if base < 1.0:
                raise PlanError("the two hits on side %d landed on the same spot" % (g + 1))
            votes.append((math.atan2(d[1], d[0]), base))
    if not votes:
        raise PlanError("no side is long enough to measure rotation")
    ref = votes[0][0]
    folded = []
    for ang, w in votes:
        delta = (ang - ref + math.pi / 4) % (math.pi / 2) - math.pi / 4
        folded.append((delta, w))
    squareness = math.degrees(max(abs(d) for d, _ in folded))
    if squareness > MAX_SQUARENESS_DEG:
        raise PlanError("sides disagree by %.1f deg: not a rectangle, or a hit landed on a chip "
                        "or a clamp" % squareness)
    theta = ref + sum(d * w for d, w in folded) / sum(w for _, w in folded)
    theta = (theta + math.pi / 4) % (math.pi / 2) - math.pi / 4      # -45..45 deg
    u = np.array([math.cos(theta), math.sin(theta)])
    v = np.array([-u[1], u[0]])
    lo_hi = {}
    for g, lst in sides.items():
        n = -lst[0][0].direction                      # outward normal of this side
        axis = u if abs(np.dot(n, u)) > abs(np.dot(n, v)) else v
        key = ("u" if axis is u else "v", 1 if np.dot(n, axis) > 0 else -1)
        if key in lo_hi:
            raise PlanError("two sides face the same way: redraw the outline")
        # stylus centres sit one radius outside the face, along the fitted normal
        lo_hi[key] = float(np.mean([np.dot(p, axis) for _, p in lst])) - key[1] * stylus_radius
    if len(lo_hi) != 4:
        raise PlanError("could not match the hits to four sides")
    u0, u1, v0, v1 = lo_hi[("u", -1)], lo_hi[("u", 1)], lo_hi[("v", -1)], lo_hi[("v", 1)]
    if u1 - u0 < 1.0 or v1 - v0 < 1.0:
        raise PlanError("measured size is zero or negative: hits are inconsistent")
    center = u * (u0 + u1) / 2 + v * (v0 + v1) / 2
    corners = [u * a + v * b for a, b in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
    return dict(center=center, angle_deg=math.degrees(theta), size=(u1 - u0, v1 - v0),
                corners=corners, squareness_deg=squareness, trips=pts)


def solve_circle(moves, trips, stylus_radius, max_residual=0.3):
    """Least-squares circle through the stylus centres, minus the stylus radius.
    Returns center, diameter, residual."""
    pts = np.asarray(_centres(moves, trips))        # these lie on a circle of radius r + stylus
    A = np.hstack([2 * pts, np.ones((len(pts), 1))])
    b = (pts ** 2).sum(1)
    sol, _, rank, _ = np.linalg.lstsq(A, b, rcond=None)
    if rank < 3:
        raise PlanError("hits are on one line: cannot fit a circle")
    center = sol[:2]
    r2 = sol[2] + center @ center
    if r2 <= 0:
        raise PlanError("hits do not describe a circle")
    r = math.sqrt(r2) - stylus_radius
    if r <= 0:
        raise PlanError("hits do not describe a circle")
    resid = float(np.abs(np.linalg.norm(pts - center, axis=1) - r - stylus_radius).max())
    if len(pts) > 3 and resid > max_residual:
        raise PlanError("hits are %.2f mm off a true circle: not round, or a hit landed on "
                        "something else" % resid)
    return dict(center=center, diameter=2 * r, residual=resid, trips=list(pts))


ORIGINS = ("center", "corner -X -Y", "corner +X -Y", "corner +X +Y", "corner -X +Y")


def origin_point(rect, which):
    """Machine XY of the chosen origin on a solved rectangle (corners are in the part frame)."""
    if which == "center":
        return np.asarray(rect["center"])
    if which not in ORIGINS:
        raise PlanError("unknown origin %r" % which)
    return np.asarray(rect["corners"][ORIGINS.index(which) - 1])


def wcs_z(probed_machine_z, tool_length):
    """G5x Z that makes the touched surface Z0.  tool_length = active tool offset Z (G43)."""
    return float(probed_machine_z) - float(tool_length)


def g10_line(wcs_index, xy=None, z=None, angle_deg=None):
    """The MDI line that writes the offset.  wcs_index 1 = G54 ... 9 = G59.3."""
    if not 1 <= int(wcs_index) <= 9:
        raise PlanError("work offset must be G54 to G59.3")
    words = ["G10 L2 P%d" % int(wcs_index)]
    if xy is not None:
        words += ["X%.4f" % xy[0], "Y%.4f" % xy[1]]
    if z is not None:
        words.append("Z%.4f" % z)
    if angle_deg is not None:
        words.append("R%.4f" % angle_deg)
    if len(words) == 1:
        raise PlanError("nothing to write")
    return " ".join(words)
