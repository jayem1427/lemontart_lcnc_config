"""Test driver that runs inside LinuxCNC as the DISPLAY program (see stubs/bin/probe_basic)."""
import os, sys, time, subprocess, threading, traceback, mmap, struct
COLS = 36
# columns of a recording
MOT = slice(33,36)   # joint.N.motor-pos-cmd, what goes into the filter
T,J,OUT,CP,VEL,REQ,TOL,COND,DEPTH,ID,PLAN,DTG,SPD,SPDFB,BITS,LINE,MT,SCALE,STATE,CYC,FLAG,TLO,PAUSED,NC = 0,slice(1,5),slice(5,9),slice(9,13),13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32
BI = ["joint.0.amp-enable-out","motion.in-position","joint.0.homing","joint.1.homing","joint.2.homing","cmdsmooth.0.active",
      "motion.digital-out-03","spindle.0.on","motion.probe-input","iocontrol.0.tool-change","halui.program.is-idle",
      "motion.coord-mode","motion.feed-inhibit","cia402.0.enable","spindle.0.at-speed","iocontrol.0.coolant-flood"]
PIN = {"simrec.out-%d" % i: "cia402.%d.pos-cmd" % i for i in range(4)}
PIN.update({"simrec.motor-%d" % i: "joint.%d.motor-pos-cmd" % i for i in range(3)})
PIN.update({"simrec.spindle-cmd": "spindle.0.speed-out", "simrec.spindle-fb": "spindle.0.speed-in", "simrec.line": "motion.program-line"})
PIN.update({"simrec.b-%02d" % i: p for i, p in enumerate(BI)})

def sh(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True); return (r.stdout + r.stderr).strip()

def netpin(pin, to, tag):
    """join `to` to whatever signal the pin is on, or make one"""
    o = sh("halcmd -s show pin " + pin).split()
    if not o: return False
    l = [x for x in sh("halcmd -s show pin " + pin).splitlines() if x.split() and x.split()[-1] == pin or pin in x.split()]
    w = l[0].split(); i = w.index(pin); sig = w[i+2] if len(w) > i+2 else None
    r = sh("halcmd net %s %s" % (sig, to)) if sig else sh("halcmd net simrec-%s %s %s" % (tag, pin, to))
    if r: print("netpin", pin, sig, r)
    return True

class Sim:
    def __init__(s, out):
        import linuxcnc, hal
        s.l = linuxcnc; s.hal = hal; s.out = out
        s.c = linuxcnc.command(); s.s = linuxcnc.stat(); s.e = linuxcnc.error_channel(); s.errs = []
    def log(s, *a):
        print(*a, file=s.out, flush=True)
    def poll(s):
        s.s.poll()
        while 1:
            e = s.e.poll()
            if not e: break
            s.errs.append(e); s.log("   [message]", e[1].strip() if isinstance(e[1], str) else e)
        return s.s
    def tol(s): return s.hal.get_value('simrec.tolerance')
    def n(s): return s.hal.get_value("simrec.n")
    def get(s, p): return s.hal.get_value(p)
    def setp(s, p, v): r = sh("halcmd setp %s %s" % (p, v)); r and s.log("setp", p, r)
    def sets(s, p, v): r = sh("halcmd sets %s %s" % (p, v)); r and s.log("sets", p, r)
    def wait(s, f, t=30, dt=.005):
        t0 = time.time()
        while time.time() - t0 < t:
            s.poll()
            if f(s.s): return True
            time.sleep(dt)
        return False
    def state(s, st): s.c.state(st); s.c.wait_complete(5); s.poll()
    def on(s):
        s.state(s.l.STATE_ESTOP_RESET); time.sleep(.2); s.state(s.l.STATE_ON); time.sleep(.3)
        assert s.poll().task_state == s.l.STATE_ON, "machine did not turn on: %s" % s.s.task_state
    def mode(s, m, t=5):
        s.c.mode(m); s.c.wait_complete(t); return s.poll().task_mode == m
    def home(s, t=60):
        s.mode(s.l.MODE_MANUAL); s.c.teleop_enable(0); s.c.wait_complete(2); s.c.home(-1)
        r = s.wait(lambda x: all(x.homed[:4]) and not any(x.joint[j]["homing"] for j in range(4)), t)
        time.sleep(.3); return r
    def idle(s, t=600):
        """wait for interpreter idle and motion done, as a GUI sees it"""
        return s.wait(lambda x: x.interp_state == s.l.INTERP_IDLE and x.exec_state in (s.l.EXEC_DONE, s.l.EXEC_ERROR) and x.queue == 0 and x.inpos, t)
    def mdi(s, *lines, t=120):
        ok = s.poll().task_mode == s.l.MODE_MDI or s.mode(s.l.MODE_MDI)
        for g in lines:
            s.c.mdi(g); r = s.c.wait_complete(t)
            if r == s.l.RCS_ERROR: s.log("   mdi error:", g)
            elif r != s.l.RCS_DONE: s.log("   mdi not done in time:", g, r)
        s.poll(); return ok
    def program(s, text, name="t.ngc", line=0, wait=True, t=600):
        p = os.path.join(os.environ["SIM_RUN"], name)
        if text is not None: open(p, "w").write(text)
        s.mode(s.l.MODE_AUTO); s.c.program_open(p); s.c.wait_complete(5)
        s.c.auto(s.l.AUTO_RUN, line); time.sleep(.05)
        if wait:
            s.wait(lambda x: x.interp_state != s.l.INTERP_IDLE, 2)
            if not s.idle(t): s.log("   program did not end in", t, "s")
        return p

