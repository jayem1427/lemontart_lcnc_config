#!/usr/bin/env python3
"""Home-switch repeatability measured against the encoder index. No probe needed.

Each cycle: home the axis on its switch (today's LinuxCNC homing), then creep
12 mm away with the drive's Z latch armed (0x60B8, as scripts/index_survey.py)
and read the latched count (0x60BA). From it:

  clearance = distance from the switch trigger point to the index next to it

The index is a fixed mark on the motor, so over N homes the SPREAD of the
clearance is the repeatability of the switch homing itself, to one encoder
count (0.076 um). The mean is the number drive homing needs to be 2..8 mm
(docs/DRIVE_HOMING.md on dev-drive-homing). The latched count modulo one turn
("residue") must not change: that is the "is the index signal good" check.

Run on the SWITCH-homing config with the machine on and homed:

    source ~/src/linuxcnc-tpnext/scripts/rip-environment
    python3 scripts/home_index_repeat.py X                # checks only
    python3 scripts/home_index_repeat.py X --run          # 10 homes
    python3 scripts/home_index_repeat.py Z --run --cycles 20
    python3 scripts/home_index_repeat.py Y --run --no-rehome --cycles 3   # latch repeat only

Motion it commands: the axis's normal home, then G53 G1 12 mm away from the
switch at F300 and a G53 G0 back. Z moves DOWN 12 mm from its home at the top,
never above G53 Z0. X and Y refuse to start unless Z is at the top (above -1 mm)
or the axis is already at its home, because that first move is a rapid. A timeout
or Ctrl+C turns the machine OFF. Nothing is written to the drive except 0x60B8, which is
set back to 0.
"""
import argparse
import csv
import datetime
import os
import statistics
import subprocess
import sys
import time

import linuxcnc

AX = {"X": 0, "Y": 1, "Z": 2}
# machine coordinate of the switch edge after a switch home (= HOME_OFFSET), and
# which end of travel it is at. Same table as scripts/index_survey.py.
# Y: the switch was moved on 2026-11-28; its closing edge is at 3.593 in the machine frame.
SWITCH = {"X": (-5.0, -1), "Y": (3.593, -1), "Z": (2.0, +1)}
CPR = 131072
SCALE = 13107.2          # counts per mm
SWEEP = 12.0             # mm: more than one screw turn (10 mm), so one index is always crossed
FEED = 300               # mm/min = 5 mm/s, the latch speed the survey recommends


