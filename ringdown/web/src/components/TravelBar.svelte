<script lang="ts">
  // The travel window drawn like a dimension on a drawing: extension lines at
  // both ends, a datum at the session origin, and a pointer where the axis is.
  import { num, trim, unitLabel } from '../lib/fmt';
  import type { Unit } from '../lib/types';

  let { travel, rel, unit = 'mm', limits = { neg: false, pos: false }, live = true }: {
    travel: [number, number]; rel: number; unit?: Unit;
    limits?: { neg: boolean; pos: boolean }; live?: boolean;
  } = $props();

  const span = $derived(Math.max(travel[1] - travel[0], 1e-9));
  const pct = (v: number) => Math.min(100, Math.max(0, ((v - travel[0]) / span) * 100));
  const digits = $derived(unit === 'deg' ? 1 : 2);
</script>

<div class="tb" class:idle={!live} role="img"
  aria-label={`Travel window ${trim(travel[0], 3)} to ${trim(travel[1], 3)} ${unitLabel(unit)}, axis at ${trim(rel, 3)}`}>
  <div class="track">
    <i class="base"></i>
    <i class="end l" class:hit={limits.neg}></i>
    <i class="end r" class:hit={limits.pos}></i>
    <i class="datum" style:left="{pct(0)}%"></i>
    {#if live}<i class="ptr" style:left="{pct(rel)}%"></i>{/if}
  </div>
  <div class="scale num">
    <span class:hit={limits.neg}>{num(travel[0], digits)}</span>
    <span class="zero" style:left="{pct(0)}%">0</span>
    <span class:hit={limits.pos}>{num(travel[1], digits, true)}<span class="unit">{unitLabel(unit)}</span></span>
  </div>
</div>

<style>
  .tb { min-width: 0; }
  .track { position: relative; height: 22px; margin: 0 1px; }
  .base { position: absolute; left: 0; right: 0; top: 10px; height: 2px; background: var(--ink-2); }
  .end { position: absolute; top: 0; bottom: 0; width: 2px; background: var(--ink); }
  .end.l { left: 0; } .end.r { right: 0; }
  .end.hit { width: 6px; background: var(--stop); }
  .datum { position: absolute; top: 12px; width: 0; height: 0; margin-left: -6px;
    border-left: 6px solid transparent; border-right: 6px solid transparent; border-bottom: 9px solid var(--ink); }
  .ptr { position: absolute; top: -1px; width: 12px; height: 12px; margin-left: -6px; background: var(--blue);
    clip-path: polygon(0 0, 100% 0, 50% 100%); transition: left 0.08s linear; }
  .idle .base { background: var(--edge); }
  .scale { position: relative; display: flex; justify-content: space-between; font-size: 12px; color: var(--ink-2); height: 16px; }
  .scale .zero { position: absolute; transform: translateX(-50%); top: 0; }
  .scale .hit { color: var(--stop-deep); font-weight: 700; }
  .scale .unit { font-size: 11px; }
</style>
