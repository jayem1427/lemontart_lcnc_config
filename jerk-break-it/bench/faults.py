"""faults.py [number ...]: shows every fault of FINDINGS.md that the motion modules alone can show, on up to three builds:
  jerk   the jerk build as it is, planner type 1      today  the build in use, planner type 0
  fixed  the jerk build with the patches in patches/, planner type 1
Exit code 0 when all came out as FINDINGS.md says (fault there on the builds it names, gone on "fixed")."""
from common import *
TYPE = dict(jerk=1, today=0, fixed=1); LIB = dict(jerk='jerk', today='old', fixed='fixed')
def mill(b, **k): return Mill(LIB[b], type=TYPE[b], **k)
def acc(r, a=0): return float(np.abs(derivs(r[a:, 4:7])[1]).max())
F = []
def fault(n, title, unit, limit, builds):
    """limit: above it the fault is there. builds: where it is expected"""
    def d(f): F.append((n, title, unit, limit, builds, f)); return f
    return d
@fault('1', 'planner left without a corner tolerance (what a fault of the spindle drive at start leaves): corner at F3000 cut inside by', 'mm', .02, ('jerk', 'today'))
def f1(b):
    m = mill(b); m.g64(0. if b != 'fixed' else .01); m.line([60, 0, 0], 50.); m.line([60, 60, 0], 50.); m.run(); r = m.rec()
    return float(np.linalg.norm(r[:, 4:6] - [60, 0], axis=1).min())
@fault('2', 'MDI or Auto 30 ms after the end of a 100 mm/s jog: largest speed step in 1 ms', 'mm/s', 5., ('jerk', 'today'))
def f2(b):
    m = start(LIB[b], TYPE[b], at=[-200, 0, 0]); jog(m, 0, 100.); m.cycle(300); stop(m, 0); m.cycle(30); m.simple('COORD'); m.cycle(500); return acc(m.rec()) * DT