def sh(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("%s: %s" % (" ".join(cmd), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


class Axis:
    def __init__(self, name):
        self.name, self.n = name, AX[name]
        self.c, self.s = linuxcnc.command(), linuxcnc.stat()

    # -- drive SDO ---------------------------------------------------------
    def up(self, typ, idx):
        return int(sh("ethercat", "upload", "-p", str(self.n), "-t", typ, hex(idx), "0").split()[0], 0)

    def down(self, idx, val):
        sh("ethercat", "download", "-p", str(self.n), "-t", "uint16", hex(idx), "0", str(val))

    # -- LinuxCNC ------------------------------------------------------------
    def poll(self):
        self.s.poll()
        return self.s

    def check_ok(self):
        s = self.poll()
        if s.task_state != linuxcnc.STATE_ON:
            raise RuntimeError("machine is not ON (E-stop or drive fault?)")

    def wait(self, cond, timeout, what):
        t = time.time()
        while time.time() - t < timeout:
            self.check_ok()
            if cond(self.s):
                return
            time.sleep(0.05)
        raise TimeoutError("timeout waiting for " + what)

    def settle(self):
        self.wait(lambda s: s.inpos and s.interp_state == linuxcnc.INTERP_IDLE, 60, "motion to finish")
        time.sleep(0.4)

    def sample(self):
        """(raw encoder counts, machine position) with the axis standing still."""
        self.settle()
        raw = int(sh("halcmd", "getp", "lcec.0.%d.pos-fb" % self.n))
        return raw, self.poll().joint_actual_position[self.n]

    def mdi(self, line):
        self.c.mode(linuxcnc.MODE_MDI)
        self.c.wait_complete()
        self.c.mdi(line)
        self.c.wait_complete(120)
        self.settle()

    def rehome(self):
        self.c.mode(linuxcnc.MODE_MANUAL)
        self.c.wait_complete()
        self.c.teleop_enable(0)
        self.c.wait_complete()
        self.c.unhome(self.n)
        self.c.wait_complete()
        self.wait(lambda s: not s.homed[self.n], 5, "unhome")
        self.c.home(self.n)
        self.wait(lambda s: s.homed[self.n] and not s.joint[self.n]["homing"], 90, "home")
        self.settle()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("axis", choices=list(AX))
    ap.add_argument("--run", action="store_true", help="actually move (without it: checks only)")
    ap.add_argument("--cycles", type=int, default=10)
    ap.add_argument("--no-rehome", action="store_true",
                    help="don't re-home between cycles: measures the latch's own repeatability")
    ap.add_argument("--note", default="", help="free text saved with the results (temperature, warm/cold)")
    a = ap.parse_args()

    ax = Axis(a.axis)
    edge, end = SWITCH[a.axis]
    away = -end                                  # direction away from the switch
    s = ax.poll()
    ini = linuxcnc.ini(s.ini_filename)
    lo = float(ini.find("AXIS_" + a.axis, "MIN_LIMIT"))
    hi = float(ini.find("AXIS_" + a.axis, "MAX_LIMIT"))
    home = float(ini.find("JOINT_%d" % ax.n, "HOME") or 0.0)
    far = home + away * SWEEP
    problems = []
    if s.task_state != linuxcnc.STATE_ON:
        problems.append("machine is not ON")
    if s.interp_state != linuxcnc.INTERP_IDLE:
        problems.append("a program is running")
    if not s.homed[ax.n]:
        problems.append("%s must be homed first (machine coordinates must be valid)" % a.axis)
    elif not all(s.homed[:3]):
        print("note: not every axis is homed; only %s moves, so that is fine" % a.axis)
    if s.spindle[0]["enabled"]:
        problems.append("spindle is on")
    # FIX 2026-12-31: the run starts with a full-speed G53 G0 to home at the current Z.
    z_top = s.homed[2] and s.joint_actual_position[2] > -1.0
    if not (z_top or abs(s.joint_actual_position[ax.n] - home) <= 1.0):
        problems.append("raise Z to the top (above G53 Z-1), or jog %s to its home %g, first" % (a.axis, home))
    if not lo <= far <= hi:
        problems.append("sweep end %.1f is outside the soft limits %g..%g" % (far, lo, hi))
    if a.axis == "Z" and max(home, far) > 0.001:
        problems.append("Z sweep would go above G53 Z0")
    try:
        if ax.up("uint16", 0x60B8) != 0:
            problems.append("0x60B8 is not 0: the touch probe is already in use")
    except RuntimeError as exc:
        problems.append(str(exc))
    print("%s: home at G53 %g, switch edge %g (%s end), sweep to G53 %g at F%d, %d cycles%s" % (
        a.axis, home, edge, "-" if end < 0 else "+", far, FEED, a.cycles,
        ", no re-home" if a.no_rehome else ", re-home each cycle"))
    if problems:
        print("NOT RUNNING:\n  " + "\n  ".join(problems))
        return 2
    if not a.run:
        print("checks OK. Add --run to start.")
        return 0

    rows, t0 = [], time.time()
    try:
        ax.mdi("G53 G0 %s%.4f" % (a.axis, home))
        for i in range(1, a.cycles + 1):
            if not a.no_rehome:
                ax.rehome()
                ax.mdi("G53 G0 %s%.4f" % (a.axis, home))
            raw0, pos0 = ax.sample()
            ax.down(0x60B8, 0)
            ax.down(0x60B8, 0x0015)              # probe 1: enable, single shot, Z signal, rising edge
            ax.mdi("G53 G1 %s%.4f F%d" % (a.axis, far, FEED))
            if not ax.up("uint16", 0x60B9) & 0x0002:
                raise RuntimeError("no index latched in a %.0f mm sweep (0x60B9 = 0x%04x)" % (
                    SWEEP, ax.up("uint16", 0x60B9)))
            latched = ax.up("int32", 0x60BA)
            ax.down(0x60B8, 0)
            raw1, pos1 = ax.sample()
            scale = (raw1 - raw0) / (pos1 - pos0)                 # signed counts/mm, measured
            if abs(abs(scale) - SCALE) > 0.002 * SCALE:
                raise RuntimeError("measured scale %.2f, expected +-%.1f" % (scale, SCALE))
            sgn = 1.0 if scale > 0 else -1.0
            # machine coordinate of the latched index, using the exact INI scale
            idx = pos0 + (latched - raw0) / (sgn * SCALE)
            pitch = CPR / SCALE
            k = round((edge - idx) / pitch)
            cands = [idx + (k + d) * pitch for d in (-2, -1, 0, 1, 2)]
            # the index a drive would take: first one on the travel side of the edge
            take = min(c for c in cands if c > edge) if end < 0 else max(c for c in cands if c < edge)
            row = {
                "cycle": i, "t_s": round(time.time() - t0, 1),
                "clearance_mm": round(abs(take - edge), 6),
                "index_machine_mm": round(take, 6),
                "latched_raw": latched, "residue_counts": latched % CPR,
                "raw_at_home": raw0, "home_pos_mm": round(pos0, 6),
                "scale_measured": round(scale, 3),
            }
            rows.append(row)
            print("%2d  clearance %.4f mm   index at G53 %.4f   residue %6d   raw@home %d" % (
                i, row["clearance_mm"], take, row["residue_counts"], raw0), flush=True)
            ax.mdi("G53 G0 %s%.4f" % (a.axis, home))
    except RuntimeError as exc:
        print("STOPPED: %s" % exc)
    except (TimeoutError, KeyboardInterrupt) as exc:
        # FIX 2026-12-31: a move or a home may still be running: stop it.
        ax.c.state(linuxcnc.STATE_OFF)
        print("STOPPED, MACHINE OFF: %s" % (str(exc) or "Ctrl+C"))
    finally:
        try:
            ax.down(0x60B8, 0)
        except RuntimeError:
            pass

    if not rows:
        return 1
    cl = [r["clearance_mm"] for r in rows]
    res = [r["residue_counts"] for r in rows]
    # residues near the wrap (0 / 131071) must not look like a big spread
    res_c = [((v + CPR // 2) % CPR) - CPR // 2 for v in res] if max(res) - min(res) > CPR // 2 else res
    rng_um = (max(cl) - min(cl)) * 1000
    sd_um = statistics.pstdev(cl) * 1000 if len(cl) > 1 else 0.0
    mean = statistics.mean(cl)
    pitch = CPR / SCALE
    L = [
        "# home vs index, %s, %s%s" % (a.axis, datetime.datetime.now().isoformat(timespec="seconds"),
                                       ", no re-home (latch repeatability)" if a.no_rehome else ""),
        "note: " + a.note if a.note else "",
        "cycles: %d" % len(rows),
        "switch-to-index clearance: mean %.4f mm, range %.2f um, std %.2f um" % (mean, rng_um, sd_um),
        "  -> %s" % ("this is the latch's own noise floor" if a.no_rehome else
                     "this spread is the homing repeatability (switch or drive/index, "
                     "whichever [JOINT_n] uses) measured against the index"),
        "index residue (latched count mod %d): %d .. %d, spread %d counts (%.2f um)  %s" % (
            CPR, min(res), max(res), max(res_c) - min(res_c), (max(res_c) - min(res_c)) / SCALE * 1000,
            "OK" if max(res_c) - min(res_c) <= 8 else "<-- NOT repeatable"),
        "clearance verdict for drive homing: %s (want %.1f to %.1f mm)" % (
            "OK" if 0.2 * pitch <= mean <= 0.8 * pitch else "MARGINAL - home could jump one turn",
            0.2 * pitch, 0.8 * pitch),
        "HOME_OFFSET that keeps machine zero where it is now: %.4f" % statistics.mean(
            r["index_machine_mm"] for r in rows),
    ]
    print("\n" + "\n".join(x for x in L if x))
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "drive_homing")
    os.makedirs(d, exist_ok=True)
    stem = os.path.join(d, datetime.datetime.now().strftime("%Y-%m-%d_%H%M") + "_home_index_%s%s" % (
        a.axis, "_norehome" if a.no_rehome else ""))
    with open(stem + ".csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(stem + ".txt", "w") as fh:
        fh.write("\n".join(x for x in L if x) + "\n")
    print("saved", os.path.normpath(stem + ".csv"), "and .txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
