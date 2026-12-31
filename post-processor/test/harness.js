'use strict';
// Stand-in for the Autodesk post engine, just enough to run linuxcnc-djr.cps in plain Node.
// It is a stub: when callbacks fire and how cycles expand are assumptions, not Fusion.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const CPS = process.env.CPS || path.join(__dirname, '..', 'linuxcnc-djr.cps');

class Vector {
  constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
  get length() { return Math.hypot(this.x, this.y, this.z); }
  get forward() { return this; }
  static diff(a, b) { return new Vector(a.x - b.x, a.y - b.y, a.z - b.z); }
  static sum(a, b) { return new Vector(a.x + b.x, a.y + b.y, a.z + b.z); }
}

class PostError extends Error {}

function createFormat(o) {
  const f = {
    format(v) {
      let s = (v * (o.scale || 1)).toFixed(o.decimals || 0);
      if (s.includes('.')) s = s.replace(/0+$/, '').replace(/\.$/, '');
      if (o.forceDecimal && !s.includes('.')) s += '.';
      if (s === '-0' || s === '-0.') s = s.slice(1);
      return (o.prefix || '') + s;
    },
    areDifferent(a, b) { return f.format(a) !== f.format(b); },
  };
  return f;
}

function createVariable(o, fmt) {
  let cur;
  let enabled = true;
  return {
    format(v) {
      if (!enabled) return '';
      const s = fmt.format(v);
      if (!o.force && cur !== undefined && s === fmt.format(cur)) return '';
      cur = v;
      if (o.onchange) o.onchange();
      return (o.prefix || '') + s;
    },
    reset() { cur = undefined; },
    getCurrent() { return cur; },
    disable() { enabled = false; },
  };
}

function createModal(o, fmt) {
  let cur;
  return {
    format(v) {
      if (v === cur) return '';
      cur = v;
      if (o.onchange) o.onchange();
      return fmt.format(v);
    },
    reset() { cur = undefined; },
    getCurrent() { return cur; },
  };
}

const MOVEMENTS = ['RAPID', 'CUTTING', 'FINISH_CUTTING', 'LEAD_IN', 'LEAD_OUT', 'LINK_TRANSITION',
  'LINK_DIRECT', 'RAMP', 'RAMP_HELIX', 'RAMP_PROFILE', 'RAMP_ZIG_ZAG', 'PLUNGE', 'PREDRILL',
  'EXTENDED', 'REDUCED', 'HIGH_FEED'];
const COMMANDS = ['COMMAND_STOP', 'COMMAND_OPTIONAL_STOP', 'COMMAND_END', 'COMMAND_SPINDLE_CLOCKWISE',
  'COMMAND_SPINDLE_COUNTERCLOCKWISE', 'COMMAND_START_SPINDLE', 'COMMAND_STOP_SPINDLE',
  'COMMAND_LOAD_TOOL', 'COMMAND_BREAK_CONTROL', 'COMMAND_LOCK_MULTI_AXIS',
  'COMMAND_UNLOCK_MULTI_AXIS', 'COMMAND_TOOL_MEASURE', 'COMMAND_ORIENTATE_SPINDLE'];

