import math, os, re, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
import probe_plan as pp, cam_sequencer as sq
from test_probe_plan import rect

L, DIA = 45.0422, 2.0                     # T99
TABLE = -190.0                            # machine Z of the table top (tip)

class Sim(object):
    """Simulates cam_probe_z / cam_probe_xy against a true rectangular part."""
    def __init__(self, corners, top_z, wcs_rot_deg=0.0):
        self.c = np.asarray(corners); self.top = top_z
        self.snap = dict(estop=False, enabled=True, homed=(1, 1, 1, 1), idle=True, tool=99,
                         tool_length=L, tool_diameter=DIA, probe_val=0, probed=(0, 0, 0),
                         probe_tripped=False, aout7=0.0, pos=(0, 0, 0))
        self.calls = []; self.busy_ticks = 0; self.break_mode = None; self.aborted = False
        self.rot = math.radians(wcs_rot_deg)
    def poll(self):
        if self.busy_ticks > 0:
            self.busy_ticks -= 1
            if self.busy_ticks == 0:
                self.snap.update(self._result); self.snap["idle"] = True
        return dict(self.snap)
    def abort(self): self.aborted = True; self.busy_ticks = 0; self.snap["idle"] = True
    def inside(self, xy, grow=0.0):
        mid = self.c.mean(0)
        for i in range(4):
            a, b = self.c[i], self.c[(i + 1) % 4]
            al = (b - a) / np.linalg.norm(b - a); n = np.array([al[1], -al[0]])
            if np.dot(n, (a + b) / 2 - mid) < 0: n = -n
            if np.dot(np.asarray(xy) - a, n) > grow: return False
        return True
    def mdi(self, text):
        self.calls.append(text)
        name = re.match(r"o<(\w+)> call", text).group(1)
        a = [float(v) for v in re.findall(r"\[([-\d.]+)\]", text)]
        r = L and DIA / 2
        res = dict(aout7=0.0, probe_tripped=False)
        if name == "cam_probe_z":
            x, y, zf, zc, ff, fs, bo, tok = a
            assert zc <= 0 and zf < zc
            surf = (self.top if self.inside((x, y)) else TABLE) + L       # nose Z at contact
            if surf >= zf - 1e-9 and self.break_mode != "z_miss":
                res = dict(aout7=tok, probe_tripped=True, probed=(x, y, surf))
        else:
            sx, sy, dx, dy, trav, zp, zc, ff, fs, bo, tok = a
            assert zc <= 0 and zp < zc - 1 and abs(dx * dx + dy * dy - 1) < 1e-3
            assert zp - L >= TABLE - 1e-6, "stylus tip sent below the table"
            start = np.array([sx, sy]); d = np.array([dx, dy])
            if self.break_mode == "mirror": d = -d
            if self.inside(start, grow=r):
                res = dict(aout7=0.0, probe_tripped=True, probed=(sx, sy, self.top + L))   # hit on the way down
            elif zp - L < self.top:
                best = None
                for t in np.arange(0, trav + 1e-9, 0.002):
                    if self.inside(start + d * t, grow=r): best = t; break
                if best is not None and self.break_mode != "xy_miss":
                    hit = start + d * best
                    res = dict(aout7=tok, probe_tripped=True, probed=(hit[0], hit[1], zp))
        self._result = res; self.snap["idle"] = False; self.snap["aout7"] = 0.0; self.busy_ticks = 3

def run(sim, job, **settings):
    s = dict(floor_z=TABLE + 0.3, **settings)
    seq = sq.Sequencer(sim, s, cal_offset=0.0, clock=iter(np.arange(0, 1e4, 0.1)).__next__)
    seq.start(job)
    for _ in range(2000):
        if seq.tick() != sq.RUNNING: break
    return seq

def job_for(drawn, with_z=True, surface=None):
    mid = np.mean(drawn, 0)
    return dict(shape="rect", outline=lambda z: drawn, z_point=(lambda z: mid) if with_z else None,
                surface_z=surface)

