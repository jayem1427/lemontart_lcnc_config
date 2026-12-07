<script lang="ts">
  // The measurement views shared by a live run and a stored one: gain ladder,
  // the selected move's trace, its spectrum, and a fourth cell the caller fills.
  import type { Snippet } from 'svelte';
  import LadderPlot from './LadderPlot.svelte';
  import TracePlot from './TracePlot.svelte';
  import SpectrumPlot from './SpectrumPlot.svelte';
  import { PHASE_TEXT, VERDICT_TEXT, errUnit, num, phaseOfLabel } from '../lib/fmt';
  import type { Measurement, Unit } from '../lib/types';

  let { measurements, axes, unitOf, picked = $bindable(null), aside, asideTitle = '' }: {
    measurements: Measurement[]; axes: string[]; unitOf: (axis: string) => Unit;
    picked?: { axis: string; label: string } | null; aside?: Snippet; asideTitle?: string;
  } = $props();

  const LADDERS = ['speed', 'position', 'integral', 'feedforward'];
  const ladderOf = (m: Measurement) => {
    const p = m.phase ?? phaseOfLabel(m.label);
    return p === 'notch' || p === 'rescue' ? 'speed' : p;
  };

  let pinAxis = $state('');
  let pinPhase = $state('');

  const latest = $derived(measurements[measurements.length - 1]);
  const axis = $derived(picked?.axis ?? (pinAxis && axes.includes(pinAxis) ? pinAxis : latest?.axis ?? axes[0] ?? ''));
  const mine = $derived(measurements.filter((m) => m.axis === axis));
  const phases = $derived(LADDERS.filter((p) => mine.some((m) => ladderOf(m) === p)));
  const current = $derived(
    (picked && mine.find((m) => m.label === picked!.label)) || mine[mine.length - 1] || null,
  );
  const phase = $derived.by(() => {
    if (pinPhase && (phases.includes(pinPhase) || pinPhase === 'baseline')) return pinPhase;
    const p = current ? ladderOf(current) : '';
    if (phases.includes(p)) return p;
    return phases[phases.length - 1] ?? 'baseline';
  });
  const steps = $derived(mine.filter((m) => (phase === 'baseline' ? /^baseline/.test(m.label) : ladderOf(m) === phase)));
  const baselines = $derived(mine.filter((m) => /^baseline_\d+$/.test(m.label)));
  const baseScore = $derived(baselines.length ? baselines.reduce((s, m) => s + (m.metrics.score ?? 0), 0) / baselines.length : undefined);
  const ghost = $derived(baselines.length && current && !/^baseline/.test(current.label) ? baselines[baselines.length - 1].trace : null);
  const u = $derived(unitOf(axis));
  // The service reports the largest spectral peak on every move. It is a
  // resonance only when the engine judged the move unstable.
  const judged = $derived(current?.verdict === 'ringing' || current?.verdict === 'hf');

  function pickAxis(a: string) { pinAxis = a; pinPhase = ''; picked = null; }
  function pickPhase(p: string) { pinPhase = p; picked = null; }
  function follow() { pinAxis = ''; pinPhase = ''; picked = null; }
</script>

