"""Shared by the fault scripts: every case runs in a process of its own, because the motion modules keep static state."""
import os; os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import sys, pickle, collections, time, multiprocessing as mp, numpy as np
from bench import *
from check import Seg, deviation, limits
def iso(f, *a):
    """f(*a) in a forked process. 'CRASH' if it died."""
    r, w = os.pipe(); p = os.fork()
    if p == 0:
        os.close(r); os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
        try: o = f(*a)
        except BaseException as e: o = 'EXC ' + repr(e)
        with os.fdopen(w, 'wb') as h: pickle.dump(o, h)
        os._exit(0)
    os.close(w)
    with os.fdopen(r, 'rb') as h: b = h.read()
    s = os.waitpid(p, 0)[1]
    return pickle.loads(b) if b else 'CRASH signal %d' % (s & 127)
def each(f, args, procs=1):
    with mp.get_context('fork').Pool(procs, maxtasksperchild=1) as p: return p.map(f, args, chunksize=1)
def jog(m, ax, vel, tele=1): return m.L.b_jog(0, ax, m.d(0.), m.d(vel), tele)
def inc(m, ax, dist, vel, tele=1): return m.L.b_jog(1, ax, m.d(dist), m.d(vel), tele)
def stop(m, ax, tele=1): return m.L.b_jogstop(ax, tele)
def pin(m, n): return m.L.b_getint(n.encode())
def wheel(m, ax, scale=.001, vel_mode=0, tele=1):
    for p in ([f'axis.{"xyza"[ax]}'] if tele else [f'joint.{ax}']):
        m.L.b_setreal(f'{p}.jog-scale'.encode(), m.d(scale)); m.pin(f'{p}.jog-vel-mode', vel_mode); m.pin(f'{p}.jog-enable', 1)
def counts(m, ax, n, tele=1): m.L.b_setint((f'axis.{"xyza"[ax]}.jog-counts' if tele else f'joint.{ax}.jog-counts').encode(), int(n))
def start(build, type=1, mode='teleop', at=None, **k):
    m = Mill(build, type=type, mode='coord', **k)
    if at is not None: m.line(at); m.run()
    m.simple('TELEOP' if mode == 'teleop' else 'FREE'); m.cycle(20); m.clear(); return m
# ---------------------------------------------------------------- paths: each queues moves and returns Segs
class Path:
    def __init__(s, m, P=0.01): s.m = m; s.segs = []; s.P = P; m.g64(P); s.p = m.p.copy()
    def l(s, q, f=None, rapid=False, probe=-1):
        q = np.asarray(list(q) + [s.p[3]] * (4 - len(q)), float); i = s.m.line(q, f, rapid, probe)
        if s.m.last == 0 and np.abs(q - s.p).max() > 1e-9: s.segs.append(Seg(i, 'l', s.p, q, f or 500., s.P, 'g64', rapid or f is None)); s.p = q
        return i
    def arc(s, c, sweep, f, dz=0.):
        ccw = sweep > 0; c3 = np.array([c[0], c[1], s.p[2]]); r = s.p[:2] - c3[:2]; a = sweep; S = abs(sweep)
        e = np.array([c3[0] + r[0] * np.cos(a) - r[1] * np.sin(a), c3[1] + r[0] * np.sin(a) + r[1] * np.cos(a), s.p[2] + dz, s.p[3]])
        k = int(S // (2 * np.pi)) if S % (2 * np.pi) > 1e-9 else int(round(S / (2 * np.pi))) - 1
        if S % (2 * np.pi) < 1e-9: e[:2] = s.p[:2]
        i = s.m.arc(e, c3, (0, 0, 1), k if ccw else -1 - k, f)
        assert s.m.last == 0
        s.segs.append(Seg(i, 'a', s.p, e, f, s.P, 'g64', c=c3, n=(0, 0, 1), sweep=a)); s.p = e
def p_rapidX(m, f): w = Path(m); w.l([300, 0, 0]); w.l([0, 0, 0]); return w
def p_rapidXYZ(m, f): w = Path(m); w.l([200, 130, 60]); w.l([20, 10, 0]); return w
def p_lineX(m, f): w = Path(m); w.l([150, 0, 0], f); w.l([150, 80, 0], f); return w
def p_lineXY(m, f): w = Path(m); w.l([90, 40, -12], f); w.l([20, 100, 0], f); return w
def p_short(m, f):
    """dense round contour: 0.3 mm chords on a R12 circle and R40 sweeps"""
    w = Path(m); th = 0.; p = np.zeros(3)
    for i in range(700):
        r = 12. if (i // 150) % 2 == 0 else 40.; th += .3 / r * (1 if (i // 300) % 2 == 0 else -1); p = p + .3 * np.array([np.cos(th), np.sin(th), 0]); w.l(np.round(p, 4), f)
    return w
def p_cam(m, f):
    """CAM-like: chord lengths .05 to 1, wandering curvature, rounding noise"""
    w = Path(m); th = 0.; p = np.zeros(3); rng = np.random.default_rng(5)
    for i in range(600):
        ch = float(np.exp(rng.uniform(np.log(.05), np.log(1.)))); r = 8 + 30 * (1 + np.sin(i / 60.)); th += ch / r; p = p + ch * np.array([np.cos(th), np.sin(th), .02 * np.sin(i / 20)]); w.l(np.round(p + rng.normal(size=3) * .0005, 3), f)
    return w
def p_zig(m, f):
    w = Path(m)
    for i in range(30): w.l([4. * (i + 1), 3. * (i % 2), 0], f)
    return w
def p_arcs(m, f):
    w = Path(m)
    for i in range(8): w.arc([w.p[0] + 8, w.p[1]], np.pi * (1 if i % 2 else -1), f); w.l(w.p[:3] + [3, 0, 0], f)
    w.arc([w.p[0], w.p[1] + 15], 2 * np.pi, f, 2.)
    return w
def p_mix(m, f):
    w = Path(m); w.l([40, 10, 0]); w.l([40, 10, -5], 20); w.l([60, 10, -5], f); w.arc([60, 20], np.pi / 2, f)
    for i in range(60): w.l(w.p[:3] + [-.2 * np.sin(i / 30), .2 * np.cos(i / 30), 0], f)
    w.l([0, 30, -5], f); w.l([0, 30, 5]); w.l([30, 0, 5, 40]); w.l([35, 0, 5, 80], f)
    return w
PATHS = dict(rapidX=p_rapidX, rapidXYZ=p_rapidXYZ, lineX=p_lineX, lineXY=p_lineXY, short=p_short, cam=p_cam, zig=p_zig, arcs=p_arcs, mix=p_mix)

def worst(j, lim):
    """per joint worst speed, accel, jerk over the limits. returns dict"""
    v, a, k = derivs(j); o = {}
    for n, d, L in (('v', v, lim.v), ('a', a, lim.a), ('j', k, lim.j)):
        q = np.abs(d) / np.array(L)
        i, ax = np.unravel_index(int(q.argmax()), q.shape) if q.size else (0, 0)
        o[n] = float(q[i, ax]) if q.size else 0.; o[n + 'i'] = int(i); o[n + 'ax'] = 'XYZA'[ax]; o[n + 'n'] = int((q.max(1) > 1.001).sum()) if q.size else 0
        o[n + 'sp'] = float(np.abs(v[min(i, len(v) - 1), ax])) if len(v) else 0.
    return o
def motion_speed(j): return np.linalg.norm(np.diff(j[:, :3], axis=0), axis=1) / DT

fork = iso
