#!/usr/bin/env python3
"""Stall guard: message + trip log on the machine, and an offline replay test.

The guard itself is realtime HAL (stall_guard.hal). As a HAL component this only
tells the operator what tripped and appends a row to logs/stall_guard.csv.

    python3 scripts/stall_guard.py --show [N]            last N trips (default 20)
    python3 scripts/stall_guard.py --replay LOG [LOG..]  run stall_guard.hal over signal logs
    python3 scripts/stall_guard.py --selftest            logic test, no LinuxCNC needed
    python3 scripts/stall_guard.py --check               wiring test against the other HAL files
      --set PIN=VALUE   try another limit, e.g. --set stall-z-cmp.min=-40

--replay reads the real stall_guard.hal and evaluates it row by row (100 Hz, the
machine runs it at 1 kHz). It shows when the guard would have tripped; it cannot
show what the cut would have done after the feed stopped.
Logs have no motion type or run state, so a requested feed under 9000 mm/min
counts as a cutting move and the program counts as running throughout.
"""
import csv
import datetime
import gzip
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAL_FILE = os.path.join(ROOT, "stall_guard.hal")
LOG_PATH = os.path.join(ROOT, "logs", "stall_guard.csv")
# New columns go at the END, so rows logged under an older header still line up.
FIELDS = ["time", "check", "action", "z_torque_pct", "amps", "program", "line", "x", "y", "z",
          "rpm_fb", "rpm_cmd", "link_lost", "x_torque_pct", "y_torque_pct"]
REASONS = {
    "z": "Z is pushing too hard",
    "load": "spindle load too high in a ramp",
    "spindle": "spindle is not at the commanded speed",
    "x": "X servo torque is high",
    "y": "Y servo torque is high",
}
WARN_ONLY = ("x", "y")   # issue #79: message and log row only, once per program run
LIFT_CHECKS = ("z", "load")   # a spindle trip holds only: never drag a cutter that may not be turning
LINK_LOST_TEXT = ("VFD LINK LOST. THE SPINDLE MAY STILL BE RUNNING. "
                  "Use the E-stop that cuts power, or the VFD's own stop. ")
ARRIVED = 0.05   # mm: a lift move counts as done only this close to its target
# Pins of the component, by type
BIT_PINS = ("trip-z", "trip-load", "trip-spindle", "trip-x", "trip-y", "link-lost", "holding", "retract-enable")
FLOAT_PINS = ("z-torque", "amps", "rpm-fb", "rpm-cmd", "x-torque", "y-torque")


# ---------------------------------------------------------------- on the machine
def message(check, holding, z, amps, retract=False, rpm=(0.0, 0.0), link_lost=False, torque=0.0):
    if check in WARN_ONLY:
        return "STALL GUARD: %s (%.0f %%). Warn only: feed NOT stopped." % (REASONS[check], torque)
    if check == "spindle" and link_lost:   # LinuxCNC cuts messages at about 250 characters
        return ("STALL GUARD: " + LINK_LOST_TEXT + ("Feed stopped. Press STOP." if holding else
                                                    "Warn only: feed NOT stopped."))
    if check == "spindle":
        head = "STALL GUARD: %s (%.0f of %.0f rpm, %.1f A). " % (REASONS[check], rpm[0], rpm[1], amps)
    else:
        head = "STALL GUARD: %s (Z %.0f %%, %.1f A). " % (REASONS[check], z, amps)
    if link_lost:   # FIX 2026-12-31: M5 cannot reach the VFD, say so first
        head += LINK_LOST_TEXT
    if not holding:
        return head + "Warn only: feed NOT stopped."
    if retract:
        return head + "Job stopped, lifting Z to the top. Check the cutter before restarting."
    if link_lost:
        return head + "Feed stopped. Press STOP."
    if check == "spindle":
        return head + ("Feed stopped. Press STOP, check the spindle, then jog Z up. "
                       "To carry on: FEED HOLD, then CYCLE START.")
    return head + ("Feed stopped, spindle still on. Press STOP, then jog Z up and check the cutter. "
                   "To carry on: FEED HOLD, then CYCLE START.")


# ---- START REVERT: STALL RETRACT (2026-12-22) ----
# On a trip in STOP mode: abort the job, then lift Z only, to G53 Z0. The first
# RETRACT_STEP mm go up at RETRACT_FEED so a welded lump or a broken stub comes out
# gently, then a rapid to the top. X and Y never move. The abort runs on_abort.ngc
# (M5), but the lift starts while the VFD is still slowing the spindle down.
# Off: setp stall-guard.retract-enable 0 in stall_guard.hal (feed hold only, as before).
RETRACT_STEP = 5.0     # mm at feed before the rapid
RETRACT_FEED = 500.0   # mm/min
RETRACT_WAIT = 3.0     # s to wait for the abort and for feed-inhibit to clear


