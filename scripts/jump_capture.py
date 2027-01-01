#!/usr/bin/env python3
"""Find out what causes the short jumps in following error. Only records, never moves.

  python3 scripts/jump_capture.py                 record until Ctrl+C, then report
  python3 scripts/jump_capture.py --seconds 300   record for 5 minutes
  python3 scripts/jump_capture.py --blocks        add one line per block of jump_test.ngc
  python3 scripts/jump_capture.py --analyze F     report again from a saved .npz
  python3 scripts/jump_capture.py --selftest      check the sorting on made-up data

Run it in a second terminal while a program runs. Source the running build first:
  source ~/src/linuxcnc-tpnext/scripts/rip-environment        (launch-tpnext.sh)
  source ~/src/linuxcnc-tpnext-jerk/scripts/rip-environment   (launch-jerk.sh)

Reads sampler.1 (custom.hal, CYCLE TIMING CAPTURE), one row per servo cycle. Every jump
in the drives' following error is put in one of four boxes, first match wins:
  dc resync      the EtherCAT clock correction jumped a whole period
  late cycle     the servo cycle started, or sent its frame, off time by more than --late
  command step   the planner's position command itself had a step larger than --step
  on time        command smooth, cycle on time: the frame got lost or late after the PC sent
                 it, or it is the drive or the load
Writes logs/clunk/<stamp>_jumps.txt and _jumps_events.csv.gz (the cycles around each jump,
tracked in git), and the full recording as _jumps.npz (stays on this PC).
What each answer means: docs/JERK_LIMITING.md, "Command jumps".
"""
import argparse
import gzip
import os
import signal
import subprocess
import tempfile
import time

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = "sampler.1"
COLS = ["wake_ns", "send_ns", "x_cmd", "y_cmd", "z_cmd", "x_ferr", "y_ferr", "z_ferr",
        "x_torque", "y_torque", "line", "dc_err_ns", "dc_resets"]
SCALE = 13107.2      # counts/mm, XYZ
JUMP_UM = 8.0        # normal motion stays under 6 (logs/clunk, 400 000 cycles)
BOXES = ["dc resync", "late cycle", "command step", "on time"]


def halcmd(*a):
    r = subprocess.run(["halcmd", *a], capture_output=True, text=True, timeout=5)
    if r.returncode:
        raise SystemExit(f"halcmd {' '.join(a)}: {r.stderr.strip() or r.stdout.strip()}\n"
                         "Is LinuxCNC running, and is its rip-environment sourced in this "
                         "terminal (see the top of this script)?")
    return r.stdout.strip()


def record(seconds):
    """Returns (rows, warnings)."""
    if halcmd("getp", f"{S}.enable") == "TRUE":
        raise SystemExit(f"{S} is already recording. If nothing else uses it: "
                         f"halcmd setp {S}.enable 0")
    depth = int(halcmd("getp", f"{S}.curr-depth"))
    if depth:                                         # left over from a killed run
        subprocess.run(["halsampler", "-c", "1", "-n", str(depth)],
                       stdout=subprocess.DEVNULL, timeout=20, check=False)
    over0, warn, stop = int(halcmd("getp", f"{S}.overruns")), [], []
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.append(1))
    with tempfile.NamedTemporaryFile("w+", suffix=".txt") as tmp:
        # own session: Ctrl+C must not stop halsampler before the FIFO is empty
        p = subprocess.Popen(["halsampler", "-c", "1"], stdout=tmp, start_new_session=True)
        try:
            halcmd("setp", f"{S}.enable", "1")
            t0 = time.monotonic()
            print("recording, Ctrl+C to stop" if not seconds else f"recording {seconds:g} s",
                  flush=True)
            while not stop and p.poll() is None and (not seconds or time.monotonic() - t0 < seconds):
                time.sleep(0.1)
        finally:
            halcmd("setp", f"{S}.enable", "0")
            took = time.monotonic() - t0
            for _ in range(100):
                if p.poll() is not None or int(halcmd("getp", f"{S}.curr-depth")) == 0:
                    break
                time.sleep(0.02)
            time.sleep(0.2)
            p.terminate()
            p.wait(timeout=5)
        tmp.seek(0)
        rows = parse(tmp)
    lost = int(halcmd("getp", f"{S}.overruns")) - over0
    if lost:
        warn.append(f"{lost} overruns: cycles are missing, and a gap can look like a jump")
    if not len(rows):
        raise SystemExit("nothing was recorded (is the servo thread running?)")
    if abs(len(rows) - took * 1000) > 0.05 * took * 1000 + 200:
        warn.append(f"{len(rows)} cycles in {took:.1f} s: the count is off")
    return rows, warn


