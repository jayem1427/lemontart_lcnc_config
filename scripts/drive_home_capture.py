#!/usr/bin/env python3
"""Home ONE drive-homed axis under watch, and record what the drive did.

While a drive homes itself, LinuxCNC's following-error check is blind and the
limit switches are ignored. This wrapper adds two software watchdogs that turn
the machine OFF, and captures the drive's own following error (60F4), torque
and LinuxCNC's command at the servo rate (sampler.0, as the tuner does), so
the hand-back from homing mode to position mode can be judged.

    source ~/src/linuxcnc-tpnext/scripts/rip-environment
    python3 scripts/drive_home_capture.py A            # checks only
    python3 scripts/drive_home_capture.py A --run      # home A, capture, verdict
    python3 scripts/drive_home_capture.py X --run

Watchdogs (both -> machine OFF, joint left unhomed):
  1. drive following error above --ferr-limit counts at any time
  2. X / Y / Z only: the axis moves AWAY from its home switch by more than
     --wrong-way mm before the switch has been seen (a search in the wrong
     direction would otherwise run until the 60-90 s timeouts)
They react in tens of ms. They are not a safety function: hand on the E-stop.
A timeout, Ctrl+C, an error or no samples also turn the machine OFF.

Stop the Servo Tuning plot first (one reader on sampler.0).
Saves logs/drive_homing/<time>_drivehome_<AXIS>.csv and .txt.
"""
import argparse
import atexit
import datetime
import os
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "probe_basic", "python"))

import linuxcnc  # noqa: E402
import rt_capture  # noqa: E402

AX = {"X": 0, "Y": 1, "Z": 2, "A": 3}
SCALE = {"X": 13107.2, "Y": 13107.2, "Z": 13107.2, "A": 364.0889}
UNIT = {"X": "mm", "Y": "mm", "Z": "mm", "A": "deg"}
# HAL signal of the home switch as LinuxCNC sees it, and the direction (sign) of the switch
SWITCH = {"X": ("x-home", -1), "Y": ("yz-home", -1), "Z": ("z-home", +1)}


def hc(*args):
    r = subprocess.run(["halcmd"] + list(args), capture_output=True, text=True)
    return r.stdout.strip()


def getp(pin):
    return hc("getp", pin)


