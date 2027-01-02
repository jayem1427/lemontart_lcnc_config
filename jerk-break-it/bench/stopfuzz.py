"""stopfuzz.py BUILD TYPE N SEED0 [CHAIN -1=either]: random programs with random holds, overrides (also every cycle), pause/step/reverse, abort, E-stop, probe trips.
Checks in every cycle: speed, accel, jerk; rest after abort/E-stop/hold; reported = joint position; no stall; end position; path tolerance."""
from common import *
import fuzz as jbfuzz
def one(build, typ, seed, chain, evset=None):
    rng = np.random.default_rng(seed); chain = (0., 30.)[int(rng.integers(2))] if chain < 0 else chain
    m = Mill(build, type=typ, chain=chain); P = .01; m.g64(P); segs = []; cut = []; log = []; probs = []
    kinds = ['mixed', 'short', 'collinear', 'zigzag', 'arcs', 'helix', 'curve', 'noisecurve', 'amix', 'scales', 'cam']
    def still(n, why):
        n0 = m.L.b_reclen(); m.cycle(n); r = m.rec()[n0:, 4:8]; q = float(np.ptp(r, axis=0).max())
        if q > 1e-10: probs.append((why, q, n0))
    for prog in range(3):
        kind = kinds[int(rng.integers(len(kinds)))]; F = float(np.exp(rng.uniform(np.log(20), np.log(170)))); m.p = m.pos(); ss = None
        for ss in jbfuzz.make(rng, kind, m, lambda s: F, lambda s: (P, 'g64'), int(rng.integers(4, 40))): 
            if m.L.b_depth() > 1500: break
        m.cycle(1); n0 = m.L.b_reclen() - 1; ended = False; guard = 0; rate = float(rng.choice([.002, .01, .05]))
        segs.append((n0, ss))
        while not ended:
            guard += 1
            if m.done() or guard > 4000: break
            if rng.random() > rate: m.cycle(1); continue
            u = str(rng.choice(evset or ['hold', 'hold', 'inhibit', 'pause', 'scale', 'scale', 'everycycle', 'rapid', 'step', 'reverse', 'abort', 'estop', 'probe'], p=None)); k = m.L.b_reclen(); log.append((k, u))
            d = int(rng.choice([1, 2, 3, 5, 8, 15, 30, 60, 150, 900]))
            if u in ('abort', 'estop', 'probe') and rng.random() < .6: continue
            if u == 'hold': m.hold(1); m.cycle(d); d > 800 and still(50, 'moves in hold'); m.hold(0)
            elif u == 'inhibit': m.pin('motion.feed-inhibit', 1); m.cycle(d); d > 800 and still(50, 'moves in hold'); m.pin('motion.feed-inhibit', 0)
            elif u == 'pause': m.simple('PAUSE'); m.cycle(d); d > 800 and still(50, 'moves in pause'); m.simple('RESUME')
            elif u == 'scale': m.scale(float(rng.choice([0, .01, .1, .5, 1, 1.5, 2.5]))); m.cycle(d); rng.random() < .7 and m.scale(1.)
            elif u == 'rapid': m.rapid(float(rng.choice([0, .05, .5, 1]))); m.cycle(d); m.rapid(1.)
            elif u == 'everycycle':
                a, b = sorted(rng.uniform(0, 2.5, 2))
                for _ in range(min(d, 150)): m.scale(float(rng.uniform(a, b))); m.rapid(min(1., float(rng.uniform(a, b)))); m.cycle(1)
                m.scale(1.); m.rapid(1.)
            elif u == 'step':
                m.simple('PAUSE'); m.cycle(d)
                for _ in range(int(rng.integers(1, 4))): m.simple('STEP'); m.cycle(int(rng.choice([1, 5, 30, 400])))
                m.simple('RESUME')
            elif u == 'reverse':
                m.simple('PAUSE'); m.cycle(900); still(5, 'moves in pause'); m.simple('REVERSE'); m.simple('RESUME'); m.cycle(d); rng.random() < .5 and (m.hold(1), m.cycle(5), m.hold(0)); m.cycle(20); m.simple('PAUSE'); m.cycle(900); m.simple('FORWARD'); m.simple('RESUME')
            elif u in ('abort', 'probe'):
                if u == 'abort': m.simple('ABORT')
                else: m.pin('motion.probe-input', 1)
                h = rng.random() < .3
                if h: m.hold(1)
                m.cycle(900); m.hold(0); m.pin('motion.probe-input', 0); m.scale(1.); still(300, 'moves after ' + u); ended = True
                if not m.done(): probs.append(('not done after ' + u, 0, k))
            elif u == 'estop':
                m.pin('motion.enable', 0); m.cycle(d); cut.append((k, k + d + 8)); m.pin('motion.enable', 1); m.simple('ENABLE'); m.cycle(3); m.scale(1.); still(300, 'moves after E-stop'); ended = True
        m.scale(1.)
        if not ended:
            for _ in range(400):
                if m.run(1500): break
                if np.ptp(m.rec()[-1400:, 4:8], axis=0).max() < 1e-9: probs.append(('STALL', guard, m.L.b_reclen())); break
            if probs and probs[-1][0] == 'STALL': break
        m.cycle(10); r = m.rec(); cj = float(np.abs(r[-1, :4] - r[-1, 4:8]).max())
        if cj > 1e-9: probs.append(('reported != joints', cj, len(r)))
        if not ended and ss:
            e = float(np.abs(r[-1, 4:8] - ss[-1].p1).max()); e > 1e-6 and probs.append(('end off', e, len(r)))
    r = m.rec(); j = r[:, 4:8]; v, a, k = derivs(j); ok = np.ones(len(j), bool)
    for x, y in cut: ok[max(0, x - 4):y] = False
    res = dict(seed=seed, chain=chain, n=len(r), ev=len(log), probs=probs)
    for nm, d, L, off in (('v', v, m.v, 1), ('a', a, m.a, 2), ('j', k, m.j, 3)):
        q = np.abs(d) / np.array(L); q[~ok[off:]] = 0; i, ax = np.unravel_index(int(q.argmax()), q.shape); lim = {'v': 1.001, 'a': 1.005, 'j': 1.05}[nm]
        res[nm] = float(q[i, ax]); res[nm + 'i'] = int(i); res[nm + 'ax'] = 'XYZA'[ax]; hit = np.nonzero(q.max(1) > lim)[0]; res[nm + 'n'] = len(hit); res[nm + 'run'] = max((len(g) for g in np.split(hit, np.nonzero(np.diff(hit) > 1)[0] + 1)), default=0) if len(hit) else 0
        res[nm + 'v'] = float(np.linalg.norm(v[min(i, len(v) - 1), :3])); res[nm + 'vmax'] = float(max((np.linalg.norm(v[h, :3]) for h in hit if h < len(v)), default=0))
    dv = -1.
    for q, (n0, ss) in enumerate(segs):
        n1 = segs[q + 1][0] if q + 1 < len(segs) else len(r)
        if ss and len(ss) < 200 and n1 > n0:
            p = r[n0:n1:2, :3]; b = np.full(len(p), 1e9)
            for s in ss: b = np.minimum(b, s.dist(p))
            dv = max(dv, float(b.max() - P))
    res['dev'] = dv; res['log'] = log
    return res