def retract_lines(z_machine):
    """MDI lines that lift Z from z_machine (G53 mm) to G53 Z0. Never above Z0 (rule 2)."""
    if z_machine >= -0.01:
        return []
    step = min(z_machine + RETRACT_STEP, 0.0)
    # FIX 2026-12-31: G21 G94, or an inch or G95 program turns these numbers into a plunge.
    lines = ["G21 G94 G90 G53 G1 Z%.4f F%.0f" % (step, RETRACT_FEED)]
    if step < 0.0:
        lines.append("G21 G90 G53 G0 Z0")
    return lines


def wait_move(lc, stat, target, sleep):
    """True once Z has arrived at target. False if the move was stopped, refused or stuck."""
    t = stopped = 0.0
    while t < 60.0:   # feed override can slow the move
        sleep(0.05)
        t += 0.05
        stat.poll()
        if stat.task_state != lc.STATE_ON:
            return False
        if stat.interp_state == lc.INTERP_IDLE and stat.inpos:
            if abs(stat.actual_position[2] - target) <= ARRIVED:
                return True
            stopped += 0.05
            if stopped >= 0.5:
                return False
        else:
            stopped = 0.0
    return False


def retract(lc, stat, cmd, holding_pin, sleep=time.sleep):
    """Abort and lift Z. Returns a short result for the log. lc is the linuxcnc module."""
    stat.poll()
    if stat.task_state != lc.STATE_ON or stat.estop:
        return "no retract: machine not on"
    if not stat.homed[2]:
        cmd.abort()
        return "aborted, no retract: Z not homed"
    cmd.abort()
    # Wait for the program to stop (that clears the HAL latch, so feed-inhibit drops).
    t = 0.0
    while t < RETRACT_WAIT:
        sleep(0.05)
        t += 0.05
        stat.poll()
        if stat.interp_state == lc.INTERP_IDLE and not holding_pin():
            break
    else:
        return "aborted, no retract: still busy or feed held after %.0f s" % RETRACT_WAIT
    if stat.task_state != lc.STATE_ON:
        return "aborted, no retract: machine went off"
    lines = retract_lines(stat.actual_position[2])
    cmd.mode(lc.MODE_MDI)
    cmd.wait_complete(2.0)
    for line in lines:
        cmd.mdi(line)
        # FIX 2026-12-31: send the next line only if this one really arrived. An operator STOP,
        # a refused move or 0 % feed override all leave Z short of the target.
        if not wait_move(lc, stat, float(line.split("Z")[1].split()[0]), sleep):
            if stat.task_state == lc.STATE_ON:
                if stat.interp_state != lc.INTERP_IDLE or not stat.inpos:
                    cmd.abort()   # or the stuck move would run later
                cmd.spindle(lc.SPINDLE_OFF)   # stops the spindle without going back into MDI
            return "aborted, retract interrupted"
    # on_abort.ngc already sends M5 M9, but an abort once left the spindle on (2026-12-17).
    cmd.mdi("M5 M9")
    cmd.wait_complete(2.0)
    cmd.mode(lc.MODE_MANUAL)  # so jog works afterwards (see issue #78)
    return "aborted, Z lifted to G53 Z0" if lines else "aborted, Z already at the top"
# ---- END REVERT: STALL RETRACT ----


def fix_header(path):
    """Bring an older log's header up to FIELDS so new rows do not land in the wrong columns."""
    if not os.path.exists(path) or not os.path.getsize(path):
        return
    with open(path, newline="") as fh:
        head, _, rest = fh.read().partition("\n")
    old = head.rstrip("\r").split(",")
    if old == FIELDS:
        return
    if old != FIELDS[:len(old)]:
        os.replace(path, path + ".old")   # not ours: keep it, start a new file
        return
    with open(path + ".tmp", "w", newline="") as fh:
        fh.write(",".join(FIELDS) + "\r\n" + rest)
    os.replace(path + ".tmp", path)


