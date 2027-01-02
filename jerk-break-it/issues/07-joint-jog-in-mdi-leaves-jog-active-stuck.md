# A joint jog that arrives in MDI or Auto leaves "jog is active" on for good

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. Today's build does the same.

**Setup.** A joint jog command reaches motion while it is in MDI or Auto, for example from a pendant or a screen button pressed during the switch.

**Expected.** Refused, or done.

**Actual.** Nothing moves, but `motion.jog-is-active` stays on. LinuxCNC then refuses every mode change until an abort or E-stop in joint mode. In a very rare case (the jog lands in the same millisecond as the switch to world mode) the axis runs to its soft limit by itself at the next switch to joint mode. This may be the "must home again to jog after a job" you have seen; I could not check that.

**Where.** `src/emc/motion/command.c:568`: no check for coordinated mode. `:978` and `:1054` set the flag, and nothing clears it in that mode.

**Test.**

```bash
git clone -b lemontart-tpnext https://github.com/jayem1427/linuxcnc lcnc && cd lcnc && git checkout 7afa5fa5c
cd src && ./autogen.sh && ./configure --with-realtime=uspace --disable-build-documentation && make -j4 && cd ..
mkdir t && cp tests/jog-speed-change/{sim.hal,test.ini,tool.tbl} t/ && cd t
sed -i -e 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 1\nMAX_LINEAR_JERK = 100000/' -e 's/^MAX_ACCELERATION = .*$/&\nMAX_JERK = 100000/' test.ini
# save the script below as test-ui.py, chmod +x
. ../scripts/rip-environment; linuxcnc -r test.ini
```

Wanted: `jog-is-active False, Manual reached: True`. Seen: `jog-is-active True, Manual reached: False`.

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
# a joint jog that arrives in MDI mode: refused or done, but jog-is-active must not stay on
c.mode(linuxcnc.MODE_MDI); c.wait_complete(5); until(lambda: s.task_mode == linuxcnc.MODE_MDI)
c.jog(linuxcnc.JOG_INCREMENT, True, 0, 20.0, 1.0); time.sleep(3)
a = hal.get_value("motion.jog-is-active"); c.mode(linuxcnc.MODE_MANUAL); c.wait_complete(3); s.poll()
print("3 s after the command: jog-is-active %s, Manual reached: %s" % (a, s.task_mode == linuxcnc.MODE_MANUAL)); sys.exit(bool(a))
```

It runs on LinuxCNC's own simulated machine (3 axes, 800 mm/s²), not on the mill's config.

**Possible fix.** Tested: `patches/2-jog-and-mode-change.patch` refuses the jog and clears the flags at every mode change.