def test_full_rectangle_job():
    true = rect((100, 50), 120, 70, 4.0); top = TABLE + 12.0
    sim = Sim(true, top)
    seq = run(sim, job_for(rect((101.5, 49), 122, 68, 0)), wcs=2, origin="center")
    assert seq.state == sq.DONE, seq.message
    assert len(sim.calls) == 9 and sim.calls[0].startswith("o<cam_probe_z>")
    r = seq.result
    assert np.allclose(r["center"], (100, 50), atol=0.01) and abs(r["angle_deg"] - 4.0) < 0.02
    assert abs(r["surface_z"] - top) < 1e-6
    w = dict((t[0], float(t[1:])) for t in r["g10"].split()[2:])
    assert r["g10"].startswith("G10 L2 P2 X") and abs(w["X"] - 100) < 0.01 and abs(w["Y"] - 50) < 0.01
    assert abs(w["Z"] - top) < 1e-4 and abs(w["R"] - 4.0) < 0.02
    # travel height is 15 mm above the part, as nose Z, and never above machine zero
    a = [float(v) for v in re.findall(r"\[([-\d.]+)\]", sim.calls[1])]
    assert abs(a[6] - (top + 15.0 + L)) < 1e-3 and abs(a[5] - (top - 3.0 + L)) < 1e-3

def test_thin_part_uses_floor_or_refuses():
    true = rect((0, 0), 100, 60, 0)
    sim = Sim(true, TABLE + 2.0)                     # 2 mm sheet: tip stops at the floor
    seq = run(sim, job_for(true))
    assert seq.state == sq.DONE, seq.message
    sim = Sim(true, TABLE + 1.2)                     # 1.2 mm sheet: stylus cannot get on the edge
    seq = run(sim, job_for(true))
    assert seq.state == sq.FAILED and "too thin" in seq.message, seq.message
    assert len(sim.calls) == 1                       # only the Z touch ran

def test_failures_stop_the_job():
    true = rect((0, 0), 100, 60, 0); top = TABLE + 20
    for mode, text in (("z_miss", "failed"), ("xy_miss", "failed"), ("mirror", "failed")):
        sim = Sim(true, top); sim.break_mode = mode
        seq = run(sim, job_for(true))
        assert seq.state == sq.FAILED and text in seq.message, (mode, seq.message)
        assert seq.result is None
    # outline drawn 12 mm too small: start points are over the part -> trips on the way down
    sim = Sim(true, top)
    seq = run(sim, job_for(rect((0, 0), 76, 36, 0)))
    assert seq.state == sq.FAILED and len(sim.calls) == 2

def test_stale_token_not_believed():
    true = rect((0, 0), 100, 60, 0); sim = Sim(true, TABLE + 20)
    orig = sim.mdi
    def lying(text):                                  # macro "finishes" with an old token
        orig(text); sim._result = dict(aout7=55.0, probe_tripped=True, probed=sim._result.get("probed", (0, 0, 0)))
    sim.mdi = lying
    seq = run(sim, job_for(true))
    assert seq.state == sq.FAILED

def test_wrong_direction_caught_by_line_check():
    true = rect((0, 0), 100, 60, 0); sim = Sim(true, TABLE + 20)
    orig = sim.mdi; n = [0]
    def skew(text):
        orig(text); n[0] += 1
        if n[0] == 3:
            p = sim._result["probed"]; sim._result["probed"] = (p[0] + 1.0, p[1] + 1.0, p[2])
    sim.mdi = skew
    seq = run(sim, job_for(true))
    assert seq.state == sq.FAILED and "off its line" in seq.message, seq.message

