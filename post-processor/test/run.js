'use strict';
// node post-processor/test/run.js            PASS/FAIL per scenario, exit 1 on any failure
// node post-processor/test/run.js --dump DIR also writes each posted program to DIR
// CPS=/path/to/other.cps runs the same scenarios against another post (e.g. an old revision).
const fs = require('fs');
const path = require('path');
const run = require('./harness.js');

const T = (n, extra) => Object.assign({
  number: n, clockwise: true, coolant: 1, comment: '', lengthOffset: n, diameterOffset: n,
  threadPitch: 0.7, diameter: 6, cornerRadius: 0, taperAngle: 0, numberOfFlutes: 3,
}, extra);
const op = (n, extra) => Object.assign({
  tool: T(n), rpm: 24000, init: [10, 10, 40],
  moves: (a) => { a.rapid(10, 10, 30); a.line(10, 10, -2, 200, 11); a.line(20, 10, -2, 1000); a.rapid(20, 10, 40); },
}, extra);
const noN = (l) => l.replace(/^N\d+ /, '');

function need(cond, what) { if (!cond) throw new Error(what); }
function ok(r) { need(!r.error, 'post error: ' + r.error); return r; }
function refused(r, re) { need(r.error && re.test(r.error), 'expected refusal ' + re + ', got: ' + (r.error || 'output')); }
const count = (r, re) => r.lines.filter((l) => re.test(noN(l))).length;
function order(r, res) {
  let i = 0;
  for (const re of res) {
    while (i < r.lines.length && !re.test(noN(r.lines[i]))) i++;
    need(i < r.lines.length, 'missing or out of order: ' + re);
    i++;
  }
}

