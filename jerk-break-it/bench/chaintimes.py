"""Times of four short-line paths with CHAIN=30, and the longest way a feed hold takes on a circle: what the short-lines patch is for."""
import numpy as np
from bench import *
def go(pts, f, hold=None):
    m = Mill('jerk', type=1, chain=30.); m.g64(.01); m.line(list(pts[0]) + [0], 300); m.run(); m.clear()
    fs = f if np.ndim(f) else [f] * (len(pts) - 1)
    for p, q in zip(pts[1:], fs): m.line(list(p) + [0], q)
    if hold is not None:
        m.cycle(hold); a = m.rec()[-1, 4:7].copy(); n = len(m.rec()); m.hold(1); m.cycle(400); r = m.rec(); return float(np.linalg.norm(np.diff(r[n - 1:, 4:7], axis=0), axis=1).sum())
    m.run(); return len(m.rec())
def poly(r, l, turns=3): n = int(2 * np.pi * r / l * turns); t = np.arange(n + 1) * l / r; return [[r * np.cos(x) - r, r * np.sin(x), 0.] for x in t]
c = poly(5.8, .3); out = [go(c, 76.), go([[i * .3, .02 * np.sin(i), 0.] for i in range(200)], 60.)]
out.append(go([[0., 0, 0], [0, 0, -30.], [0, 0, -31.], [0, 0, -32.]], [100., 10., 5.]))
out.append(go([[i * .5, (i % 2) * .05, 0.] for i in range(150)], 50.))
print('ms:', out, 'hold mm: %.2f' % max(go(c, 76., h) for h in range(200, 900, 100)))
