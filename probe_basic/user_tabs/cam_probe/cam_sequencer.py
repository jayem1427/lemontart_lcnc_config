"""Runs a camera-probe job one hit at a time.  No Qt, no linuxcnc import.

The tab owns a `machine` adapter (machine.py on the mill, a simulator in the
tests) and calls Sequencer.tick() from a QTimer.  Each hit is one MDI call of
cam_probe_z.ngc / cam_probe_xy.ngc.  After every hit the result is checked
three ways before it is believed:

  1. the macro wrote this hit's token to M68 E7 (it only does that at the end
     of a clean hit, and zeroes it at the start),
  2. linuxcnc reports the probe tripped,
  3. the trip position lies on the line that was planned.

Anything else stops the job.  Nothing is written to a work offset here: the
tab shows the result and the operator presses SET.
"""

import math
import time

import numpy as np

import probe_plan as pp

IDLE, RUNNING, DONE, FAILED = "idle", "running", "done", "failed"

DEFAULTS = dict(
    probe_tool=99,
    fast_feed=400.0,          # mm/min, XY touches and short descents
    z_fast_feed=900.0,        # first long descent from the top
    slow_feed=50.0,
    backoff=1.0,
    clearance=8.0,            # start this far outside the drawn edge
    overtravel=8.0,           # search this far past it
    depth=3.0,                # stylus tip this far below the part top
    travel_clear=15.0,        # travel this far above the part top between hits
    floor_z=None,             # lowest machine Z the stylus TIP may reach (table top + margin)
    max_part_height=150.0,    # Z touch searches down to floor_z, never further than this below the nose start
    hit_timeout_s=120.0,
    wcs=1, origin="center", set_z=True, set_rotation=True,
    limits=((-254.0, 370.0), (-254.0, 308.0)),
    view_z=0.0,               # nose Z for looking through the camera (click-to-move needs this height)
)

LINE_TOL = 0.3      # mm a trip may sit off its planned line
Z_TOL = 0.1


class JobError(Exception):
    pass


def preflight(snap, s):
    """Reasons the machine cannot probe right now (empty list = go)."""
    bad = []
    if snap.get("estop"):
        bad.append("machine is in E-stop")
    if not snap.get("enabled"):
        bad.append("machine is off")
    if not all(snap.get("homed", (0, 0, 0))[:3]):
        bad.append("home X, Y and Z first")
    if not snap.get("idle"):
        bad.append("a program or MDI command is running")
    if snap.get("tool") != s["probe_tool"]:
        bad.append("load the touch probe (T%d) first" % s["probe_tool"])
    elif snap.get("tool_length", 0.0) <= 1.0:
        bad.append("T%d has no length in the tool table" % s["probe_tool"])
    elif snap.get("tool_diameter", 0.0) <= 0.2:
        bad.append("T%d has no tip diameter in the tool table" % s["probe_tool"])
    if snap.get("probe_val"):
        bad.append("the probe input is already on (unplugged or touching something)")
    if s.get("floor_z") is None:
        bad.append("teach the table height first (SET TABLE)")
    return bad


def stylus_radius(snap, cal_offset):
    """Probe Basic's effective radius: tip diameter / 2 - calibration offset (#3032)."""
    return snap["tool_diameter"] / 2.0 - cal_offset


def fmt(v):
    return "%.4f" % (float(v) + 0.0)


def z_call(xy, z_floor_nose, z_clear_nose, s, token, fast=None):
    args = [xy[0], xy[1], z_floor_nose, z_clear_nose, fast or s["z_fast_feed"], s["slow_feed"],
            s["backoff"], token]
    return "o<cam_probe_z> call " + " ".join("[%s]" % fmt(a) for a in args)


def xy_call(move, z_probe_nose, z_clear_nose, s, token):
    args = [move.start[0], move.start[1], move.direction[0], move.direction[1], move.travel,
            z_probe_nose, z_clear_nose, s["fast_feed"], s["slow_feed"], s["backoff"], token]
    return "o<cam_probe_xy> call " + " ".join("[%s]" % fmt(a) for a in args)


