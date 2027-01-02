# A world jog command just after motion switched itself off ends the motion process

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. Today's build does the same, and the lines are still there in LinuxCNC master of 2 January 2027.

**Setup.** Motion switches itself off (enable input, E-stop chain, following error) while a world jog command is on its way. A held jog key or the pendant sends them all the time.

**Expected.** "Can't jog joint when not enabled."

**Actual.** `rtapi_app` dies on a null pointer. Nothing sends positions to the drives any more, so how the axes stop is up to the drives' own watchdog. The window is a few milliseconds.

**Where.** `src/emc/motion/command.c:938`, `:948`, `:1005`, `:1015`: `SET_JOINT_ERROR_FLAG(joint, 1)`. A world jog has no joint, `joint` is NULL.

**Test.**

```bash
git clone -b lemontart-tpnext https://github.com/jayem1427/linuxcnc lcnc && cd lcnc && git checkout 7afa5fa5c
cd src && ./autogen.sh && ./configure --with-realtime=uspace --disable-build-documentation && make -j4 && cd ..
mkdir t && cp tests/jog-speed-change/{sim.hal,test.ini,tool.tbl} t/ && cd t
sed -i -e 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 1\nMAX_LINEAR_JERK = 100000/' -e 's/^MAX_ACCELERATION = .*$/&\nMAX_JERK = 100000/' test.ini
# save the script below as test-ui.py, chmod +x
. ../scripts/rip-environment; linuxcnc -r test.ini
```

Wanted: `8 tries, still running`. Seen: `the realtime process is gone, try 1`.

```python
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
```

It runs on LinuxCNC's own simulated machine (3 axes, 800 mm/s²), not on the mill's config.

**Possible fix.** `if (joint != 0)` in front of the four, in `patches/2-jog-and-mode-change.patch`. Tested.
