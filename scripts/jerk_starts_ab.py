#!/usr/bin/env python3
"""Jerk limiting on against off, from recordings that already exist on the mill PC. Reads only, moves nothing.

  python3 scripts/jerk_starts_ab.py OFF_jumps.npz ON_jumps.npz      (jump_capture.py recordings of jump_test.ngc)
  python3 scripts/jerk_starts_ab.py --selftest

Each recording holds 9 starts and 9 stops from and to standstill, one row per servo cycle. For every start and stop:
highest following error, ringing (rms of the following error above 20 Hz, 30 to 230 ms after the command has settled),
highest torque step in 5 ms, and the strongest ringing frequency. Same move, same acceleration: what differs is the jerk.
The encoders sit on the motors: this shows what the drives feel, not how the frame shakes."""
import sys, numpy as np
C = 13107.2
def table(z):
    c = np.stack([z['x_cmd'], z['y_cmd']], 1).astype(float); e = np.stack([z['x_ferr'], z['y_ferr']], 1) / C * 1000; u = np.stack([z['x_torque'], z['y_torque']], 1) * .1
    sp = np.r_[0, np.linalg.norm(np.diff(c, axis=0), axis=1)] * 1000; m = sp > .2; ed = np.nonzero(np.diff(np.r_[0, m, 0]))[0].reshape(-1, 2); runs = []
    for a, b in ed:
        if runs and a - runs[-1][1] < 500: runs[-1][1] = b
        else: runs.append([a, b])
    runs = [r for r in runs if r[1] - r[0] > 5000]; out = {'start': [], 'stop': []}
    jk = np.abs(np.diff(c, 3, axis=0)).max(1) * 1e9
    for a, b in runs:
        for kind, i, w in (('start', a, (0, 300)), ('stop', b, (-150, 250))):
            s = slice(max(0, i + w[0]), min(len(c), i + w[1])); q = e[s]
            settle = i + 30 if kind == 'stop' else i + 90
            r = e[settle:settle + 200]; t = np.arange(len(r))
            if len(r) < 200: continue
            r = r - np.stack([np.polyval(np.polyfit(t, r[:, k], 3), t) for k in (0, 1)], 1); R = np.fft.rfft(r * np.hanning(200)[:, None], axis=0); f = np.fft.rfftfreq(200, .001); R[f < 20] = 0
            k = np.abs(R).max(0).argmax(); ring = np.sqrt((np.abs(R[:, k]) ** 2).sum() * 2) / 200 / np.sqrt(.375)
            out[kind].append([np.abs(q).max(), ring, np.abs(u[s][5:] - u[s][:-5]).max(), f[np.abs(R[:, k]).argmax()], jk[max(0, s.start - 2):s.stop].max()])
    return {k: np.array(v) for k, v in out.items()}
def show(A, B):
    print('%-6s %-5s %4s %22s %22s %22s %16s %12s' % ('', '', 'n', 'following error um', 'ringing um rms', 'torque step %', 'ringing at Hz', 'jerk mm/s3'))
    for k in ('start', 'stop'):
        for lab, T in (('off', A), ('on', B)):
            q = T[k]; f = lambda i: '%6.2f (%.2f to %.2f)' % (np.median(q[:, i]), q[:, i].min(), q[:, i].max())
            print('%-6s %-5s %4d %22s %22s %22s %16.0f %12.0f' % (k, lab, len(q), f(0), f(1), f(2), np.median(q[:, 3]), q[:, 4].max()))
        a, b = A[k], B[k]
        for i, n in ((0, 'following error'), (1, 'ringing'), (2, 'torque step')):
            p = (np.sum(b[:, i][:, None] < a[:, i][None]) + .5 * np.sum(b[:, i][:, None] == a[:, i][None])) / (len(a) * len(b))
            print('   %s: on is lower in %.0f %% of all pairs -> %s' % (n, p * 100, 'clearly lower' if p > .85 else 'clearly higher' if p < .15 else 'no clear difference'))
def selftest():
    def made(J, seed):
        rng = np.random.default_rng(seed); v = []
        for _ in range(9):
            T = 1471 / J * 1000; n = max(1, int(round(T))); a = np.r_[np.linspace(0, 1, n), np.ones(20), np.linspace(1, 0, n)]; up = np.cumsum(a); up = up / up[-1] * 60
            v += [np.zeros(1000), up, np.full(6000, 60.), up[::-1]]
        v = np.concatenate(v + [np.zeros(1000)]); x = np.cumsum(v) / 1000; acc = np.gradient(v) * 1000; w = 2 * np.pi * 45; y = np.zeros(len(v)); d = 0.
        for i in range(1, len(v)):
            for _ in range(10): d += 1e-4 * (acc[i] - w * w * y[i - 1] - 2 * .04 * w * d); y[i] = y[i - 1] = y[i - 1] + 1e-4 * d
        o = np.zeros(len(v)); return dict(x_cmd=x, y_cmd=o, x_ferr=np.round((y * 50 + rng.normal(0, .0002, len(v))) * C), y_ferr=o, x_torque=acc / 20, y_torque=o)
    A, B = table(made(1e6, 1)), table(made(6.6e4, 2)); show(A, B); ok = len(A['stop']) == 9 and len(B['start']) == 9 and np.median(B['stop'][:, 1]) < .6 * np.median(A['stop'][:, 1]) and abs(np.median(A['stop'][:, 3]) - 45) <= 5
    S = table(made(1e6, 3)); same = np.median(S['stop'][:, 1]) / np.median(A['stop'][:, 1]); ok &= .9 < same < 1.1
    print('selftest', 'OK' if ok else 'FAILED'); return 0 if ok else 1
if __name__ == '__main__':
    if '--selftest' in sys.argv: sys.exit(selftest())
    if len(sys.argv) != 3: sys.exit(__doc__)
    show(table(np.load(sys.argv[1])), table(np.load(sys.argv[2])))
