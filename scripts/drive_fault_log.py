#!/usr/bin/env python3
"""HAL userspace component: record every drive fault, then allow it to be reset.

Loaded by drive_faults.hal. For each of the four A6 drives it watches the
statusword fault bit (cia402.N.stat-fault). When a fault appears (or is already
latched when LinuxCNC starts) it reads the drive's error codes over SDO and
appends one row to logs/drive_faults.csv, together with what the machine was
doing. The row is flushed to disk before anything else happens.

Start-up blips are left out: while the bus comes up, each drive shows the fault
bit with 0x8700 for a fraction of a second and clears it by itself. So a fault
that appears with the machine off and is gone again within SETTLE_S is dropped.
A fault with the machine on is written at once; one that stays is written after
SETTLE_S with the codes and state read at the moment it appeared.

Reset: when the operator resets the E-stop (rising edge of reset-request), each
drive that is in fault AND already recorded gets a fault-reset pulse. A fault is
never reset before it is on disk, and never while the drive is enabled.

    python3 scripts/drive_fault_log.py --show [N]     last N rows (default 20)
    python3 scripts/drive_fault_log.py --record       log the drives' state now (LinuxCNC running)
    python3 scripts/drive_fault_log.py --selftest     logic test, no LinuxCNC needed

Pins:  fault-0..3 (in)   reset-request (in)   reset-0..3 (out)   recorded-0..3 (out)
"""
from __future__ import annotations

import csv
import datetime
import os
import shutil
import subprocess
import sys
import time

COMPONENT_NAME = "drive-fault-log"
AXES = ("X", "Y", "Z", "A")
POLL_S = 0.02
RESET_PULSE_S = 0.3
SETTLE_S = 1.0                # machine off: a fault must last this long to be written
RETRY_S = 5.0                 # a row that could not be written is tried again this often
SDO_TIMEOUT_S = 2.0
SDO_RETRIES = 3

_HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(os.path.dirname(_HERE), "logs", "drive_faults.csv")

FIELDS = [
    "time", "event", "axis", "slave", "error_603F", "meaning", "drive_code_203F",
    "statusword", "opmode", "machine", "homed", "program", "line",
    "joint_pos", "joint_vel", "ferr_counts", "torque_pct", "note",
]

# CiA 301/402 error code classes (generic, by the top bits of 0x603F). The exact
# A6 meaning is in the drive manual's alarm table; the panel shows it as ErNN.N.
_CLASSES = [
    (0xFF00, 0x8700, "sync / EtherCAT timing"),
    (0xFF00, 0x8600, "positioning / following error"),
    (0xFF00, 0x8100, "communication"),
    (0xFF00, 0x7500, "communication"),
    (0xFF00, 0x7300, "sensor / encoder"),
    (0xF000, 0x2000, "current"),
    (0xF000, 0x3000, "voltage"),
    (0xF000, 0x4000, "temperature"),
    (0xF000, 0x5000, "drive hardware"),
    (0xF000, 0x6000, "drive software / parameters"),
    (0xF000, 0x7000, "additional modules (encoder, brake, ...)"),
    (0xF000, 0x8000, "monitoring"),
    (0xFF00, 0xFF00, "manufacturer specific"),
]


def meaning(code):
    if code is None:
        return ""
    if code == 0:
        return "no error code"
    for mask, val, text in _CLASSES:
        if code & mask == val:
            return text
    return ""


def now():
    return datetime.datetime.now().isoformat(timespec="milliseconds")


