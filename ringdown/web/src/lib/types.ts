// Shapes from ringdown/ARCHITECTURE.md and ringdown/ringdown/contracts.py.
// Fields the contract does not promise are optional here and the UI copes
// without them.

export type Unit = 'mm' | 'deg';
export type Side = 'neg' | 'pos' | 'both';
export type Verdict = 'stable' | 'ringing' | 'hf' | 'fault';

export interface NetInterface { name: string; description: string; mac?: string; is_sim?: boolean }

export interface Slave {
  position: number; name: string; vendor_id: number; product_code: number; revision: number;
  serial: number; has_dc: boolean; state: string; profile_id?: string; profile_name?: string;
  tunable?: boolean; di_labels?: string[];
}

export interface LimitInput { bit: number; active_high: boolean; side: Side; label: string }

export interface AxisSetup {
  name: string; slave: number; unit: Unit; counts_per_unit: number; direction: number;
  travel_neg: number; travel_pos: number; max_vel: number; max_accel: number; max_jerk: number;
  vertical: boolean; limit_inputs: LimitInput[]; ferr_trip: number; stimulus: Record<string, number>;
}

export interface MachineSetup { name: string; interface: string; cycle_us: number; axes: AxisSetup[]; source: string }

export interface AxisState {
  name: string; slave: number; armed: boolean; enabled: boolean; fault: boolean;
  pos: number; origin: number; cmd: number; vel: number; torque_pct: number; ferr: number;
  di: boolean[]; limits: { neg: boolean; pos: boolean }; travel: [number, number];
  busy: boolean; error: string; unit?: Unit;
  // Sent by the real service; the UI copes without them.
  profile_id?: string; profile_name?: string; tunable?: boolean; di_labels?: string[];
}

export interface BusState {
  in_op: boolean; cycle_us: number; wkc_ok: boolean; jitter_us_max: number; jitter_us_rms: number;
  stop_latched: boolean; stop_reason: string;
  realtime?: boolean; // false when the cycle loop could not get real-time scheduling
}

export interface StateEvent {
  type: 'state'; t: number; connected: boolean; sim: boolean; demo?: boolean; interface: string;
  backend?: string; fallback?: boolean; fallback_reason?: string;
  bus: BusState; axes: AxisState[];
  tune: { running: boolean; run_id: string; phase: string; axis: string };
}

export interface Metrics { ferr_rms?: number; ferr_peak?: number; torque_peak_pct?: number; ms?: number; score?: number; [k: string]: number | undefined }
export interface Trace { dt: number; cmd: number[]; ferr: number[]; torque_pct: number[] }
export interface Spectrum { freq_hz: number[]; amp: number[] }

export interface Measurement {
  type?: string; run_id?: string; axis: string; label: string; verdict: Verdict; why?: string;
  gains: Record<string, number>; metrics: Metrics;
  resonance: { freq_hz: number; prominence: number } | null;
  trace: Trace; spectrum: Spectrum; t?: number;
  phase?: string; // added by the UI from the progress events
}

export interface Progress { axis: string; phase: string; message: string; step: number; of: number; t?: number }

export interface SideSummary { gains: Record<string, number>; metrics: Metrics }
export interface AxisSummary { before: any; after: any; notes?: string[]; status?: string }

export interface TuneRequest {
  axes: string[]; mode: 'sequential' | 'simultaneous';
  profile: 'conservative' | 'balanced' | 'aggressive'; dry_run: boolean; options: Record<string, any>;
}

export interface RunSummary {
  run_id: string; started?: string; finished?: string; status?: string; axes?: string[];
  mode?: string; profile?: string; dry_run?: boolean; summary?: Record<string, AxisSummary>;
  request?: TuneRequest; machine?: string;
}
export interface RunDetail extends RunSummary { events?: any[]; measurements?: Measurement[] }

export interface ParamSchema { key: string; label: string; unit: string; min: number; max: number; group: string; writable: boolean; help: string }
export interface Backup { id: string; created: string; label: string }

export interface LogLine { t: number; wall: number; level: string; message: string }
export interface Trip { wall: number; kind: 'limit' | 'stop'; text: string; active?: boolean }