@fault('3', 'Step pressed 50 ms after Pause in a contour of 0.3 mm lines at F10200: largest acceleration', 'mm/s2', 1600., ('jerk', 'today'))
def f3(b):
    m = mill(b, chain=30. if b != 'today' else 0.); m.g64(.01); th = 0.; p = np.zeros(3)
    for i in range(700):
        r = 12. if (i // 150) % 2 == 0 else 40.; th += .3 / r * (1 if (i // 300) % 2 == 0 else -1); p = p + .3 * np.array([np.cos(th), np.sin(th), 0]); m.line(np.round(p, 4), 170.)
    m.cycle(900); m.simple('PAUSE'); m.cycle(50); m.simple('STEP'); m.cycle(800); return acc(m.rec(), 890)
@fault('4', 'world jog command 1 ms after motion switched itself off: motion process ends', '(1 = crash)', .5, ('jerk', 'today'))
def f4(b):
    m = start(LIB[b], TYPE[b], at=[0, 0, 0]); jog(m, 0, 50.); m.cycle(200); m.pin('motion.enable', 0); m.cycle(3); jog(m, 0, 50.); m.cycle(20); return 0.
@fault('5', 'four 40-line paths nobody touches, G64 P0.001: largest acceleration', 'mm/s2', 3000., ('today',))
def f5(b):
    def one(s):
        rng = np.random.default_rng(s); th = rng.uniform(0, 6.28); p = np.zeros(3); pts = []; fd = float(rng.choice([5, 20, 50, 100, 170])); lo = float(rng.choice([.001, .01, .05]))
        for _ in range(40): th += rng.normal() * .5; L = float(np.exp(rng.uniform(np.log(lo), np.log(.6)))); p = p + L * np.array([np.cos(th), np.sin(th), 0]); pts.append(np.round(p, 4))
        m = mill(b); m.g64(.001)
        for q in pts: m.line(q, fd)
        m.run(60000); return acc(m.rec())
    return max(iso(one, s) for s in (2339, 1, 2, 3))
def short(b, seed, every):
    import fuzz
    o = fuzz.parser().parse_args(f'{LIB[b]} --chain {30 if b != "today" else 0} --type {TYPE[b]} --seed {seed} --kind short --tol 0.01 --feed 60 {every}'.split()); keep = []
    lim = fuzz.limits; fuzz.limits = lambda r, *a, **k: (keep.append(r), lim(r, *a, **k))[1]; fuzz.one((o, seed, 'short')); return acc(keep[0])
@fault('6', 'CHAIN=30, lines arriving 20 ms apart: a 0.002 mm line arrives while it brakes, largest acceleration', 'mm/s2', 1600., ('jerk',))
def f6(b): return short(b, 9052, '')
@fault('6b', 'CHAIN=30, lines arriving 3 ms apart at the start of a program: largest acceleration', 'mm/s2', 1600., ('jerk',))
def f6b(b): return short(b, 81616, '--every 3')
@fault('7', 'joint jog command sent in MDI: "jog is active" 5 s later, mode changes refused from then on', '(1 = stuck)', .5, ('jerk', 'today'))
def f7(b):
    m = mill(b); m.line([50, 0, 0]); m.run(); inc(m, 0, 1., 50., 0); m.cycle(5000); return float(pin(m, 'motion.jog-is-active'))
@fault('8', 'feed hold of 1 to 40 ms just before an exact stop: largest jerk over 100000, times (today has no jerk limit)', 'x', 1.1, ('jerk', 'today'))
def f8(b):
    def go(k, d):
        m = mill(b); m.g64(.01); m.line([30, 0, 0], 50.); m.line([30, 20, 0], 50.); m.cycle(k); m.hold(1); m.cycle(d); m.hold(0); m.run(); return float(np.abs(derivs(m.rec()[max(0, k - 2):, 4:7])[2]).max()) / 1e5
    def n():
        m = mill(b); m.g64(.01); m.line([30, 0, 0], 50.); m.line([30, 20, 0], 50.); m.run(); return len(m.rec())
    N = iso(n); return max(iso(go, k, d) for k in range(N - 75, N - 8, 3) for d in (1, 4, 12, 40))
@fault('9', 'planner type 1 to 0 in a jog, back to 1 at rest: the axis then moves by itself', 'mm', .001, ('jerk', ))
def f9(b):
    if b == 'today': return 0.
    m = start(LIB[b], 1, at=[10, 0, 0]); jog(m, 0, 300.); m.cycle(30); m.L.b_type(0); m.cycle(50); stop(m, 0); m.cycle(1000); i = len(m.rec()); m.L.b_type(1); m.cycle(1000); x = m.rec()[i - 1:, 4]; return float(np.abs(x - x[0]).max())
@fault('10', 'stall guard (motion.feed-inhibit) while M49 or M51 P0 is on: still moves on in the next 300 ms', 'mm', .1, ('jerk', 'today'))
def f10(b):
    m = mill(b); m.g64(.01); m.L.b_ssen(0); m.line([100, 0, 0], 50.); m.cycle(500); m.pin('motion.feed-inhibit', 1); m.cycle(300); n = len(m.rec()); m.cycle(300); return float(np.ptp(m.rec()[n:, 4]))
@fault('11', 'A axis (off on the mill now), A only move followed by a move with hardly any X Y Z: A acceleration over its limit, times', 'x', 1.1, ('jerk', 'fixed'))
def f11(b):
    import fuzz
    o = fuzz.parser().parse_args(f'{LIB[b]} --vary --type {TYPE[b]} --seed 1257 --kind amix'.split()); keep = []
    lim = fuzz.limits; fuzz.limits = lambda r, *a, **k: (keep.append(r), lim(r, *a, **k))[1]; fuzz.one((o, 1257, 'amix')); return float(np.abs(derivs(keep[0][:, 4:8])[1][:, 3]).max()) / 1200
@fault('12', 'X0, X300, X0 at F10200 in two G1 lines, G64 P0.001: turns round early by', 'mm', .1, ('today',))
def f12(b):
    m = mill(b); m.g64(.001); m.line([300, 0, 0], 170.); m.line([0, 0, 0], 170.); m.run(); return 300. - float(m.rec()[:, 4].max())
if __name__ == '__main__':
    want = sys.argv[1:]; bad = 0; print('%-4s%-118s%12s%12s%12s' % ('', 'largest value seen', 'jerk', 'today', 'fixed'))
    for n, title, unit, limit, builds, f in F:
        if want and n not in want: continue
        v = {b: iso(f, b) for b in TYPE}; v = {b: 1. if isinstance(x, str) and x.startswith('CRASH') else x for b, x in v.items()}
        if any(isinstance(x, str) for x in v.values()): print(n, v); bad += 1; continue
        ok = all((x > limit) == (b in builds) for b, x in v.items()); bad += not ok
        print('%-4s%-118s' % (n, title + ' (' + unit + ')') + ''.join('%11.4g%s' % (x, '*' if x > limit else ' ') for x in v.values()), '' if ok else '  <-- not what FINDINGS.md says', flush=True)
    print('* = fault there.', 'All as in FINDINGS.md' if not bad else '%d differ from FINDINGS.md' % bad); sys.exit(bad > 0)
