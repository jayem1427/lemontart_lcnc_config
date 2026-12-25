#!/usr/bin/env python3
"""How well do X/Y follow circles (helixes, bores, threads)? From signal logs.

    python3 scripts/helix_tracking.py logs/signals/<run>.csv[.gz] [...]
    python3 scripts/helix_tracking.py --all          # every log with drive ferr columns
      --csv OUT.csv    write one row per arc window

Finds circular motion from the log itself (no G-code needed): 0.3 s windows
whose COMMANDED X/Y points (position feedback + drive following error) lie on a
circle (fit residual under 3 um, radius 0.3-60 mm, at least 90 degrees swept).
For each window it fits the commanded circle and reports how the ACTUAL path
(motor encoders) sits against it:

  dr_mean  mean radial error, um (+ = actual circle bigger)  -> diameter error = 2 x
  dr_pp    max - min radial error over the window, um        -> roundness
  ell      2-theta component of the radial error, um, and its angle
           (an ellipse: one axis lagging more than the other)
  acc      centripetal acceleration v^2/R, mm/s^2

Motor encoders only: play after the motor (loose ball-nut bolts, deflection)
is invisible here. Y had such play until 2026-12-23.
"""
import csv
import glob
import gzip
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN = 30            # samples per window (0.3 s at 100 Hz)
STEP = 15
MAX_RES_UM = 3.0
R_MIN, R_MAX = 0.3, 60.0
MIN_SWEEP = math.pi / 2


def rows_of(path):
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", newline="") as fh:
        rd = csv.DictReader(fh)
        need = {"t", "x_pos", "y_pos", "x_ferr_drive", "y_ferr_drive", "tool_vel"}
        if not need <= set(rd.fieldnames or []):
            return None
        out = []
        for r in rd:
            try:
                out.append((float(r["t"]), float(r["x_pos"]), float(r["y_pos"]),
                            float(r["x_ferr_drive"]), float(r["y_ferr_drive"]),
                            float(r["tool_vel"]) / 60.0, float(r.get("spindle_rpm_cmd") or 0)))
            except (TypeError, ValueError):
                pass
        return out


def fit_circle(pts):
    """Least-squares circle (Kasa, then Gauss-Newton). Returns cx, cy, r, rms residual."""
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    suu = svv = suv = suuu = svvv = suvv = svuu = 0.0
    for x, y in pts:
        u, v = x - mx, y - my
        suu += u * u; svv += v * v; suv += u * v
        suuu += u ** 3; svvv += v ** 3; suvv += u * v * v; svuu += v * u * u
    det = suu * svv - suv * suv
    if abs(det) < 1e-18:
        return None
    a = 0.5 * (suuu + suvv); b = 0.5 * (svvv + svuu)
    uc = (a * svv - b * suv) / det
    vc = (b * suu - a * suv) / det
    cx, cy = uc + mx, vc + my
    for _ in range(5):
        rs = [math.hypot(x - cx, y - cy) for x, y in pts]
        r = sum(rs) / n
        gx = sum((x - cx) * (1 - r / max(d, 1e-12)) for (x, y), d in zip(pts, rs)) / n
        gy = sum((y - cy) * (1 - r / max(d, 1e-12)) for (x, y), d in zip(pts, rs)) / n
        cx += gx; cy += gy
    rs = [math.hypot(x - cx, y - cy) for x, y in pts]
    r = sum(rs) / n
    res = math.sqrt(sum((d - r) ** 2 for d in rs) / n)
    return cx, cy, r, res