def probe_heights(surface_z, tool_length, tip_radius, s):
    """(nose Z while probing a wall, nose Z for travel) for a part whose top is at surface_z."""
    floor = s["floor_z"]
    tip = max(surface_z - s["depth"], floor)
    if surface_z - tip < tip_radius + 0.2:
        raise JobError("part is too thin to probe on its edge: the top is only %.1f mm above the "
                       "table limit, the stylus needs %.1f mm" % (surface_z - floor, tip_radius + 0.2))
    z_probe = tip + tool_length
    z_clear = min(0.0, surface_z + s["travel_clear"] + tool_length)
    if z_probe > z_clear - 1.0:
        raise JobError("no room above the part: probing height is within 1 mm of machine Z0")
    return z_probe, z_clear


class Sequencer(object):
    """job = dict(shape='rect'|'circle', outline=callable(surface_z) -> corners | (center, radius),
                  z_point=callable(surface_z) -> xy or None to skip the Z touch (then surface_z given),
                  surface_z=float or None)
       or   dict(shape='z_only', z_point=callable -> xy, z_floor_tip=lowest tip Z to search to)
            one touch straight down; used to teach the table height (no floor_z needed)."""

    def __init__(self, machine, settings, cal_offset=0.0, clock=time.monotonic):
        self.m = machine
        self.s = dict(DEFAULTS, **settings)
        self.cal_offset = cal_offset
        self.clock = clock
        self.state = IDLE
        self.message = ""
        self.result = None
        self.moves = []
        self.trips = []
        self._token = 100
        self._pending = None

    # -- public --------------------------------------------------------------
    def start(self, job):
        """Checks the machine, then sends the first hit.  Raises JobError (state stays
        idle, nothing sent) if the job cannot start."""
        if self.state == RUNNING:
            raise JobError("already probing")
        try:
            self._start(job)
        except (JobError, pp.PlanError) as exc:
            self.state, self._pending = IDLE, None
            raise JobError(str(exc))

    def _start(self, job):
        snap = self.m.poll()
        z_only = job.get("shape") == "z_only"
        bad = preflight(snap, dict(self.s, floor_z=0.0) if z_only else self.s)
        if not snap.get("mailbox", True):
            bad.append("motion has no analog-out-07: this branch needs num_aio=8 in ethercat_mill.hal")
        if bad:
            raise JobError(bad[0])
        self.job = job
        self.result, self.moves, self.trips = None, [], []
        self.tool_length = snap["tool_length"]
        self.radius = stylus_radius(snap, self.cal_offset)
        if self.radius <= 0.1:
            raise JobError("stylus radius works out to %.3f mm: check the tool table and #3032" % self.radius)
        self.surface_z = job.get("surface_z")
        self.state = RUNNING
        self._queue = []
        if job.get("z_point") is not None:
            floor_tip = job["z_floor_tip"] if z_only else self.s["floor_z"]
            guess = self.surface_z if self.surface_z is not None else floor_tip
            xy = np.asarray(job["z_point"](guess), dtype=float)
            self._check_xy(xy, "Z touch point")
            floor_nose = floor_tip + self.tool_length
            if floor_nose > -1.0:
                self.state = IDLE
                raise JobError("Z search limit is above machine Z0")
            self._send("z", z_call(xy, floor_nose, 0.0, self.s, self._next_token()),
                       dict(xy=xy, z_min=floor_nose))
        else:
            try:
                if self.surface_z is None:
                    raise JobError("no surface height: probe Z or enter it")
                self._plan_xy()
                self._send_next()
            except (JobError, pp.PlanError):
                self.state = IDLE
                raise

    def stop(self, why="stopped"):
        if self.state == RUNNING:
            self.m.abort()
            self._fail(why)

    def tick(self):
        if self.state != RUNNING or self._pending is None:
            return self.state
        snap = self.m.poll()
        p = self._pending
        if snap.get("estop") or not snap.get("enabled"):
            return self._fail("machine went off during probing")
        if not p["seen_busy"]:
            if not snap.get("idle"):
                p["seen_busy"] = True
            elif snap.get("aout7") == p["token"]:
                p["seen_busy"] = True          # finished between two ticks
            elif self.clock() - p["t0"] > 3.0:
                return self._fail("the probe macro did not start (check the MDI error)")
            else:
                return self.state
        if not snap.get("idle"):
            if self.clock() - p["t0"] > self.s["hit_timeout_s"]:
                self.m.abort()
                return self._fail("hit timed out")
            return self.state
        # macro finished: believe it only if all three checks pass
        if snap.get("aout7") != p["token"]:
            return self._fail("probe hit failed (see the message on screen)")
        if not snap.get("probe_tripped"):
            return self._fail("macro finished but no trip was recorded")
        trip = np.asarray(snap["probed"], dtype=float)[:3]
        self._pending = None
        try:
            if p["kind"] == "z":
                self._accept_z(trip, p)
            else:
                self._accept_xy(trip, p)
            self._send_next()
        except (JobError, pp.PlanError) as exc:
            self._fail(str(exc))
        return self.state

    def progress(self):
        has_z = self.job.get("z_point") is not None
        total = (len(self.moves) or (0 if self.job["shape"] == "z_only" else 8)) + (1 if has_z else 0)
        done = len(self.trips) + (1 if (has_z and self.surface_z is not None and self._pending is None
                                        or has_z and self.moves) else 0)
        return done, total

    # -- internals -----------------------------------------------------------
    def _next_token(self):
        self._token = self._token + 1 if self._token < 9000 else 101
        return self._token

    def _fail(self, why):
        self.state, self.message, self._pending = FAILED, why, None
        return self.state

    def _check_xy(self, xy, what):
        for k, name in ((0, "X"), (1, "Y")):
            lo, hi = self.s["limits"][k]
            if not lo + 2 <= xy[k] <= hi - 2:
                raise JobError("%s is outside the soft limits in %s" % (what, name))

    def _send(self, kind, text, extra):
        token = self._token
        self._pending = dict(kind=kind, token=token, t0=self.clock(), seen_busy=False, **extra)
        self.m.mdi(text)

    def _accept_z(self, trip, p):
        if np.linalg.norm(trip[:2] - p["xy"]) > LINE_TOL:
            raise JobError("Z touch tripped %.2f mm away from where it was sent" %
                           np.linalg.norm(trip[:2] - p["xy"]))
        if not p["z_min"] - Z_TOL <= trip[2] <= 0.0:
            raise JobError("Z touch tripped outside its search range")
        self.surface_z = float(trip[2] - self.tool_length)
        if self.job["shape"] != "z_only":
            self._plan_xy()

    def _plan_xy(self):
        s = self.s
        self.z_probe, self.z_clear = probe_heights(self.surface_z, self.tool_length, self.radius, s)
        shape = self.job["outline"](self.surface_z)
        kw = dict(clearance=s["clearance"], overtravel=s["overtravel"], stylus_radius=self.radius,
                  limits=s["limits"])
        if self.job["shape"] == "rect":
            self.moves = pp.plan_rectangle(shape, **kw)
        elif self.job["shape"] == "circle":
            self.moves = pp.plan_circle(shape[0], shape[1], **kw)
        else:
            raise JobError("unknown shape %r" % self.job["shape"])
        self._queue = list(self.moves)

    def _accept_xy(self, trip, p):
        m = p["move"]
        rel = trip[:2] - m.start
        along = float(np.dot(rel, m.direction))
        across = float(abs(rel[0] * m.direction[1] - rel[1] * m.direction[0]))
        if across > LINE_TOL:
            raise JobError("%s tripped %.2f mm off its line: wrong direction or a rotated "
                           "work offset problem. Nothing was set." % (m.label, across))
        if not -0.5 <= along <= m.travel + 0.5:
            raise JobError("%s tripped outside its search distance" % m.label)
        if abs(trip[2] - self.z_probe) > Z_TOL:
            raise JobError("%s tripped at the wrong height (on the way down?)" % m.label)
        self.trips.append(trip[:2])

    def _send_next(self):
        if self._queue:
            m = self._queue.pop(0)
            self._send("xy", xy_call(m, self.z_probe, self.z_clear, self.s, self._next_token()),
                       dict(move=m))
            return
        if self.job["shape"] == "z_only":
            self.result = dict(surface_z=self.surface_z, z_touched=True, g10=None)
            self.state, self.message = DONE, "touched"
            return
        if self.job["shape"] == "rect":
            r = pp.solve_rectangle(self.moves, self.trips, self.radius)
            xy = pp.origin_point(r, self.s["origin"])
            angle = r["angle_deg"]
        else:
            r = pp.solve_circle(self.moves, self.trips, self.radius)
            xy, angle = r["center"], None
        r.update(origin_xy=xy, surface_z=self.surface_z,
                 z_touched=self.job.get("z_point") is not None)
        r["g10"] = pp.g10_line(
            self.s["wcs"], xy=xy,
            z=self.surface_z if (self.s["set_z"] and r["z_touched"]) else None,
            angle_deg=angle if (self.s["set_rotation"] and angle is not None) else None)
        self.result = r
        self.state, self.message = DONE, "probed"