def parse(lines):
    """halsampler text to an array. Skips "overrun" and half lines. Ten minutes is 600 000 rows."""
    good = [ln for ln in lines if ln[:1] in "-0123456789" and len(ln.split()) == len(COLS)]
    return np.loadtxt(good, ndmin=2) if good else np.empty((0, len(COLS)))


def running_median(x, n=15):
    v = np.lib.stride_tricks.sliding_window_view(np.pad(x, (n // 2, n // 2), mode="edge"), n)
    return np.concatenate([np.median(v[i:i + 100000], axis=1) for i in range(0, len(v), 100000)])


def analyze(d, late_us=100.0, step_um=4.0):
    """One dict per jump, plus the per-cycle arrays the report uses."""
    c = {n: d[:, i] for i, n in enumerate(COLS)}
    per = np.median(c["wake_ns"])
    wake, send = [(c[k] - np.median(c[k])) / 1000 for k in ("wake_ns", "send_ns")]
    wake[0] = send[0] = 0
    cmd = d[:, 2:5]
    ferr = d[:, 5:8] / SCALE * 1000
    vel = np.zeros(len(d))
    vel[1:] = np.linalg.norm(np.diff(cmd, axis=0), axis=1) * 1e9 / per       # mm/s
    step = np.zeros(len(d))
    step[2:] = np.abs(np.diff(cmd, n=2, axis=0)).max(1) * 1000              # um per cycle
    resid = np.stack([ferr[:, k] - running_median(ferr[:, k]) for k in range(3)], 1)
    hit = np.nonzero(np.abs(resid).max(1) > JUMP_UM)[0]
    late = np.maximum(np.abs(wake), np.abs(send))
    resets = np.concatenate([[0], np.diff(c["dc_resets"])])
    ev = []
    for i in hit:
        if ev and i - ev[-1]["last"] <= 15:          # same jump, still ringing
            ev[-1]["last"] = i
            continue
        a, b = max(0, i - 6), i + 2
        box = (0 if resets[a:b].any() else 1 if late[a:b].max() > late_us
               else 2 if step[a:b].max() > step_um else 3)
        ax = int(np.abs(resid[i]).argmax())
        w = slice(max(0, i - 3), i + 4)
        ev.append(dict(i=i, last=i, box=BOXES[box], axis="XYZ"[ax],
                       um=float(np.abs(resid[i:i + 15]).max()), speed=float(vel[w].max()),
                       late=float(late[a:b].max()), step=float(step[a:b].max()),
                       repeat=bool((np.diff(d[a:b, 5 + ax]) == 0).any()),
                       line=int(c["line"][i])))
    return ev, dict(per=per, wake=wake, send=send, vel=vel, step=step, late=late,
                    torque=d[:, 8:10] * 0.1, line=c["line"], resets=resets, dc=c["dc_err_ns"] / 1000)


def report(ev, q, warn=(), blocks=False, late_us=100.0):
    hz = 1e9 / q["per"]
    move = q["vel"] > 1.0
    mins = move.sum() / hz / 60
    o = [f"WARNING: {w}" for w in warn]
    o.append(f"{len(move) / hz:.1f} s recorded, {mins * 60:.1f} s moving, cycle {q['per'] / 1000:.1f} us")
    o.append("off time (us)     p99   p99.9     max   cycles over %g" % late_us)
    for n in ("wake", "send"):
        a = np.abs(q[n])
        o.append(f"  {n:<12}{np.percentile(a, 99):7.1f} {np.percentile(a, 99.9):7.1f} {a.max():7.1f}   {(a > late_us).sum()}")
    o.append(f"  EtherCAT clock error: max {np.abs(q['dc']).max():.1f} us, resyncs {int(q['resets'].sum())}")
    o.append(f"largest step in the command: {q['step'].max():.2f} um in one cycle (0.15 g is 1.47, 0.25 g is 2.45)")
    o.append("highest torque: " + ", ".join(f"{a} {np.abs(q['torque'][:, k]).max():.0f} %" for k, a in enumerate("XY"))
             + "   (the drives stop at 80 %)")
    o.append("")
    o.append(f"JUMPS over {JUMP_UM:g} um: {len(ev)}" + (f", {len(ev) / mins:.1f} per minute of motion" if mins > 0 else ""))
    for b in BOXES:
        e = [x for x in ev if x["box"] == b]
        o.append(f"  {b:<13}{len(e):5d}" + (f"   median {np.median([x['um'] for x in e]):.0f} um, "
                 f"{np.median([x['um'] / max(x['speed'], 1) for x in e]):.1f} ms of travel, "
                 f"{sum(x['repeat'] for x in e)} after a repeated reading" if e else ""))
    near = np.zeros(len(move), bool)
    for x in ev:
        near[max(0, x["i"] - 20):x["i"] + 20] = True
    o.append(f"  late cycles while moving with no jump near them: {int(((q['late'] > late_us) & move & ~near).sum())}")

    n = int(hz)                                       # one second bins
    m = len(move) // n
    if m:
        lines = np.abs(np.diff(q["line"], prepend=q["line"][0])) > 0
        r = lambda a: a[:m * n].reshape(m, n).sum(1)
        mv, ln = r(move) / hz, r(lines)
        js = np.zeros(len(move))
        js[[x["i"] for x in ev]] = 1
        js = r(js)
        o += ["", "program lines/s   moving s   jumps   per minute"]
        for lo, hi in [(0, 10), (10, 30), (30, 60), (60, 100), (100, 150), (150, 250), (250, 1e9)]:
            k = (ln >= lo) & (ln < hi) & (mv > 0)
            if mv[k].sum() > 1:
                o.append(f"  {lo:>4} to {('%g' % hi) if hi < 1e9 else 'more':<7}{mv[k].sum():8.0f}{js[k].sum():8.0f}{js[k].sum() / mv[k].sum() * 60:12.1f}")
    if blocks:
        o += ["", "block   start s   moving s   mm/s   lines/s   jumps   per minute"]
        edge = np.nonzero(np.diff(np.concatenate([[0], move, [0]])))[0].reshape(-1, 2)
        runs = []
        for a, b in edge:
            if runs and a - runs[-1][1] < 0.7 * hz:
                runs[-1][1] = b
            else:
                runs.append([a, b])
        for k, (a, b) in enumerate([x for x in runs if x[1] - x[0] > hz], 1):
            s = (b - a) / hz
            j = sum(a <= x["i"] < b + 20 for x in ev)
            o.append(f"{k:>5}{a / hz:10.1f}{s:11.1f}{q['vel'][a:b].mean():7.0f}"
                     f"{(np.diff(q['line'][a:b]) != 0).sum() / s:10.0f}{j:8d}{j / s * 60:13.1f}")
    if ev:
        o += ["", "largest jumps:   time s    axis   um   mm/s   off time us   step um   line   box"]
        for x in sorted(ev, key=lambda e: -e["um"])[:15]:
            o.append(f"{x['i'] / hz:22.3f}{x['axis']:>7}{x['um']:6.0f}{x['speed']:7.0f}"
                     f"{x['late']:12.0f}{x['step']:11.2f}{x['line']:8d}   {x['box']}")
    return "\n".join(o)


def save(d, ev, text, tag):
    out = os.path.join(REPO, "logs", "clunk")
    os.makedirs(out, exist_ok=True)
    base = os.path.join(out, time.strftime("%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "") + "_jumps")
    np.savez_compressed(base + ".npz", **{n: d[:, i] if "cmd" in n else d[:, i].astype(np.int64)
                                          for i, n in enumerate(COLS)})
    with open(base + ".txt", "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    if ev:
        with gzip.open(base + "_events.csv.gz", "wt") as fh:
            fh.write("jump,box,cycle," + ",".join(COLS) + "\n")
            for k, x in enumerate(ev[:300]):
                for i in range(max(0, x["i"] - 25), min(len(d), x["i"] + 40)):
                    fh.write(f"{k},{x['box']},{i}," + ",".join(f"{v:.10g}" for v in d[i]) + "\n")
    print("saved", base + ".txt")


def selftest():
    n = 60000
    rng = np.random.default_rng(1)
    d = np.zeros((n, len(COLS)))
    t = np.arange(n) / 1000
    d[:, 0] = d[:, 1] = 1e6
    d[:, :2] += rng.normal(0, 3000, (n, 2))
    d[:, 2], d[:, 3] = 20 * np.cos(t * 4), 20 * np.sin(t * 4)             # 80 mm/s circle
    v = np.gradient(d[:, 2:5], axis=0) * 1000
    d[:, 5:8] = (v * 0.0003 + rng.normal(0, 0.0006, v.shape)) * SCALE
    d[:, 10] = np.arange(n) // 10

    def glitch(i):                                                       # 1 ms late to the drive
        d[i:i + 2, 5:8] += v[i:i + 2] * np.array([[-0.5], [0.5]]) * 1e-3 * SCALE
    want = {}
    for i, box in ((10000, "late cycle"), (20000, "command step"), (30000, "on time"), (40000, "dc resync")):
        glitch(i)
        want[i] = box
    d[9999, 0] += 400e3
    d[10000, 0] -= 400e3
    d[20000:, 2] += 0.03
    d[40000:, 12] += 1
    d[50000, 1] += 300e3                                                  # late, but no jump
    ev, q = analyze(d)
    got = {x["i"]: x["box"] for x in ev}
    text = report(ev, q, blocks=True)
    lines = ["overrun\n", "1 2 3\n"] + [" ".join(f"{v:.6f}" for v in row) + " \n" for row in d[:50]]
    ok = (parse(lines).shape == (50, len(COLS)) and parse([]).shape[0] == 0 and len(ev) == 4 and all(any(abs(i - j) <= 2 and b == want[i] for j, b in got.items()) for i in want)
          and "with no jump near them: 1" in text)
    quiet = len(analyze(np.delete(d, np.s_[9000:41000], 0)[:9000])[0]) == 0
    print(text)
    print("selftest", "OK" if ok and quiet else f"FAILED {got}")
    return 0 if ok and quiet else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--late", type=float, default=100.0, help="us off time that counts as late (100)")
    ap.add_argument("--step", type=float, default=4.0, help="um command step that counts (4)")
    ap.add_argument("--blocks", action="store_true")
    ap.add_argument("--tag", default="", help="extra text in the file names")
    ap.add_argument("--analyze", metavar="NPZ")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    warn = []
    if a.analyze:
        z = np.load(a.analyze)
        d = np.stack([z[n].astype(float) for n in COLS], 1)
    else:
        d, warn = record(a.seconds)
    if len(d) < 100:
        raise SystemExit("too short to say anything")
    ev, q = analyze(d, a.late, a.step)
    text = report(ev, q, warn, a.blocks, a.late)
    print(text)
    if not a.analyze:
        save(d, ev, text, "".join(c for c in a.tag if c.isalnum() or c in "-_"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