def windows(rows):
    for i in range(0, len(rows) - WIN, STEP):
        w = rows[i:i + WIN]
        if min(p[5] for p in w) < 0.5 or w[0][6] <= 0:      # moving at least 30 mm/min, spindle on
            continue
        cmd = [(p[1] + p[3], p[2] + p[4]) for p in w]
        f = fit_circle(cmd)
        if not f:
            continue
        cx, cy, r, res = f
        if not (R_MIN <= r <= R_MAX) or res * 1000 > MAX_RES_UM:
            continue
        ang = [math.atan2(y - cy, x - cx) for x, y in cmd]
        sweep = sum(abs((b - a + math.pi) % (2 * math.pi) - math.pi) for a, b in zip(ang, ang[1:]))
        if sweep < MIN_SWEEP:
            continue
        dr, c2, s2 = [], 0.0, 0.0
        for p, (qx, qy), th in zip(w, cmd, ang):
            d = (math.hypot(p[1] - cx, p[2] - cy) - math.hypot(qx - cx, qy - cy)) * 1000
            dr.append(d)
            c2 += d * math.cos(2 * th); s2 += d * math.sin(2 * th)
        n = len(dr)
        v = sum(p[5] for p in w) / n
        yield dict(t=w[0][0] - rows[0][0], cx=cx, cy=cy, r=r, v=v * 60, acc=v * v / r,
                   sweep=math.degrees(sweep), dr_mean=sum(dr) / n, dr_pp=max(dr) - min(dr),
                   ell=2 * math.hypot(c2, s2) / n, ell_deg=math.degrees(math.atan2(s2, c2)) / 2,
                   ferr_x=max(abs(p[3]) for p in w) * 1000, ferr_y=max(abs(p[4]) for p in w) * 1000)


def pct(vals, q):
    s = sorted(vals)
    return s[min(len(s) - 1, int(q * len(s)))] if s else float("nan")


def main(argv):
    out_csv = None
    paths = []
    it = iter(argv)
    for a in it:
        if a == "--csv":
            out_csv = next(it)
        elif a == "--all":
            seen = set()
            for p in sorted(glob.glob(os.path.join(ROOT, "logs", "signals", "*.csv*"))):
                key = p[:-3] if p.endswith(".gz") else p
                if key not in seen:
                    seen.add(key)
                    paths.append(p if not os.path.exists(key) else key)
        else:
            paths.append(a)
    if not paths:
        print(__doc__)
        return 2
    allw = []
    print("%-58s %5s %6s %7s %7s %7s %7s" % ("log", "arcs", "R mm", "dr um", "pp um", "ell um", "maxYf"))
    for p in paths:
        rows = rows_of(p)
        if not rows:
            continue
        ws = list(windows(rows))
        if not ws:
            continue
        for w in ws:
            w["log"] = os.path.basename(p)
        allw += ws
        print("%-58s %5d %6.2f %+7.1f %7.1f %7.1f %7.0f" % (
            os.path.basename(p)[:58], len(ws), pct([w["r"] for w in ws], .5),
            pct([w["dr_mean"] for w in ws], .5), pct([w["dr_pp"] for w in ws], .95),
            pct([w["ell"] for w in ws], .95), max(w["ferr_y"] for w in ws)))
    if not allw:
        print("no circular moves found")
        return 1
    print("\nAll %d arc windows, by centripetal acceleration (v^2/R):" % len(allw))
    print("%-16s %6s %10s %10s %10s %10s" % ("acc mm/s^2", "n", "dr med", "dr p95", "pp p95", "ell p95"))
    for lo, hi in ((0, 50), (50, 200), (200, 500), (500, 1500), (1500, 1e9)):
        b = [w for w in allw if lo <= w["acc"] < hi]
        if b:
            print("%-16s %6d %+10.1f %+10.1f %10.1f %10.1f" % (
                "%g-%s" % (lo, "" if hi > 1e8 else "%g" % hi), len(b), pct([w["dr_mean"] for w in b], .5),
                pct([w["dr_mean"] for w in b], .95), pct([w["dr_pp"] for w in b], .95), pct([w["ell"] for w in b], .95)))
    # least squares dr_mean = k * acc + c
    n = len(allw)
    sx = sum(w["acc"] for w in allw); sy = sum(w["dr_mean"] for w in allw)
    sxx = sum(w["acc"] ** 2 for w in allw); sxy = sum(w["acc"] * w["dr_mean"] for w in allw)
    den = n * sxx - sx * sx
    if den:
        k = (n * sxy - sx * sy) / den
        c = (sy - k * sx) / n
        print("\nFit: radial error = %.4f um per mm/s^2 x (v^2/R) %+.1f um" % (k, c))
    if out_csv:
        keys = ["log", "t", "cx", "cy", "r", "v", "acc", "sweep", "dr_mean", "dr_pp", "ell", "ell_deg", "ferr_x", "ferr_y"]
        with open(out_csv, "w", newline="") as fh:
            wr = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
            wr.writeheader()
            wr.writerows(allw)
        print("wrote", out_csv)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
