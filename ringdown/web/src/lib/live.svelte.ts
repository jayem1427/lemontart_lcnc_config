// Everything that arrives over /ws, kept in one place.
import { api, msg } from './api';
import { phaseOfLabel, stopReason } from './fmt';
import type { AxisState, LogLine, MachineSetup, Measurement, Progress, StateEvent, Trip, TuneRequest, Unit } from './types';

const JITTER_N = 1200; // one minute at 20 Hz
const SCOPE_N = 2400; // twelve seconds at 200 Hz

class Ring {
  data: Float32Array;
  n = 0;
  head = 0;
  constructor(size: number) { this.data = new Float32Array(size); }
  push(v: number) {
    this.data[this.head] = v;
    this.head = (this.head + 1) % this.data.length;
    if (this.n < this.data.length) this.n++;
  }
  /** Oldest first. */
  at(i: number) { return this.data[(this.head - this.n + i + this.data.length * 2) % this.data.length]; }
  clear() { this.n = 0; this.head = 0; }
}

export interface ScopeBuf { ferr: Ring; torque: Ring; vel: Ring; dt: number }

export interface TuneLive {
  runId: string;
  request: TuneRequest | null;
  estimate: number;
  startedWall: number;
  progress: Record<string, Progress>;
  phases: Record<string, string[]>; // phases seen, per axis, in order
  measurements: Measurement[];
  finished: { status: string; summary: Record<string, any>; error?: string } | null;
  finishedWall: number;
  /** 'full': every event since the start is here. 'partial': the page joined late and the earlier ones could not be read. */
  history: 'full' | 'loading' | 'partial';
}

class Live {
  status = $state.raw<StateEvent | null>(null);
  wsUp = $state(false);
  everUp = $state(false);
  setup = $state.raw<MachineSetup | null>(null);
  log = $state.raw<LogLine[]>([]);
  trips = $state.raw<Trip[]>([]);
  tune = $state.raw<TuneLive | null>(null);
  stopError = $state('');
  stopping = $state(false);

  // High-rate data stays out of the reactive graph; charts poll these.
  jitterMax = new Ring(JITTER_N);
  jitterRms = new Ring(JITTER_N);
  scope: Record<string, ScopeBuf> = {};

  private ws: WebSocket | null = null;
  private retry = 0;
  private pingTimer = 0;
  private resync = false; // the socket was down: events may have been missed
  private restoring = ''; // run id being read back
  private held: any[] = []; // tune events that arrived while reading back

  // Derived flags only notify when they flip, not on every 20 Hz state.
  connected = $derived(!!this.status?.connected);
  stopLatched = $derived(!!this.status?.bus.stop_latched);
  tuning = $derived(!!this.status?.tune.running);
  tuneDone = $derived(this.tune?.finished ? this.tune.runId : '');
  axisNames = $derived((this.status?.axes ?? []).map((a) => a.name).join('\u0000'));
  get axes(): AxisState[] { return this.status?.axes ?? []; }

  axis(name: string): AxisState | undefined { return this.axes.find((a) => a.name === name); }

  unitOf(name: string): Unit {
    const fromSetup = this.setup?.axes.find((a) => a.name === name)?.unit;
    return fromSetup ?? this.axis(name)?.unit ?? 'mm';
  }

  start() {
    this.open();
    this.loadSetup();
    window.addEventListener('keydown', (e) => {
      // Escape stops whenever a drive is enabled or a run is going. With
      // nothing enabled there is nothing to stop, and Escape keeps its usual job.
      if (e.key === 'Escape' && (this.tuning || this.axes.some((a) => a.armed || a.busy))) this.stop();
    });
  }

  async loadSetup() {
    try { this.setup = await api.getSetup(); } catch { /* shown by the screens that need it */ }
  }

  /** Stop everything. Always allowed, even when the socket is down. */
  async stop() {
    if (!this.connected && this.wsUp) return;
    this.stopping = true;
    try {
      await api.stop();
      this.stopError = '';
    } catch (e) {
      this.stopError = `Stop was not confirmed by the server: ${msg(e)} Use the machine's E-stop.`;
    } finally {
      this.stopping = false;
    }
  }

  async clearStop() {
    try {
      await api.clearStop();
      this.stopError = '';
    } catch (e) {
      this.stopError = `Could not clear the stop: ${msg(e)}`;
    }
  }

