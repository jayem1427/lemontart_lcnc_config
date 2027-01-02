# Switching to MDI or Auto while a jog still slows down stops the axis dead

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. Today's build does the same, and so does LinuxCNC master of 2 January 2027 (read, not run).

**Setup.** World jog on a key or button, release, switch to MDI, Auto or joint mode before the axis has stopped.

**Expected.** The axis ramps down at 1471 mm/s², then the mode changes.

**Actual.** In the 1 ms of the switch the commanded speed doubles, then it is 0. From a 100 mm/s jog: 100, 200, 0 mm/s. From 500 mm/s with the switch 50 ms after release: 438, 872, 0. That is a full-torque knock. The handwheel mostly stays safe, because its filter keeps the jog active until the axis is slow.

**Where.**
- `src/emc/motion/axis.c:399` `axis_jog_abort()`: clears the jog flag at key up, while the axis still ramps down.
- `src/emc/task/emctaskmain.cc:160`: task's check for "still jogging" reads only that flag.
- `src/emc/motion/control.c`, world mode part of `get_pos_cmds()`: never clears "in position", so motion accepts the switch too.

**Test.**

```bash
git clone -b lemontart-tpnext https://github.com/jayem1427/linuxcnc lcnc && cd lcnc && git checkout 7afa5fa5c
cd src && ./autogen.sh && ./configure --with-realtime=uspace --disable-build-documentation && make -j4 && cd ..
mkdir t && cp tests/jog-speed-change/{sim.hal,test.ini,tool.tbl} t/ && cd t
sed -i -e 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 1\nMAX_LINEAR_JERK = 100000/' -e 's/^MAX_ACCELERATION = .*$/&\nMAX_JERK = 100000/' test.ini
# save the script below as test-ui.py, chmod +x
. ../scripts/rip-environment; linuxcnc -r test.ini
```

Wanted: `largest acceleration 800 mm/s2`. Seen: about `60000 mm/s2`.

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
# world jog of X at 80 mm/s, key released, MDI asked for 20 ms later: the axis must still ramp down at 800 mm/s2
c.jog(linuxcnc.JOG_CONTINUOUS, False, 0, 80.0); time.sleep(0.5); c.jog(linuxcnc.JOG_STOP, False, 0)
time.sleep(0.02); c.mode(linuxcnc.MODE_MDI); c.wait_complete(5); time.sleep(0.5)
w = worst(); print("largest acceleration %.0f mm/s2, the limit is 800" % w); sys.exit(w > 850)
```

It runs on LinuxCNC's own simulated machine (3 axes, 800 mm/s²), not on the mill's config.

On the mill's own config: `cd jerk-break-it && bash run.sh full`, part 2.

**Possible fix.** Tested: `patches/2-jog-and-mode-change.patch`. "Still jogging" and "in position" follow the axis itself, and the switch waits for the ramp. Every switch in 100 random sessions was then smooth, and LinuxCNC's 10 jog, motion and planner tests pass.

Until then: wait half a second after a jog. Step 5 of "First start on the machine" says the switch happens at once; it should say to wait for the axis to stop.