def test_preflight():
    sim = Sim(rect((0, 0), 50, 50, 0), TABLE + 10)
    base = dict(sq.DEFAULTS, floor_z=TABLE)
    assert sq.preflight(sim.snap, base) == []
    for key, val, text in (("estop", True, "E-stop"), ("enabled", False, "off"), ("homed", (1, 0, 1), "home"),
                           ("idle", False, "running"), ("tool", 3, "T99"), ("tool_length", 0.0, "length"),
                           ("tool_diameter", 0.0, "diameter"), ("probe_val", 1, "already on")):
        s = dict(sim.snap); s[key] = val
        assert any(text in b for b in sq.preflight(s, base)), key
    assert any("table" in b for b in sq.preflight(sim.snap, dict(base, floor_z=None)))
    sim.snap["tool"] = 5
    try: run(sim, job_for(rect((0, 0), 50, 50, 0)))
    except sq.JobError as e: assert "T99" in str(e)
    else: raise AssertionError
    assert sim.calls == []

def test_stop_and_timeout():
    true = rect((0, 0), 100, 60, 0); sim = Sim(true, TABLE + 20)
    seq = sq.Sequencer(sim, dict(floor_z=TABLE), clock=iter(np.arange(0, 1e5, 50.0)).__next__)
    seq.start(job_for(true)); sim.busy_ticks = 99
    for _ in range(10): seq.tick()
    assert seq.state == sq.FAILED and "timed out" in seq.message and sim.aborted
    sim = Sim(true, TABLE + 20)
    seq = sq.Sequencer(sim, dict(floor_z=TABLE)); seq.start(job_for(true)); seq.stop()
    assert seq.state == sq.FAILED and sim.aborted

def test_no_z_touch_keeps_z():
    true = rect((0, 0), 100, 60, 0); top = TABLE + 20; sim = Sim(true, top)
    seq = run(sim, job_for(true, with_z=False, surface=top))
    assert seq.state == sq.DONE and " Z" not in seq.result["g10"] and len(sim.calls) == 8

def test_table_teach():
    sim = Sim(rect((500, 500), 1, 1, 0), TABLE + 5)          # nothing near: touches the table
    seq = sq.Sequencer(sim, {})                              # floor_z not taught yet
    seq.start(dict(shape="z_only", z_point=lambda z: (10.0, 20.0), z_floor_tip=-200.0))
    for _ in range(50):
        if seq.tick() != sq.RUNNING: break
    assert seq.state == sq.DONE and abs(seq.result["surface_z"] - TABLE) < 1e-6 and len(sim.calls) == 1
    seq = sq.Sequencer(sim, {})
    try: seq.start(dict(shape="z_only", z_point=lambda z: (10.0, 20.0), z_floor_tip=-30.0))
    except sq.JobError as e: assert "above machine Z0" in str(e) and seq.state == sq.IDLE
    else: raise AssertionError
    sim.snap["mailbox"] = False
    try: seq.start(dict(shape="z_only", z_point=lambda z: (10.0, 20.0), z_floor_tip=-200.0))
    except sq.JobError as e: assert "num_aio" in str(e)
    else: raise AssertionError

def test_bad_start_leaves_idle():
    sim = Sim(rect((0, 0), 50, 50, 0), TABLE + 10)
    seq = sq.Sequencer(sim, dict(floor_z=TABLE))
    job = dict(shape="rect", outline=lambda z: rect((0, 0), 50, 50, 0), z_point=lambda z: (999.0, 0.0), surface_z=None)
    try: seq.start(job)
    except sq.JobError as e: assert "soft limits" in str(e)
    else: raise AssertionError
    assert seq.state == sq.IDLE and sim.calls == []
    seq.start(job_for(rect((0, 0), 50, 50, 0)))          # and it can start again
    assert seq.state == sq.RUNNING
    try: seq.start(job_for(rect((0, 0), 50, 50, 0)))
    except sq.JobError as e: assert "already" in str(e)
    assert seq.state == sq.RUNNING and seq._pending is not None      # the running hit is untouched

def test_limits():
    true = rect((362, 0), 30, 30, 0); sim = Sim(true, TABLE + 20)
    seq = run(sim, job_for(true))
    assert seq.state == sq.FAILED and "soft limits" in seq.message and len(sim.calls) == 1

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
