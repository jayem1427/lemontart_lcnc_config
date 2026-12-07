<script lang="ts">
  // The gain ladder for one phase: each step's gain against its score.
  // Marker shape and colour give the verdict.
  import Canvas from './Canvas.svelte';
  import { C, FONT, VERDICT_COLOR, marker, text } from '../lib/plot';
  import { VERDICT_TEXT, errUnit, gainLabel, gainValue, nice, trim } from '../lib/fmt';
  import type { Measurement, Unit } from '../lib/types';

  let { steps, baseline = undefined, start = undefined, unit = 'mm', selected = '', onpick = undefined }: {
    steps: Measurement[]; baseline?: number; start?: Record<string, number>; unit?: Unit; selected?: string;
    onpick?: (m: Measurement) => void;
  } = $props();

  // The gain this phase is stepping: the one that takes the most values.
  const key_ = $derived.by(() => {
    let best = '', count = 1;
    const keys = new Set(steps.flatMap((m) => Object.keys(m.gains ?? {})));
    for (const k of keys) {
      // the gains before the run count too, so a one-step ladder still knows its gain
      const n = new Set([...steps.map((m) => m.gains?.[k]), ...(start && k in start ? [start[k]] : [])]).size;
      if (n > count) { best = k; count = n; }
    }
    return best;
  });

  let hit: { x: number; y: number; m: Measurement }[] = [];

  function draw(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const b = { x: 56, y: 14, w: w - 56 - 16, h: h - 14 - 48 };
    ctx.strokeStyle = C.gridHi; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(b.x + 0.5, b.y); ctx.lineTo(b.x + 0.5, b.y + b.h + 0.5); ctx.lineTo(b.x + b.w, b.y + b.h + 0.5); ctx.stroke();
    hit = [];
    if (!steps.length) {
      text(ctx, 'No steps in this phase yet', b.x + b.w / 2, b.y + b.h / 2, C.dim, FONT(13), 'center', 'middle');
      return;
    }
    const scores = steps.map((m) => (m.metrics?.score ?? 0) * 1000);
    const base = baseline !== undefined ? baseline * 1000 : undefined;
    const top = Math.max(...scores, base ?? 0) * 1.12 || 1;
    const stepY = nice(top / 4);
    const Y = (v: number) => b.y + b.h - (v / top) * b.h;
    const slot = b.w / Math.max(steps.length, 6);
    const X = (i: number) => b.x + slot * (i + 0.5);

    ctx.save(); ctx.setLineDash([1, 3]); ctx.strokeStyle = C.grid; ctx.beginPath();
    for (let v = stepY; v < top; v += stepY) { const y = Math.round(Y(v)) + 0.5; ctx.moveTo(b.x, y); ctx.lineTo(b.x + b.w, y); }
    ctx.stroke(); ctx.restore();
    for (let v = 0; v < top; v += stepY) text(ctx, trim(v, 2), b.x - 7, Y(v), C.dim, FONT(11), 'right', 'middle');
    ctx.save(); ctx.translate(12, b.y + b.h / 2); ctx.rotate(-Math.PI / 2);
    text(ctx, `score, ${errUnit(unit)}`, 0, 0, C.dim, FONT(11), 'center', 'middle');
    ctx.restore();

    if (base !== undefined) {
      const y = Math.round(Y(base)) + 0.5;
      ctx.save(); ctx.strokeStyle = C.dim; ctx.setLineDash([6, 4]);
      ctx.beginPath(); ctx.moveTo(b.x, y); ctx.lineTo(b.x + b.w, y); ctx.stroke(); ctx.restore();
      text(ctx, `baseline ${trim(base, 1)}`, b.x + b.w - 4, y - 5, C.dim, FONT(11), 'right');
    }

    ctx.strokeStyle = C.dim; ctx.lineWidth = 1.2;
    ctx.beginPath();
    scores.forEach((s, i) => { if (i) ctx.lineTo(X(i), Y(s)); else ctx.moveTo(X(i), Y(s)); });
    ctx.stroke();

    const dense = slot < 52;
    steps.forEach((m, i) => {
      const x = X(i), y = Y(scores[i]);
      if (m.label === selected) {
        ctx.strokeStyle = C.ink; ctx.lineWidth = focused ? 2.5 : 1.5;
        ctx.beginPath(); ctx.arc(x, y, 10, 0, Math.PI * 2); ctx.stroke();
        if (focused) { // a drop line, so the eye finds the step from the gain axis
          ctx.save(); ctx.setLineDash([2, 3]); ctx.lineWidth = 1; ctx.strokeStyle = C.dim;
          ctx.beginPath(); ctx.moveTo(x + 0.5, y + 11); ctx.lineTo(x + 0.5, b.y + b.h); ctx.stroke(); ctx.restore();
        }
      }
      marker(ctx, x, y, m.verdict, 5.5);
      hit.push({ x, y, m });
      const settle = /settle|backoff/.test(m.label);
      text(ctx, trim(scores[i], 1), x, y - 12, VERDICT_COLOR[m.verdict] ?? C.ink, FONT(11), 'center');
      const g = key_ ? gainValue(key_, m.gains?.[key_]) : String(i + 1);
      if (!dense || i % 2 === 0 || i === steps.length - 1) text(ctx, g, x, b.y + b.h + 16, settle ? C.ink : C.dim, FONT(11, settle), 'center');
      if (settle) text(ctx, 'settled', x, b.y + b.h + 30, C.ink, FONT(10), 'center');
      else if (/^notch/.test(m.label)) text(ctx, 'notch', x, b.y + b.h + 30, C.ch4, FONT(10), 'center');
    });
    const [gl, gu] = key_ ? gainLabel(key_) : ['Step', ''];
    text(ctx, gu ? `${gl}, ${gu}` : gl, b.x + b.w, h - 4, C.dim, FONT(11), 'right');
  }

  function click(e: MouseEvent) {
    if (!onpick) return;
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    let best: Measurement | null = null, d = 24;
    for (const p of hit) { const dd = Math.hypot(p.x - x, p.y - y); if (dd < d) { d = dd; best = p.m; } }
    if (best) onpick(best);
  }

  // Keyboard: the ladder is one tab stop; arrows walk the steps.
  const uid = $props.id();
  const at = $derived(steps.findIndex((m) => m.label === selected));
  const optId = (i: number) => `${uid}-s${i}`;
  let focused = $state(false);

  function key(e: KeyboardEvent) {
    if (!onpick || !steps.length || e.altKey || e.ctrlKey || e.metaKey) return;
    const last = steps.length - 1;
    const from = at < 0 ? last : at;
    let to = -1;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') to = Math.min(last, from + 1);
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') to = Math.max(0, from - 1);
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = last;
    else if (e.key === 'Enter' || e.key === ' ') to = from;
    else return;
    e.preventDefault();
    onpick(steps[to]);
  }

  function describe(m: Measurement, i: number) {
    const g = key_ ? `${gainLabel(key_)[0]} ${gainValue(key_, m.gains?.[key_])} ${gainLabel(key_)[1]}`.trim() : m.label;
    return `Step ${i + 1} of ${steps.length}, ${g}, score ${trim((m.metrics?.score ?? 0) * 1000, 1)} ${errUnit(unit)}, ${VERDICT_TEXT[m.verdict] ?? m.verdict}`;
  }
</script>

{#if onpick}
  <!-- svelte-ignore a11y_click_events_have_key_events -->
  <div class="wrap pick" class:focused role="listbox" tabindex="0" aria-label="Gain ladder steps. Arrow keys choose a step."
    aria-activedescendant={at >= 0 ? optId(at) : undefined}
    onclick={click} onkeydown={key} onfocus={() => (focused = true)} onblur={() => (focused = false)}>
    <Canvas {draw} decorative />
    {#each steps as m, i (m.label)}
      <span class="sr" role="option" id={optId(i)} aria-selected={i === at}>{describe(m, i)}</span>
    {/each}
  </div>
{:else}
  <div class="wrap"><Canvas {draw} label="Gain ladder: score at each gain step" /></div>
{/if}

<style>
  .wrap { width: 100%; height: 100%; position: relative; border-radius: 3px; }
  .pick { cursor: crosshair; }
  .pick:focus-visible { outline: 2px solid var(--screen-ink); outline-offset: -2px; box-shadow: none; }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
</style>
