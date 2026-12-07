import type { Backup, MachineSetup, Measurement, NetInterface, ParamSchema, RunDetail, RunSummary, Slave, StateEvent, TuneRequest } from './types';

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError('The Ringdown server is not answering. Is it still running?', 0);
  }
  let data: any = null;
  try { data = await resp.json(); } catch { /* empty or not JSON */ }
  if (!resp.ok) throw new ApiError(data?.error ?? `${method} ${path} failed (${resp.status})`, resp.status);
  return data as T;
}

const ax = (axis: string) => `/api/axes/${encodeURIComponent(axis)}`;

export const api = {
  interfaces: () => call<NetInterface[]>('GET', '/api/interfaces'),
  scan: (iface: string) => call<Slave[]>('POST', '/api/scan', { interface: iface }),
  connect: (setup?: MachineSetup) => call<StateEvent>('POST', '/api/connect', setup),
  disconnect: () => call<StateEvent>('POST', '/api/disconnect'),
  status: () => call<StateEvent>('GET', '/api/status'),
  getSetup: () => call<MachineSetup>('GET', '/api/setup'),
  putSetup: (s: MachineSetup) => call<{ setup: MachineSetup; warnings: string[] }>('PUT', '/api/setup', s),
  importLinuxcnc: (ini_path: string) => call<MachineSetup>('POST', '/api/import/linuxcnc', { ini_path }),
  arm: (a: string) => call('POST', `${ax(a)}/arm`),
  disarm: (a: string) => call('POST', `${ax(a)}/disarm`),
  jog: (a: string, distance: number, speed?: number) => call('POST', `${ax(a)}/jog`, { distance, speed }),
  stop: () => call('POST', '/api/stop'),
  clearStop: () => call('POST', '/api/clear_stop'),
  params: (a: string) => call<{ params: Record<string, number>; schema: ParamSchema[] }>('GET', `${ax(a)}/params`),
  writeParams: (a: string, values: Record<string, number>) =>
    call<{ params: Record<string, number>; backup_id: string }>('PUT', `${ax(a)}/params`, { values }),
  backups: (a: string) => call<Backup[]>('GET', `${ax(a)}/backups`),
  restore: (a: string, id: string) => call('POST', `${ax(a)}/backups/${encodeURIComponent(id)}/restore`),
  tune: (req: TuneRequest) => call<{ run_id: string }>('POST', '/api/tune', req),
  cancelTune: () => call('POST', '/api/tune/cancel'),
  runs: () => call<RunSummary[]>('GET', '/api/runs'),
  run: (id: string) => call<RunDetail>('GET', `/api/runs/${encodeURIComponent(id)}`),
  testMove: (axes: string[]) => call<any>('POST', '/api/test_move', { axes }),
  demoInput: (axis: string, bit: number, active: boolean) => call('POST', '/api/demo/input', { axis, bit, active }),
};

/** test_move's result shape is loosely specified: accept the likely forms. */
export function measurementsOf(resp: any): Measurement[] {
  if (!resp) return [];
  if (Array.isArray(resp)) return resp;
  if (Array.isArray(resp.measurements)) return resp.measurements;
  if (resp.trace) return [resp];
  return Object.entries(resp)
    .filter(([, v]: any) => v && typeof v === 'object' && v.trace)
    .map(([k, v]: any) => ({ axis: k, ...v }));
}

export const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));
