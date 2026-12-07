<script lang="ts">
  import { api, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { C } from '../lib/plot';
  import { clock, diLabel, jitterLevel, num, trim } from '../lib/fmt';
  import StripPlot from '../components/StripPlot.svelte';

  const _props: { arg?: string } = $props();

  let demoError = $state('');
  let held = $state<Record<string, boolean>>({});

  const setupOf = (name: string) => live.setup?.axes.find((a) => a.name === name);
  const bus = $derived(live.status?.bus);
  const bits = $derived(Math.max(5, ...live.axes.map((a) => a.di.length)));
  // Column heads use the drives' own input names when every drive agrees on them.
  const labelSets = $derived.by(() => { live.axisNames; return live.axes.map((a) => (a.di_labels ?? []).join('\u0000')); });
  const agree = $derived(labelSets.length > 0 && labelSets.every((l) => l && l === labelSets[0]));
  const mixed = $derived(!agree && labelSets.some((l) => l));
  const heads = $derived(Array.from({ length: bits }, (_, b) => diLabel(agree ? live.axes[0]?.di_labels : undefined, b)));

  async function press(axis: string, bit: number) {
    const k = `${axis}:${bit}`;
    const on = !held[k];
    try {
      await api.demoInput(axis, bit, on);
      held = { ...held, [k]: on };
      demoError = '';
    } catch (e) { demoError = msg(e); }
  }

  const lanes = [
    { name: 'WORST', unit: 'µs', color: C.ch1, ring: live.jitterMax, zero: 'bottom' as const },
    { name: 'RMS', unit: 'µs', color: C.ch2, ring: live.jitterRms, zero: 'bottom' as const },
  ];
  // one scale for both so they can be compared
  const scale = $derived.by(() => { live.status; let m = 0; for (let i = 0; i < live.jitterMax.n; i++) m = Math.max(m, live.jitterMax.at(i)); const raw = Math.max(m, 10) / 3.6; const e = 10 ** Math.floor(Math.log10(raw)); const f = raw / e; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * e; });
  const scaled = $derived(lanes.map((l) => ({ ...l, scale })));
</script>

<div class="page">
  <div class="page-head">
    <h1>Limits</h1>
    <p>Watch the end-stop inputs without moving anything. Press each switch by hand and check the right lamp lights.</p>
  </div>

  {#if !live.connected}
    <div class="empty"><p>No bus connected, so no inputs to watch.</p><a class="btn primary" href="#/connect">Go to Connect</a></div>
  {:else}
    <div class="cols">
      <section class="section">
        <h2>Inputs</h2>
        <table class="data inputs">
          <thead>
            <tr>
              <th>Axis</th>
              {#each heads as h}<th class="c num">{h}</th>{/each}
              <th class="c wide">Negative end</th><th class="c wide">Positive end</th>
            </tr>
          </thead>
          <tbody>
            {#each live.axes as a (a.name)}
              {@const s = setupOf(a.name)}
              <tr>
                <td class="nm">{a.name}</td>
                {#each Array(bits) as _, b}
                  {@const m = s?.limit_inputs.find((l) => l.bit === b)}
                  <td class="c bit" class:mapped={!!m}>
                    <span class="lamp big" class:on={a.di[b]} class:red={!!m}></span>
                    <div class="use">{m ? (m.label || (m.side === 'both' ? 'both ends' : m.side === 'neg' ? 'negative' : 'positive')) : mixed && a.di_labels?.[b] ? a.di_labels[b] : ' '}</div>
                  </td>
                {/each}
                <td class="c end" class:trip={a.limits.neg}>{a.limits.neg ? 'Tripped' : s?.limit_inputs.some((l) => l.side !== 'pos') ? 'clear' : 'no input'}</td>
                <td class="c end" class:trip={a.limits.pos}>{a.limits.pos ? 'Tripped' : s?.limit_inputs.some((l) => l.side !== 'neg') ? 'clear' : 'no input'}</td>
              </tr>
            {/each}
          </tbody>
        </table>
        <p class="small muted">Red lamps are inputs assigned as limits in Machine setup. Amber lamps are other inputs that are on.</p>

        {#if live.status?.demo}
          <div class="demo">
            <h3>Simulated switches</h3>
            <p class="small muted">This is synthetic data, so there is no switch to press. These stand in for a finger on the switch.</p>
            <div class="row">
              {#each live.axes as a}
                {#each setupOf(a.name)?.limit_inputs ?? [] as li}
                  {@const k = `${a.name}:${li.bit}`}
                  <button class="btn sm" aria-pressed={!!held[k]} class:held={held[k]} onclick={() => press(a.name, li.bit)}>
                    {held[k] ? 'Release' : 'Press'} {li.label || `${a.name} ${diLabel(a.di_labels, li.bit)}`}
                  </button>
                {/each}
              {/each}
            </div>
            {#if demoError}<p class="note error">{demoError}</p>{/if}
          </div>
        {/if}
      </section>

      <div class="right">
      <section class="section hist">
        <div class="section-head">
          <h2>Trip history</h2>
          <span class="spacer"></span>
          {#if live.trips.length}<button class="btn sm quiet" onclick={() => (live.trips = [])}>Clear list</button>{/if}
        </div>
        {#if !live.trips.length}
          <p class="muted">Nothing has tripped since this page was opened.</p>
        {:else}
          <div class="scroll">
            <table class="data">
              <tbody>
                {#each live.trips as t}
                  <tr class={t.kind} class:rel={t.kind === 'limit' && !t.active}>
                    <td class="num tm">{clock(t.wall)}</td><td>{t.text}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {/if}
      </section>
      <section class="section health">
        <div class="section-head">
          <h2>Bus timing</h2>
          {#if bus}
            <span class="kv">cycle <b class="num">{trim(bus.cycle_us, 0)}</b><span class="unit">&micro;s</span></span>
            {@const lvl = jitterLevel(bus.jitter_us_max, bus.cycle_us)}
            <span class="kv">worst jitter <b class="num">{num(bus.jitter_us_max, 1)}</b><span class="unit">&micro;s</span></span>
            {#if lvl !== 'ok'}<span class="tag {lvl}">{lvl === 'warn' ? 'over a quarter of the cycle' : 'over half the cycle'}</span>{/if}
            {#if bus.realtime === false}<span class="tag warn">not real-time</span>{/if}
            <span class="kv">RMS <b class="num">{num(bus.jitter_us_rms, 1)}</b><span class="unit">&micro;s</span></span>
            <span class="tag {bus.wkc_ok ? 'ok' : 'bad'}">working counter {bus.wkc_ok ? 'OK' : 'wrong'}</span>
            <span class="tag {bus.in_op ? 'ok' : 'bad'}">{bus.in_op ? 'all drives in OP' : 'not in OP'}</span>
          {/if}
        </div>
        <div class="screen strip"><StripPlot lanes={scaled} seconds={60} label="Cycle jitter over the last minute" /></div>
        <p class="small muted">Jitter is how far each cycle lands from its slot. Tens of microseconds on a 1000 &micro;s cycle is healthy. Hundreds mean the PC is not keeping real time.</p>
      </section>
      </div>
    </div>

  {/if}
</div>

<style>
  .cols { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(320px, 1fr); gap: 28px; align-items: start; }
  .right { display: grid; gap: 16px; min-width: 0; }
  .inputs { table-layout: fixed; }
  .inputs th:first-child { width: 70px; }
  .inputs th.c, .inputs td.c { text-align: center; }
  .inputs th.wide { width: 17%; }
  .inputs td { padding-top: 7px; padding-bottom: 5px; }
  .nm { font-size: 30px; font-weight: 600; line-height: 1; }
  .lamp.big { width: 20px; height: 20px; }
  .bit .use { font-size: 12.5px; color: var(--ink-2); line-height: 1.1; margin-top: 2px; white-space: nowrap; }
  .bit.mapped { background: var(--well); }
  .end { font-weight: 600; color: var(--ink-3); white-space: nowrap; }
  .end.trip { background: var(--stop); color: #fff; font-size: 17px; }
  .demo { margin-top: 12px; padding: 10px 12px; border: 1px dashed var(--edge); border-radius: var(--r); display: grid; gap: 6px; }
  .held { background: var(--ink); color: #fff; border-color: var(--ink); }
  .held:hover:not(:disabled) { background: var(--ink-2); }
  .scroll { max-height: 172px; overflow: auto; }
  .tm { width: 84px; font-size: 13.5px; color: var(--ink-2); }
  tr.stop td { font-weight: 600; color: var(--stop-deep); }
  tr.rel td { color: var(--ink-3); }
  .health .section-head { gap: 6px 14px; flex-wrap: wrap; }
  .kv { font-size: 15px; color: var(--ink-2); white-space: nowrap; }
  .kv b { color: var(--ink); font-weight: 700; font-size: 14.5px; }
  .strip { height: clamp(170px, calc(100vh - 640px), 300px); margin-bottom: 6px; }
  @media (max-width: 1500px) {
    .cols { gap: 20px; }
    .inputs td { padding-top: 4px; padding-bottom: 3px; }
  }
</style>
