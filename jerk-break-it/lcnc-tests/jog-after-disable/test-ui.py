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
# motion switches itself off (enable input, as an E-stop relay or a following error does) while a world jog command is on its way
import subprocess
for k in range(8):
    hal.set_p("motion.enable", "0"); time.sleep(0.0005 * (k % 8)); c.jog(linuxcnc.JOG_CONTINUOUS, False, 0, 10.0); time.sleep(0.05)
    if subprocess.run(["pgrep", "-x", "rtapi_app"], stdout=subprocess.DEVNULL).returncode: print("the realtime process is gone, try %d" % (k + 1)); sys.exit(1)
    hal.set_p("motion.enable", "1"); time.sleep(0.1); c.state(linuxcnc.STATE_ESTOP_RESET); c.state(linuxcnc.STATE_ON); c.wait_complete(5); c.mode(linuxcnc.MODE_MANUAL); c.teleop_enable(1); c.wait_complete(5); until(lambda: s.motion_mode == linuxcnc.TRAJ_MODE_TELEOP, 3)
print("8 tries, still running"); sys.exit(0)
