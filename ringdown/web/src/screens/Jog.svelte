<script lang="ts">
  import { api, measurementsOf, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { C } from '../lib/plot';
  import { VERDICT_TEXT, errUnit, num, posDigits, trim, unitLabel } from '../lib/fmt';
  import TravelBar from '../components/TravelBar.svelte';
  import StripPlot from '../components/StripPlot.svelte';
  import TracePlot from '../components/TracePlot.svelte';
  import type { AxisState, Measurement } from '../lib/types';

  const _props: { arg?: string } = $props();

  const STEPS = [0.01, 0.1, 1, 10];
  const SPEEDS = [{ pct: 2, label: 'Creep' }, { pct: 10, label: 'Slow' }, { pct: 40, label: 'Fast' }];

  let step = $state(1);
  let speedPct = $state(10);
  let errors = $state<Record<string, string>>({});
  let pending = $state<Record<string, boolean>>({});
  let watch = $state('');
  let testing = $state(false);
  let testError = $state('');
  let result = $state.raw<Measurement | null>(null);

  const axes = $derived(live.axes);
  const watched = $derived(axes.find((a) => a.name === watch) ?? axes.find((a) => a.armed) ?? axes[0]);
  const wu = $derived(watched ? live.unitOf(watched.name) : 'mm');
  const blocked = $derived(live.stopLatched || live.tuning);
  const setupOf = (name: string) => live.setup?.axes.find((a) => a.name === name);

  async function act(name: string, fn: () => Promise<unknown>) {
    pending = { ...pending, [name]: true };
    try {
      await fn();
      errors = { ...errors, [name]: '' };
    } catch (e) {
      errors = { ...errors, [name]: msg(e) };
    } finally {
      pending = { ...pending, [name]: false };
    }
  }

  const arm = (a: AxisState) => act(a.name, () => (a.armed ? api.disarm(a.name) : api.arm(a.name)));
  function jog(a: AxisState, dir: number) {
    const max = setupOf(a.name)?.max_vel;
    return act(a.name, () => api.jog(a.name, dir * step, max ? (max * speedPct) / 100 : undefined));
  }
  async function armAll(on: boolean) {
    for (const a of axes) if (a.armed !== on) await act(a.name, () => (on ? api.arm(a.name) : api.disarm(a.name)));
  }

  const stim = $derived(watched ? setupOf(watched.name)?.stimulus : undefined);

  async function testMove() {
    if (!watched) return;
    testing = true; testError = '';
    try {
      const ms = measurementsOf(await api.testMove([watched.name]));
      result = ms.find((m) => m.axis === watched.name) ?? ms[0] ?? null;
      if (!result) testError = 'The test move returned no measurement.';
    } catch (e) { testError = msg(e); } finally { testing = false; }
  }

  const lanes = $derived(watched ? [
    { name: 'ERR', unit: errUnit(wu), color: C.ch2, ring: live.scope[watched.name]?.ferr, k: 1000 },
    { name: 'TRQ', unit: '%', color: C.ch3, ring: live.scope[watched.name]?.torque },
  ] : []);
  const seconds = $derived(watched && live.scope[watched.name] ? live.scope[watched.name].ferr.data.length * live.scope[watched.name].dt : 12);
</script>

<div class="page">
  <div class="page-head">
    <h1>Jog</h1>
    <p>Arming enables the drive and makes the current position zero. Moves stay inside the travel window.</p>
  </div>

  {#if !live.connected}
    <div class="empty">
      <p>No bus connected, so there is nothing to arm.</p>
      <a class="btn primary" href="#/connect">Go to Connect</a>
    </div>
  {:else}
    <div class="cols">
      <section class="section">
        <div class="section-head">
          <h2>Axes</h2>
          <span class="spacer"></span>
          <span class="label">Step</span>
          <div class="seg" role="group" aria-label="Jog step">
            {#each STEPS as s}<button class="num" aria-pressed={step === s} onclick={() => (step = s)}>{s}</button>{/each}
          </div>
          <span class="label">Speed</span>
          <div class="seg" role="group" aria-label="Jog speed">
            {#each SPEEDS as s}<button aria-pressed={speedPct === s.pct} onclick={() => (speedPct = s.pct)} title="{s.pct} % of the axis maximum">{s.label}</button>{/each}
          </div>
        </div>

        {#each axes as a (a.name)}
          {@const u = live.unitOf(a.name)}
          {@const rel = a.pos - a.origin}
          {@const max = setupOf(a.name)?.max_vel}
          <div class="axis" class:armed={a.armed}>
            <div class="id">
              <span class="nm">{a.name}</span>
              <button class="btn arm" class:primary={!a.armed} onclick={() => arm(a)}
                disabled={pending[a.name] || (!a.armed && live.stopLatched) || (a.armed && (a.busy || live.tuning))}>
                {a.armed ? 'Disarm' : 'Arm'}
              </button>
            </div>
            <div class="where">
              <div class="pos num" class:off={!a.armed}>
                {a.armed ? num(rel, posDigits(u), true) : '--'}<span class="unit">{unitLabel(u)} from origin</span>
              </div>
              <TravelBar travel={a.travel} rel={a.armed ? rel : 0} unit={u} limits={a.limits} live={a.armed} />
            </div>
            <div class="jog">
              <button class="btn big num" onclick={() => jog(a, -1)} disabled={!a.armed || blocked || pending[a.name]}
                aria-label="Jog {a.name} negative by {step} {unitLabel(u)}">&minus;{step}</button>
              <button class="btn big num" onclick={() => jog(a, 1)} disabled={!a.armed || blocked || pending[a.name]}
                aria-label="Jog {a.name} positive by {step} {unitLabel(u)}">+{step}</button>
              <span class="spd small muted num">{max ? trim((max * speedPct) / 100, 1) : '--'} {unitLabel(u)}/s</span>
            </div>
            {#if errors[a.name] || a.error || a.fault}
              <p class="note error msg">
                <span>{errors[a.name] || a.error || 'Drive fault'}</span><span class="spacer"></span>
                {#if errors[a.name]}<button class="btn sm quiet" onclick={() => (errors = { ...errors, [a.name]: '' })}>Dismiss</button>{/if}
              </p>
            {/if}
          </div>
        {/each}

        <div class="row all">
          <button class="btn" onclick={() => armAll(true)} disabled={live.stopLatched || axes.every((a) => a.armed)}>Arm all</button>
          <button class="btn" onclick={() => armAll(false)} disabled={live.tuning || !axes.some((a) => a.armed)}>Disarm all</button>
          <span class="small muted">Limit inputs block motion toward the switch. A tripped input latches a stop.</span>
        </div>
      </section>

      <section class="section side">
        <div class="section-head">
          <h2>Live</h2>
          <span class="spacer"></span>
          <div class="seg" role="group" aria-label="Axis to watch">
            {#each axes as a}<button aria-pressed={watched?.name === a.name} onclick={() => { watch = a.name; result = null; testError = ''; }}>{a.name}</button>{/each}
          </div>
        </div>
        <div class="screen scope"><StripPlot {lanes} {seconds} stacked label="Live following error and torque" /></div>

        <div class="test">
          <div class="grow">
            <h3>Test move</h3>
            <p class="small muted">
              {#if stim?.stroke}
                {watched?.name} travels +{trim(stim.stroke, 3)} {unitLabel(wu)} and back{#if stim.cycles}, {stim.cycles} times{/if}{#if stim.feed}, at {trim(stim.feed, 0)} {unitLabel(wu)}/min{/if}. Gains are not changed.
              {:else}
                {watched?.name} makes one tuning stroke with the gains as they are. Nothing is written.
              {/if}
            </p>
          </div>
          <button class="btn" onclick={testMove} disabled={!watched?.armed || blocked || testing || watched?.busy}>
            {testing ? 'Moving…' : `Run test move on ${watched?.name ?? ''}`}
          </button>
        </div>
        {#if testError}<p class="note error">{testError}</p>{/if}
        {#if !watched?.armed}<p class="small muted">Arm {watched?.name} to run a test move.</p>{/if}
        {#if result}
          <div class="res">
            <span class="tag {result.verdict === 'stable' ? 'ok' : 'bad'}">{VERDICT_TEXT[result.verdict] ?? result.verdict}</span>
            <span>peak <span class="num">{num((result.metrics.ferr_peak ?? NaN) * 1000, 1)}</span><span class="unit">{errUnit(wu)}</span></span>
            <span>RMS <span class="num">{num((result.metrics.ferr_rms ?? NaN) * 1000, 2)}</span><span class="unit">{errUnit(wu)}</span></span>
            <span>torque <span class="num">{num(result.metrics.torque_peak_pct, 1)}</span><span class="unit">%</span></span>
            <span>Ms <span class="num">{num(result.metrics.ms, 2)}</span></span>
          </div>
          <div class="screen trace"><TracePlot trace={result.trace} unit={wu} caption={result.axis} /></div>
        {/if}
      </section>
    </div>
  {/if}
</div>

<style>
  .cols { display: grid; grid-template-columns: minmax(0, 1fr) minmax(420px, 0.82fr); gap: 28px; align-items: start; }
  .axis {
    display: grid; grid-template-columns: 138px minmax(0, 1fr) auto; column-gap: 20px; align-items: center;
    padding: 12px 0 11px; border-bottom: 1px solid var(--rule);
  }
  .id { display: flex; align-items: center; gap: 12px; }
  .id .nm { font-size: 40px; font-weight: 600; line-height: 1; width: 36px; }
  .arm { min-width: 84px; }
  .where { display: grid; gap: 7px; min-width: 0; }
  .pos { font-size: 26px; line-height: 1; white-space: pre; }
  .pos.off { color: var(--ink-3); }
  .pos .unit { font-family: var(--sans); font-size: 14px; }
  .jog { display: grid; grid-template-columns: 82px 82px; gap: 6px; }
  .jog .btn { padding: 0; font-size: 16px; min-height: 48px; }
  .spd { grid-column: 1 / -1; text-align: center; font-size: 12px; }
  .msg { grid-column: 1 / -1; margin-top: 8px; align-items: center; }
  .all { margin-top: 12px; }

  .side { display: grid; gap: 10px; }
  .side .section-head { margin: 0; }
  .scope { height: 210px; }
  .trace { height: 230px; }
  .test { display: flex; align-items: center; gap: 14px; padding-top: 10px; border-top: 1px solid var(--rule); }
  .res { display: flex; flex-wrap: wrap; gap: 4px 16px; align-items: center; font-size: 15px; }

  @media (max-width: 1500px) {
    .cols { grid-template-columns: minmax(0, 1fr) 400px; gap: 20px; }
    .axis { grid-template-columns: 124px minmax(0, 1fr) auto; column-gap: 14px; padding: 9px 0 8px; }
    .id .nm { font-size: 34px; width: 30px; }
    .jog { grid-template-columns: 70px 70px; }
    .jog .btn { min-height: 44px; }
    .scope { height: 180px; }
    .trace { height: 200px; }
  }
</style>
