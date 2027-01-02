"""Random mode changes, disable/enable, handwheel and jogs at random (often 1-3 cycle) distances. modefuzz.py BUILD TYPE N SEED GATE [FIX]
GATE 1: what task does: COORD refused while motion.jog-is-active; COORD command is followed by ABORT. Joint mode (FREE) is not refused by task.
Looks for: speed steps away from a mode change or disable, flags stuck, motion nobody asked for, non-finite, leftovers after enable."""
from common import *
from collections import Counter
def one(a):
    build, type, seed, gate = a; rng = np.random.default_rng(seed)
    m = Mill(build, type=type, mode='coord'); m.line([float(rng.uniform(-200, 200)), 0, 0]); m.run(); m.clear(); log = []; f = []
    wh = rng.random() < .5; cnt = [0, 0, 0]
    for ax in range(3): wheel(m, ax, .01, 0, 1); wheel(m, ax, .01, 0, 0)
    def turn(ax, n):
        cnt[ax] += n; counts(m, ax, cnt[ax], 1); counts(m, ax, cnt[ax], 0)
    req = 'COORD'
    for _ in range(int(rng.integers(10, 60))):
        at = m.L.b_reclen(); u = rng.random(); ax = int(rng.integers(0, 3)); s = float(rng.choice([-1, 1])); V = float(rng.choice([5, 50, 166, 500])) ; V = min(V, m.v[ax]); st = m.L.b_state()
        if u < .3:
            to = str(rng.choice(['COORD', 'FREE', 'TELEOP']))
            if not (gate and to == 'COORD' and pin(m, 'motion.jog-is-active')): m.simple(to); log.append((at, to)); req = to; (to == 'COORD' and gate) and m.simple('ABORT')
        elif u < .55:
            tele = int(st == 2) if rng.random() < .9 else int(rng.integers(0, 2))
            if st == 0 and tele: continue   # known crash, see jogoff.py
            (jog(m, ax, s * V, tele) if rng.random() < .6 else inc(m, ax, float(rng.choice([.01, 1, 10])), s * V, tele)); log.append((at, 'jog', ax, s * V, tele))
        elif u < .7: stop(m, ax, int(st == 2)); log.append((at, 'stop', ax))
        elif u < .8 and wh: turn(ax, int(s * rng.integers(1, 200))); log.append((at, 'wheel', ax))
        elif u < .86: m.simple('DISABLE'); m.cycle(int(rng.choice([1, 2, 50]))); m.simple('ENABLE'); log.append((at, 'off/on'))
        elif u < .9: m.simple('DISABLE'); log.append((at, 'off'))
        elif u < .97: m.simple('ENABLE'); log.append((at, 'on'))
        else: m.simple('ABORT'); log.append((at, 'ABORT'))
        m.cycle(int(rng.choice([1, 1, 2, 3, 20, 100, 500])))
    # all quiet: nothing is commanded any more
    m.simple('ABORT'); m.cycle(1)
    for ax in range(3): stop(m, ax, int(m.L.b_state() == 2))
    m.cycle(1500); act = pin(m, 'motion.jog-is-active'); r = m.rec()
    if act: f.append('jog-is-active stuck (' + ' '.join(k for k in ('kb-jog', 'wheel-jog') if any(pin(m, f'joint.{j}.{k}-active') for j in range(4))) + ' of a joint; ' + ' '.join(k for k in ('kb-jog', 'wheel-jog') if any(pin(m, f'axis.{j}.{k}-active') for j in 'xyza')) + f' of an axis), state {m.L.b_state()}')
    if np.abs(np.diff(r[-200:, 4:8], axis=0)).max() > 0: f.append('still moving')
    # every mode in turn must move nothing and clear the flags
    for to in ('ENABLE', 'FREE', 'TELEOP', 'COORD', 'FREE', 'TELEOP'):
        p0 = m.rec()[-1, 4:8]; m.simple(to); m.cycle(300); d = np.abs(m.rec()[-300:, 4:8] - p0).max()
        if d > 1e-9: f.append(f'{to} with nothing asked moves an axis by {d:.4f} mm'); break
    if pin(m, 'motion.jog-is-active'): f.append('jog-is-active stuck to the end')
    if m.L.b_state() != 2: f.append('TELEOP not reached')
    r = m.rec()
    if not np.isfinite(r[:, 4:8]).all(): f.append('not finite')
    v, a, j = derivs(r[:, 4:8]); big = np.abs(a).max(1) * DT; sl = r[:, 19]; chg = np.flatnonzero(np.diff(sl)); mask = np.ones(len(big), bool)
    hs = []
    for c in chg: k = slice(max(0, c - 4), c + 6); hs.append((f'{int(sl[c])}->{int(sl[c+1])}' if (sl[max(0, c - 12):c + 14] > 0).all() else 'on/off within 12 ms', float(big[k].max()))); mask[k] = False
    w = np.flatnonzero((big > 1.475) & mask)
    if len(w): i = int(w[0]); f.append(f'speed step {big[i]:.1f} mm/s at {i} away from a mode change (state {int(sl[i])}) ' + str([l for l in log if l[0] <= i + 3][-4:]))
    return seed, len(r), f, hs
if __name__ == '__main__':
    b, t, N, S, g = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
    R = each(one, [(b, t, S + i, g) for i in range(N)], 2); bad = [r for r in R if r[2]]; W = {}
    for r in R:
        for k, x in r[3]: c = W.setdefault(k, [0, 0, 0.]); c[0] += 1; c[1] += x > 2 * 1.471; c[2] = max(c[2], x)
    print(f'{b} type {t} gate {g}: {N} sessions, {sum(r[1] for r in R)} cycles, {len(bad)} with findings'); print('  speed step at mode changes (0 off 1 joint 2 world 3 coord): ' + ', '.join(f'{k}: {c[1]} of {c[0]} hard, worst {c[2]:.0f} mm/s' for k, c in sorted(W.items())))
    print('  ', Counter(x.split(' away')[0].split(' moves')[0][:60] if 'speed step' not in x else 'speed step away from a mode change' for r in bad for x in r[2]).most_common(8))
    for r in bad[:int(sys.argv[6]) if len(sys.argv) > 6 else 5]: print(' seed', r[0], '|', '; '.join(r[2])[:500])
