"""Independent checks of a recorded run against the programmed geometry."""
import numpy as np
from bench import *

class Seg:
    """kind 'l' line or 'a' arc (plane normal n, signed sweep, helix along n); ends p0 p1 as XYZA"""
    def __init__(s, id, kind, p0, p1, feed, tol, mode, rapid=False, c=None, n=None, sweep=0.):
        s.id, s.kind, s.p0, s.p1, s.feed, s.tol, s.mode, s.rapid = id, kind, np.array(p0, float), np.array(p1, float), feed, tol, mode, rapid
        if kind == 'a':
            s.c = np.array(c, float); n = np.array(n, float); s.n = n / np.linalg.norm(n); s.sweep = sweep
            r0 = s.p0[:3] - s.c; s.h0 = r0 @ s.n; r0 = r0 - s.h0 * s.n; s.r0 = np.linalg.norm(r0); s.u = r0 / s.r0; s.w = np.cross(s.n, s.u)
            r1 = s.p1[:3] - s.c; s.h1 = r1 @ s.n; s.r1 = np.linalg.norm(r1 - s.h1 * s.n)
            s.len = np.hypot(abs(sweep) * s.r0, s.h1 - s.h0)
        else: s.len = np.linalg.norm(s.p1[:3] - s.p0[:3])
    def dist(s, q):
        """distance of points q (n,3) from the segment in XYZ"""
        if s.kind == 'l':
            d = s.p1[:3] - s.p0[:3]; L2 = d @ d
            if L2 < 1e-24: return np.linalg.norm(q - s.p0[:3], axis=1)
            t = np.clip((q - s.p0[:3]) @ d / L2, 0, 1); return np.linalg.norm(q - s.p0[:3] - t[:, None] * d, axis=1)
        v = q - s.c; h = v @ s.n; x = v @ s.u; y = v @ s.w; ang = np.arctan2(y, x) * np.sign(s.sweep); S = abs(s.sweep)
        best = np.full(len(q), 1e99); dh = s.h1 - s.h0; dr = s.r1 - s.r0
        ks = range(-1, int(S / (2 * np.pi)) + 2)
        for k in ks:
            th = np.clip(ang + 2 * np.pi * k, 0, S); f = th / S
            for _ in range(2 if dh or dr else 1):
                a = th * np.sign(s.sweep); r = s.r0 + dr * f
                P = np.stack([r * np.cos(a), r * np.sin(a), s.h0 + dh * f], 1); Q = np.stack([x, y, h], 1)
                D = np.stack([-r * np.sin(a) * np.sign(s.sweep) + dr / S * np.cos(a), r * np.cos(a) * np.sign(s.sweep) + dr / S * np.sin(a), np.full(len(q), dh / S)], 1)
                th = np.clip(th + ((Q - P) * D).sum(1) / (D * D).sum(1), 0, S); f = th / S
            a = th * np.sign(s.sweep); r = s.r0 + dr * f
            P = np.stack([r * np.cos(a), r * np.sin(a), s.h0 + dh * f], 1)
            best = np.minimum(best, np.linalg.norm(np.stack([x, y, h], 1) - P, axis=1))
        return best

def moveidx(rec, segs):
    """which programmed move each sample belongs to; an idle planner reports id 0, which counts as the move before"""
    ids = rec[:, 8].astype(int); f = np.where(ids > 0, np.arange(len(ids)), -1); f = np.maximum.accumulate(f)
    return np.where(f >= 0, np.clip(ids[np.maximum(f, 0)] - segs[0].id, 0, len(segs) - 1), 0)

def deviation(rec, segs, win=3):
    """distance of every sample from the programmed path near the move it reports; and of every corner from the samples"""
    q = rec[:, 0:3]; dev = np.full(len(q), 1e99); tol = np.zeros(len(q))
    idx = moveidx(rec, segs)
    for k in np.unique(idx):
        m = idx == k
        for i in range(max(0, k - win), min(len(segs), k + win + 1)):
            dev[m] = np.minimum(dev[m], segs[i].dist(q[m]))
        tol[m] = max(s.tol for s in segs[max(0, k - 1):k + 2])
    return dev, tol

def corners(rec, segs, step):
    """how far the run passes from each programmed corner, less half a step of travel. Uses samples of the two moves beside it."""
    q = rec[:, 0:3]; idx = moveidx(rec, segs); out = []
    starts = np.searchsorted(np.maximum.accumulate(idx), np.arange(len(segs) + 2))
    for k, s in enumerate(segs[:-1]):
        a, b = starts[max(0, k - 1)], starts[min(len(segs), k + 3)]
        if b <= a: continue
        pts = q[max(0, a - 1):b + 1]; p = s.p1[:3]
        if len(pts) < 2: out.append((np.linalg.norm(pts - p, axis=1).min(), s.tol)); continue
        d = pts[1:] - pts[:-1]; L2 = (d * d).sum(1); t = np.clip(((p - pts[:-1]) * d).sum(1) / np.where(L2 > 0, L2, 1), 0, 1)
        out.append((np.linalg.norm(pts[:-1] + t[:, None] * d - p, axis=1).min(), s.tol))
    return out

def limits(rec, m, cols=slice(0, 4), jerk=True, slack=1.001):
    """list of (what, axis, worst value, limit, cycle) for every axis limit passed"""
    v, a, j = derivs(rec[:, cols]); bad = []
    for name, d, L in (('speed', v, m.v), ('accel', a, m.a), ('jerk', j, m.j)):
        if name == 'jerk' and not jerk: continue
        for ax in range(4):
            w = np.abs(d[:, ax]); i = int(w.argmax()) if len(w) else 0
            if len(w) and w[i] > L[ax] * slack: bad.append((name, 'XYZA'[ax], float(w[i]), L[ax], i, int((w > L[ax] * slack).sum())))
    return bad