def display_main(argv):
    run = os.environ["SIM_RUN"]; out = open(run + "/out.txt", "w")
    ini = argv[argv.index("-ini") + 1]
    try:
        import hal
        q = hal.component("qtpyvcp")
        for n, t in (("timerseconds.in", hal.HAL_U32), ("timerminutes.in", hal.HAL_U32), ("timerhours.in", hal.HAL_U32),
                     ("spindle-encoder-rpm.in", hal.HAL_FLOAT), ("spindle-load-indicator.in-f", hal.HAL_FLOAT)):
            q.newpin(n, t, hal.HAL_IN)
        q.ready()
        m = hal.component("qtpyvcp_manualtoolchange")
        m.newpin("change", hal.HAL_BIT, hal.HAL_IN); m.newpin("changed", hal.HAL_BIT, hal.HAL_OUT); m.newpin("number", hal.HAL_S32, hal.HAL_IN)
        m.ready()
        global TC_DELAY; TC_DELAY = float(os.environ.get("TC_DELAY", "0.3"))
        def tc():
            while 1:
                time.sleep(.02)
                if m["change"] and not m["changed"]: time.sleep(TC_DELAY); m["changed"] = True
                elif not m["change"]: m["changed"] = False
        threading.Thread(target=tc, daemon=True).start()
        for i, (to, p) in enumerate(PIN.items()): netpin(p, to, "%d" % i)
        open(run + "/thread.txt", "w").write(sh("halcmd show thread servo-thread"))
        r = sh("halcmd -i %s -f probe_basic/probe_basic_postgui.hal" % ini)
        if r: out.write("postgui: " + r + "\n")
        sim = Sim(out); sim.ini = ini; sim.run = run; sim.args = os.environ.get("SIM_ARGS", "").split()
        ns = {"sim": sim, "__name__": "__main__", "__file__": os.environ["SIM_SCRIPT"]}
        exec(compile(open(os.environ["SIM_SCRIPT"]).read(), os.environ["SIM_SCRIPT"], "exec"), ns)
        sim.poll()
    except BaseException:
        out.write(traceback.format_exc())
    out.write("END\n"); out.close()

# ---------- reading a recording (outside the sim) ----------
def load(run):
    import numpy as np
    f = "@W@/full/runs/%s/rec.bin" % run
    a = np.memmap(f, dtype="f8", mode="r"); n = int(a[0]); return np.array(a[8:8 + n * COLS]).reshape(n, COLS)
def bit(r, name): return (r[:, BITS].astype(int) >> BI.index(name)) & 1