class Log:
    """Append-only CSV. Every row is flushed and fsynced before append() returns."""

    def __init__(self, path=LOG_PATH):
        self.path = path

    def append(self, row):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        new = not os.path.exists(self.path) or os.path.getsize(self.path) == 0
        with open(self.path, "a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow({k: row.get(k, "") for k in FIELDS})
            fh.flush()
            os.fsync(fh.fileno())


class Drives:
    """Everything that touches the real machine. Replaced by a fake in --selftest."""

    def __init__(self):
        import hal
        import linuxcnc
        self.hal, self.linuxcnc = hal, linuxcnc
        self.stat = linuxcnc.stat()
        self.cmd = linuxcnc.command()
        self.ethercat = shutil.which("ethercat") or "/usr/bin/ethercat"

    def sdo(self, slave, index):
        """uint16 object, or None if the drive did not answer."""
        for _ in range(SDO_RETRIES):
            try:
                r = subprocess.run(
                    [self.ethercat, "upload", "-p", str(slave), "-t", "uint16", hex(index), "0"],
                    capture_output=True, text=True, timeout=SDO_TIMEOUT_S)
                if r.returncode == 0:
                    return int(r.stdout.split()[0], 0)
            except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
                pass
            time.sleep(0.1)
        return None

    def pin(self, name):
        try:
            return self.hal.get_value(name)
        except Exception:  # noqa: BLE001
            return None

    def enabled(self, n):
        return bool(self.pin("cia402.%d.enable" % n))

    def machine_on(self):
        try:
            self.stat.poll()
            return self.stat.task_state == self.linuxcnc.STATE_ON
        except Exception:  # noqa: BLE001
            return True               # unknown: don't filter

    def context(self, n):
        lc, c = self.linuxcnc, {}
        sw = self.pin("lcec.0.%d.status-word" % n)
        c["statusword"] = "" if sw is None else "0x%04x" % int(sw)
        c["opmode"] = self.pin("lcec.0.%d.opmode-display" % n)
        c["ferr_counts"] = self.pin("lcec.0.%d.ferr-fb" % n)
        tq = self.pin("lcec.0.%d.torque-fb" % n)
        c["torque_pct"] = "" if tq is None else "%.1f" % (tq / 10.0)
        try:
            s = self.stat
            s.poll()
            state = {lc.STATE_ESTOP: "ESTOP", lc.STATE_ESTOP_RESET: "OFF", lc.STATE_ON: "ON"}.get(s.task_state, "?")
            mode = {lc.MODE_MANUAL: "manual", lc.MODE_AUTO: "auto", lc.MODE_MDI: "mdi"}.get(s.task_mode, "?")
            interp = {lc.INTERP_IDLE: "idle", lc.INTERP_READING: "running", lc.INTERP_PAUSED: "paused",
                      lc.INTERP_WAITING: "running"}.get(s.interp_state, "?")
            c["machine"] = "%s %s %s%s" % (state, mode, interp, " HOMING" if s.joint[n]["homing"] else "")
            c["homed"] = "".join(a if s.homed[i] else "-" for i, a in enumerate(AXES))
            c["program"] = os.path.basename(s.file) if s.file and interp != "idle" else ""
            c["line"] = s.motion_line if interp != "idle" else ""
            c["joint_pos"] = "%.4f" % s.joint_actual_position[n]
            c["joint_vel"] = "%.3f" % s.joint[n]["velocity"]
        except Exception as exc:  # noqa: BLE001
            c["machine"] = "status unavailable (%s)" % exc
        return c

    def tell_operator(self, text):
        try:
            self.cmd.error_msg(text)
        except Exception:  # noqa: BLE001
            sys.stderr.write("drive_fault_log: %s\n" % text)


class Monitor:
    """Edge logic. step() is called every POLL_S with the input pins."""

    def __init__(self, drives, log, clock=time.monotonic):
        self.d, self.log, self.clock = drives, log, clock
        self.prev_fault = [False] * 4
        self.prev_req = True          # no reset on the first cycle
        self.recorded = [False] * 4
        self.pending = [None] * 4     # (time it appeared, row) waiting for SETTLE_S or a retry
        self.reset_until = [0.0] * 4
        self.reset_asked = [False] * 4

    def snapshot(self, n, event, note=""):
        """Read the drive and the machine now. Slow (SDO), so only on an edge."""
        row = {"time": now(), "event": event, "axis": AXES[n], "slave": n, "note": note}
        if event == "FAULT":
            code, drv = self.d.sdo(n, 0x603F), self.d.sdo(n, 0x203F)
            row["error_603F"] = "unreadable" if code is None else "0x%04x" % code
            row["drive_code_203F"] = "unreadable" if drv is None else "0x%04x" % drv
            row["meaning"] = meaning(code)
        row.update(self.d.context(n))
        return row

    def write(self, n, row):
        try:
            self.log.append(row)
        except OSError as exc:
            self.d.tell_operator("Drive fault log could not be written (%s): %s drive fault NOT reset" % (exc, AXES[n]))
            return False
        if row["event"] == "FAULT":
            self.d.tell_operator("%s drive fault %s %s (logged)" % (
                AXES[n], row["error_603F"], ("- " + row["meaning"]) if row["meaning"] else ""))
        return True

    def step(self, fault, reset_request):
        """fault: 4 bools; reset_request: bool. Returns (reset outs, recorded outs)."""
        t = self.clock()
        for n in range(4):
            if fault[n] and not self.prev_fault[n]:
                live = self.d.machine_on() or self.d.enabled(n)
                row = self.snapshot(n, "FAULT")
                if live:
                    self.recorded[n] = self.write(n, row)
                    self.pending[n] = None if self.recorded[n] else (t - SETTLE_S + RETRY_S, row)
                else:
                    self.pending[n] = (t, row)
            elif not fault[n] and self.prev_fault[n]:
                if self.recorded[n]:
                    self.write(n, self.snapshot(
                        n, "CLEARED", "after E-stop reset" if self.reset_asked[n] else "without a reset from here"))
                self.recorded[n] = self.reset_asked[n] = False
                self.pending[n] = None        # gone before SETTLE_S: a start-up blip, not written
            elif fault[n] and self.pending[n] and t - self.pending[n][0] >= SETTLE_S:
                row = self.pending[n][1]
                self.recorded[n] = self.write(n, row)
                self.pending[n] = None if self.recorded[n] else (t - SETTLE_S + RETRY_S, row)
            self.prev_fault[n] = fault[n]
        if reset_request and not self.prev_req:
            for n in range(4):
                if fault[n] and self.recorded[n] and not self.d.enabled(n):
                    self.reset_until[n] = t + RESET_PULSE_S
                    self.reset_asked[n] = True
        self.prev_req = reset_request
        return [t < u for u in self.reset_until], list(self.recorded)


def run():
    import hal
    drives = Drives()
    h = hal.component(COMPONENT_NAME)
    for n in range(4):
        h.newpin("fault-%d" % n, hal.HAL_BIT, hal.HAL_IN)
        h.newpin("reset-%d" % n, hal.HAL_BIT, hal.HAL_OUT)
        h.newpin("recorded-%d" % n, hal.HAL_BIT, hal.HAL_OUT)
    h.newpin("reset-request", hal.HAL_BIT, hal.HAL_IN)
    h.ready()
    mon = Monitor(drives, Log())
    time.sleep(1.0)               # let the HAL file finish netting the pins
    try:
        while True:
            try:
                fault = [bool(h["fault-%d" % n]) for n in range(4)]
                req = bool(h["reset-request"])
            except Exception:  # noqa: BLE001
                break
            reset, rec = mon.step(fault, req)
            for n in range(4):
                h["reset-%d" % n] = reset[n]
                h["recorded-%d" % n] = rec[n]
            time.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    return 0


def show(count):
    if not os.path.exists(LOG_PATH):
        print("no drive faults recorded yet (%s)" % LOG_PATH)
        return 0
    with open(LOG_PATH, newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows[-count:]:
        print("%s  %-7s %s  %s %s  drive %s  sw %s  %s  homed %s  pos %s  ferr %s  torque %s%%  %s %s  %s" % (
            r["time"], r["event"], r["axis"], r["error_603F"] or "-", r["meaning"], r["drive_code_203F"] or "-",
            r["statusword"], r["machine"], r["homed"], r["joint_pos"], r["ferr_counts"], r["torque_pct"],
            r["program"], r["line"], r["note"]))
    print("%d of %d rows, %s" % (min(count, len(rows)), len(rows), LOG_PATH))
    return 0


def record_now():
    import hal
    h = hal.component("%s-manual-%d" % (COMPONENT_NAME, os.getpid()))
    h.ready()
    mon = Monitor(Drives(), Log())
    mon.d.tell_operator = lambda text: print(text)
    for n in range(4):
        in_fault = int(mon.d.pin("lcec.0.%d.status-word" % n) or 0) & 0x8
        mon.write(n, mon.snapshot(n, "FAULT" if in_fault else "SNAPSHOT", "manual --record"))
    return show(4)


def selftest():
    import tempfile

    class Fake:
        def __init__(self):
            self.en, self.on, self.msgs = [False] * 4, False, []
        def sdo(self, n, index):
            return {0x603F: 0x8700, 0x203F: 0x0c11}[index] if n == 1 else None
        def enabled(self, n):
            return self.en[n]
        def machine_on(self):
            return self.on
        def context(self, n):
            return {"statusword": "0x1618", "machine": "ESTOP manual idle"}
        def tell_operator(self, text):
            self.msgs.append(text)

    t = [0.0]
    path = os.path.join(tempfile.mkdtemp(), "f.csv")
    d = Fake()
    m = Monitor(d, Log(path), clock=lambda: t[0])

    def rows():
        if not os.path.exists(path):
            return []
        with open(path, newline="") as fh:
            return list(csv.DictReader(fh))

    F, ok = False, True
    def check(cond, what):
        nonlocal ok
        print("%s  %s" % ("PASS" if cond else "FAIL", what))
        ok = ok and bool(cond)

    # start-up blip: machine off, fault gone again in 0.2 s
    m.step([True, F, F, F], F)
    t[0] += 0.2; m.step([F, F, F, F], F)
    t[0] += 2; m.step([F, F, F, F], F)
    check(rows() == [], "start-up blip (machine off, gone within SETTLE_S) is not written")
    # latched fault with the machine off, E-stop already reset
    r, rec = m.step([F, True, F, F], True)
    check(rows() == [] and not rec[1], "machine off: not written before SETTLE_S")
    t[0] += 0.5; m.step([F, True, F, F], F)
    t[0] += 0.1; r, rec = m.step([F, True, F, F], True)
    check(not any(r), "no reset before the fault is on disk")
    t[0] += SETTLE_S; r, rec = m.step([F, True, F, F], True)
    check(len(rows()) == 1 and rows()[-1]["error_603F"] == "0x8700" and rec[1], "a fault that stays is written with its code")
    t[0] += 1; m.step([F, True, F, F], F)
    t[0] += 1; r, _ = m.step([F, True, F, F], True)
    check(r == [F, True, F, F], "E-stop reset pulses only the faulted, recorded drive")
    t[0] += RESET_PULSE_S + 0.1; r, _ = m.step([F, True, F, F], True)
    check(not any(r), "reset pulse ends")
    t[0] += 1; m.step([F, F, F, F], True)
    check(rows()[-1]["event"] == "CLEARED" and "E-stop" in rows()[-1]["note"], "clearing is recorded")
    # machine on: written at once, even from a drive that does not answer
    d.on = d.en[0] = True
    t[0] += 1; r, rec = m.step([True, F, F, F], True)
    check(len(rows()) == 3 and rows()[-1]["error_603F"] == "unreadable" and rec[0], "machine on: written at once, unreadable drive included")
    t[0] += 1; m.step([True, F, F, F], F)
    t[0] += 1; r, _ = m.step([True, F, F, F], True)
    check(not any(r), "no reset while the drive is enabled")
    # log not writable: no reset, and no message storm
    d.on = d.en[0] = False
    d.msgs.clear()
    m2 = Monitor(d, Log("/proc/nonexistent/x.csv"), clock=lambda: t[0])
    m2.step([True, F, F, F], F)
    for _ in range(100):
        t[0] += 0.05; r, rec = m2.step([True, F, F, F], F)
    t[0] += 0.05; r, rec = m2.step([True, F, F, F], True)
    check(not any(r) and not rec[0], "no reset when the fault could not be written to disk")
    check(1 <= len(d.msgs) <= 2, "write failure is reported, not repeated every cycle (%d messages in 5 s)" % len(d.msgs))
    print("ALL PASSED" if ok else "FAILED")
    return 0 if ok else 1


def main():
    a = sys.argv[1:]
    if a and a[0] == "--show":
        return show(int(a[1]) if len(a) > 1 else 20)
    if a and a[0] == "--record":
        return record_now()
    if a and a[0] == "--selftest":
        return selftest()
    return run()


if __name__ == "__main__":
    sys.exit(main())
