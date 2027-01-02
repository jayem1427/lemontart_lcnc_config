"""mut.py mot|plan [n] : one small mistake at a time in the lines the two patches changed; would a test notice?
Each mutant is compiled and run against (1) the bench, (2, motion module only) LinuxCNC's own jog-speed-change test."""
import re, subprocess, sys, os, random, json, concurrent.futures as cf
H = os.path.dirname(os.path.abspath(__file__)); J = os.environ.get('WORK', os.path.expanduser('~/jerk-break-it-work')) + '/jerk'; S = J + '/src'; W = '/tmp/mutw'; os.makedirs(W, exist_ok=True)
def sh(c, t=100, **e):
    import signal
    p = subprocess.Popen(c, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, **e}, start_new_session=True)
    try: o, x = p.communicate(timeout=t)
    except subprocess.TimeoutExpired: os.killpg(p.pid, signal.SIGKILL); p.wait(); raise
    return subprocess.CompletedProcess(c, p.returncode, o, x)
FL = f"-O2 -g -fwrapv -fPIC -DRTAPI -DUSPACE -D_GNU_SOURCE -Drealtime -D__MODULE__ -I{S}/include -I{J}/include -I{S} -I{S}/emc -w -fno-fast-math"
def added(f):
    """line numbers the patches added (code, not comments)"""
    n = 0; out = []
    for l in sh(f'git -C {J} diff -U0 945d3c12b HEAD -- {f}').stdout.split('\n'):
        m = re.match(r'@@ -\S+ \+(\d+)', l)
        if m: n = int(m[1]) - 1; continue
        if l.startswith('+') and not l.startswith('+++'): n += 1; out.append(n)
    return out
def strip(src):
    """blank out comments, same length"""
    return re.sub(r'/\*.*?\*/|//[^\n]*', lambda m: re.sub(r'[^\n]', ' ', m[0]), src, flags=re.S)
OPS = [(r'(?<![<>=!-])<(?![<=])', '>'), (r'(?<![<>=!-])>(?![>=])', '<'), (r'<=', '<'), (r'>=', '>'), (r'==', '!='), (r'!=', '=='), (r'&&', '||'), (r'\|\|', '&&'),
       (r'(?<=[\w\)\]] )\+(?= )', '-'), (r'(?<=[\w\)\]] )-(?= )', '+'), (r'(?<=[\w\)\]] )\*(?= )', '/'), (r'(?<=[\w\)\]] )/(?= )', '*'), (r'\+=', '-='), (r'-=', '+='),
       (r'\b0\.5\b', '0.6'), (r'\b2\.0\b', '2.1'), (r'\b1\.0\b', '1.05'), (r'\b0\.0\b', '1.0'), (r'\b6\.0\b', '5.0'), (r'tpnMin\(', 'tpnMax('), (r'return 1;', 'return 0;'), (r'return 0;', 'return 1;'), (r'return i;', 'return 0;')]
def mutants(f, lines):
    src = open(f'{J}/{f}').read(); cs = strip(src); off = [0]
    for l in src.split('\n'): off.append(off[-1] + len(l) + 1)
    for n in lines:
        a, b = off[n - 1], off[n] - 1; t = cs[a:b]
        for p, r in OPS:
            for m in re.finditer(p, t): yield f, n, src[a:b].strip(), m[0] + ' -> ' + r, src[:a + m.start()] + r + src[a + m.end():]
        if re.match(r'\s*[\w>\.\-\[\]]+ [-+*/]?= [^;]*;\s*$', t): yield f, n, src[a:b].strip(), 'deleted', src[:a] + ' ' * (b - a) + src[b:]
