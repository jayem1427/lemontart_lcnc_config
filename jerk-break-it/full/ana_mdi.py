import sys; sys.path.insert(0, '@W@/full'); from simlib import *; import numpy as np
run = sys.argv[1]; r = load(run); worst = 0
for w in (x.split() for x in open(f'@W@/full/runs/{run}/out.txt') if x.startswith('JOG')):
    V, D, n0, n1, n2 = map(int, w[1:6]); v = np.diff(r[n0:n2 + 400, MOT.start]) / .001; a = np.abs(np.diff(v)); i = int(a.argmax()); worst = max(worst, a[i])
    print(f'  {run}: jog {V} mm/s, MDI {D} ms after key up: largest step of the X motor command {a[i]:.1f} mm/s in 1 ms, speeds {np.round(v[max(0,i-3):i+5]).astype(int).tolist()}')
