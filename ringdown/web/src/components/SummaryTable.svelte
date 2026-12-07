<script lang="ts">
  // Before and after, per axis: the gains the run changed and what it measured.
  import { METRIC_ROWS, STATUS_TEXT, errUnit, gainLabel, gainValue, num, splitSide, trim } from '../lib/fmt';
  import type { AxisSummary, Unit } from '../lib/types';

  let { summary, unitOf, order = [] }: {
    summary: Record<string, AxisSummary>; unitOf: (axis: string) => Unit; order?: string[];
  } = $props();

  const entries = $derived(Object.entries(summary).sort(([a], [b]) => {
    const ia = order.indexOf(a), ib = order.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  }));

  const tagClass = (s?: string) =>
    s === 'improved' ? 'ok' : s === 'failed' ? 'bad' : s === 'margin_limited' || s === 'cancelled' ? 'warn' : s ? 'info' : '';

  function change(b: number | undefined, a: number | undefined): { text: string; cls: string } {
    if (b === undefined || a === undefined || !Number.isFinite(b) || !Number.isFinite(a) || b === 0) return { text: '', cls: '' };
    const pct = ((a - b) / Math.abs(b)) * 100;
    if (Math.abs(pct) < 0.5) return { text: 'same', cls: 'same' };
    return { text: `${pct > 0 ? '+' : '−'}${trim(Math.abs(pct), 0)} %`, cls: '' };
  }

  // a notch at 5000 Hz is "off", so a percentage would mean nothing
  function gainChange(k: string, b: number | undefined, a: number | undefined, text: string): string {
    if (k.includes('notch') && ((b ?? 0) >= 5000 || (a ?? 0) >= 5000)) return b === a ? 'same' : (a ?? 0) >= 5000 ? 'removed' : 'placed';
    return text;
  }
</script>

<div class="sum">
  {#each entries as [axis, s] (axis)}
    {@const b = splitSide(s.before)}
    {@const a = splitSide(s.after)}
    {@const u = unitOf(axis)}
    {@const keys = [...new Set([...Object.keys(b.gains), ...Object.keys(a.gains)])]}
    <article>
      <header>
        <span class="nm">{axis}</span>
        {#if s.status}<span class="tag {tagClass(s.status)}">{STATUS_TEXT[s.status] ?? s.status}</span>{/if}
      </header>
      <table class="data">
        <thead><tr><th></th><th class="r">Before</th><th class="r">After</th><th class="r">Change</th></tr></thead>
        <tbody>
          {#each keys as k}
            {@const [label, unit] = gainLabel(k)}
            {@const c = change(b.gains[k], a.gains[k])}
            <tr class:moved={c.text && c.cls !== 'same'}>
              <td>{label}{#if unit}<span class="unit">{unit}</span>{/if}</td>
              <td class="r num">{gainValue(k, b.gains[k])}</td>
              <td class="r num after">{gainValue(k, a.gains[k])}</td>
              <td class="r num chg {c.cls}">{gainChange(k, b.gains[k], a.gains[k], c.text)}</td>
            </tr>
          {/each}
          {#each METRIC_ROWS as m, i}
            {@const bv = b.metrics[m.key]}
            {@const av = a.metrics[m.key]}
            {#if bv !== undefined || av !== undefined}
              {@const k = m.err ? 1000 : 1}
              {@const c = change(bv, av)}
              <tr class:first-metric={i === 0} class:metric={true}>
                <td>{m.label}<span class="unit">{m.err ? errUnit(u) : m.unit}</span></td>
                <td class="r num">{num(bv === undefined ? undefined : bv * k, m.digits)}</td>
                <td class="r num after">{num(av === undefined ? undefined : av * k, m.digits)}</td>
                <td class="r num chg {c.cls}" class:better={m.err && av !== undefined && bv !== undefined && av < bv * 0.97}>{c.text}</td>
              </tr>
            {/if}
          {/each}
        </tbody>
      </table>
      {#if s.notes?.length}
        <ul class="notes">{#each s.notes as n}<li>{n}</li>{/each}</ul>
      {/if}
    </article>
  {/each}
</div>

<style>
  .sum { display: grid; grid-template-columns: repeat(auto-fit, minmax(400px, 1fr)); gap: 16px 28px; }
  article { min-width: 0; max-width: 640px; }
  header { display: flex; align-items: center; gap: 10px; margin-bottom: 2px; }
  .nm { font-size: 30px; font-weight: 600; line-height: 1; }
  table.data td, table.data th { padding: 3px 8px; }
  table.data th { position: static; }
  td:first-child, th:first-child { padding-left: 0; }
  .after { font-weight: 700; }
  .chg { color: var(--ink-3); width: 76px; }
  .chg.same { color: var(--ink-3); }
  .chg.better { color: var(--green); font-weight: 700; }
  .first-metric td { border-top: 1px solid var(--ink-3); }
  .notes { margin: 6px 0 0; padding-left: 18px; font-size: 15px; color: var(--ink-2); }
</style>
