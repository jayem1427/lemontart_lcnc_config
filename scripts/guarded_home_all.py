#!/usr/bin/env python3
"""REF ALL with a software guard that turns the machine OFF if an axis oscillates.

    source ~/src/linuxcnc-tpnext/scripts/rip-environment
    python3 scripts/guarded_home_all.py            # checks only
    python3 scripts/guarded_home_all.py --run      # machine must be ON

The guard reads every drive's following error (60F4) at the servo rate through
sampler.0 (rt_capture.RtStream) and trips on either of:
  - oscillation: within the last 100 ms, the following error crossed
    +/-OSC_AMP at least OSC_REVERSALS times (alternating sign). A normal move
    has a slow following error with a few crossings at most.
  - size: |following error| above HARD_LIMIT counts.
It reacts in tens of ms. It is NOT a safety function; it exists because the
2026-11-28 vibration (docs/DRIVE_HOMING.md) gave no drive fault at all.
Also refuses to start if any joint is in abort recovery, or if the capture
delivers no samples. A timeout, Ctrl+C or a stalled capture turns the machine OFF.
"""
import os
import signal
import subprocess
import sys
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "probe_basic", "python"))
import linuxcnc  # noqa: E402
import rt_capture  # noqa: E402

AXES = (("X", 0), ("Y", 4), ("Z", 8), ("A", 12))
OSC_AMP = 150          # counts (11 um on X/Y/Z)
OSC_REVERSALS = 6      # alternating crossings in 100 ms = 30 Hz or faster
HARD_LIMIT = 3000      # counts (0.23 mm on X/Y/Z); the drives fault at 6554 after 250 ms
WINDOW = 100           # servo cycles
NO_SAMPLE_S = 0.2      # no new row for this long = the guard is blind


def hc(*a):
    return subprocess.run(["halcmd"] + list(a), capture_output=True, text=True).stdout.strip()


def reversals(vals):
    n, last = 0, 0
    for v in vals:
        sgn = 1 if v > OSC_AMP else (-1 if v < -OSC_AMP else 0)
        if sgn and sgn != last:
            if last:
                n += 1
            last = sgn
    return n


def main():
    run = "--run" in sys.argv
    c, s = linuxcnc.command(), linuxcnc.stat()
    s.poll()
    problems = []
    if s.task_state != linuxcnc.STATE_ON:
        problems.append("machine is not ON")
    if s.interp_state != linuxcnc.INTERP_IDLE:
        problems.append("a program is running")
    if s.spindle[0]["enabled"]:
        problems.append("spindle is on")
    for j in range(4):
        if hc("getp", "joint.%d.cia-peer-abort" % j) == "TRUE":
            problems.append("joint %d is in abort recovery: restart LinuxCNC" % j)
    if rt_capture._getp("sampler.0.enable") >= 0.5:
        problems.append("sampler.0 is busy")
    print("drive homing: %s" % {"XYZA"[j]: hc("getp", "joint.%d.is-custom-homing" % j) for j in range(4)})
    if problems:
        print("NOT RUNNING:\n  " + "\n  ".join(problems))
        return 2
    if not run:
        print("checks OK. Add --run for a guarded REF ALL.")
        return 0

    stream = rt_capture.RtStream(seconds=180.0)
    stream.start()
    # FIX 2026-12-31: a guard with no samples can never trip, so don't home without them.
    wait = time.monotonic()
    while len(stream._rows) < WINDOW and time.monotonic() - wait < 2.0:
        time.sleep(0.05)
    if len(stream._rows) < WINDOW:
        stream.stop()
        print("NOT RUNNING:\n  no samples from sampler.0, the guard would be blind")
        return 2
    for sig in (signal.SIGTERM, signal.SIGHUP):   # closed terminal: same as Ctrl+C
        signal.signal(sig, signal.default_int_handler)
    stop, trip = threading.Event(), []
    peak = {a: 0.0 for a, _ in AXES}

    def guard():
        newest, seen_at = None, time.monotonic()
        while not stop.is_set():
            if stream._rows[-1] is not newest:
                newest, seen_at = stream._rows[-1], time.monotonic()
            elif time.monotonic() - seen_at > NO_SAMPLE_S and not trip:
                trip.append("no samples from sampler.0 for %.1f s" % NO_SAMPLE_S)
                c.state(linuxcnc.STATE_OFF)
                print("GUARD -> MACHINE OFF: " + trip[0], flush=True)
            rows = list(stream._rows)[-WINDOW:]
            for name, k in AXES[:3]:          # A is a bare motor with a 10 deg window
                vals = [r[k] for r in rows]
                if not vals:
                    continue
                m = max(abs(v) for v in vals)
                peak[name] = max(peak[name], m)
                why = None
                if m > HARD_LIMIT:
                    why = "%s drive following error %.0f counts" % (name, m)
                elif reversals(vals) >= OSC_REVERSALS:
                    why = "%s is oscillating (%d reversals of +/-%d counts in 100 ms)" % (name, reversals(vals), OSC_AMP)
                if why and not trip:
                    trip.append(why)
                    c.state(linuxcnc.STATE_OFF)
                    print("GUARD -> MACHINE OFF: " + why, flush=True)
            time.sleep(0.005)

    watcher = threading.Thread(target=guard, daemon=True)
    watcher.start()
    time.sleep(0.5)
    done = False
    t0 = time.monotonic()
    try:
        c.mode(linuxcnc.MODE_MANUAL)
        c.wait_complete()
        c.teleop_enable(0)
        c.wait_complete()
        t0 = time.monotonic()
        c.home(-1)
        while time.monotonic() - t0 < 150:
            s.poll()
            if trip or s.task_state != linuxcnc.STATE_ON or not watcher.is_alive():
                break
            if all(s.homed[:4]) and not any(j["homing"] for j in s.joint[:4]) and time.monotonic() - t0 > 2:
                done = True
                break
            time.sleep(0.05)
        time.sleep(0.5)
    finally:
        # FIX 2026-12-31: never leave homing running after the guard is gone.
        if not done or trip:
            c.state(linuxcnc.STATE_OFF)
            print("MACHINE OFF: homing did not finish under the guard", flush=True)
    stop.set()
    ov = stream.overruns()
    stream.stop()
    time.sleep(0.2)
    s.poll()
    print("RESULT: %s in %.1f s | homed %s | machine %s | peak drive following error (counts) %s | guard: %s | overruns %d" % (
        "ALL HOMED" if done else "NOT FINISHED", time.monotonic() - t0, [bool(x) for x in s.homed[:4]],
        "ON" if s.task_state == linuxcnc.STATE_ON else "OFF",
        {k: int(v) for k, v in peak.items() if k != "A"}, trip[0] if trip else "never tripped", ov), flush=True)
    os._exit(0 if done and not trip else 1)


if __name__ == "__main__":
    sys.exit(main())
