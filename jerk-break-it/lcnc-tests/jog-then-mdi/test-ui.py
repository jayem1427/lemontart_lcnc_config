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
# world jog of X at 80 mm/s, key released, MDI asked for 20 ms later: the axis must still ramp down at 800 mm/s2
c.jog(linuxcnc.JOG_CONTINUOUS, False, 0, 80.0); time.sleep(0.5); c.jog(linuxcnc.JOG_STOP, False, 0)
time.sleep(0.02); c.mode(linuxcnc.MODE_MDI); c.wait_complete(5); time.sleep(0.5)
w = worst(); print("largest acceleration %.0f mm/s2, the limit is 800" % w); sys.exit(w > 850)