def num(pin):
    try:
        return float(getp(pin))
    except ValueError:
        return float("nan")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("axis", choices=list(AX))
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--ferr-limit", type=float, default=None,
                    help="drive following error that trips the watchdog, counts "
                         "(default 5000 = 0.38 mm linear, 3000 = 8.2 deg on A)")
    ap.add_argument("--wrong-way", type=float, default=1.5, help="mm away from the switch that trips watchdog 2")
    ap.add_argument("--timeout", type=float, default=100.0)
    a = ap.parse_args()
    ax, n = a.axis, AX[a.axis]
    scale = SCALE[ax]
    ferr_limit = a.ferr_limit or (3000.0 if ax == "A" else 5000.0)

    c, s = linuxcnc.command(), linuxcnc.stat()
    s.poll()
    ini = linuxcnc.ini(s.ini_filename)
    want = {k: ini.find("JOINT_%d" % n, "DRIVE_HOME_" + k) for k in ("ENABLE", "METHOD", "SPEED_FAST", "SPEED_SLOW", "ACCEL")}
    problems = []
    if s.task_state != linuxcnc.STATE_ON:
        problems.append("machine is not ON")
    if s.interp_state != linuxcnc.INTERP_IDLE:
        problems.append("a program is running")
    if s.spindle[0]["enabled"]:
        problems.append("spindle is on")
    if getp("joint.%d.is-custom-homing" % n) != "TRUE":
        problems.append("joint %d is not on drive homing (DRIVE_HOME_ENABLE = %s)" % (n, want["ENABLE"]))
    for j in range(4):
        if getp("joint.%d.cia-peer-abort" % j) == "TRUE":
            problems.append("joint %d is in abort recovery (cia-peer-abort TRUE): restart LinuxCNC" % j)
        if int(num("joint.%d.cia-state" % j)) != 0:
            problems.append("joint %d homing state machine is not idle" % j)
    if int(num("lcec.0.%d.opmode-display" % n)) != 8:
        problems.append("drive is not in CSP (opmode-display %s)" % getp("lcec.0.%d.opmode-display" % n))
    pdo = {"METHOD": "home-method", "SPEED_FAST": "home-speed-fast", "SPEED_SLOW": "home-speed-slow", "ACCEL": "home-accel"}
    for k, pin in pdo.items():
        v = num("lcec.0.%d.%s" % (n, pin))
        if want[k] is None or abs(v - float(want[k])) > 0.5:
            problems.append("lcec.0.%d.%s = %s but the INI says %s" % (n, pin, getp("lcec.0.%d.%s" % (n, pin)), want[k]))
    if int(num("lcec.0.%d.home-offset" % n)) != 0 or int(num("lcec.0.%d.home-calc-method" % n)) != 0:
        problems.append("drive home-offset / home-calc-method are not 0")
    sw = SWITCH.get(ax)
    on_switch = None
    if sw:
        on_switch = hc("gets", sw[0]) == "TRUE"
        if ax in ("Y", "Z") and on_switch:  # HAL aborts a Y or Z drive home that starts on its switch
            problems.append("the %s home switch is closed: jog %s off it first" % (ax, ax))
    if rt_capture._getp("sampler.0.enable") >= 0.5:
        problems.append("sampler.0 is busy: stop the Servo Tuning plot")

    print("%s (joint %d): method %s, fast %s, slow %s counts/s, accel %s; home switch now %s; watchdogs: ferr > %.0f counts%s" % (
        ax, n, want["METHOD"], want["SPEED_FAST"], want["SPEED_SLOW"], want["ACCEL"],
        {None: "n/a", True: "CLOSED", False: "open"}[on_switch], ferr_limit,
        ", or %.1f mm the wrong way" % a.wrong_way if sw else ""))
    if problems:
        print("NOT RUNNING:\n  " + "\n  ".join(problems))
        return 2
    if not a.run:
        print("checks OK. Add --run to home %s." % ax)
        return 0

    raw0 = int(num("lcec.0.%d.pos-fb" % n))
    events, trip = [], []
    stop = threading.Event()
    cap = rt_capture.RtCapture(ax)
    cap.start()
    # FIX 2026-12-31: no samples = blind ferr watchdog: don't home.
    time.sleep(0.3)
    if not cap._rows:
        cap.abort()
        print("NOT RUNNING:\n  no samples from sampler.0, the watchdog would be blind")
        return 2
    t0 = time.monotonic()

    def log(msg):
        events.append("%7.3f s  %s" % (time.monotonic() - t0, msg))
        print(events[-1], flush=True)

    def off(reason):
        if not trip:
            trip.append(reason)
            c.state(linuxcnc.STATE_OFF)
            log("WATCHDOG -> MACHINE OFF: " + reason)

    def fast_watch():      # every ~5 ms, from the realtime stream
        count, seen_at = 0, time.monotonic()
        while not stop.is_set():
            if len(cap._rows) != count:
                count, seen_at = len(cap._rows), time.monotonic()
            elif time.monotonic() - seen_at > 0.2:
                off("no samples from sampler.0 for 0.2 s")
            f = cap.latest_ferr_counts
            if f is not None and abs(f) > ferr_limit:
                off("drive following error %.0f counts (%.3f %s) > %.0f" % (f, f / scale, UNIT[ax], ferr_limit))
            time.sleep(0.005)

    # FIX 2026-12-31: Ctrl+C, a closed terminal or an error must not leave it homing unwatched.
    # done/trip are set below; the normal end is os._exit, which skips this.
    def off_on_exit():
        if not done:
            off("script stopped before homing finished")

    done = False
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.default_int_handler)
    atexit.register(off_on_exit)
    threading.Thread(target=fast_watch, daemon=True).start()
    time.sleep(0.3)
    c.mode(linuxcnc.MODE_MANUAL)
    c.wait_complete()
    c.teleop_enable(0)
    c.wait_complete()
    c.home(n)
    log("home requested")

    last = (None, None)
    seen_switch = bool(on_switch)
    while time.monotonic() - t0 < a.timeout:
        s.poll()
        state = int(num("joint.%d.cia-state" % n))
        mode = int(num("lcec.0.%d.opmode-display" % n))
        if (state, mode) != last:
            log("cia-state %d, drive opmode %d" % (state, mode))
            last = (state, mode)
        if sw and not seen_switch:
            if hc("gets", sw[0]) == "TRUE":
                seen_switch = True
                log("home switch closed")
            else:
                moved = (int(num("lcec.0.%d.pos-fb" % n)) - raw0) / scale
                if moved * sw[1] < -a.wrong_way:
                    off("moved %.2f mm AWAY from the home switch before reaching it" % abs(moved))
        if s.task_state != linuxcnc.STATE_ON:
            log("machine is no longer ON")
            break
        if s.homed[n] and not s.joint[n]["homing"] and s.joint[n]["inpos"] and state == 0:
            done = True
            log("homed, final move finished")
            break
        if trip:
            break
        time.sleep(0.03)
    else:
        off("no completion within %.0f s" % a.timeout)
    time.sleep(0.5)
    stop.set()
    status = int(num("lcec.0.%d.status-word" % n)) if getp("lcec.0.%d.status-word" % n) else -1
    err = subprocess.run(["ethercat", "upload", "-p", str(n), "-t", "uint16", "0x603F", "0"],
                         capture_output=True, text=True).stdout.strip()
    try:
        data = cap.stop()
        health = "ok"
    except rt_capture.CaptureError as exc:
        data, health = cap._to_axis(), "UNTRUSTED: %s" % exc
    ferr = data.ferr_counts
    cmd = data.pos_cmd
    tq = data.torque_pct
    fs = data.fs_hz
    # the hand-back: where LinuxCNC's command is re-synced (its largest single-cycle step)
    steps = [abs(cmd[i + 1] - cmd[i]) for i in range(len(cmd) - 1)] or [0.0]
    k = max(range(len(steps)), key=steps.__getitem__)
    lo, hi = max(k - 50, 0), min(k + 250, len(ferr))
    hb_ferr = max((abs(v) for v in ferr[lo:hi]), default=0.0)
    hb_tq = max((abs(v) for v in tq[lo:hi]), default=0.0)
    s.poll()
    L = [
        "# drive home %s, %s" % (ax, datetime.datetime.now().isoformat(timespec="seconds")),
        "result: %s" % ("HOMED" if done else "NOT HOMED" + (" (" + trip[0] + ")" if trip else "")),
        "capture: %d samples at %.0f Hz, %s" % (len(ferr), fs, health),
        "drive following error (60F4): max %.0f counts = %.4f %s over the whole home" % (
            max((abs(v) for v in ferr), default=0), max((abs(v) for v in ferr), default=0) / scale, UNIT[ax]),
        "torque: max %.0f %% rated" % max((abs(v) for v in tq), default=0),
        "hand-back (command re-synced at t = %.3f s, step %.4f %s, expected: the drive's new zero):" % (k / fs, steps[k], UNIT[ax]),
        "  in the 50 ms before / 250 ms after it: drive following error max %.0f counts (%.4f %s), torque max %.0f %%" % (
            hb_ferr, hb_ferr / scale, UNIT[ax], hb_tq),
        "  verdict: %s" % ("CLEAN" if hb_ferr < ferr_limit / 5 else "ROUGH: look at the CSV before homing anything with a load"),
        "drive position after homing, before LinuxCNC's final move would be 0 counts at the index;",
        "  now (after the move to HOME): raw %d counts, joint %.4f %s, homed=%s" % (
            int(num("lcec.0.%d.pos-fb" % n)), s.joint_actual_position[n], UNIT[ax], bool(s.homed[n])),
        "statusword at the end: 0x%04x (bit10 %d, bit12 %d, bit13 %d, bit15 %d); last drive error 603F: %s" % (
            status & 0xFFFF, status >> 10 & 1, status >> 12 & 1, status >> 13 & 1, status >> 15 & 1, err),
        "events:",
    ] + ["  " + e for e in events]
    print("\n" + "\n".join(L))
    d = os.path.join(REPO, "logs", "drive_homing")
    os.makedirs(d, exist_ok=True)
    stem = os.path.join(d, datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_drivehome_" + ax)
    with open(stem + ".csv", "w") as fh:
        fh.write("t_s,pos_cmd,ferr_counts,torque_pct\n")
        for i in range(len(ferr)):
            fh.write("%.4f,%.6f,%.0f,%.1f\n" % (i / fs, cmd[i], ferr[i], tq[i]))
    with open(stem + ".txt", "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("saved", stem + ".csv and .txt")
    sys.stdout.flush()
    os._exit(0 if done and not trip else 1)


if __name__ == "__main__":
    sys.exit(main())
