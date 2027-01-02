#!/usr/bin/env python3
"""Which part of Probe Basic's redraw delays the servo thread? Only reads two recordings.

  python3 scripts/screen_report.py              newest logs/clunk/*_screen.csv.gz and *_jumps.npz
  python3 scripts/screen_report.py S.csv.gz J.npz
  python3 scripts/screen_report.py --selftest

S comes from [DISPLAY]SCREEN_TEST = 1 (probe_basic/screen_load), J from scripts/jump_capture.py,
both of the same run of jump_test.ngc. The two clocks are lined up by where the machine was.
"""
import csv
import glob
import gzip
import os
import sys

import numpy as np

CLUNK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "clunk")
WHAT = {"as_is": "as today", "slow_110": "refresh every 110 ms", "no_backplot": "backplot not redrawn",
        "no_smoothing": "backplot without smoothing", "no_follow": "G-code line not followed",
        "numbers_only": "only the numbers redrawn"}
WIN = (-3, 30)           # cycles around a refresh in which its late cycles are looked for


def late_us(wake, send):
    """How much later than usual each frame left: running sum minus the median of each 2 s."""
    x = np.cumsum((send - wake).astype(float)) / 1000
    k = np.arange(0, len(x), 2000)
    return x - np.interp(np.arange(len(x)), k + 1000, [np.median(x[i:i + 2000]) for i in k])


def line_up(t, xy, cmd):
    """Cycle number at time t[0], from the positions. Fixed offsets between the two are removed."""
    rel = (t - t[0]) * 1000
    pick = np.linspace(0, len(t) - 1, min(len(t), 400)).astype(int)

    def miss(c0):
        i = (c0 + rel[pick]).astype(int)
        if i[0] < 0 or i[-1] >= len(cmd):
            return 1e9
        d = cmd[i] - xy[pick]
        return np.abs(d - np.median(d, 0)).mean()
    hi = len(cmd) - rel[-1] - 1
    if hi < 1:
        raise SystemExit("the recording is shorter than the screen test: start the recorder first, stop it last")
    c = min(np.arange(0, hi, 20), key=miss)
    c = min(np.arange(max(0, c - 40), min(hi, c + 41)), key=miss)
    return c, miss(c)


