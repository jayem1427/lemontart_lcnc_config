import sys, numpy as np, fuzz; from check import *
def rerun(argv, want=None):
    o=fuzz.parser().parse_args(argv); kinds=fuzz.KINDS if o.kind=='all' else o.kind.split(',')
    import bench
    keep={}
    orig=fuzz.limits
    def lim(r,m,c,jerk=True,slack=1.001): keep['r']=r; keep['m']=m; return orig(r,m,c,jerk,slack)
    fuzz.limits=lim
    od=fuzz.deviation
    def dv(r,s,win=3): keep['s']=s; return od(r,s,win)
    fuzz.deviation=dv
    k=kinds[(o.seed-1)%len(kinds)] if o.kind=='all' else kinds[0]
    res=fuzz.one((o,o.seed,k)); return res,keep['r'],keep['s'],keep['m']
if __name__=='__main__':
    at=int(sys.argv[1]); res,r,s,m=rerun(sys.argv[2:])
    print(fuzz.verdict(res,1)); np.set_printoptions(precision=5,suppress=True,linewidth=170)
    v,a,j=derivs(r[:,4:8]); idx=moveidx(r,s)
    for i in range(at-8,at+9): print(i,idx[i],r[i,4:8],'v',v[i],'a',a[i],'j',j[i],'| path v %.4f a %.1f j %.0f depth %d'%(r[i,10],r[i,21],r[i,22],r[i,9]))
    for k in range(max(0,idx[at-3]-2),min(len(s),idx[at+5]+3)): print(k,s[k].kind,s[k].p0,s[k].p1,'len %.6f'%s[k].len,'f',s[k].feed,'sweep',getattr(s[k],'sweep',0))
