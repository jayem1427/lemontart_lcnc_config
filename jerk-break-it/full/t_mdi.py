# the whole LinuxCNC of the mill (task, motion, HAL) with stand-in drives: world jog, key released, MDI asked for D ms later
import time
s = sim; l = s.l; s.on(); s.log("homed", s.home()); s.mode(l.MODE_MANUAL); s.c.teleop_enable(1); s.c.wait_complete(2)
s.mdi("G53 G0 X0 Y0"); s.mode(l.MODE_MANUAL); time.sleep(.3)
for V, D in ((100, 0), (100, 20), (300, 0), (300, 100), (500, 50), (500, 200)):
    x0 = s.poll().joint_position[0]; sg = -1 if x0 > 0 else 1
    n0 = s.n(); s.c.jog(l.JOG_CONTINUOUS, 0, 0, sg * V); time.sleep(.1 + V / 1471.)
    n1 = s.n(); s.c.jog(l.JOG_STOP, 0, 0); time.sleep(D / 1000.); s.c.mode(l.MODE_MDI); s.c.wait_complete(1); n2 = s.n(); md = s.poll().task_mode
    s.c.mdi("G91 G1 Y1 F600"); r = s.c.wait_complete(3); s.poll()
    s.log("JOG", V, D, int(n0), int(n1), int(n2), "mode after request", md, "(3 = MDI)  mdi line:", r); time.sleep(.8)
    s.mode(l.MODE_MANUAL); time.sleep(.5)
# joint jog while in MDI
s.log("mode MDI", s.mode(l.MODE_MDI)); s.c.jog(l.JOG_INCREMENT, 1, 0, 20, 1.0); time.sleep(.3)
s.log("joint jog +1 in MDI: jog-is-active", s.get("motion.jog-is-active"), "| Manual possible:", s.mode(l.MODE_MANUAL), "task mode", s.poll().task_mode); time.sleep(2)
s.log("2 s later: jog-is-active", s.get("motion.jog-is-active"), "| Manual possible:", s.mode(l.MODE_MANUAL))