def analyze(s, d):
    t = s["mono_s"]
    c0, err = line_up(t, np.c_[s["x"], s["y"]], np.c_[d["x_cmd"], d["y_cmd"]])
    late = late_us(d["wake_ns"], d["send_ns"])
    at = (c0 + (t - t[0]) * 1000).astype(int)
    ok = (at + WIN[0] >= 0) & (at + WIN[1] < len(late))
    first = {k: t[s["slot"] == k].min() for k in np.unique(s["slot"])}
    ok &= np.array([x - first[k] > 0.5 for x, k in zip(t, s["slot"])])        # half a second to settle
    worst = np.array([late[a + WIN[0]:a + WIN[1]].max() if o else 0 for a, o in zip(at, ok)])
    lag = np.array([late[a + WIN[0]:a + WIN[1]].argmax() + WIN[0] if o else 0 for a, o in zip(at, ok)])
    gap = np.array([late[a + 38:a + 68].max() if o and a + 68 < len(late) else np.nan for a, o in zip(at, ok)])
    out = {}
    for arm in WHAT:
        m = ok & (s["arm"] == arm)
        if m.sum() < 20:
            continue
        slots = np.unique(s["slot"][m])
        share = np.array([(worst[m & (s["slot"] == k)] > 200).mean() for k in slots])
        out[arm] = dict(n=int(m.sum()), med=float(np.median(worst[m])), max=float(worst[m].max()),
                        over={u: float((worst[m] > u).mean()) for u in (100, 200, 300)},
                        se=float(share.std(ddof=1) / len(share) ** .5) if len(share) > 1 else 1.0,
                        busy=float(np.median(s["busy_ms"][m])), render=float(np.median(s["render_ms"][m])),
                        lag=float(np.median(lag[m][worst[m] > 150])) if (worst[m] > 150).any() else float("nan"))
    m = ok & (s["arm"] == "slow_110")
    between = float((gap[m & ~np.isnan(gap)] > 150).mean()) if m.any() else float("nan")
    seen = late[at[0]:at[-1]]
    seen = seen[:len(seen) // 75 * 75].reshape(-1, 75).max(1)      # any late frame at all, wherever it sits
    return dict(arms=out, err=err, c0=c0, between=between, any=float((seen > 100).mean()))


def verdict(r):
    a, o = r["arms"], []
    if "as_is" not in a or "slow_110" not in a:
        return ["Not enough data: let jump_test.ngc run to the end."]
    base, slow = a["as_is"], a["slow_110"]
    if r["any"] < 0.2:
        return ["Hardly any late frames in this run, even as today. Nothing to decide from it."]
    if base["over"][100] > 0.5 and slow["over"][100] > 0.5 and r["between"] < 0.1:
        o.append("PROVEN: with the refresh at 110 ms the late frames moved with it. The screen causes them.")
    else:
        return ["NOT the screen refresh: the late frames did not move with it. Next: record each function's .time."]

    def gain(arm):
        """share of the frames over 200 us that go away, and whether that is more than chance"""
        if arm not in a or base["over"][200] < 0.03:
            return 0.0
        g = base["over"][200] - a[arm]["over"][200]
        return g / base["over"][200] if g > 2 * (base["se"] ** 2 + a[arm]["se"] ** 2) ** .5 else 0.0
    g = {k: gain(k) for k in ("no_backplot", "no_smoothing", "no_follow", "numbers_only")}
    if base["over"][200] < 0.03:
        return o + ["But almost none is over 200 us, so there is nothing worth fixing."]
    setting = []
    if g["no_smoothing"] >= 0.5:
        setting.append("BACKPLOT_SMOOTHING = 0")
    if g["no_backplot"] >= 0.3 and g["no_smoothing"] < 0.7 * g["no_backplot"]:
        setting.append("FPS = 2")
    if g["no_follow"] >= 0.3:
        setting.append("GCODE_FOLLOW_MS = 500")
    if not setting and g["numbers_only"] >= 0.3:
        setting += ["FPS = 2", "GCODE_FOLLOW_MS = 500"]
    if not setting:
        setting.append("SCREEN_REFRESH_MS = 200")
        o.append("No single part stands out, so the refresh itself has to come less often.")
    o.append("Set in [DISPLAY], with SCREEN_TEST = 0:  " + ",  ".join(setting))
    return o


def report(r):
    print(f"clocks lined up to {r['err'] * 1000:.0f} um of position" + ("   WARNING: poor match, are both files from the same run?" if r["err"] > 1 else ""))
    print(f"{'':28}{'refreshes':>10}{'frames late by more than':^30}{'median':>8}{'worst':>7}{'screen busy':>13}")
    print(f"{'':38}{'100 us':>9}{'200 us':>14}{'300 us':>7}{'us':>8}{'us':>7}{'ms':>13}")
    for k, v in r["arms"].items():
        print(f"{WHAT[k]:28}{v['n']:>10}{v['over'][100] * 100:>8.0f}%{v['over'][200] * 100:>8.0f}% +-{v['se'] * 100:<2.0f}{v['over'][300] * 100:>6.0f}%"
              f"{v['med']:>8.0f}{v['max']:>7.0f}{v['busy']:>13.1f}")
    print(f"refresh at 110 ms: late frames halfway between two refreshes {r['between'] * 100:.0f} % (should be near 0)")
    print()
    print("\n".join(verdict(r)))


def load_screen(path):
    with gzip.open(path, "rt") as fh:
        rows = list(csv.DictReader(fh))
    if len(rows) < 100:
        raise SystemExit(f"{path}: too few refreshes, let jump_test.ngc run to the end")
    return {k: np.array([r[k] for r in rows]) if k == "arm" else np.array([float(r[k]) for r in rows]) for k in rows[0]}


def fake(effect, screen=True, seed=0, seconds=184):
    """Made-up run. effect: us of delay per refresh for each step; screen=False: late every 75 cycles whatever the screen does."""
    rng = np.random.default_rng(seed)
    n = seconds * 1000 + 30000
    start = 12000
    a = np.maximum(0, np.arange(n) - start) / 1000 * 2.77
    cmd = np.c_[30 * np.cos(a) + .01 * a, 30 * np.sin(a)]
    extra, rows, t, slot, order, arm = rng.normal(0, 5, n), [], 0.0, -1, [], None
    while t < seconds:
        if t >= (slot + 1) * 4.0:
            order = order or list(rng.permutation(list(WHAT)))
            arm, slot = order.pop(), slot + 1
        c = int(start + t * 1000)
        if screen:
            extra[c + 6 + rng.integers(-1, 2):][:2] += max(0, rng.normal(effect[arm], 45))
        rows.append((1000 + t, arm, slot, 8 if arm != "no_backplot" else 2, 5, cmd[c, 0] + 3.5, cmd[c, 1] - 8.5))
        t += .110 if arm == "slow_110" else .075
    if not screen:
        for c in range(start, n - 5, 75):
            extra[c:c + 2] += max(0, rng.normal(175, 45))
    wake = 1e6 + rng.choice([-900., 900.], n)
    z = list(zip(*rows))
    s = dict(mono_s=np.array(z[0]), arm=np.array(z[1]), slot=np.array(z[2], float), busy_ms=np.array(z[3], float),
             render_ms=np.array(z[4], float), x=np.array(z[5]), y=np.array(z[6]))
    return s, dict(wake_ns=wake, send_ns=wake + np.diff(np.r_[0, extra]) * 1000, x_cmd=cmd[:, 0], y_cmd=cmd[:, 1])


def selftest():
    full = dict.fromkeys(WHAT, 175)
    cases = [("backplot, smoothing", dict(full, no_backplot=70, no_smoothing=90, numbers_only=60), True, ["PROVEN", "BACKPLOT_SMOOTHING = 0"], ["FPS", "FOLLOW"]),
             ("backplot only", dict(full, no_backplot=70, numbers_only=60), True, ["PROVEN", "FPS = 2"], ["SMOOTHING", "FOLLOW"]),
             ("text", dict(full, no_follow=80, numbers_only=70), True, ["PROVEN", "GCODE_FOLLOW_MS"], ["SMOOTHING", "FPS"]),
             ("nothing stands out", full, True, ["PROVEN", "SCREEN_REFRESH_MS"], ["SMOOTHING", "FPS"]),
             ("not the screen", full, False, ["NOT the screen"], ["PROVEN"]),
             ("quiet run", dict.fromkeys(WHAT, 0), True, ["Hardly any"], ["PROVEN"])]
    bad = 0
    for name, eff, scr, want, never in cases:
        for seed in (1, 2, 3):
            r = analyze(*fake(eff, scr, seed))
            text = " ".join(verdict(r))
            ok = all(w in text for w in want) and not any(w in text for w in never) and r["err"] < .3
            bad += not ok
            if not ok or seed == 1:
                print("ok  " if ok else "FAIL", name, "|", text)
    print("selftest", "OK" if not bad else f"FAILED ({bad})")
    return 1 if bad else 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    f = sys.argv[1:]
    if not f:
        f = [max(glob.glob(os.path.join(CLUNK, p)) or [""], key=lambda x: x and os.path.getmtime(x)) for p in ("*_screen.csv.gz", "*_jumps.npz")]
    if len(f) != 2 or not all(f):
        raise SystemExit(__doc__)
    print("screen test:", os.path.basename(f[0]), "  recording:", os.path.basename(f[1]))
    report(analyze(load_screen(f[0]), np.load(f[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
