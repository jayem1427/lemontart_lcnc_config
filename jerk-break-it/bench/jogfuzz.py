"""Random jogs through the real motion modules. jogfuzz.py BUILD TYPE MODE N SEED [nolimitchange]
MODE teleop|free|unhomed. Commands: continuous, incremental, re-sent every 30 ms, stop, other way without stop, handwheel
(pendant filter as in the mill's HAL: counts x1000 through ilowpass gain 0.01, scale 0.001), jog-stop, jog-inhibit, feed hold.
Checks, from the motor commands only: speed/accel/jerk limits, soft limits, jogs end, flags clear, target of increments."""
from common import *
import time
def one(a):
    build, type, mode, seed = a; rng = np.random.default_rng(seed); tele = mode == 'teleop'
    m = Mill(build, type=type, mode='coord' if mode != 'unhomed' else 'free', home=mode != 'unhomed', jerk=float(os.environ.get('JERK', 1e5)), acc_xy=float(os.environ.get('ACC', 0)) or None)
    near = rng.random() < .6
    if mode != 'unhomed':
        p = [rng.choice([-254, 370]) * (1 - rng.random() ** 3 * .3 * near) if near else rng.uniform(-250, 300), rng.uniform(-200, 250), rng.uniform(-150, 350), 0]
        p[0] = float(np.clip(p[0], -253.9, 369.9)); m.line(p, None); m.run()
        m.simple('TELEOP' if tele else 'FREE'); m.cycle(20)
    m.clear(); log = []; held = {}; raw = [0., 0., 0., 0.]; flt = [0.] * 4; wh = False; every = 0
    ax2 = rng.random() < .3; n = int(rng.integers(3, 25)); ne0 = len(m.errors())
    if rng.random() < .4:
        wh = True; vm = int(rng.random() < .5); sc = float(rng.choice([.001, .01, .1, .5, 1.])) * .001
        for ax in range(3): wheel(m, ax, sc, vm, tele)
    def tick(k):
        nonlocal every
        for _ in range(k):
            every += 1
            if every % 30 == 0:
                for ax, v in held.items():
                    if v[1]: jog(m, ax, v[0], tele)
            if wh:
                for ax in range(3):
                    flt[ax] += (raw[ax] * 1000 - flt[ax]) * .01; counts(m, ax, round(flt[ax]), tele)
            m.cycle(1)
    t0 = lambda: len(m.L.b_err(0)) if 0 else 0
    for _ in range(n):
        ax = int(rng.integers(0, 3 if ax2 else 1)); u = rng.random(); V = float(np.exp(rng.uniform(np.log(.5), np.log(500)))) if rng.random() < .7 else 500.; V = min(V, m.v[ax]); s = float(rng.choice([-1, 1])); at = m.L.b_reclen()
        if wh and u < .6: raw[ax] += int(s * rng.integers(1, 30)); log.append((at, 'wheel', ax, raw[ax]))
        elif u < .35: jog(m, ax, s * V, tele); held[ax] = (s * V, rng.random() < .5); log.append((at, 'cont', ax, round(s * V, 1), held[ax][1]))
        elif u < .55: held.pop(ax, 0); d = float(rng.choice([.001, .01, .1, 1, 10])); inc(m, ax, d, s * V, tele); log.append((at, 'inc', ax, s * d, round(V, 1)))
        elif u < .8: held.pop(ax, 0); stop(m, ax, tele); log.append((at, 'stop', ax))
        elif u < .84: held.clear(); m.pin('motion.jog-stop', 1); tick(1); m.pin('motion.jog-stop', 0); log.append((at, 'jog-stop'))
        elif u < .88: m.pin('motion.jog-inhibit', 1); tick(int(rng.integers(1, 100))); m.pin('motion.jog-inhibit', 0); log.append((at, 'inhibit'))
        elif u < .92: h = int(rng.random() < .5); m.hold(h); log.append((at, 'hold', h))
        tick(int(np.exp(rng.uniform(0, np.log(600)))))
    m.hold(0); held.clear(); fin = len(m.rec())
    for ax in range(3): stop(m, ax, tele)
    for k in range(3000):
        tick(1)
        if k > 30 and not pin(m, 'motion.jog-is-active') and k > (1500 if wh else 30) and np.abs(np.diff(m.rec()[-6:, 4:7], axis=0)).max() == 0: break
    r = m.rec(); f = []
    if k >= 2999: f.append('still moving or jog-is-active %d three seconds after stop' % pin(m, 'motion.jog-is-active'))
    for b in limits(r, m, slice(4, 8), jerk=type == 1, slack=1.002): f.append('%s %s %.1f over %.1f, %d cycles, at %d' % (b[1], b[0], b[2] * (DT if b[0] == 'accel' else 1), b[3] * (DT if b[0] == 'accel' else 1), b[5], b[4]))
    if mode != 'unhomed':
        for ax in range(3):
            o = max(r[:, 4 + ax].max() - LIM['hi'][ax], LIM['lo'][ax] - r[:, 4 + ax].min())
            if o > 1e-9: f.append('%s past soft limit by %.6f' % ('XYZ'[ax], o))
    er = [e for e in m.errors()[ne0:] if 'jog-stop' not in e and 'jog-inhibit' not in e and 'further past' not in e]
    if er: f.append('error ' + er[0][:90])
    st = (float(np.abs(np.diff(r[:, 4:7], axis=0)).max() / DT), float(min((LIM["hi"][a] - r[:, 4 + a].max()) for a in range(3))), float(min(r[:, 4 + a].min() - LIM["lo"][a] for a in range(3))))
    return seed, len(r), f, log, st
if __name__ == '__main__':
    b, t, mo, N, S = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5]); t0 = time.time()
    R = each(one, [(b, t, mo, S + i) for i in range(N)], 2); bad = [r for r in R if r[2]]
    print(f'{b} type {t} {mo}: {N} sessions, {sum(r[1] for r in R)} cycles, {len(bad)} with findings, {time.time()-t0:.0f} s; top speed {max(r[4][0] for r in R):.0f}, sessions over 300 mm/s {sum(r[4][0]>300 for r in R)}, sessions that came to rest on a soft limit {sum(min(r[4][1:])<1e-3 for r in R)}')
    for r in sorted(bad, key=lambda r: -len(r[2]))[:int(sys.argv[6]) if len(sys.argv) > 6 else 8]: print(' seed', r[0], '|', '; '.join(r[2]), '|', r[3][-4:])
