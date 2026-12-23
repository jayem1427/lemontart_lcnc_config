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
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAL_FILE = os.path.join(ROOT, "stall_guard.hal")
LOG_PATH = os.path.join(ROOT, "logs", "stall_guard.csv")
FIELDS = ["time", "check", "action", "z_torque_pct", "amps", "program", "line", "x", "y", "z"]
REASONS = {
    "z": "Z is pushing too hard",
    "load": "spindle load too high in a ramp",
}


# ---------------------------------------------------------------- on the machine
def message(check, holding, z, amps):
    head = "STALL GUARD: %s (Z %.0f %%, %.1f A). " % (REASONS[check], z, amps)
    if not holding:
        return head + "Warn only: feed NOT stopped."
    return head + ("Feed stopped, spindle still on. Press STOP, then jog Z up and check the cutter. "
                   "To carry on: FEED HOLD, then CYCLE START.")


def append(row):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def component():
    import hal
    import linuxcnc
    c = hal.component("stall-guard")
    for name in ("trip-z", "trip-load", "holding"):
        c.newpin(name, hal.HAL_BIT, hal.HAL_IN)
    for name in ("z-torque", "amps"):
        c.newpin(name, hal.HAL_FLOAT, hal.HAL_IN)
    c.ready()
    stat = cmd = None
    prev = dict.fromkeys(REASONS, False)
    was_holding = False
    try:
        while True:
            new_trip = False
            for check in REASONS:
                on = bool(c["trip-" + check])
                if on and not prev[check]:
                    new_trip = True
                    z, amps, holding = c["z-torque"], c["amps"], bool(c["holding"])
                    row = {"time": datetime.datetime.now().isoformat(timespec="milliseconds"),
                           "check": check, "action": "stopped" if holding else "warned",
                           "z_torque_pct": "%.1f" % z, "amps": "%.2f" % amps}
                    text = message(check, holding, z, amps)
                    try:
                        cmd = cmd or linuxcnc.command()
                        cmd.error_msg(text)
                    except Exception as exc:  # noqa: BLE001
                        sys.stderr.write("%s (%s)\n" % (text, exc))
                    try:
                        stat = stat or linuxcnc.stat()
                        stat.poll()
                        row.update(program=os.path.basename(stat.file or ""), line=stat.motion_line)
                        row.update(zip("xyz", ("%.3f" % p for p in stat.actual_position[:3])))
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        append(row)
                    except OSError as exc:
                        sys.stderr.write("stall_guard: log not written: %s\n" % exc)
                prev[check] = on
            holding = bool(c["holding"])
            if holding and not was_holding and not new_trip:
                try:
                    cmd = cmd or linuxcnc.command()
                    cmd.error_msg("STALL GUARD: switched to STOP with a warning already latched. "
                                  "Feed stopped. FEED HOLD, then CYCLE START to carry on.")
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write("stall_guard: %s\n" % exc)
            was_holding = holding
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------- offline
class Hal:
    """Evaluates the loadrt/addf/setp/net lines of stall_guard.hal (stock component maths)."""

    TYPES = {"wcomp", "lut5", "timedelay", "conv_sint_real"}

    def __init__(self, text, overrides=None):
        self.kind, self.order, self.val, self.sig_of, self.timer = {}, [], {}, {}, {}
        self.writer = {}
        for line in text.splitlines():
            w = line.split("#")[0].split()
            if not w:
                continue
            if w[0] == "loadrt":
                if w[1] not in self.TYPES:
                    raise ValueError("replay does not know " + w[1])
                if w[2].startswith("names="):
                    self.kind.update((n, w[1]) for n in w[2][6:].split(","))
                else:
                    self.kind["conv-sint-real.16"] = w[1]
            elif w[0] == "addf":
                self.order.append(w[1])
            elif w[0] == "setp":
                self.val[w[1]] = float(int(w[2], 0)) if w[2].startswith("0x") else float(w[2])
            elif w[0] == "net":
                for pin in (p for p in w[2:] if p not in ("=>", "<=")):
                    if pin in self.sig_of:
                        raise ValueError("pin on two nets: " + pin)
                    self.sig_of[pin] = w[1]
                    if re.search(r"\.(out|under|over)$", pin):
                        if w[1] in self.writer:
                            raise ValueError("two writers on " + w[1])
                        self.writer[w[1]] = pin
        if sorted(self.order) != sorted(self.kind):
            raise ValueError("loadrt and addf do not match: %s" % (set(self.order) ^ set(self.kind)))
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

    def step(self, dt, inputs):
        self.sig.update(inputs)
        for n in self.order:
            k = self.kind[n]
            if k == "conv_sint_real":
                self.put(n + ".out", self.get(n + ".in"))
            elif k == "wcomp":
                x, lo, hi = (self.get(n + p) for p in (".in", ".min", ".max"))
                self.put(n + ".under", x <= lo)
                self.put(n + ".over", x >= hi)
                self.put(n + ".out", lo < x < hi)
            elif k == "lut5":
                bits = sum((self.get("%s.in-%d" % (n, i)) > 0.5) << i for i in range(5))
                self.put(n + ".out", int(self.val[n + ".function"]) >> bits & 1)
            else:
                on, out = self.get(n + ".in") > 0.5, self.get(n + ".out") > 0.5
                t = self.timer.get(n, 0.0) + dt if on != out else 0.0
                if on != out and t >= self.get(n + (".on-delay" if on else ".off-delay"), 0.5) - 1e-9:
                    self.put(n + ".out", on)
                    t = 0.0
                self.timer[n] = t