const scenarios = {
  'plain three-op job': () => {
    const r = ok(run({}, [op(3), op(3), op(7)]));
    order(r, [/^G90 G94 G17 G91\.1$/, /^G21$/, /^T3 M600$/, /^S24000 M3$/, /^G54$/, /^M8$/,
      /^G43|^G0 G43/, /^M5$/, /^T7 M600$/, /^M9$/, /^o<park_after_job> call$/, /^M30$/]);
    return r;
  },
  'Z retract follows every tool change': () => {
    const r = ok(run({}, [op(3), op(7)]));
    r.lines.forEach((l, i) => {
      if (/M600$/.test(l)) need(r.lines[i + 1] === 'G90 G53 G0 Z0.', 'no retract after ' + l);
    });
    need(count(r, /M600$/) === 2, 'two tool changes');
    return r;
  },
  'work offsets 7 8 9 are G59.1 G59.2 G59.3': () => {
    const r = ok(run({}, [op(3, { wo: 7 }), op(3, { wo: 8 }), op(3, { wo: 9 })]));
    order(r, [/^G59\.1$/, /^G59\.2$/, /^G59\.3$/]);
    need(count(r, /P\d/) === 0, 'P word');
    return r;
  },
  'vibration filter: on only for operations that leave stock': () => {
    const st = (v, more) => ({ params: Object.assign({ 'operation-strategy': 'adaptive', 'operation:useStockToLeave': 1, 'operation:stockToLeave': v }, more) });
    const ops = [op(3, st(0.2)), op(3, st(0.2)), op(3, st(0)), op(7, st(0.3)), op(7, st(0.3, { 'operation:useStockToLeave': 0 })),
      op(7, st(0.3)), op(3, st(0.3, { 'operation-comment': 'wall [finish]' })), op(3, st(0, { 'operation-comment': '[rough]' }))];
    need(count(ok(run({}, ops)), /M203/) === 0, 'off by default');
    const r = ok(run({ props: { roughingFilter: true } }, ops));
    const seq = r.lines.map(noN).filter((l) => /^(M203|T\d+ M600|M30)/.test(l));
    const want = ['T3 M600', 'M203 P1 Q0.003', 'M203 P0 Q0.001', 'T7 M600', 'M203 P1 Q0.003', 'M203 P0 Q0.001',
      'M203 P1 Q0.003', 'M203 P0 Q0.001', 'T3 M600', 'M203 P1 Q0.003', 'M203 P0 Q0.001', 'M30'];
    need(JSON.stringify(seq) === JSON.stringify(want), 'order: ' + seq.join(' | '));
    return r;
  },
  'tapping is refused': () => {
    for (const type of ['tapping', 'left-tapping', 'right-tapping', 'tapping-with-chip-breaking']) {
      const r = run({}, [{ tool: T(5), rpm: 500, init: [0, 0, 40],
        moves: (a) => a.cycle(type, { clearance: 10, retract: 3, feedrate: 350 }, [[0, 0, -8]]) }]);
      refused(r, /Tapping/);
      need(count(r, /G33/) === 0, 'G33.1 written');
    }
  },
  'drilling cycle': () => {
    const r = ok(run({}, [{ tool: T(2), rpm: 8000, init: [0, 0, 40],
      moves: (a) => a.cycle('drilling', { clearance: 10, retract: 3, feedrate: 300 }, [[0, 0, -8], [5, 0, -8]]) }]));
    order(r, [/^G98 G81 X0\. Y0\. Z-8\. R3\. F300\.$/, /^X5\.$/, /^G80$/]);
    return r;
  },
  'parametric feed: arcs and lines keep the right F': () => {
    const r = ok(run({ props: { useParametricFeed: true } }, [{ tool: T(3), rpm: 24000, init: [0, 0, 40],
      movements: (1 << 1) | (1 << 8),
      params: { 'operation-strategy': 'adaptive', 'operation:tool_feedCutting': 3000, 'operation:tool_feedRamp': 300 },
      moves: (a) => {
        a.arc(true, 1, 0, 0, 2, 0, -1, 300, 8);
        a.line(8, 0, -1, 3000, 1);
        a.arc(true, 9, 0, -2, 10, 0, -2, 300, 8);
        a.line(12, 0, -2, 3000, 1);
      } }]));
    // Replay the modal feed: ramp arcs must run at 300, cutting lines at 3000.
    const vars = {};
    let feed;
    const seen = [];
    for (const l of r.lines) {
      const d = l.match(/^#(\d+)=([\d.]+)/);
      if (d) { vars[d[1]] = +d[2]; continue; }
      const f = l.match(/F(#?)([\d.]+)/);
      if (f) feed = f[1] ? vars[f[2]] : +f[2];
      if (/X(2|8|10|12)\./.test(l)) seen.push(feed);
    }
    need(seen.join() === '300,3000,300,3000', 'feeds in force: ' + seen.join());
    return r;
  },
  'two different cutters on one tool number are refused': () => {
    refused(run({}, [op(1, { tool: T(1, { diameter: 6.35 }) }), op(1, { tool: T(1, { diameter: 12 }) })]),
      /same tool number/);
    ok(run({}, [op(1), op(1)]));
  },
  'length offset other than the tool number is refused': () => {
    refused(run({}, [op(3, { tool: T(3, { lengthOffset: 0 }) })]), /Length offset/);
    refused(run({}, [op(3), op(4, { tool: T(4, { lengthOffset: 3 }) })]), /Length offset/);
  },
  'tool number 0 is refused': () => {
    refused(run({}, [op(0)]), /Tool number 0/);
  },
  'T only mode: one tool posts, two are refused': () => {
    const one = ok(run({ props: { toolChangeMode: 'T_ONLY' } }, [op(3), op(3)]));
    order(one, [/^T3$/, /^S24000 M3$/]);
    refused(run({ props: { toolChangeMode: 'T_ONLY' } }, [op(3), op(7)]), /T only/);
    ok(run({ props: { toolChangeMode: 'M6' } }, [op(3), op(7)]));
    return one;
  },
  'inch output is refused': () => {
    refused(run({ unit: 0 }, [op(3)]), /millimeters/);
  },
  'probing operation is refused': () => {
    refused(run({}, [op(99, { params: { 'operation-strategy': 'probe' } }), op(3)]), /Probing/);
  },
  'same tool, new spindle speed': () => {
    const r = ok(run({}, [op(3), op(3, { rpm: 12000 })]));
    order(r, [/^S24000 M3$/, /^S12000 M3$/]);
    need(count(r, /M600/) === 1 && count(r, /^M8$/) === 1 && count(r, /G43/) === 1, 'M600/M8/G43 once');
    return r;
  },
  'spindle stopped by manual NC is restarted': () => {
    const first = op(3);
    first.moves = (a) => { a.line(10, 10, -2, 500); a.command('COMMAND_STOP_SPINDLE'); };
    const r = ok(run({}, [first, op(3)]));
    order(r, [/^M5$/, /^S24000 M3$/, /M30/]);
    return r;
  },
  'coolant off between two ops, MQL whole job': () => {
    const r = ok(run({}, [op(3), op(3, { tool: T(3, { coolant: 0 }) }), op(3)]));
    need(count(r, /^M8$/) === 1 && count(r, /^M9$/) === 1, 'M8 and M9 once');
    return r;
  },
  'coolant off between two ops, per-tool coolant': () => {
    const r = ok(run({ props: { mqlWholeJob: false } }, [op(3), op(3, { tool: T(3, { coolant: 0 }) }), op(3)]));
    order(r, [/^M8$/, /^M9$/, /^M8$/, /^M9$/]);
    return r;
  },
  'cutter compensation G41 then G40 before tool change': () => {
    const comp = op(3);
    comp.moves = (a) => {
      a.comp(1); a.line(10, 30, 30, 500);
      a.line(40, 30, 30, 500);
      a.comp(0); a.line(40, 50, 30, 500);
    };
    const r = ok(run({}, [comp, op(7)]));
    order(r, [/G41 .*D3/, /G40/, /^T7 M600$/]);
    comp.tool = T(3, { diameterOffset: 0 });
    refused(run({}, [comp]), /Diameter offset/);
    return r;
  },
  'helical arcs in G18 and G19': () => {
    const o = op(3);
    o.moves = (a) => {
      a.line(10, 10, 30, 500);
      a.arc(true, 11, 10, 30, 12, 11, 30, 500, 1, { plane: 1, helical: true });
      a.arc(false, 12, 12, 30, 13, 12, 31, 500, 1, { plane: 2, helical: true });
      a.line(14, 12, 31, 500);
    };
    const r = ok(run({}, [o, op(7)]));
    order(r, [/^G18 G2 X12\. Y11\. I1\. K0\.$/, /^G19 G3 X13\. Y12\. Z31\. J1\. K0\.$/, /^G17$/, /^T7 M600$/]);
    return r;
  },
  'full circle and helical full circle': () => {
    const o = op(3);
    o.moves = (a) => {
      a.line(12, 10, 30, 500);
      a.arc(true, 10, 10, 30, 12, 10, 30, 500, 1, { full: true });
      a.arc(true, 10, 10, 29, 12, 10, 29, 500, 1, { full: true, helical: true });
    };
    const r = ok(run({}, [o]));
    order(r, [/^G2 I-2\. J0\.$/, /^G1 Z29\.$/]);
    return r;
  },
  'dwell and spindle speed inside an operation': () => {
    const o = op(3);
    o.moves = (a) => { a.speed(9000); a.line(11, 10, 30, 500); a.dwell(1.5); a.line(12, 10, 30, 500); };
    const r = ok(run({}, [o, op(3)]));
    order(r, [/^S9000$/, /^G4 P1\.5$/, /^S24000 M3$/]);
    return r;
  },
  'manual stop and optional stop': () => {
    const o = op(3);
    o.moves = (a) => { a.command('COMMAND_STOP'); a.command('COMMAND_OPTIONAL_STOP'); };
    const r = ok(run({}, [o, op(3)]));
    order(r, [/^M0$/, /^M1$/, /^S24000 M3$/]);
    return r;
  },
  'long notes and odd program name fit the line limit': () => {
    const r = ok(run({ programName: 'bad (name) ; %\u00e9 #1', props: { showNotes: true } },
      [op(3, { params: { notes: 'x'.repeat(600), 'operation-comment': 'op (1) [a]' } })]));
    need(r.lines.every((l) => l.length <= 255), 'line over 255 characters');
    need(r.lines.every((l) => !/^\(.*[()].*\)$/.test(l)), 'nested parenthesis');
    need(r.lines.includes('(BAD NAME   1)'), 'program name filtered');
    return r;
  },
  'sequence numbers, including the park call': () => {
    const r = ok(run({ props: { showSequenceNumbers: true } }, [op(3), op(7)]));
    need(r.lines.some((l) => /^N\d+ o<park_after_job> call$/.test(l)), 'numbered park call');
    need(r.lines.some((l) => /^N\d+ G90 G53 G0 Z0\.$/.test(l)), 'numbered retract');
    return r;
  },
  'fourth axis along X': () => {
    const r = ok(run({ props: { fourthAxisAround: 'x' } }, [op(3), op(7)]));
    order(r, [/^T3 M600$/, /^G90 G53 G0 Z0\.$/, /A0\./, /^T7 M600$/]);
    return r;
  },
};

const dumpDir = process.argv[2] === '--dump' ? process.argv[3] : null;
if (dumpDir) fs.mkdirSync(dumpDir, { recursive: true });
let failed = 0;
for (const [name, fn] of Object.entries(scenarios)) {
  try {
    const r = fn();
    if (dumpDir && r) fs.writeFileSync(path.join(dumpDir, name.replace(/[^a-z0-9]+/gi, '_') + '.ngc'), r.text);
    console.log('PASS  ' + name);
  } catch (e) {
    failed++;
    console.log('FAIL  ' + name + ': ' + e.message);
  }
}
console.log((Object.keys(scenarios).length - failed) + ' passed, ' + failed + ' failed');
process.exit(failed ? 1 : 0);