def append(row, path=None):
    path = path or LOG_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fix_header(path)
    new = not os.path.exists(path) or not os.path.getsize(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


class Guard:
    """What the component does each cycle: messages, CSV rows, the lift. pins is read by name."""

    def __init__(self, pins, lc, log=append, sleep=time.sleep):
        self.c, self.lc, self.log, self.sleep = pins, lc, log, sleep
        self.stat = self.cmd = None
        self.prev = dict.fromkeys(REASONS, False)
        self.warned = set()   # warn-only checks already reported in this program run
        self.was_holding = False
        self.told_link = False

    def command(self):
        self.cmd = self.cmd or self.lc.command()
        return self.cmd

    def status(self):
        self.stat = self.stat or self.lc.stat()
        self.stat.poll()
        return self.stat

    def say(self, text):
        try:
            self.command().error_msg(text)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("%s (%s)\n" % (text, exc))

    def cycle(self):
        c, new_trip = self.c, False
        if self.warned:
            try:
                if self.status().interp_state == self.lc.INTERP_IDLE:
                    self.warned.clear()
            except Exception:  # noqa: BLE001
                pass
        for check in REASONS:
            on = bool(c["trip-" + check])
            edge, self.prev[check] = on and not self.prev[check], on
            if not edge:
                continue
            if check in WARN_ONLY:
                if check in self.warned:
                    continue
                self.warned.add(check)
            else:
                new_trip = True
            self.trip(check)
        holding, lost = bool(c["holding"]), bool(c["link-lost"])
        if lost and c["trip-spindle"] and not self.told_link:   # link dropped after the trip
            self.told_link = True
            self.say("STALL GUARD: " + LINK_LOST_TEXT)
        if not lost:
            self.told_link = False
        if holding and not self.was_holding and not new_trip:
            self.say("STALL GUARD: switched to STOP with a warning already latched. "
                     "Feed stopped. FEED HOLD, then CYCLE START to carry on.")
        self.was_holding = holding

    def trip(self, check):
        c, warn = self.c, check in WARN_ONLY
        z, amps, lost = c["z-torque"], c["amps"], bool(c["link-lost"])
        holding = bool(c["holding"]) and not warn
        lift = holding and check in LIFT_CHECKS and bool(c["retract-enable"])
        row = {"time": datetime.datetime.now().isoformat(timespec="milliseconds"),
               "check": check, "action": "stopped" if holding else "warned",
               "z_torque_pct": "%.1f" % z, "amps": "%.2f" % amps,
               "rpm_fb": "%.0f" % c["rpm-fb"], "rpm_cmd": "%.0f" % c["rpm-cmd"], "link_lost": int(lost),
               "x_torque_pct": "%.1f" % c["x-torque"], "y_torque_pct": "%.1f" % c["y-torque"]}
        self.told_link = self.told_link or (lost and not warn)
        self.say(message(check, holding, z, amps, lift, (c["rpm-fb"], c["rpm-cmd"]), lost,
                         c[check + "-torque"] if warn else 0.0))
        try:
            stat = self.status()
            row.update(program=os.path.basename(stat.file or ""), line=stat.motion_line)
            row.update(zip("xyz", ("%.3f" % p for p in stat.actual_position[:3])))
        except Exception:  # noqa: BLE001
            pass
        if lift:
            try:
                result = retract(self.lc, self.status(), self.command(),
                                 lambda: bool(c["holding"]), self.sleep)
            except Exception as exc:  # noqa: BLE001
                result = "retract failed: %s" % exc
            row["action"] = "stopped; " + result
            if "Z lifted" not in result and "already" not in result:
                self.say("STALL GUARD: " + result + ". Jog Z up by hand.")
        try:
            self.log(row)
        except OSError as exc:
            sys.stderr.write("stall_guard: log not written: %s\n" % exc)


def component():
    import hal
    import linuxcnc
    c = hal.component("stall-guard")
    for name in BIT_PINS:
        c.newpin(name, hal.HAL_BIT, hal.HAL_IN)
    for name in FLOAT_PINS:
        c.newpin(name, hal.HAL_FLOAT, hal.HAL_IN)
    c.ready()
    guard = Guard(c, linuxcnc)
    try:
        while True:
            guard.cycle()
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------- offline
# component type -> (input pins, output pins). Anything else in stall_guard.hal is an error.
_CONV = (("in",), ("out",))
PINS = {
    "wcomp": (("in", "min", "max"), ("out", "under", "over")),
    "lut5": (("in-0", "in-1", "in-2", "in-3", "in-4", "function"), ("out",)),
    "timedelay": (("in", "on-delay", "off-delay"), ("out",)),
    "sum2": (("in0", "in1", "gain0", "gain1", "offset"), ("out",)),
    "conv_sint_real": _CONV, "conv_uint_real": _CONV, "conv_s32_float": _CONV, "conv_u32_float": _CONV,
}
DEFAULTS = {"sum2": {"gain0": 1.0, "gain1": 1.0}, "timedelay": {"on-delay": 0.5, "off-delay": 0.5}}
# Pins owned by someone else that stall_guard.hal may read or drive
ERRORS_PIN = re.compile(r"mb2hal\.[\w-]+\.num_errors$")   # not in the logs: 0 unless a test feeds it
SOURCE_PINS = ("motion.motion-type", "motion.current-vel")
SINK_PINS = ("motion.feed-inhibit",)


class Hal:
    """Evaluates the loadrt/addf/setp/net lines of stall_guard.hal (stock component maths)."""

    def __init__(self, text, overrides=None):
        self.kind, self.order, self.val, self.sig_of, self.timer = {}, [], {}, {}, {}
        self.writer, counted, setps, nets = {}, {}, [], []
        for line in text.splitlines():
            w = line.split("#")[0].split()
            if not w or w[0] == "loadusr":
                continue
            if w[0] == "loadrt":
                if w[1] not in PINS:
                    raise ValueError("replay does not know " + w[1])
                if len(w) != 3 or not w[2].startswith(("names=", "count=")):
                    raise ValueError("replay does not know: " + line.strip())
                if w[2].startswith("names="):
                    self.kind.update((n, w[1]) for n in w[2][6:].split(","))
                else:
                    counted[w[1]] = counted.get(w[1], 0) + int(w[2][6:])
            elif w[0] == "addf":
                self.order.append(w[1])
            elif w[0] == "setp":
                setps.append(w)
            elif w[0] == "net":
                nets.append(w)
            else:
                raise ValueError("replay does not know: " + line.strip())
        # count= instances are numbered after the ones other files load: take the names from addf
        for t, count in counted.items():
            mine = [n for n in self.order
                    if n not in self.kind and re.match(re.escape(t.replace("_", "-")) + r"\.\d+$", n)]
            if len(mine) != count:
                raise ValueError("%s count=%d but %d addf" % (t, count, len(mine)))
            self.kind.update((n, t) for n in mine)
        if sorted(self.order) != sorted(self.kind):
            raise ValueError("loadrt and addf do not match: %s" % (set(self.order) ^ set(self.kind)))
        read, errors = set(), set()
        for w in nets:
            for pin in (p for p in w[2:] if p not in ("=>", "<=")):
                if pin in self.sig_of:
                    raise ValueError("pin on two nets: " + pin)
                self.sig_of[pin] = w[1]
                comp, _, name = pin.rpartition(".")
                output = source = False
                if comp in self.kind:
                    ins, outs = PINS[self.kind[comp]]
                    if name not in ins + outs:
                        raise ValueError("replay does not know pin " + pin)
                    output = name in outs
                elif ERRORS_PIN.match(pin):
                    errors.add(w[1])
                elif pin in SOURCE_PINS:
                    source = True
                elif not (comp == "stall-guard" and name in BIT_PINS + FLOAT_PINS) and pin not in SINK_PINS:
                    raise ValueError("replay does not know pin " + pin)
                if output:
                    if w[1] in self.writer:
                        raise ValueError("two writers on " + w[1])
                    self.writer[w[1]] = pin
                elif not source and not ERRORS_PIN.match(pin) and pin not in SINK_PINS:
                    read.add(w[1])
        unknown = read - set(self.writer) - set(inputs()) - errors
        if unknown:
            raise ValueError("replay has no input for signal(s) %s" % ", ".join(sorted(unknown)))
        for w in setps:
            comp, _, name = w[1].rpartition(".")
            known = PINS[self.kind[comp]][0] if comp in self.kind else \
                (("retract-enable",) if comp == "stall-guard" else ())
            if name not in known:
                raise ValueError("replay does not know pin " + w[1])
            v = w[2].upper()
            self.val[w[1]] = float(v == "TRUE") if v in ("TRUE", "FALSE") else \
                float(int(w[2], 0)) if v.startswith("0X") else float(w[2])
        for pin, v in (overrides or {}).items():
            if pin not in self.val:
                raise ValueError("no such setp in stall_guard.hal: " + pin)
            self.val[pin] = v
        self.sig = dict.fromkeys(self.sig_of.values(), 0.0)

    def get(self, pin, default=0.0):
        s = self.sig_of.get(pin)
        return self.sig[s] if s else self.val.get(pin, default)

    def put(self, pin, v):
        s = self.sig_of.get(pin)
        if s:
            self.sig[s] = float(v)

    def flag(self, pin):
        """A signal by the pin it is on; None if that pin is not wired."""
        s = self.sig_of.get(pin)
        return None if s is None else bool(self.sig[s])

    def step(self, dt, values):
        self.sig.update((k, v) for k, v in values.items() if k in self.sig)
        for n in self.order:
            k = self.kind[n]
            d = DEFAULTS.get(k, {})
            get = lambda p: self.get(n + "." + p, d.get(p, 0.0))  # noqa: E731
            if k.startswith("conv_"):
                self.put(n + ".out", get("in"))
            elif k == "sum2":
                self.put(n + ".out", get("in0") * get("gain0") + get("in1") * get("gain1") + get("offset"))
            elif k == "wcomp":
                x, lo, hi = get("in"), get("min"), get("max")
                self.put(n + ".under", x <= lo)
                self.put(n + ".over", x >= hi)
                self.put(n + ".out", lo < x < hi)
            elif k == "lut5":
                bits = sum((get("in-%d" % i) > 0.5) << i for i in range(5))
                self.put(n + ".out", int(self.val[n + ".function"]) >> bits & 1)
            else:
                on, out = get("in") > 0.5, get("out") > 0.5
                t = self.timer.get(n, 0.0) + dt if on != out else 0.0
                if on != out and t >= get("on-delay" if on else "off-delay") - 1e-9:
                    self.put(n + ".out", on)
                    t = 0.0
                self.timer[n] = t


def load(overrides=None):
    with open(HAL_FILE, encoding="ascii") as fh:
        return Hal(fh.read(), overrides)


def inputs(motion=2, vel=40.0, running=1, spindle=1, z=-15.0, zvel=0.0, amps=2.0,
           rpm=18000.0, rpm_fb=None, xq=0.0, yq=0.0, link_lost=0):
    return {"stall-motion-type": motion, "stall-current-vel": vel, "pdnt.program-is-running": running,
            "pdnt.spindle.is-on": spindle, "z-torque-pct": z, "z-vel-cmd": zvel, "spindle-current": amps,
            "pdnt.spindle-speed-abs": rpm if spindle else 0.0,
            "spindle-speed-in": (rpm if spindle else 0.0) if rpm_fb is None else rpm_fb,
            "x-torque-pct": xq, "y-torque-pct": yq, "vfd-link-lost": link_lost}


def replay(path, overrides=None):
    """[(seconds, check)] for every trip; the latches are cleared 1 s after each so later ones show too."""
    trips, h, cleared_at, last, seen, zv = [], load(overrides), None, None, set(), []
    with (gzip.open if path.endswith(".gz") else open)(path, "rt", newline="") as fh:
        reader = csv.DictReader(fh)
        if "tool_vel_req" not in (reader.fieldnames or []):
            return None, None
        for r in reader:
            t = float(r["t"])
            dt = t - last if last is not None else 0.01
            last = t
            zv = (zv + [float(r["z_vel"]) / 60.0])[-5:]
            running = not (cleared_at and t >= cleared_at)
            if not running:
                cleared_at = None
                seen = set()
            req, rpm = float(r["tool_vel_req"]), float(r["spindle_rpm_cmd"])
            h.step(dt, inputs(motion=2 if 0 < req < 9000 else 1, vel=float(r["tool_vel"]) / 60.0, running=running,
                              spindle=rpm > 0, z=float(r["z_torque"]), zvel=sum(zv) / len(zv),
                              amps=float(r["spindle_amps"]), rpm=rpm,
                              rpm_fb=float(r.get("spindle_rpm_fb") or rpm),
                              xq=float(r.get("x_torque") or 0), yq=float(r.get("y_torque") or 0)))
            for check in REASONS:
                if h.flag("stall-guard.trip-" + check) and check not in seen:
                    seen.add(check)
                    trips.append((round(t, 2), check))
                    if check not in WARN_ONLY:
                        cleared_at = cleared_at or t + 1.0
    return trips, last


def selftest():
    def run(seconds, h, **kw):
        for _ in range(int(round(seconds * 1000))):
            h.step(0.001, inputs(**kw))
        return bool(h.sig["stall-feed-hold"])

    cases = [
        ("normal cut", False, 2.0, {}),
        ("Z push", True, 0.06, dict(z=-35)),
        ("Z push too short", False, 0.04, dict(z=-35)),
        ("Z push on a rapid", False, 1.0, dict(z=-80, motion=1)),
        ("Z push while probing", False, 1.0, dict(z=-80, motion=5)),
        ("Z push, spindle off", False, 1.0, dict(z=-80, spindle=0)),
        ("Z pulling up", False, 1.0, dict(z=80)),
        ("load in a ramp", True, 0.9, dict(amps=5, zvel=-2)),
        ("same load, flat adaptive", False, 3.0, dict(amps=5)),
        ("same load, climbing", False, 3.0, dict(amps=5, zvel=2)),
        ("load too short", False, 0.75, dict(amps=5, zvel=-2)),
        ("load just under the limit", False, 3.0, dict(amps=4.1, zvel=-2)),
        ("spindle speeding up in the hole, not moving", False, 6.0, dict(amps=8, vel=0, zvel=-2)),
        ("Z push while not moving", False, 1.0, dict(z=-80, vel=0)),
        ("ramp at the highest healthy load seen", False, 3.0, dict(amps=3.43, zvel=-2)),
        ("jogging, no program or MDI running", False, 1.0, dict(z=-80, amps=5, zvel=-2, running=0)),
    ]
    bad = 0

    def check(name, got, want):
        nonlocal bad
        bad += got != want
        print("%-4s %s" % ("ok" if got == want else "FAIL", name))

    stop = {"stall-hold.in-3": 1.0}
    for name, want, secs, kw in cases:
        h = load(stop)
        run(0.2, h)
        check(name, run(secs, h, **kw), want)
    h = load()
    check("ships in STOP (stall_guard.hal as it is): holds", run(0.1, h, z=-40), True)
    h = load({"stall-hold.in-3": 0.0})
    check("warn only: no hold", run(0.1, h, z=-40), False)
    check("warn only: still reports", bool(h.sig["stall-tripped-z"]), True)
    h = load(stop)
    run(0.1, h, z=-40)
    check("stays held after the push is gone", run(1.0, h, vel=0), True)
    check("clears when stopped or paused", run(0.01, h, vel=0, running=0), False)
    check("runs on after resume", run(1.0, h), False)

    # ---- retract (STALL RETRACT), against a fake linuxcnc ----
    check("lift from Z-72.9: 5 mm at feed, then rapid to Z0",
          retract_lines(-72.9), ["G21 G94 G90 G53 G1 Z-67.9000 F500", "G21 G90 G53 G0 Z0"])
    check("lift from Z-3: feed straight to Z0, no rapid", retract_lines(-3.0), ["G21 G94 G90 G53 G1 Z0.0000 F500"])
    check("already at the top: no move", retract_lines(0.0), [])
    check("never a target above Z0", all(float(l.split("Z")[1].split()[0]) <= 0.0
                                         for z in (-200, -5, -4.99, -0.5) for l in retract_lines(z)), True)

    class Lc:
        STATE_ON, STATE_ESTOP, INTERP_IDLE, INTERP_READING = 4, 1, 1, 2
        MODE_MDI, MODE_MANUAL, SPINDLE_OFF = 3, 1, 0

    class Stat:
        def __init__(self, z=-72.9, state=4, homed=(1, 1, 1), busy_polls=3):
            self.task_state, self.estop, self.homed = state, 0, homed
            self.actual_position = (0.0, 0.0, z)
            self.interp_state, self.busy = Lc.INTERP_READING, busy_polls
            self.inpos, self.target, self.file, self.motion_line = True, None, "/x/job.ngc", 7

        def poll(self):
            if self.busy > 0:
                self.busy -= 1
                return
            self.interp_state = Lc.INTERP_IDLE
            if self.target is not None:
                self.actual_position, self.target = (0.0, 0.0, self.target), None

    class Cmd:
        def __init__(self, stat, short=None, stuck=None):
            self.log, self.stat, self.short, self.stuck = [], stat, short, stuck
            self.errors, self.moves = [], 0

        def abort(self):
            self.log.append("abort")
            self.stat.busy, self.stat.inpos, self.stat.target = 3, True, None

        def mode(self, m):
            self.log.append("mode %d" % m)

        def wait_complete(self, t=0):
            pass

        def spindle(self, what):
            self.log.append("spindle %d" % what)

        def error_msg(self, text):
            self.errors.append(text)

        def mdi(self, line):
            self.log.append(line)
            if " Z" not in line:
                return
            self.stat.interp_state, self.stat.busy = Lc.INTERP_READING, 3
            self.stat.target = float(line.split("Z")[1].split()[0])
            if self.moves == self.stuck:      # 0 % feed override: never finishes
                self.stat.busy, self.stat.inpos = 10 ** 9, False
            elif self.moves == self.short:    # operator STOP (or refused): idle, short of the target
                self.stat.target -= 2.0
            self.moves += 1

    nosleep = lambda s: None  # noqa: E731
    st = Stat()
    cm = Cmd(st)
    res = retract(Lc, st, cm, lambda: False, nosleep)
    check("retract: abort, MDI, lift, rapid, M5 M9, back to Manual",
          cm.log, ["abort", "mode 3", "G21 G94 G90 G53 G1 Z-67.9000 F500", "G21 G90 G53 G0 Z0", "M5 M9", "mode 1"])
    check("retract: reports the lift", res, "aborted, Z lifted to G53 Z0")
    st = Stat(state=Lc.STATE_ESTOP)
    cm = Cmd(st)
    check("retract: machine off, nothing sent", (retract(Lc, st, cm, lambda: False, nosleep), cm.log),
          ("no retract: machine not on", []))
    st = Stat(homed=(1, 1, 0))
    cm = Cmd(st)
    retract(Lc, st, cm, lambda: False, nosleep)
    check("retract: Z not homed, abort only", cm.log, ["abort"])
    st = Stat()
    cm = Cmd(st)
    res = retract(Lc, st, cm, lambda: True, nosleep)
    check("retract: feed-inhibit never clears, no motion sent", (cm.log, res.startswith("aborted, no retract")),
          (["abort"], True))
    st = Stat()
    cm = Cmd(st, short=0)
    res = retract(Lc, st, cm, lambda: False, nosleep)
    check("retract: STOP in the slow move, no rapid and no MDI after it",
          (cm.log[2:], res), (["G21 G94 G90 G53 G1 Z-67.9000 F500", "spindle 0"], "aborted, retract interrupted"))
    st = Stat()
    cm = Cmd(st, short=1)
    res = retract(Lc, st, cm, lambda: False, nosleep)
    check("retract: rapid stopped short is not reported as lifted", res, "aborted, retract interrupted")
    st = Stat()
    cm = Cmd(st, stuck=0)
    res = retract(Lc, st, cm, lambda: False, nosleep)
    check("retract: stuck move (0 % override) is aborted, rapid not queued behind it",
          (cm.log[2:], res),
          (["G21 G94 G90 G53 G1 Z-67.9000 F500", "abort", "spindle 0"], "aborted, retract interrupted"))

    # ---- messages, rate limit and CSV (the component's cycle, no HAL) ----
    class Run:
        def __init__(self, **pins):
            self.pins = dict.fromkeys(BIT_PINS, False)
            self.pins.update(dict.fromkeys(FLOAT_PINS, 0.0))
            self.pins.update(pins)
            self.st, self.rows = Stat(), []
            self.cm = Cmd(self.st)
            lc = type("L", (Lc,), {"stat": lambda _: self.st, "command": lambda _: self.cm})()
            self.guard = Guard(self.pins, lc, self.rows.append, nosleep)

        def cycle(self, **pins):
            self.pins.update(pins)
            self.guard.cycle()

    r = Run(holding=True, **{"retract-enable": True, "rpm-fb": 1200.0, "rpm-cmd": 18000.0})
    r.cycle(**{"trip-spindle": True})
    check("spindle trip: holds, does not lift", (r.cm.log, r.rows[0]["action"]), ([], "stopped"))
    check("spindle trip: names the rpm", "1200 of 18000 rpm" in r.cm.errors[0], True)
    check("spindle trip with the link up: no 'still running' warning", "STILL BE RUNNING" in r.cm.errors[0], False)
    r.cycle(**{"link-lost": True})
    r.cycle()
    check("link lost after the trip: warned once",
          ["STILL BE RUNNING" in e for e in r.cm.errors], [False, True])
    r = Run(holding=True, **{"link-lost": True})
    r.cycle(**{"trip-spindle": True})
    check("link lost: says the spindle may still be running and how to stop it",
          "STILL BE RUNNING" in r.cm.errors[0] and "VFD's own stop" in r.cm.errors[0], True)
    r = Run(holding=True, **{"retract-enable": True, "x-torque": 41.0})
    r.st.interp_state, r.st.busy = Lc.INTERP_READING, 10 ** 9   # program running
    for on in (True, False, True, False):
        r.cycle(**{"trip-x": on})
    check("x torque: warn only, once per program run, no lift",
          (len(r.rows), r.rows[0]["action"], r.cm.log, "Warn only" in r.cm.errors[0]), (1, "warned", [], True))
    r.st.busy = 0                       # program ends
    r.cycle()
    r.st.interp_state, r.st.busy = Lc.INTERP_READING, 10 ** 9
    r.cycle(**{"trip-x": True})
    check("x torque: reported again in the next run", len(r.rows), 2)

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "g.csv")
        with open(path, "w", newline="") as fh:
            fh.write(",".join(FIELDS[:10]) + "\r\n" + ",".join("abcdefghij") + "\r\n")
        append({"time": "t2", "link_lost": 1}, path)
        with open(path, newline="") as fh:
            got = list(csv.DictReader(fh))
        check("old CSV header is widened, rows stay aligned",
              (got[0]["z"], got[1]["time"], got[1]["link_lost"], None in got[1]), ("j", "t2", "1", False))

    longest = max(len(message(k, h, -100, 10.0, r, (24000, 24000), l, -100.0))
                  for k in REASONS for h in (0, 1) for r in (0, 1) for l in (0, 1))
    check("no message is long enough to be cut (%d)" % longest, longest <= 250, True)

    # ---- the added checks, when stall_guard.hal wires them ----
    if load().flag("stall-guard.trip-spindle") is None:
        print("skip spindle check: stall_guard.hal does not wire stall-guard.trip-spindle")
    else:
        h = load(stop)
        check("spindle at speed: no spindle trip", (run(10.0, h), h.flag("stall-guard.trip-spindle")),
              (False, False))
        h = load(stop)
        check("spindle stopped while cutting: trips and holds",
              (run(10.0, h, rpm_fb=0.0), h.flag("stall-guard.trip-spindle")), (True, True))
        h = load(stop)
        check("spindle 10 % slow: no trip", run(10.0, h, rpm_fb=16200.0), False)
        h = load(stop)
        check("VFD link lost while cutting: holds at once", run(0.05, h, link_lost=1), True)
        h = load(stop)
        check("VFD link lost, not cutting: no hold", run(5.0, h, link_lost=1, vel=0), False)
        h = load(stop)
        run(0.05, h, link_lost=1)
        check("VFD link back: still held until stopped", run(1.0, h), True)
    for axis, kw in (("x", "xq"), ("y", "yq")):
        if load().flag("stall-guard.trip-" + axis) is None:
            print("skip %s torque check: not wired" % axis)
            continue
        for sign in (1, -1):
            h = load(stop)
            check("%s torque %+d %%: reported, feed not held" % (axis, 80 * sign),
                  (run(1.0, h, **{kw: 80.0 * sign}), h.flag("stall-guard.trip-" + axis)), (False, True))
    for bad_line in ("loadrt ddt names=a", "setp stall-z-cmp.nope 1", "net q foo.out", "newsig a bit",
                     "loadrt wcomp names=zz\naddf zz servo-thread\nnet mystery zz.in"):
        with open(HAL_FILE, encoding="ascii") as fh:
            text = fh.read()
        try:
            Hal(text + "\n" + bad_line)
            refused = False
        except ValueError:
            refused = True
        check("replay refuses: " + bad_line.replace("\n", "; "), refused, True)

    print("%s" % ("ALL OK" if not bad else "%d FAILED" % bad))
    return 1 if bad else 0