if __name__ == '__main__':
    a = sys.argv; build, typ, n, s0 = a[1], int(a[2]), int(a[3]), int(a[4]); chain = float(a[5]) if len(a) > 5 else -1.; out = []; t = time.time()
    for s in range(s0, s0 + n): out.append(fork(one, build, typ, s, chain))
    f = [o for o in out if o['probs'] or o['v'] > 1.001 or o['a'] > 1.005 or (typ and o['j'] > 1.05) or o['dev'] > 2e-6]
    print(f"{build}{typ}: {n} runs from seed {s0}, {sum(o['n'] for o in out)} cycles, {sum(o['ev'] for o in out)} events, {time.time()-t:.0f}s. speed>{sum(o['v'] > 1.001 for o in out)} accel>{sum(o['a'] > 1.005 for o in out)} jerk>{sum(o['j'] > 1.05 for o in out)} path>{sum(o['dev'] > 2e-6 for o in out)}", collections.Counter(p[0] for o in out for p in o['probs']))
    f.sort(key=lambda o: -(100 * len(o['probs']) + 50 * max(0, o['a'] - 1.005) + 50 * max(0, o['v'] - 1.001) + o['j'] * (1 + o['jvmax'])))
    for o in f[:int(os.environ.get('SHOW', 14))]: print(f" seed {o['seed']} ch{o['chain']:g} probs {o['probs'][:3]} v {o['v']:.3f} a {o['a']:.3f}({o['an']}cyc {o['aax']} at {o['ai']} v{o['av']:.1f}) j {o['j']:.2f}({o['jn']}cyc run{o['jrun']} {o['jax']} at {o['ji']} v{o['jv']:.2f} vmax{o['jvmax']:.1f}) dev {o['dev']:.4f}", [x for x in o['log'] if x[0] <= o['ji'] + 5][-2:])
