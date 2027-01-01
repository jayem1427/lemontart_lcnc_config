#!/usr/bin/env python3
"""One guarded Y drive-home trial: home Y, record the drive's velocity, then find
which index it took by creeping back to the home switch.

    python3 scripts/y_index_trial.py "label"      (machine on, Z homed and off the shared bus)

Guard (machine OFF at once): any axis' drive following error > GUARD counts,
Y moving > 1.5 mm away from its switch before reaching it, or no finish in 60 s.
A timeout, Ctrl+C, an error or no samples also turn the machine OFF.
Prints one RESULT line. Used 2026-11-28 to find why Y took the index one screw
turn late (docs/DRIVE_HOMING.md).
"""
import atexit, os, signal, subprocess, sys, threading, time
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "probe_basic", "python"))
import linuxcnc, rt_capture
import numpy as np

GUARD = 800          # counts = 61 um on X/Y/Z; a clean Y drive home peaks near 230
SCALE = 13107.2
EDGE_OK = 3.593      # where the Y switch closes when machine zero is right (switch moved 2026-11-28; was -2.011)
label = sys.argv[1] if len(sys.argv) > 1 else ""
c, s = linuxcnc.command(), linuxcnc.stat()
def hc(*a): return subprocess.run(["halcmd"] + list(a), capture_output=True, text=True).stdout.strip()
def sw(): return hc("gets", "yz-home") == "TRUE"
trip = []
def off(why):
    if not trip:
        trip.append(why); c.state(linuxcnc.STATE_OFF); print("GUARD -> MACHINE OFF: " + why, flush=True)

s.poll()
if s.task_state != linuxcnc.STATE_ON or not s.homed[2] or s.interp_state != linuxcnc.INTERP_IDLE:
    sys.exit("need machine ON, idle, Z homed")
if sw(): sys.exit("shared Y/Z bus is closed")
if any(hc("getp", "joint.%d.cia-peer-abort" % j) == "TRUE" for j in range(4)): sys.exit("a joint is in recovery")

stream = rt_capture.RtStream(seconds=120.0)
stream.start()
stop = threading.Event()
# FIX 2026-12-31: no samples = blind guard: don't start, and machine off if they stop.
time.sleep(0.4)
if not stream._rows:
    sys.exit("no samples from sampler.0, the guard would be blind")
def guard():
    newest, seen_at = None, time.monotonic()
    while not stop.is_set():
        row = stream._rows[-1]
        if row is not newest: newest, seen_at = row, time.monotonic()
        elif time.monotonic() - seen_at > 0.2: off("no samples from sampler.0 for 0.2 s")
        for k, name in ((0, "X"), (4, "Y"), (8, "Z")):
            if abs(row[k]) > GUARD: off("%s drive following error %.0f counts" % (name, row[k]))
        time.sleep(0.004)
# FIX 2026-12-31: Ctrl+C, a closed terminal or an error must not leave it moving unguarded.
# The normal end is os._exit, which skips this.
for sig in (signal.SIGTERM, signal.SIGHUP): signal.signal(sig, signal.default_int_handler)
atexit.register(off, "script stopped before it finished")
threading.Thread(target=guard, daemon=True).start()

def wait_idle(timeout=30):
    t = time.time()
    while time.time() - t < timeout:
        s.poll()
        if s.task_state != linuxcnc.STATE_ON: return False
        if s.inpos and s.interp_state == linuxcnc.INTERP_IDLE: return True
        time.sleep(0.03)
    return False

raw0 = int(float(hc("getp", "lcec.0.1.pos-fb")))
c.mode(linuxcnc.MODE_MANUAL); c.wait_complete(); c.teleop_enable(0); c.wait_complete()
t0 = time.monotonic(); c.home(1)
seen = False; homed = False
while time.monotonic() - t0 < 60:
    s.poll()
    if s.task_state != linuxcnc.STATE_ON or trip: break
    if not seen:
        if sw(): seen = True
        elif (int(float(hc("getp", "lcec.0.1.pos-fb"))) - raw0) / SCALE > 1.5: off("Y moved away from its switch")
    if s.homed[1] and not s.joint[1]["homing"] and s.joint[1]["inpos"] and time.monotonic() - t0 > 1.5:
        homed = True; break
    time.sleep(0.03)
else:
    off("no finish in 60 s")
home_s = time.monotonic() - t0
time.sleep(0.3)
snap = stream.snapshot("Y", seconds=home_s + 1.0)
v = np.array(snap.vel_counts_s) / SCALE
x = np.cumsum(v) / snap.fs_hz
creep = float("nan"); ferr_max = max((abs(f) for f in snap.ferr_counts), default=0)
if len(x):
    i = int(np.argmin(x)); mv = np.nonzero(np.abs(v) > 0.05)[0]
    creep = float(x[mv[-1]] - x[i]) if mv.size else float("nan")

edge = None
if homed and not trip:
    c.mode(linuxcnc.MODE_MDI); c.wait_complete(); c.mdi("G53 G1 Y%.3f F120" % (EDGE_OK - 11.0))   # 1 mm past where a one-turn-off edge would be
    t = time.time()
    while time.time() - t < 15:
        s.poll()
        if s.task_state != linuxcnc.STATE_ON or trip: break
        if sw(): edge = s.joint_actual_position[1]; c.abort(); break
        if s.inpos and s.interp_state == linuxcnc.INTERP_IDLE and time.time() - t > 0.5: break
    else:
        off("creep to the switch did not finish in 15 s")
    c.wait_complete(); time.sleep(0.3)
    if not trip:
        c.mode(linuxcnc.MODE_MDI); c.wait_complete(); c.mdi("G53 G0 Y10"); c.wait_complete(20)
        if not wait_idle(): off("return to Y10 did not finish")
stop.set(); ov = stream.overruns(); stream.stop()
s.poll()
turns = None if edge is None else round((edge - EDGE_OK) / 10.0)
print("RESULT %s | homed=%s trip=%s | home took %.1f s, creep after turn-around %.2f mm | max Y drive ferr %.0f counts | switch closes at Y %s -> %s | machine %s, overruns %d" % (
    label, homed, trip[0] if trip else "none", home_s, creep, ferr_max,
    "%.3f" % edge if edge is not None else "n/a",
    "n/a" if turns is None else ("CORRECT INDEX" if turns == 0 else "WRONG INDEX (%+d turn)" % -turns),
    "ON" if s.task_state == linuxcnc.STATE_ON else "OFF", ov), flush=True)
os._exit(0 if homed and not trip else 1)
