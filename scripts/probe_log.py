#!/usr/bin/env python3
"""Log every probe touch and every work-offset change, for repeatability checks.

Probe Basic writes its probing results straight into the work offset and keeps
no history, so repeated runs can't be compared afterwards. This runs all the
time: custom.hal starts it with LinuxCNC (REVERT: PROBE LOG) as the HAL component
probe-log, so "halcmd unload all" at shutdown ends it. By hand:

    source ~/src/linuxcnc-tpnext/scripts/rip-environment
    python3 scripts/probe_log.py --show          # summarize today's log
    python3 scripts/probe_log.py --show logs/probe/2026-12-27_probe.csv

Appends to logs/probe/<date>_probe.csv (one file per day). Read-only: it
commands nothing. docs/SIGNAL_LOGGING.md (Probe log) has the details.

Rows:
  touch   one per finished G38 move: the machine position where the probe
          tripped (stat.probed_position, mm), or tripped=0 for a miss
  offset  the active G5x offset after it changed (that is a probing result)
Each row carries the probe screen feeds in force (#3015 slow, #3016 fast,
#3017 traverse), taken from the last "touch_probe_param_update" line in the
LinuxCNC debug log, plus the last probe macro Probe Basic started.
"""
import csv
import datetime
import glob
import os
import re
import signal
import statistics
import sys
import time

import linuxcnc

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(REPO, "logs", "probe")
FIELDS = ["t", "kind", "tool", "source", "macro", "slow", "fast", "traverse", "tripped", "x", "y", "z", "wcs"]


class DebugTail:
    """Follows the newest /tmp/linuxcnc.debug.* for probe settings and macro names."""

    PARAMS = re.compile(r"touch_probe_param_update> call \[([-\d.]+)\] \[([-\d.]+)\] \[([-\d.]+)\] \[([-\d.]+)\]")
    MACRO = re.compile(r"Issuing MDI command: o<(probe_[a-z0-9_]+)> call")

    def __init__(self):
        files = sorted(glob.glob("/tmp/linuxcnc.debug.*"), key=os.path.getmtime)
        self.fh = open(files[-1], "r", errors="replace") if files else None
        self.slow = self.fast = self.traverse = ""
        self.macro = ""
        self.poll()            # pick up the settings already in force

    def poll(self):
        if not self.fh:
            return
        for line in self.fh:
            m = self.PARAMS.search(line)
            if m:
                self.slow, self.fast, self.traverse = m.group(2), m.group(3), m.group(4)
            m = self.MACRO.search(line)
            if m:
                self.macro = m.group(1)


def connect(timeout=60.0):
    """linuxcnc.stat once task is up (HAL starts this before the GUI is ready)."""
    end = time.monotonic() + timeout
    while True:
        try:
            s = linuxcnc.stat()
            s.poll()
            return s
        except linuxcnc.error:
            if time.monotonic() > end:
                raise
            time.sleep(1.0)


def run():
    # FIX 2026-12-31: poll() never fails once task has exited, so be a HAL component:
    # LinuxCNC's "halcmd unload all" then sends SIGTERM. ready() first: HAL files load before task.
    import hal
    comp = hal.component("probe-log")
    comp.ready()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        log_loop()
    except KeyboardInterrupt:
        pass
    finally:
        comp.exit()


def log_loop():
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, datetime.date.today().isoformat() + "_probe.csv")
    s = connect()
    tail = DebugTail()
    was_probing = bool(s.probing)
    last_off = (s.g5x_index, tuple(round(v, 6) for v in s.g5x_offset[:3]))
    n = 0
    new = not os.path.exists(path)
    print("probe_log: appending to %s" % path, flush=True)
    with open(path, "a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(FIELDS)
        try:
            while True:
                time.sleep(0.01)
                try:
                    s.poll()
                except linuxcnc.error:
                    break          # LinuxCNC has shut down
                tail.poll()
                base = [datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-4]]
                tool = int(s.tool_in_spindle)
                # T99 touches come from the probe screen; any other tool is M600 on the setter
                source = "probe" if tool == 99 else "setter"
                tags = [tool, source, tail.macro if source == "probe" else "", tail.slow, tail.fast, tail.traverse]
                if was_probing and not s.probing:
                    p = s.probed_position
                    w.writerow(base + ["touch"] + tags + [int(bool(s.probe_tripped))]
                               + ["%.4f" % v for v in p[:3]] + [s.g5x_index])
                    n += 1
                    fh.flush()
                was_probing = bool(s.probing)
                off = (s.g5x_index, tuple(round(v, 6) for v in s.g5x_offset[:3]))
                if off != last_off:
                    w.writerow(base + ["offset"] + tags + [""] + ["%.4f" % v for v in off[1]] + [off[0]])
                    fh.flush()
                    last_off = off
        except KeyboardInterrupt:
            pass
    print("probe_log: %d touches logged" % n, flush=True)


def show(path=None):
    files = sorted(glob.glob(os.path.join(OUT_DIR, "*_probe.csv")), key=os.path.getmtime)
    path = path or (files[-1] if files else None)
    if not path:
        print("no logs in %s" % OUT_DIR)
        return
    rows = list(csv.DictReader(open(path)))
    offs = [r for r in rows if r["kind"] == "offset"]
    print(path)
    print("%d touches (%d misses), %d offset changes" % (
        sum(r["kind"] == "touch" for r in rows),
        sum(r["kind"] == "touch" and r["tripped"] == "0" for r in rows), len(offs)))
    groups = {}
    for r in offs:
        groups.setdefault((r["macro"], r["fast"], r["traverse"]), []).append(r)
    for (macro, fast, trav), rs in groups.items():
        print("\n%s  fast %s  traverse %s  (%d results)" % (macro, fast, trav, len(rs)))
        for ax in "xyz":
            v = [float(r[ax]) for r in rs]
            if len(v) > 1:
                print("  %s  range %6.1f um  sd %5.1f um" % (
                    ax.upper(), (max(v) - min(v)) * 1000, statistics.stdev(v) * 1000))


if __name__ == "__main__":
    if "--show" in sys.argv:
        args = [a for a in sys.argv[1:] if a != "--show"]
        show(args[0] if args else None)
    else:
        run()
