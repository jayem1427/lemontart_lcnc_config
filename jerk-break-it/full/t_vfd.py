# VFD fault active while LinuxCNC starts. The operator clears it, resets the E-stop and runs a part
import time,sys
sys.path.insert(0,"@W@/full"); import simlib as S, numpy as np
s=sim; time.sleep(1)
r=S.load(s.run.split('/')[-1]); t=(r[:,0]-r[0,0])/1e9
ch=np.flatnonzero(np.diff(r[:,S.TOL])!=0)+1; s.log("tolerance history (s, mm):",[(round(t[i],3),r[i,S.TOL]) for i in ch])
open("/tmp/vfd_clear","w"); time.sleep(.3); s.on(); s.home()
n0=s.n(); s.program("G21 G90 G54\nG0 X0 Y0\nG1 X60 F3000\nG1 Y60\nG4 P0.05\nM2\n"); time.sleep(.1)
r=S.load(s.run.split('/')[-1])[n0:]; q=r[:,S.CP][:,:2]; p=q[-1]-(0,60)
s.log("F3000 corner passes at %.4f mm, planner %.4f, screen says P%.4g"%(np.linalg.norm(q-p,axis=1).min(),s.tol(),s.poll().settings[3]))