  private open() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.wsUp = true;
      if (this.everUp) this.resync = true;
      this.everUp = true;
      this.retry = 0;
      clearInterval(this.pingTimer);
      this.pingTimer = window.setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send('{"type":"ping"}');
      }, 10000);
    };
    ws.onmessage = (m) => {
      let ev: any;
      try { ev = JSON.parse(m.data); } catch { return; }
      this.handle(ev);
    };
    ws.onclose = () => {
      this.wsUp = false;
      clearInterval(this.pingTimer);
      this.retry = Math.min(this.retry + 1, 5);
      setTimeout(() => this.open(), 400 * this.retry);
    };
    ws.onerror = () => ws.close();
  }

  private handle(ev: any) {
    if (this.restoring && typeof ev?.type === 'string' && ev.type.startsWith('tune.')) { this.held.push(ev); return; }
    switch (ev?.type) {
      case 'state': {
        const was = this.status;
        this.status = ev;
        if (ev.connected) {
          this.jitterMax.push(ev.bus.jitter_us_max);
          this.jitterRms.push(ev.bus.jitter_us_rms);
        }
        if (was && was.connected !== ev.connected) {
          this.loadSetup();
          if (!ev.connected) { this.scope = {}; this.jitterMax.clear(); this.jitterRms.clear(); }
        }
        // A page opened (or a socket reopened) in the middle of a run reads
        // the run so far back from the server, so the view is whole again.
        if (ev.tune?.running && ev.tune.run_id) {
          const mine = this.tune?.runId === ev.tune.run_id && !this.tune?.finished;
          if (!mine || this.resync) this.restoreRun(ev.tune.run_id, ev.t);
        }
        this.resync = false;
        break;
      }
      case 'scope': {
        for (const [name, d] of Object.entries<any>(ev.axes ?? {})) {
          const buf = (this.scope[name] ??= { ferr: new Ring(SCOPE_N), torque: new Ring(SCOPE_N), vel: new Ring(SCOPE_N), dt: ev.dt });
          buf.dt = ev.dt;
          const n = d.ferr?.length ?? 0;
          for (let i = 0; i < n; i++) {
            buf.ferr.push(d.ferr[i]);
            buf.torque.push(d.torque_pct?.[i] ?? 0);
            buf.vel.push(d.vel?.[i] ?? 0);
          }
        }
        break;
      }
      case 'log':
        this.addLog(ev.level ?? 'info', ev.message ?? '', ev.t);
        break;
      case 'limit':
        this.addTrip({ wall: Date.now(), kind: 'limit', active: !!ev.active,
          text: `${ev.axis} ${ev.side === 'neg' ? 'negative' : 'positive'} limit ${ev.active ? 'active' : 'released'}` });
        break;
      case 'stop':
        this.addTrip({ wall: Date.now(), kind: 'stop', text: `Stop latched: ${stopReason(ev.reason)}` });
        break;
      case 'tune.started':
        this.tune = { ...this.blankTune(ev.run_id, ev.request ?? null, ev.estimate_s ?? 0), history: 'full' };
        break;
      case 'tune.progress': {
        const t = this.tuneFor(ev.run_id);
        const seen = t.phases[ev.axis] ?? [];
        this.tune = {
          ...t,
          progress: { ...t.progress, [ev.axis]: ev },
          phases: { ...t.phases, [ev.axis]: seen.includes(ev.phase) ? seen : [...seen, ev.phase] },
        };
        this.addLog('step', `${ev.axis} ${ev.phase}: ${ev.message}`, ev.t);
        break;
      }
      case 'tune.measurement': {
        const t = this.tuneFor(ev.run_id);
        const fromLabel = phaseOfLabel(ev.label ?? '');
        const phase = t.progress[ev.axis]?.phase ?? fromLabel;
        if (t.measurements.some((m) => m.axis === ev.axis && m.label === ev.label && m.t === ev.t)) break;
        this.tune = { ...t, measurements: [...t.measurements, { ...ev, phase }] };
        this.addLog(ev.verdict === 'stable' ? 'meas' : 'warn',
          `${ev.axis} ${ev.label}: ${ev.verdict}, score ${((ev.metrics?.score ?? NaN) * 1000).toFixed(1)}`, ev.t);
        break;
      }
      case 'tune.finished': {
        const t = this.tuneFor(ev.run_id);
        this.tune = { ...t, finished: { status: ev.status, summary: ev.summary ?? {}, error: ev.error }, finishedWall: Date.now() };
        break;
      }
    }
  }

  private addLog(level: string, message: string, t = 0, wall = Date.now()) {
    this.log = [...this.log.slice(-599), { t, wall, level, message }];
  }

  /**
   * Rebuild a running run from the server's record of it: GET /api/runs/<id>
   * returns the events so far. Events that arrive on the socket meanwhile are
   * held and replayed after, skipping the ones the record already had.
   */
  private async restoreRun(runId: string, tNow: number) {
    if (this.restoring) return;
    this.restoring = runId;
    this.held = [];
    const wallNow = Date.now();
    const wallOf = (t?: number) => (typeof t === 'number' ? wallNow - (tNow - t) * 1000 : wallNow);
    const before = this.tune?.runId === runId ? this.tune : null;
    if (!before) this.tune = { ...this.blankTune(runId, null, 0), history: 'loading' };
    let events: any[] | null = null;
    try {
      const rec = await api.run(runId);
      if (Array.isArray(rec.events) && rec.events.some((e) => e?.type === 'tune.started')) events = rec.events;
    } catch { /* an older server, or the record is not readable yet */ }

    if (events) {
      let t = this.blankTune(runId, null, 0);
      t.history = 'full';
      const lines: LogLine[] = [];
      let lastT = -Infinity;
      for (const ev of events) {
        if (typeof ev?.t === 'number' && ev.t > lastT) lastT = ev.t;
        const wall = wallOf(ev.t);
        if (ev.type === 'tune.started') {
          t.request = ev.request ?? null; t.estimate = ev.estimate_s ?? 0; t.startedWall = wall;
        } else if (ev.type === 'tune.progress') {
          const seen = t.phases[ev.axis] ?? [];
          t.progress[ev.axis] = ev;
          if (!seen.includes(ev.phase)) t.phases[ev.axis] = [...seen, ev.phase];
          lines.push({ t: ev.t ?? 0, wall, level: 'step', message: `${ev.axis} ${ev.phase}: ${ev.message}` });
        } else if (ev.type === 'tune.measurement') {
          t.measurements.push({ ...ev, phase: t.progress[ev.axis]?.phase ?? phaseOfLabel(ev.label ?? '') });
          lines.push({ t: ev.t ?? 0, wall, level: ev.verdict === 'stable' ? 'meas' : 'warn',
            message: `${ev.axis} ${ev.label}: ${ev.verdict}, score ${((ev.metrics?.score ?? NaN) * 1000).toFixed(1)}` });
        } else if (ev.type === 'tune.finished') {
          t.finished = { status: ev.status, summary: ev.summary ?? {}, error: ev.error }; t.finishedWall = wall;
        }
      }
      // Lines from this run that are already on screen would be doubled.
      const keep = this.log.filter((l) => l.wall < t.startedWall - 300 || (l.level !== 'step' && l.level !== 'meas' && !/^\S+ \S+: (stable|ringing|hf|fault), score/.test(l.message)));
      this.log = [...keep, ...lines].sort((a, b) => a.wall - b.wall).slice(-600);
      this.tune = t;
      const held = this.held;
      this.restoring = '';
      this.held = [];
      for (const ev of held) if (!(typeof ev.t === 'number' && ev.t <= lastT)) this.handle(ev);
    } else {
      const held = this.held;
      this.restoring = '';
      this.held = [];
      if (this.tune?.runId === runId) this.tune = { ...this.tune, history: 'partial' };
      for (const ev of held) this.handle(ev);
    }
  }

  private addTrip(t: Trip) { this.trips = [t, ...this.trips].slice(0, 200); }

  private blankTune(runId: string, request: TuneRequest | null, estimate: number): TuneLive {
    return { runId, request, estimate, startedWall: Date.now(), progress: {}, phases: {}, measurements: [], finished: null, finishedWall: 0, history: 'partial' };
  }

  private tuneFor(runId: string): TuneLive {
    if (this.tune && this.tune.runId === runId) return this.tune;
    return this.blankTune(runId, null, 0);
  }

  dismissTune() { this.tune = null; }
}

export const live = new Live();
export type { Ring };
