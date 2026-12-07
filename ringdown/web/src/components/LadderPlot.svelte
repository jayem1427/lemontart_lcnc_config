<script lang="ts">
  // The gain ladder for one phase: each step's gain against its score.
  // Marker shape and colour give the verdict.
  import Canvas from './Canvas.svelte';
  import { C, FONT, VERDICT_COLOR, marker, text } from '../lib/plot';
  import { errUnit, gainLabel, gainValue, nice, trim } from '../lib/fmt';
  import type { Measurement, Unit } from '../lib/types';

  let { steps, baseline = undefined, start = undefined, unit = 'mm', selected = '', onpick = undefined }: {
    steps: Measurement[]; baseline?: number; start?: Record<string, number>; unit?: Unit; selected?: string;
    onpick?: (m: Measurement) => void;
  } = $props();

  // The gain this phase is stepping: the one that takes the most values.
  const key = $derived.by(() => {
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
        ctx.strokeStyle = C.ink; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.arc(x, y, 10, 0, Math.PI * 2); ctx.stroke();
      }
      marker(ctx, x, y, m.verdict, 5.5);
      hit.push({ x, y, m });
      const settle = /settle|backoff/.test(m.label);
      text(ctx, trim(scores[i], 1), x, y - 12, VERDICT_COLOR[m.verdict] ?? C.ink, FONT(11), 'center');
      const g = key ? gainValue(key, m.gains?.[key]) : String(i + 1);
      if (!dense || i % 2 === 0 || i === steps.length - 1) text(ctx, g, x, b.y + b.h + 16, settle ? C.ink : C.dim, FONT(11, settle), 'center');
      if (settle) text(ctx, 'settled', x, b.y + b.h + 30, C.ink, FONT(10), 'center');
      else if (/^notch/.test(m.label)) text(ctx, 'notch', x, b.y + b.h + 30, C.ch4, FONT(10), 'center');
    });
    const [gl, gu] = key ? gainLabel(key) : ['Step', ''];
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
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="wrap" class:pick={!!onpick} onclick={click}>
  <Canvas {draw} label="Gain ladder: score at each gain step" />
</div>

<style>
  .wrap { width: 100%; height: 100%; }
  .pick { cursor: crosshair; }
</style>
