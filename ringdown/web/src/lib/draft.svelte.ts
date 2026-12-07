// Work in progress that should survive moving between screens.
import type { MachineSetup, Slave, TuneRequest } from './types';

class SetupDraft {
  draft = $state<MachineSetup | null>(null);
  saved = $state(''); // JSON of what the server has
  warnings = $state<string[]>([]);
  error = $state('');
  savedNote = $state('');
  importNotes = $state<string[]>([]);
  selected = $state(0);

  get dirty() { return !!this.draft && JSON.stringify(this.draft) !== this.saved; }

  load(setup: MachineSetup) {
    this.saved = JSON.stringify(setup);
    this.draft = JSON.parse(this.saved);
    if (this.selected >= setup.axes.length) this.selected = 0;
  }
}
export const setupDraft = new SetupDraft();

class TuneConfig {
  axes = $state<string[]>([]);
  mode = $state<TuneRequest['mode']>('sequential');
  profile = $state<TuneRequest['profile']>('balanced');
  dryRun = $state(false);
  margin = $state<number | null>(null);
  repeats = $state<number | null>(null);
  msMax = $state<number | null>(null);
  noNotch = $state(false);
  noFf = $state(false);

  request(): TuneRequest {
    const options: Record<string, any> = {};
    if (this.margin) options.margin = this.margin;
    if (this.repeats) options.repeats = this.repeats;
    if (this.msMax) options.ms_max = this.msMax;
    if (this.noNotch) options.no_notch = true;
    if (this.noFf) options.no_ff = true;
    return { axes: [...this.axes], mode: this.mode, profile: this.profile, dry_run: this.dryRun, options };
  }
}
export const tuneCfg = new TuneConfig();

/** Last bus scan, kept so the Connect screen still shows it after a visit elsewhere. */
export const scanCache = $state<{ iface: string; slaves: Slave[] | null }>({ iface: '', slaves: null });

export const AXIS_NAMES = ['X', 'Y', 'Z', 'A', 'B', 'C', 'U', 'V', 'W'];

export function blankAxis(name: string, slave: number) {
  return {
    name, slave, unit: 'mm' as const, counts_per_unit: 13107.2, direction: 1,
    travel_neg: 10, travel_pos: 10, max_vel: 100, max_accel: 2000, max_jerk: 50000,
    vertical: false, limit_inputs: [], ferr_trip: 0.5, stimulus: {},
  };
}
