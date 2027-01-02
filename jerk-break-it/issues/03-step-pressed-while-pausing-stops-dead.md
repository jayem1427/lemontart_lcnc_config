# Step pressed while the machine still slows down from Pause stops it dead

Commit: jerk build `945d3c12b` + `patches/tpnext-scurve-jog.patch` + `patches/tpnext-short-lines.patch` (source as in jayem1427/linuxcnc `7afa5fa5c`), config `4876020`. Simulation only, nothing was run on the mill. Today's build does the same, harder.

**Setup.** A contour of short lines. Press Pause, then Step before the machine has stopped (a double click on Step does it too).

**Expected.** It keeps slowing down at the limit.

**Actual.** It stops at the end of the line it is on, however near that is. At F10200 in 0.3 mm lines: up to 12 times the acceleration limit, 48 times with `CHAIN=30` (147 mm/s to 0 in one millisecond), 34 times on today's build.

**Where.** `src/emc/tpnext/tpn_run.c:510`: a stop is put at the end of the current move whatever the distance left. `:617` is the same for reverse.

**Test.**

```bash
git clone -b lemontart-tpnext https://github.com/jayem1427/linuxcnc lcnc && cd lcnc && git checkout 7afa5fa5c
cd src && ./autogen.sh && ./configure --with-realtime=uspace --disable-build-documentation && make -j4 && cd ..
mkdir t && cp tests/jog-speed-change/{sim.hal,test.ini,tool.tbl} t/ && cd t
sed -i -e 's/^MAX_LINEAR_ACCELERATION = 800$/&\nTPMOD = tpnextmod\nPLANNER_TYPE = 1\nMAX_LINEAR_JERK = 100000/' -e 's/^MAX_ACCELERATION = .*$/&\nMAX_JERK = 100000/' test.ini
# save the script below as test-ui.py, chmod +x
. ../scripts/rip-environment; linuxcnc -r test.ini
```

Wanted: `largest acceleration 800 mm/s2`. Seen: 1599 to 2858, it depends on the millisecond.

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
# Pause in a contour of 0.3 mm lines, Step pressed 30 ms later while it still slows down: it must go on ramping down at 800 mm/s2
import math
with open("run.ngc", "w") as f:
    f.write("G21 G90 G64 P0.01 Q0\nG1 X0 Y0 F4800\n")
    f.writelines("G1 X%.4f Y%.4f\n" % (60 * math.sin(i * .005), 60 - 60 * math.cos(i * .005)) for i in range(1, 900)); f.write("M2\n")
c.mode(linuxcnc.MODE_AUTO); c.wait_complete(5); c.program_open("run.ngc"); c.auto(linuxcnc.AUTO_RUN, 0); time.sleep(1.5)
c.auto(linuxcnc.AUTO_PAUSE); time.sleep(0.03); c.auto(linuxcnc.AUTO_STEP); time.sleep(1.5)
w = worst(); print("largest acceleration %.0f mm/s2, the limit is 800" % w); sys.exit(w > 850)
```

It runs on LinuxCNC's own simulated machine (3 axes, 800 mm/s²), not on the mill's config.

**Possible fix.** Tested: `patches/1-stop-and-step.patch`. If the machine cannot stop by the end of the line, it runs on over it and pauses after that.