function load(opts) {
  const out = [];
  let sep = ' ';
  // Words arrive as nested arrays made inside the VM; flatten them and drop empties.
  const list = (x) => (x && typeof x === 'object' && typeof x.length === 'number' ? Array.from(x, list) : x);
  const flat = (a) => Array.from(a, list)
    .flat(Infinity).filter((x) => x !== '' && x !== undefined && x !== null && x !== false);

  const g = {
    Vector, createFormat, createVariable, createModal,
    createReferenceVariable: (o, f) => ({ format: (v) => (o.prefix || '') + f.format(v) }),
    MM: 1, IN: 0, unit: opts.unit === undefined ? 1 : opts.unit,
    DEG: 180 / Math.PI, toRad: (d) => d * Math.PI / 180, toDeg: (r) => r * 180 / Math.PI,
    spatial: (v) => v, clamp: (a, v, b) => Math.min(b, Math.max(a, v)),
    X: 0, Y: 1, Z: 2, PLANE_XY: 0, PLANE_ZX: 1, PLANE_YZ: 2,
    FEED_INVERSE_TIME: 1, FEED_FPM: 2, INVERSE_MINUTES: 1,
    CAPABILITY_MILLING: 1, CAPABILITY_MACHINE_SIMULATION: 2,
    COOLANT_OFF: 0, COOLANT_FLOOD: 1, COOLANT_MIST: 2, COOLANT_THROUGH_TOOL: 3, COOLANT_AIR: 4,
    COOLANT_AIR_THROUGH_TOOL: 5, COOLANT_SUCTION: 6, COOLANT_FLOOD_MIST: 7, COOLANT_FLOOD_THROUGH_TOOL: 8,
    RADIUS_COMPENSATION_OFF: 0, RADIUS_COMPENSATION_LEFT: 1, RADIUS_COMPENSATION_RIGHT: 2,
    radiusCompensation: 0,
    setCodePage() {},
    formatWords: (a) => flat(a).join(sep),
    writeWords: (...a) => out.push(flat(a).join(sep)),
    writeWords2: (p, a) => out.push([p, ...flat(a)].join(sep)),
    writeln: (s) => out.push(s),
    setWordSeparator: (s) => { sep = s; },
    localize: (s) => s,
    subst: (s, ...a) => a.reduce((t, v, i) => t.replace('%' + (i + 1), v), s),
    filterText: (t, c) => [...t].filter((ch) => c.includes(ch)).join(''),
    conditional: (c, v) => (c ? v : ''),
    error: (m) => { throw new PostError(m); },
    warning() {}, warningOnce() {},
    getCommandStringId: (c) => c,
    onImpliedCommand() {},
    onUnsupportedCommand: (c) => { throw new PostError('unsupported command ' + c); },
    onUnsupportedCoolant() {},
    programName: opts.programName === undefined ? 'TEST' : opts.programName,
    programComment: '',
  };
  MOVEMENTS.forEach((m, i) => { g['MOVEMENT_' + m] = i; });
  COMMANDS.forEach((c) => { g[c] = c; });

  g.MachineConfiguration = class {
    constructor(a) { this.a = a; }
    isReceived() { return false; }
    isMultiAxisConfiguration() { return !!this.a; }
    isMachineCoordinate(i) { return !!this.a && i === 0; }
    isHeadConfiguration() { return false; }
    hasHomePositionX() { return false; }
    hasHomePositionY() { return false; }
    getRetractPlane() { return 0; }
    getVendor() { return this.v; }
    getModel() { return this.m; }
    getDescription() { return this.d; }
    setVendor(v) { this.v = v; }
    setModel(m) { this.m = m; }
    setDescription(d) { this.d = d; }
    getPreferredABC(a) { return a; }
    remapABC(a) { return a; }
    getABC() { return new Vector(); }
    getDirection() { return new Vector(0, 0, 1); }
    isABCSupported() { return true; }
    getOrientation() { return 1; }
    getRemainingOrientation() { return new Vector(0, 0, 1); }
    setMultiAxisFeedrate() {}
  };
  g.createAxis = (o) => o;
  g.machineConfiguration = new g.MachineConfiguration();
  g.setMachineConfiguration = (m) => { g.machineConfiguration = m; };
  g.optimizeMachineAngles2 = () => {};

  vm.createContext(g);
  vm.runInContext(fs.readFileSync(CPS, 'utf8'), g, { filename: CPS });
  const props = Object.assign({ showSequenceNumbers: false, fourthAxisAround: 'none' }, opts.props);
  for (const [k, v] of Object.entries(props)) g.properties[k].value = v;
  return { g, out };
}