def load(overrides=None):
    with open(HAL_FILE, encoding="ascii") as fh:
        return Hal(fh.read(), overrides)


def inputs(motion=2, vel=40.0, running=1, spindle=1, z=-15.0, zvel=0.0, amps=2.0):
    return {"stall-motion-type": motion, "stall-current-vel": vel, "pdnt.program-is-running": running,
            "pdnt.spindle.is-on": spindle, "z-torque-pct": z, "z-vel-cmd": zvel, "spindle-current": amps}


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
            req = float(r["tool_vel_req"])
            h.step(dt, inputs(motion=2 if 0 < req < 9000 else 1, vel=float(r["tool_vel"]) / 60.0, running=running,
                              spindle=float(r["spindle_rpm_cmd"]) > 0, z=float(r["z_torque"]), zvel=sum(zv) / len(zv),
                              amps=float(r["spindle_amps"])))
            for check in REASONS:
                if h.sig["stall-tripped-" + check] and check not in seen:
                    seen.add(check)
                    trips.append((round(t, 2), check))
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
    check("ships in warn only: no hold", run(0.1, h, z=-40), False)
    check("ships in warn only: still reports", bool(h.sig["stall-tripped-z"]), True)
    h = load(stop)
    run(0.1, h, z=-40)
    check("stays held after the push is gone", run(1.0, h, vel=0), True)
    check("clears when stopped or paused", run(0.01, h, vel=0, running=0), False)
    check("runs on after resume", run(1.0, h), False)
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
    for f in files + post:
        with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                w = line.split("#")[0].split()
                if len(w) > 2 and w[0] == "net":
                    sigs.setdefault(w[1], set()).add(f)
                    for pin in (x for x in w[2:] if x not in ("=>", "<=")):
                        pins.setdefault(pin, set()).add(f)
                elif len(w) > 2 and w[0] == "setp":
                    pins.setdefault(w[1], set()).add(f)
                elif len(w) > 2 and w[0] == "loadrt":
                    for arg in w[2:]:
                        k, _, v = arg.partition("=")
                        if k in ("count", "names"):
                            forms.setdefault(w[1], set()).add(k)
                        if k == "count":
                            counts[w[1]] = counts.get(w[1], 0) + int(v)
                        if k == "names":
                            for n in v.split(","):
                                names.setdefault(n, set()).add(f)
    for mod, kinds in forms.items():
        if len(kinds) > 1:
            bad.append("%s is loaded with both count= and names=" % mod)
    for n, fs in names.items():
        if n.startswith("stall-") and fs != {mine}:
            bad.append("component name %s is also used in %s" % (n, sorted(fs - {mine})))
    if counts.get("conv_sint_real") != 17:
        bad.append("conv_sint_real instances total %s, stall_guard.hal uses number 16 (needs 17)"
                   % counts.get("conv_sint_real"))
    for sig, fs in sigs.items():
        if mine not in fs:
            continue
        if sig.startswith("stall-"):
            if fs != {mine}:
                bad.append("signal %s is also used in %s" % (sig, sorted(fs - {mine})))
        elif not fs & set(before):
            bad.append("signal %s is not made by a HAL file loaded before stall_guard.hal" % sig)
    for pin, fs in pins.items():
        if mine in fs and len(fs) > 1:
            bad.append("pin %s is also connected or set in %s" % (pin, sorted(fs - {mine})))
    known = {"motion.motion-type", "motion.current-vel", "motion.feed-inhibit"}
    known |= {"stall-guard." + n for n in ("trip-z", "trip-load", "holding", "z-torque", "amps")}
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