<div class="grid">
  <section class="cell">
    <div class="head">
      <h2>Gain ladder</h2>
      {#if axes.length > 1}
        <div class="seg" role="group" aria-label="Axis">
          {#each axes as a}<button aria-pressed={axis === a} onclick={() => pickAxis(a)}>{a}</button>{/each}
        </div>
      {/if}
      <div class="seg" role="group" aria-label="Phase">
        <button aria-pressed={phase === 'baseline'} onclick={() => pickPhase('baseline')}>Baseline</button>
        {#each phases as p}<button aria-pressed={phase === p} onclick={() => pickPhase(p)}>{PHASE_TEXT[p].replace(' gain', '')}</button>{/each}
      </div>
      <span class="spacer"></span>
      {#if picked || pinAxis || pinPhase}<button class="btn sm quiet" onclick={follow}>Show latest</button>{/if}
    </div>
    <div class="screen plot">
      <LadderPlot {steps} baseline={baseScore} start={phase === 'baseline' ? undefined : mine[0]?.gains} unit={u} selected={current?.label ?? ''} onpick={(m) => (picked = { axis: m.axis, label: m.label })} />
    </div>
    <div class="legend" aria-label="Verdicts">
      <span><i class="mk stable"></i>stable</span>
      <span><i class="mk ringing"></i>ringing</span>
      <span><i class="mk hf"></i>high-frequency noise</span>
      <span><i class="mk fault"></i>fault</span>
      <span class="muted">Lower score is better. Click a step, or use the arrow keys, to see its move.</span>
    </div>
  </section>

  <section class="cell">
    <div class="head">
      <h2>Move</h2>
      {#if current}
        <span class="num lbl">{current.axis} {current.label}</span>
        <span class="verdict {current.verdict}" title={current.why || undefined}>{VERDICT_TEXT[current.verdict] ?? current.verdict}</span>
        <span class="spacer"></span>
        <span class="m">score <b class="num">{num((current.metrics.score ?? NaN) * 1000, 1)}</b></span>
        <span class="m">peak <b class="num">{num((current.metrics.ferr_peak ?? NaN) * 1000, 1)}</b></span>
        <span class="m">RMS <b class="num">{num((current.metrics.ferr_rms ?? NaN) * 1000, 2)}</b><span class="unit">{errUnit(u)}</span></span>
        <span class="m">torque <b class="num">{num(current.metrics.torque_peak_pct, 0)}</b><span class="unit">%</span></span>
        <span class="m">Ms <b class="num">{num(current.metrics.ms, 2)}</b></span>
      {/if}
    </div>
    <div class="screen plot"><TracePlot trace={current?.trace ?? null} {ghost} unit={u} /></div>
  </section>

  <section class="cell">
    <div class="head"><h2>{asideTitle}</h2></div>
    <div class="aside">{#if aside}{@render aside()}{/if}</div>
  </section>

  <section class="cell">
    <div class="head">
      <h2>Spectrum of the following error</h2>
      <span class="spacer"></span>
      {#if current?.resonance && judged}
        <span class="m">resonance <b class="num">{num(current.resonance.freq_hz, 1)}</b><span class="unit">Hz</span></span>
      {:else if current?.resonance}
        <span class="m" title="The move was judged stable, so this peak is not treated as a resonance. It is often the test move itself.">no resonance; largest peak <b class="num">{num(current.resonance.freq_hz, 1)}</b><span class="unit">Hz</span></span>
      {:else if current}
        <span class="m muted">no resonance found</span>
      {/if}
    </div>
    <div class="screen plot"><SpectrumPlot spectrum={current?.spectrum ?? null} resonance={current?.resonance ?? null} {judged} gains={current?.gains ?? {}} unit={u} /></div>
  </section>
</div>

<style>
  .grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 12px 20px; }
  .cell { min-width: 0; display: grid; grid-template-rows: auto var(--plot-h, 250px) auto; gap: 6px; align-content: start; }
  .head { display: flex; align-items: center; gap: 10px; min-height: 34px; border-top: 2px solid var(--ink); padding-top: 6px; white-space: nowrap; overflow: hidden; }
  .head .spacer { flex: 1; min-width: 0; }
  .head .seg button { min-height: 26px; padding: 0 9px; font-size: 14px; }
  .plot { min-height: 0; overflow: hidden; }
  .aside { min-height: 0; overflow: auto; }
  .lbl { font-size: 13.5px; }
  .m { font-size: 14.5px; color: var(--ink-2); }
  .m b { font-weight: 700; color: var(--ink); font-size: 13.5px; }
  .m .unit { margin-left: 3px; }
  .verdict { font-weight: 600; font-size: 14.5px; padding: 0 7px; border-radius: 2px; line-height: 21px; background: var(--screen); }
  .verdict.stable { color: var(--v-stable); } .verdict.ringing { color: var(--v-ringing); }
  .verdict.hf { color: var(--v-hf); } .verdict.fault { color: var(--v-fault); }
  .legend { display: flex; flex-wrap: wrap; gap: 2px 14px; font-size: 14px; color: var(--ink-2); align-items: center; }
  .legend span { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
  .mk { width: 12px; height: 12px; display: inline-block; background: var(--screen); position: relative; border-radius: 2px; }
  .mk::after { content: ''; position: absolute; inset: 2px; }
  .mk.stable::after { background: var(--v-stable); border-radius: 50%; }
  .mk.ringing::after { background: var(--v-ringing); clip-path: polygon(50% 0, 100% 100%, 0 100%); }
  .mk.hf::after { background: var(--v-hf); clip-path: polygon(50% 0, 100% 50%, 50% 100%, 0 50%); }
  .mk.fault::after { background: var(--v-fault); clip-path: polygon(0 15%, 15% 0, 50% 35%, 85% 0, 100% 15%, 65% 50%, 100% 85%, 85% 100%, 50% 65%, 15% 100%, 0 85%, 35% 50%); }
  @media (max-width: 1500px) {
    .grid { gap: 8px 14px; }
    .m { font-size: 13.5px; }
    .head { gap: 7px; }
  }
</style>