def run(a):
    i, kind, (f, n, line, what, src) = a; d = f'{W}/{kind}{i}'; os.makedirs(d, exist_ok=True); lib = d + '/rt'; os.makedirs(lib, exist_ok=True)
    for m in ('trivkins', 'homemod', 'motmod', 'tpnextmod'):
        if not os.path.exists(f'{lib}/{m}.so'): os.symlink(f'{J}/rtlib/{m}.so', f'{lib}/{m}.so')
    res = dict(file=f, line=n, code=line, what=what)
    if kind == 'mot':
        b = os.path.basename(f); open(f'{d}/{b}', 'w').write(src); o = f'{d}/m.o'
        r = sh(f'gcc -c {FL} -I{S}/emc/motion {d}/{b} -o {o}')
        if r.returncode: res['res'] = 'does not compile'; return res
        objs = [x for x in MOT if x != b[:-2]]; paths = ' '.join(f'{S}/objects/rt{p}.o' for p in objs_paths if os.path.basename(p) != b[:-2])
        os.remove(f'{lib}/motmod.so'); r = sh(f'gcc -shared -Wl,-Bsymbolic {o} {paths} -o {lib}/motmod.so -lm')
        if r.returncode: res['res'] = 'does not link ' + r.stderr[-200:]; return res
        t = [f'cd {H}; python3 jogfuzz.py jerk 1 teleop 24 100 0', f'cd {H}; python3 jogfuzz.py jerk 1 free 24 200 0', f'cd {H}; python3 modefuzz.py jerk 1 12 100 0 0']
        own = f'MOT={lib}/motmod.so bash {H}/nsrun.sh {J} tests/jog-speed-change' if os.getuid() == 0 else None
    else:
        sd = f'{d}/src'; sh(f'rm -rf {sd}; cp -r {S}/emc/tpnext {sd}'); open(f'{sd}/tpn_plan.c', 'w').write(src); os.remove(f'{lib}/tpnextmod.so')
        r = sh(f'bash {H}/mk_tpn.sh {J} {sd} {lib} -DUSPACE')
        if r.returncode: res['res'] = 'does not compile'; return res
        t = [f'cd {H}; python3 fuzz.py jerk --chain 30 --kind short,curve,noisecurve,scales --tol 0.01 --feed 60 --n 60 --seed 9000 --procs 1', f'cd {H}; python3 chaintimes.py']; own = None
    sig = []
    for c in ([] if os.environ.get('OWN_ONLY') else t):
        try: r = sh(c, 60, RTLIB_JERK=lib); sig.append(re.sub(r'\d+ s\b', '', r.stdout) + (r.stderr[-200:] if r.returncode not in (0, 1) else '') + str(r.returncode))
        except subprocess.TimeoutExpired: sig.append('timeout')
    res['sig'] = sig
    if own:
        try: res['own'] = 'passes' if ' 0 failed' in sh(own, 90).stdout else 'fails'
        except subprocess.TimeoutExpired: res['own'] = 'fails'
    sh(f'rm -rf {d}'); return res
def judge(s, b):
    """limits: more runs with a finding than unchanged; times: a path or a stop takes another time; differs: only figures; same"""
    f = lambda x: [int(n) for n in re.findall(r'(\d+) with findings', x)]
    if any('timeout' in x or 'Error' in x or sum(f(x)) > sum(f(y)) for x, y in zip(s, b)): return 'limits'
    if any('ms:' in x and x != y for x, y in zip(s, b)): return 'times'
    return 'same' if s == b else 'differs'
MOT = []; objs_paths = [m for m in re.findall(r'^motmod-objs \+?:?= (\S+)\.o', open(S + '/Makefile').read(), re.M) if os.path.exists(f'{S}/objects/rt{m}.o')]
if __name__ == '__main__':
    kind = sys.argv[1]; N = int(sys.argv[2]) if len(sys.argv) > 2 else 9999; k0 = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    files = ['src/emc/motion/simple_tp.c', 'src/emc/motion/axis.c', 'src/emc/motion/control.c'] if kind == 'mot' else ['src/emc/tpnext/tpn_plan.c']
    M = [m for f in files for m in mutants(f, added(f))]; random.Random(1).shuffle(M); print(len(M), 'mutants possible')
    f0 = files[0]; base = run((99999, kind, (f0, 0, '', 'unchanged', open(f'{J}/{f0}').read())))
    out = []
    with cf.ThreadPoolExecutor(int(os.environ.get("JOBS", 4))) as ex:
        for r in ex.map(run, [(i, kind, m) for i, m in enumerate(M[k0:k0 + N])]):
            if 'sig' in r: r['bench'] = judge(r['sig'], base['sig']); r.pop('sig')
            out.append(r)
    print('unchanged:', base.get('own'), [s[:160] for s in base['sig']]); json.dump(out, open(f'{W}/{kind}_{k0}.json', 'w'), indent=0)
    for r in out: print(r.get('res') or (r.get('own', '-'), r['bench']), os.path.basename(r['file']), r['line'], r['what'], '|', r['code'][:90])