// opts: {props, unit, programName}. sections: {tool, rpm, init, wo, movements, params, moves(api)}.
// Returns {text, lines, error}; error is the post's error() message, if any.
function run(opts, sections) {
  const { g, out } = load(opts);
  const secs = sections.map((s, i) => ({
    workOffset: s.wo === undefined ? 1 : s.wo,
    workPlane: new Vector(0, 0, 1),
    getTool: () => s.tool,
    getForceToolChange: () => false,
    getGlobalFinalToolAxis: () => new Vector(0, 0, 1),
    getGlobalInitialToolAxis: () => new Vector(0, 0, 1),
    isOptimizedForMachine: () => false,
    isMultiAxis: () => false,
    getInitialPosition: () => new Vector(...s.init),
    getPatternId: () => 0,
    getMovements: () => s.movements || 0,
    getGlobalZRange: () => ({ getMinimum: () => 0, expandToRange() {} }),
    getId: () => i,
    hasParameter: (k) => (s.params || {})[k] !== undefined,
    getParameter: (k) => s.params[k],
  }));
  let cur = 0;
  let pos = new Vector();
  const par = () => (sections[cur] && sections[cur].params) || {};
  Object.assign(g, {
    getNumberOfSections: () => secs.length,
    getSection: (i) => secs[i],
    isFirstSection: () => cur === 0,
    getPreviousSection: () => secs[cur - 1],
    getNextSection: () => secs[cur + 1],
    getCurrentSectionId: () => cur,
    is3D: () => true,
    getToolTable: () => ({ getNumberOfTools: () => 0 }),
    getNextTool: () => undefined,
    hasParameter: (k) => par()[k] !== undefined,
    getParameter: (k) => par()[k],
    isSameDirection: (a, b) => a.x === b.x && a.y === b.y && a.z === b.z,
    setRotation() {}, cancelTransformation() {},
    getFramePosition: (p) => p,
    getCurrentPosition: () => pos,
    getNextRecord: () => ({ isMotion: () => true }),
    setCurrentABC() {},
    tolerance: 0.002,
    highFeedrate: 5000,
  });

  const api = {
    rapid(x, y, z) { g.onRapid(x, y, z); pos = new Vector(x, y, z); },
    line(x, y, z, f, mv) { g.movement = mv === undefined ? 1 : mv; g.onLinear(x, y, z, f); pos = new Vector(x, y, z); },
    comp(mode) { g.radiusCompensation = mode; g.onRadiusCompensation(); },
    arc(cw, cx, cy, cz, x, y, z, f, mv, o = {}) {
      g.movement = mv === undefined ? 1 : mv;
      Object.assign(g, {
        isFullCircle: () => !!o.full, isHelical: () => !!o.helical,
        getCircularPlane: () => o.plane || 0, getCircularSweep: () => 1, getCircularRadius: () => 1,
        linearize: () => api.line(x, y, z, f, mv),
      });
      g.onCircular(cw, cx, cy, cz, x, y, z, f);
      pos = new Vector(x, y, z);
    },
    dwell(s) { g.onDwell(s); },
    speed(rpm) { g.onSpindleSpeed(rpm); },
    command(c) { g.onCommand(c); },
    cycle(type, c, pts) {
      g.cycleType = type;
      g.cycle = c;
      g.cycleExpanded = false;
      g.onCycle();
      g.repositionToCycleClearance = (cy, x, y) => api.rapid(x, y, cy.clearance);
      g.expandCyclePoint = () => { g.cycleExpanded = true; out.push('(EXPANDED)'); };
      pts.forEach((p, i) => { g.isFirstCyclePoint = () => i === 0; g.onCyclePoint(...p); });
      g.onCycleEnd();
    },
  };

  let error;
  try {
    g.onOpen();
    for (cur = 0; cur < secs.length; cur++) {
      const s = sections[cur];
      g.currentSection = secs[cur];
      g.tool = s.tool;
      g.spindleSpeed = s.rpm;
      g.movement = 1;
      g.onSection();
      if (s.moves) s.moves(api);
      g.onSectionEnd();
    }
    cur = secs.length - 1;
    g.onClose();
  } catch (e) {
    if (!(e instanceof PostError)) throw e;
    error = e.message;
  }
  return { text: out.join('\n') + '\n', lines: out, error };
}

module.exports = run;
