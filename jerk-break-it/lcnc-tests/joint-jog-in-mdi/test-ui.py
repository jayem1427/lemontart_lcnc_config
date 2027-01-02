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
# a joint jog that arrives in MDI mode: refused or done, but jog-is-active must not stay on
c.mode(linuxcnc.MODE_MDI); c.wait_complete(5); until(lambda: s.task_mode == linuxcnc.MODE_MDI)
c.jog(linuxcnc.JOG_INCREMENT, True, 0, 20.0, 1.0); time.sleep(3)
a = hal.get_value("motion.jog-is-active"); c.mode(linuxcnc.MODE_MANUAL); c.wait_complete(3); s.poll()
print("3 s after the command: jog-is-active %s, Manual reached: %s" % (a, s.task_mode == linuxcnc.MODE_MANUAL)); sys.exit(bool(a))
