"""One LemonTart in memory: the real motion modules of a LinuxCNC build, stepped cycle by cycle."""
import ctypes, os, sys, numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
REC = 30
TRAV, FEED, ARC, TOOLCH, PROBE = 1, 2, 3, 4, 5
COLS = dict(x=0, y=1, z=2, a=3, j0=4, j1=5, j2=6, j3=7, id=8, depth=9, vel=10, flag=11, dtg=12, mtype=13, tripped=14,
            probing=15, px=16, py=17, pz=18, state=19, scale=20, acc=21, jerk=22, paused=23, srevs=24, srps=25, cmdst=26, inpos=28, dout=29)
DT = 0.001
LIM = dict(lo=[-254., -254., -203.2, -9999.], hi=[370., 308., 400., 9999.], v=[500., 500., 166.666667, 360.],
           a=[1471., 1471., 1471., 1200.])

class Mill:
    def __init__(self, build, jerk=100000., type=1, chain=0., acc_xy=None, trajjerk=None, mode='coord', home=True, rtlib=None, hump=0.):
        """build: 'jerk' (the new planner) or 'old' (today's). One Mill per process: the modules keep static state."""
        L = self.L = ctypes.CDLL(os.environ.get('BENCH_' + build.upper(), f'{HERE}/libbench_{build}.so'), mode=ctypes.RTLD_GLOBAL)
        L.b_pin.restype = ctypes.c_void_p; L.b_err.restype = ctypes.c_char_p; L.b_getreal.restype = ctypes.c_double
        L.b_getint.restype = ctypes.c_longlong; L.b_reclen.restype = ctypes.c_long; L.b_sprps.restype = ctypes.c_double
        for f in ('b_scale', 'b_limits', 'b_axjerk', 'b_traj', 'b_jerk', 'b_opts', 'b_term', 'b_line', 'b_arc', 'b_sync', 'b_tap', 'b_spindle', 'b_jog', 'b_setreal'):
            pass
        rt = rtlib or os.environ.get('RTLIB_' + build.upper(), os.path.expanduser(f'~/jerk-break-it-work/{build}/rtlib'))
        if L.b_init(rt.encode(), 4): raise RuntimeError('init')
        d = ctypes.c_double
        self.d = d
        L.b_njoints(4)
        self.v = list(LIM['v']); self.a = list(LIM['a'])
        if acc_xy: self.a[0] = self.a[1] = float(acc_xy)
        self.j = [float(jerk)] * 4 if np.isscalar(jerk) else list(jerk)
        L.b_traj(d(500.), d(max(self.a[:3])), d(float(trajjerk if trajjerk is not None else max(self.j))), type)
        for i in range(4):
            L.b_limits(i, d(LIM['lo'][i]), d(LIM['hi'][i]), d(self.v[i]), d(self.a[i]), d(self.j[i]), int(i == 3))
            L.b_axtype(i, int(i == 3))
        L.b_arcblend(); L.b_opts(d(2.5), d(chain), d(20.), d(hump))
        L.b_setbit(b'spindle.0.at-speed', 1)
        self.id = 0; self.p = np.zeros(4); self.type = type
        self.cycle(5); self.simple('ENABLE'); self.cycle(5)
        L.b_scale(0, d(1.), 0); L.b_scale(1, d(1.), 0); L.b_scale(2, d(1.), 1); L.b_scale(3, d(1.), 1)
        if home:
            L.b_home(-1); self.cycle(50)
        if mode == 'coord': self.simple('COORD'); self.cycle(20)
        if mode == 'free': self.simple('FREE'); self.cycle(20)
        self.clear()
    def simple(self, n): return self.L.b_simple(self.L.b_code(n.encode()))
    def cycle(self, n=1): self.L.b_cycle(int(n))
    def clear(self): self.L.b_recclear()
    def rec(self):
        n = self.L.b_reclen(); o = np.empty((n, REC)); self.L.b_recget(o.ctypes.data_as(ctypes.c_void_p)); return o
    def errors(self): return [self.L.b_err(i).decode(errors='replace').strip() for i in range(self.L.b_nerr())]
    def g64(self, p): self.L.b_term(2, self.d(p))      # G64 P
    def g61(self): self.L.b_term(1, self.d(0.))        # G61 as canon sends it
    def g611(self): self.L.b_term(0, self.d(0.))       # G61.1
    def scale(self, s): return self.L.b_scale(0, self.d(s), 0)
    def rapid(self, s): return self.L.b_scale(1, self.d(s), 0)
    def hold(self, on): self.L.b_setbit(b'motion.feed-hold', int(on))
    def pin(self, n, v): self.L.b_setbit(n.encode(), int(v))
    def caps(self, delta):
        """speed, acceleration and jerk canon sends for a straight move: the slowest axis decides. Length as canon measures it."""
        delta = np.abs(np.asarray(delta, float)); lin = np.linalg.norm(delta[:3]); L = lin if lin > 1e-9 else delta[3]
        if L <= 0: return 1e-9, 500., 1471., self.j[0]
        r = delta / L; m = r > 1e-12
        return L, min(np.array(self.v)[m] / r[m]), min(np.array(self.a)[m] / r[m]), min(np.array(self.j)[m] / r[m])
    def line(self, e, f=None, rapid=False, probe=-1):
        """e: end point X Y Z A. f: feed in mm/s (deg/s for A alone). Returns the move id."""
        e = np.asarray(list(e) + [self.p[3]] * (4 - len(e)), float)
        L, v, a, j = self.caps(e - self.p); self.id += 1
        vel = v if rapid or f is None else min(f, v)
        arr = (ctypes.c_double * 4)(*e); d = self.d
        r = self.L.b_line(self.id, arr, TRAV if (rapid or f is None) else (PROBE if probe >= 0 else FEED), d(vel), d(v), d(a), d(j), d(1.), probe)
        if r == 0: self.p = e
        self.last = r
        return self.id
    def arc(self, e, c, n=(0, 0, 1), turn=0, f=10.):
        e = np.asarray(list(e) + [self.p[3]] * (4 - len(e)), float); self.id += 1; d = self.d
        vmax = min(self.v[0], self.v[1]); r = self.L.b_arc(self.id, (ctypes.c_double * 4)(*e), (ctypes.c_double * 3)(*c), (ctypes.c_double * 3)(*n), turn, d(min(f, vmax)), d(vmax), d(1471.), d(self.j[0]))
        if r == 0: self.p = e
        self.last = r
        return self.id
    def done(self): return self.L.b_inpos() and self.L.b_depth() == 0
    def run(self, maxc=600000, settle=10):
        """until the queue is empty and the joints are at rest. Returns True if it finished."""
        n = 0
        while n < maxc:
            self.cycle(10); n += 10
            if self.done(): self.cycle(settle); return True
        return False
    def pos(self):
        o = (ctypes.c_double * 4)(); self.L.b_pos(o); return np.array(o[:])

def derivs(p):
    """speed, acceleration, jerk per axis from positions one cycle apart. With a jerk that never passes J, |third difference| <= J dt^3."""
    return np.diff(p, axis=0) / DT, np.diff(p, 2, axis=0) / DT**2, np.diff(p, 3, axis=0) / DT**3