def wiring():
    """Problems wiring stall_guard.hal into the HAL files ethercat_mill.ini loads (empty list = good)."""
    with open(os.path.join(ROOT, "ethercat_mill.ini"), encoding="utf-8") as fh:
        ini = fh.read()
    files = re.findall(r"^HALFILE\s*=\s*(\S+)", ini, re.M)
    post = re.findall(r"^POSTGUI_HALFILE\s*=\s*(\S+)", ini, re.M)
    mine = "stall_guard.hal"
    if mine not in files:
        return ["ethercat_mill.ini does not load stall_guard.hal"]
    bad, before, sigs, pins, forms, counts, names = [], files[:files.index(mine)], {}, {}, {}, {}, {}
    counts_before, my_counts, made_here = {}, {}, set()
    for f in files + post:
        with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                w = line.split("#")[0].split()
                if len(w) > 2 and w[0] == "net":
                    sigs.setdefault(w[1], set()).add(f)
                    for pin in (x for x in w[2:] if x not in ("=>", "<=")):
                        pins.setdefault(pin, set()).add(f)
                        if f == mine and (pin in SOURCE_PINS or ERRORS_PIN.match(pin)
                                          or re.search(r"\.(out|under|over)$", pin)):
                            made_here.add(w[1])
                elif len(w) > 2 and w[0] == "setp":
                    pins.setdefault(w[1], set()).add(f)
                elif len(w) > 2 and w[0] == "loadrt":
                    for arg in w[2:]:
                        k, _, v = arg.partition("=")
                        if k in ("count", "names"):
                            forms.setdefault(w[1], set()).add(k)
                        if k == "count":
                            counts[w[1]] = counts.get(w[1], 0) + int(v)
                            if f == mine:
                                my_counts[w[1]] = my_counts.get(w[1], 0) + int(v)
                            elif f in before:
                                counts_before[w[1]] = counts_before.get(w[1], 0) + int(v)
                        if k == "names":
                            for n in v.split(","):
                                names.setdefault(n, set()).add(f)
    for mod, kinds in forms.items():
        if len(kinds) > 1:
            bad.append("%s is loaded with both count= and names=" % mod)
    for n, fs in names.items():
        if n.startswith("stall-") and fs != {mine}:
            bad.append("component name %s is also used in %s" % (n, sorted(fs - {mine})))
    # count= instances are numbered across files in load order: mine must take the numbers this file addf's
    for mod, mine_n in my_counts.items():
        first = counts_before.get(mod, 0)
        with open(os.path.join(ROOT, mine), encoding="ascii") as fh:
            used = sorted(int(n) for n in re.findall(
                r"^addf\s+%s\.(\d+)\s" % re.escape(mod.replace("_", "-")), fh.read(), re.M))
        if used != list(range(first, first + mine_n)):
            bad.append("%s: %s addf's number(s) %s but its count= makes %s"
                       % (mod, mine, used, list(range(first, first + mine_n))))
    for sig, fs in sigs.items():
        if mine not in fs:
            continue
        if sig.startswith("stall-"):
            if fs != {mine}:
                bad.append("signal %s is also used in %s" % (sig, sorted(fs - {mine})))
        elif sig not in made_here and not fs & set(before):
            bad.append("signal %s is not made by a HAL file loaded before stall_guard.hal" % sig)
    for pin, fs in pins.items():
        if mine in fs and len(fs) > 1:
            bad.append("pin %s is also connected or set in %s" % (pin, sorted(fs - {mine})))
    known = {"motion.motion-type", "motion.current-vel", "motion.feed-inhibit"}
    known |= {"stall-guard." + n for n in BIT_PINS + FLOAT_PINS}
    for pin, fs in pins.items():
        if fs == {mine} and re.match(r"(motion|stall-guard|halui|spindle|joint|iocontrol)\.", pin) and pin not in known:
            bad.append("pin %s is not one this check knows (typo?)" % pin)
    for f in files + post:
        with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh:
            if f != mine and re.search(r"motion\.feed-inhibit|motion\.feed-hold", fh.read()):
                bad.append("%s also uses motion.feed-inhibit or motion.feed-hold" % f)
    return bad


def main(argv):
    if not argv:
        component()
        return 0
    if argv[0] == "--selftest":
        return selftest()
    if argv[0] == "--check":
        bad = wiring()
        print("\n".join(bad) if bad else "wiring OK")
        return 1 if bad else 0
    if argv[0] == "--show":
        n = int(argv[1]) if len(argv) > 1 else 20
        if not os.path.exists(LOG_PATH):
            print("No trips logged yet.")
            return 0
        with open(LOG_PATH) as fh:
            lines = fh.read().splitlines()
        print("\n".join(lines[:1] + lines[1:][-n:]))
        return 0
    if argv[0] == "--replay":
        paths, over = [], {}
        it = iter(argv[1:])
        for a in it:
            if a == "--set":
                pin, value = next(it).split("=")
                over[pin] = float(value)
            else:
                paths.append(a)
        for p in paths:
            trips, end = replay(p, over)
            if trips is None:
                print("%s: skipped, no tool_vel_req column (logged before the feed channels were added)"
                      % os.path.basename(p))
                continue
            print("%s (%.0f s): %s" % (os.path.basename(p), end or 0,
                                       ", ".join("%s at %.2f s" % (c, t) for t, c in trips) or "no trip"))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
