import type { Metrics, Unit } from './types';

/** Fixed decimals with a real minus sign, for tabular readouts. */
export function num(v: number | null | undefined, digits = 3, sign = false): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '--';
  const s = Math.abs(v).toFixed(digits);
  const zero = Number(s) === 0;
  const neg = v < 0 && !zero;
  return (neg ? '−' : sign ? (zero ? ' ' : '+') : '') + s;
}

/** Up to `digits` decimals, trailing zeros removed. */
export function trim(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '--';
  return String(Number(v.toFixed(digits))).replace('-', '−');
}

export const posDigits = (u: Unit | undefined) => (u === 'deg' ? 3 : 4);
export const unitLabel = (u: Unit | undefined) => (u === 'deg' ? '°' : 'mm');

/** Following error is shown in thousandths of the axis unit. */
export const errUnit = (u: Unit | undefined) => (u === 'deg' ? 'm°' : 'µm');
export const errVal = (v: number | undefined) => (v === undefined ? undefined : v * 1000);

export function hex(v: number, width = 8): string {
  return '0x' + (v >>> 0).toString(16).toUpperCase().padStart(width, '0');
}

export function revision(v: number): string {
  return `${(v >>> 16) & 0xffff}.${v & 0xffff}`;
}

const GAIN_LABELS: Record<string, [string, string]> = {
  speed_gain_hz: ['Speed loop gain', 'Hz'],
  pos_gain_rad_s: ['Position loop gain', 'rad/s'],
  integral_ms: ['Speed integral time', 'ms'],
  torque_ff_pct: ['Torque feedforward', '%'],
  notch3_hz: ['Notch 3', 'Hz'],
};

/** A gain key from the service, as a label and unit. Unknown keys still read well. */
export function gainLabel(key: string): [string, string] {
  if (GAIN_LABELS[key]) return GAIN_LABELS[key];
  const m = key.match(/^(.*)_(hz|ms|pct|rad_s)$/);
  const unit = m ? ({ hz: 'Hz', ms: 'ms', pct: '%', rad_s: 'rad/s' } as any)[m[2]] : '';
  const text = (m ? m[1] : key).replace(/_/g, ' ');
  return [text.charAt(0).toUpperCase() + text.slice(1), unit];
}

export function gainValue(key: string, v: number | undefined): string {
  if (v === undefined || v === null) return '--';
  if (/notch/.test(key) && v >= 5000) return 'off';
  return trim(v, 2);
}

export const METRIC_ROWS: { key: keyof Metrics & string; label: string; err?: boolean; unit?: string; digits: number }[] = [
  { key: 'score', label: 'Score', err: true, digits: 1 },
  { key: 'ferr_peak', label: 'Following error, peak', err: true, digits: 1 },
  { key: 'ferr_rms', label: 'Following error, RMS', err: true, digits: 2 },
  { key: 'torque_peak_pct', label: 'Torque, peak', unit: '%', digits: 1 },
  { key: 'ms', label: 'Sensitivity peak Ms', unit: '', digits: 2 },
];

const METRIC_KEYS = new Set(['ferr_rms', 'ferr_peak', 'torque_peak_pct', 'ms', 'score']);

/** before/after may be {gains, metrics} or one flat object: accept both. */
export function splitSide(side: any): { gains: Record<string, number>; metrics: Metrics } {
  if (!side || typeof side !== 'object') return { gains: {}, metrics: {} };
  if (side.gains || side.metrics) return { gains: side.gains ?? {}, metrics: side.metrics ?? {} };
  const gains: Record<string, number> = {};
  const metrics: Metrics = {};
  for (const [k, v] of Object.entries(side)) {
    if (typeof v !== 'number') continue;
    if (METRIC_KEYS.has(k)) metrics[k] = v; else gains[k] = v;
  }
  return { gains, metrics };
}

export const STATUS_TEXT: Record<string, string> = {
  improved: 'Improved',
  margin_limited: 'Margin limited',
  no_change: 'No change',
  dry_run: 'Dry run',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

export const VERDICT_TEXT: Record<string, string> = {
  stable: 'Stable', ringing: 'Ringing', hf: 'High-frequency noise', fault: 'Fault',
};

export const PHASES = ['preflight', 'baseline', 'speed', 'notch', 'position', 'integral', 'feedforward', 'verify', 'finalize'];
export const PHASE_TEXT: Record<string, string> = {
  preflight: 'Preflight', baseline: 'Baseline', rescue: 'Rescue', speed: 'Speed gain', notch: 'Notch',
  position: 'Position gain', integral: 'Integral', feedforward: 'Feedforward', verify: 'Verify', finalize: 'Finalize',
};

export function phaseOfLabel(label: string): string {
  const p = label.replace(/_(\d+|settle|warmup|backoff)$/, '');
  return p in PHASE_TEXT ? p : label.split('_')[0];
}

export function clock(wall: number): string {
  const d = new Date(wall);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function dateTime(iso: string | undefined): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function duration(s: number): string {
  if (!Number.isFinite(s) || s < 0) return '--';
  const m = Math.floor(s / 60);
  const r = Math.round(s - m * 60);
  return m ? `${m} min ${String(r).padStart(2, '0')} s` : `${r} s`;
}

/** 1-2-5 step at or above `raw`. */
export function nice(raw: number): number {
  if (!(raw > 0) || !Number.isFinite(raw)) return 1;
  const e = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * e;
}

/** A stop reason from the core ("limit X neg", "user stop") in plain words. */
export function stopReason(r: string | undefined): string {
  const m = (r ?? '').match(/^limit (\S+) (neg|pos)$/);
  if (m) return `${m[1]} ${m[2] === 'neg' ? 'negative' : 'positive'} limit input tripped`;
  if (/^user/.test(r ?? '')) return 'Stop pressed';
  return r || 'no reason given';
}

/** Name of a drive input: the profile's own label when the service sends one. */
export function diLabel(labels: string[] | undefined, bit: number): string {
  return labels?.[bit] || `DI${bit + 1}`;
}

/**
 * How bad a worst-case cycle jitter is, against the cycle time. A quarter of
 * the cycle late is already visible in a trace; half means missed cycles.
 */
export function jitterLevel(worstUs: number, cycleUs: number): 'ok' | 'warn' | 'bad' {
  if (!(cycleUs > 0)) return 'ok';
  const r = worstUs / cycleUs;
  return r >= 0.5 ? 'bad' : r >= 0.25 ? 'warn' : 'ok';
}
