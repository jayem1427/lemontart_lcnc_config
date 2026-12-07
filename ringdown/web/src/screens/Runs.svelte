<script lang="ts">
  import { api, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { STATUS_TEXT, VERDICT_TEXT, dateTime, num, phaseOfLabel } from '../lib/fmt';
  import RunCharts from '../components/RunCharts.svelte';
  import SummaryTable from '../components/SummaryTable.svelte';
  import type { Measurement, RunDetail, RunSummary, Unit } from '../lib/types';

  let { arg = '' }: { arg?: string } = $props();

  let runs = $state.raw<RunSummary[] | null>(null);
  let listError = $state('');
  let detail = $state.raw<RunDetail | null>(null);
  let detailError = $state('');
  let loadingId = $state('');
  let picked = $state<{ axis: string; label: string } | null>(null);

  const statusClass = (s?: string) => (s === 'improved' ? 'ok' : s === 'failed' ? 'bad' : s === 'margin_limited' || s === 'cancelled' ? 'warn' : 'info');

  async function loadList() {
    try { runs = await api.runs(); listError = ''; } catch (e) { listError = msg(e); }
  }
  async function open(id: string) {
    if (!id) return;
    loadingId = id; detailError = ''; picked = null;
    try { detail = await api.run(id); } catch (e) { detail = null; detailError = msg(e); } finally { loadingId = ''; }
  }

  $effect(() => { live.tuneDone; loadList(); });
  $effect(() => {
    const id = arg || (runs?.[0]?.run_id ?? '');
    if (id && id !== detail?.run_id && id !== loadingId && !detailError) open(id);
  });

  const selectedId = $derived(arg || detail?.run_id || '');

  // Stored runs may give measurements directly or only as journal events.
  const measurements = $derived.by((): Measurement[] => {
    if (!detail) return [];
    const list: any[] = detail.measurements?.length ? detail.measurements : (detail.events ?? []).filter((e) => e?.type === 'tune.measurement');
    let phase: Record<string, string> = {};
    const byEvents = !!detail.events?.length;
    if (!byEvents) return list.map((m) => ({ ...m, phase: phaseOfLabel(m.label ?? '') }));
    const out: Measurement[] = [];
    for (const e of detail.events!) {
      if (e?.type === 'tune.progress') phase[e.axis] = e.phase;
      else if (e?.type === 'tune.measurement') out.push({ ...e, phase: phase[e.axis] ?? phaseOfLabel(e.label ?? '') });
    }
    return out;
  });
  const axes = $derived(detail?.axes ?? [...new Set(measurements.map((m) => m.axis))]);
  const unitOf = (a: string): Unit => live.unitOf(a);
</script>

<div class="page">
  <div class="page-head">
    <h1>Runs</h1>
    <p>Every tune run is kept, including failed and cancelled ones.</p>
  </div>
  {#if listError}<p class="note error">{listError}</p>{/if}

  <div class="cols">
    <section class="section list">
      <h2>History</h2>
      {#if runs && !runs.length}
        <div class="empty"><p>No runs yet.</p><a class="btn" href="#/tune">Set up a tune</a></div>
      {:else if runs}
        <table class="data">
          <thead><tr><th>Started</th><th>Axes</th><th>Result</th></tr></thead>
          <tbody>
            {#each runs as r (r.run_id)}
              <tr class="pick" aria-selected={selectedId === r.run_id} onclick={() => (location.hash = `#/runs/${encodeURIComponent(r.run_id)}`)}>
                <td>
                  <a class="num when" href="#/runs/{encodeURIComponent(r.run_id)}">{dateTime(r.started)}</a>
                  <div class="small muted">{r.profile ?? ''}{r.mode === 'simultaneous' ? ', together' : ''}</div>
                </td>
                <td class="ax">{(r.axes ?? []).join(' ')}</td>
                <td><span class="tag {statusClass(r.status)}">{STATUS_TEXT[r.status ?? ''] ?? r.status ?? 'unknown'}</span></td>
              </tr>
            {/each}
          </tbody>
        </table>
      {/if}
    </section>

    <div class="detail">
      {#if detailError}
        <p class="note error">{detailError}</p>
      {:else if !detail}
        <p class="empty">{loadingId ? 'Reading the run.' : 'Pick a run to see what it measured.'}</p>
      {:else}
        <section class="section">
          <div class="section-head">
            <h2>Run <span class="num rid">{detail.run_id}</span></h2>
            <span class="tag {statusClass(detail.status)}">{STATUS_TEXT[detail.status ?? ''] ?? detail.status}</span>
            <span class="muted small">
              {dateTime(detail.started)}{detail.machine ? `, ${detail.machine}` : ''}{detail.profile ? `, ${detail.profile} profile` : ''}{detail.mode === 'simultaneous' ? ', axes together' : ''}
            </span>
          </div>
          {#if detail.summary && Object.keys(detail.summary).length}
            <SummaryTable summary={detail.summary} {unitOf} order={axes} />
          {:else}
            <p class="muted">This run has no before and after summary.</p>
          {/if}
        </section>

        {#if measurements.length}
          <RunCharts {measurements} {axes} {unitOf} bind:picked asideTitle="Measurements">
            {#snippet aside()}
              <table class="data meas">
                <thead><tr><th>Axis</th><th>Step</th><th>Verdict</th><th class="r">Score</th><th class="r">Ms</th></tr></thead>
                <tbody>
                  {#each measurements as m}
                    <tr class="pick" tabindex="0" aria-selected={picked?.axis === m.axis && picked?.label === m.label}
                      onclick={() => (picked = { axis: m.axis, label: m.label })}
                      onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); picked = { axis: m.axis, label: m.label }; } }}>
                      <td>{m.axis}</td>
                      <td class="num">{m.label}</td>
                      <td class="v {m.verdict}">{VERDICT_TEXT[m.verdict] ?? m.verdict}</td>
                      <td class="r num">{num((m.metrics.score ?? NaN) * 1000, 1)}</td>
                      <td class="r num">{num(m.metrics.ms, 2)}</td>
                    </tr>
                  {/each}
                </tbody>
              </table>
            {/snippet}
          </RunCharts>
        {/if}
      {/if}
    </div>
  </div>
</div>

<style>
  .cols { display: grid; grid-template-columns: 330px minmax(0, 1fr); gap: 28px; align-items: start; }
  .detail { display: grid; gap: 14px; min-width: 0; --plot-h: 240px; }
  .when { color: var(--ink); text-decoration: none; font-size: 14px; white-space: nowrap; }
  .ax { font-weight: 600; font-size: 18px; white-space: nowrap; }
  .rid { font-size: 14px; font-weight: 400; margin-left: 4px; }
  .meas { font-size: 14px; }
  .meas td, .meas th { padding: 2px 8px; }
  .meas .num { font-size: 13px; }
  .v.ringing, .v.hf { color: var(--amber); font-weight: 600; }
  .v.fault { color: var(--stop-deep); font-weight: 600; }
  @media (max-width: 1500px) {
    .cols { grid-template-columns: 270px minmax(0, 1fr); gap: 18px; }
    .detail { --plot-h: 210px; }
  }
</style>
