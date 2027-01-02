#!/usr/bin/env python3
import hal, linuxcnc, sys, time
c = linuxcnc.command(); s = linuxcnc.stat(); h = hal.component("test-ui"); h.ready()
def until(f, t=10):
    end = time.time() + t
    while time.time() < end:
        s.poll()
        if f(): return True
        time.sleep(0.002)
    return False
c.state(linuxcnc.STATE_ESTOP_RESET); c.state(linuxcnc.STATE_ON); c.mode(linuxcnc.MODE_MANUAL); c.wait_complete(10)
c.home(-1); until(lambda: all(s.homed[:3])); c.teleop_enable(1); c.wait_complete(5)
until(lambda: s.motion_mode == linuxcnc.TRAJ_MODE_TELEOP)
def worst():
    """largest change of the joint speed from one servo cycle to the next, times 1000: mm/s2"""
    time.sleep(0.5); v = [float(l.split()[1]) for l in open("samples.log").read().split("\n")[:-1] if len(l.split()) == 4]
    return max(abs(b - a) for a, b in zip(v, v[1:])) * 1000
# Pause in a contour of 0.3 mm lines, Step pressed 30 ms later while it still slows down: it must go on ramping down at 800 mm/s2
import math
with open("run.ngc", "w") as f:
    f.write("G21 G90 G64 P0.01 Q0\nG1 X0 Y0 F4800\n")
    f.writelines("G1 X%.4f Y%.4f\n" % (60 * math.sin(i * .005), 60 - 60 * math.cos(i * .005)) for i in range(1, 900)); f.write("M2\n")
c.mode(linuxcnc.MODE_AUTO); c.wait_complete(5); c.program_open("run.ngc"); c.auto(linuxcnc.AUTO_RUN, 0); time.sleep(1.5)
c.auto(linuxcnc.AUTO_PAUSE); time.sleep(0.03); c.auto(linuxcnc.AUTO_STEP); time.sleep(1.5)
w = worst(); print("largest acceleration %.0f mm/s2, the limit is 800" % w); sys.exit(w > 850)
