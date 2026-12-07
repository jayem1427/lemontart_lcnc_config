<script lang="ts">
  // One stimulus move as three lanes on a single graticule: command,
  // following error, torque. Scales are printed per division, like a scope.
  import Canvas from './Canvas.svelte';
  import { C, FONT, chLabel, fmtScale, graticule, line, perDiv, text } from '../lib/plot';
  import { errUnit, trim, unitLabel } from '../lib/fmt';
  import type { Trace, Unit } from '../lib/types';

  let { trace, ghost = null, unit = 'mm', caption = '' }: {
    trace: Trace | null; ghost?: Trace | null; unit?: Unit; caption?: string;
  } = $props();

  const NX = 10, NY = 8;

  function draw(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const b = { x: 10, y: 28, w: w - 20, h: h - 28 - 24 };
    graticule(ctx, b, NX, NY);
    if (!trace || !trace.ferr?.length) {
      text(ctx, 'No trace yet', b.x + b.w / 2, b.y + b.h / 2, C.dim, FONT(13), 'center', 'middle');
      return;
    }
    const div = b.h / NY;
    const n = trace.ferr.length;
    const maxAbs = (a: number[]) => { let m = 0; for (const v of a) { const x = Math.abs(v); if (x > m) m = x; } return m; };

    // lane 1: command, 2 divisions, bottom of lane = lowest command
    let lo = Infinity, hi = -Infinity;
    for (const v of trace.cmd) { if (v < lo) lo = v; if (v > hi) hi = v; }
    const sCmd = perDiv(hi - lo, 1.7);
    const base = b.y + 2 * div - 4;
    line(ctx, b, n, (i) => trace!.cmd[i], (v) => base - ((v - lo) / sCmd) * div, C.ch1, 1.5);

    // lane 2: following error about its zero line, 3 divisions
    const eMax = Math.max(maxAbs(trace.ferr), ghost ? maxAbs(ghost.ferr) : 0) * 1000;
    const sErr = perDiv(eMax, 1.4);
    const zErr = b.y + 3.5 * div;
    if (ghost?.ferr?.length) line(ctx, b, ghost.ferr.length, (i) => ghost!.ferr[i] * 1000, (v) => zErr - (v / sErr) * div, C.ch2, 1, 0.32);
    line(ctx, b, n, (i) => trace!.ferr[i] * 1000, (v) => zErr - (v / sErr) * div, C.ch2, 1.4);

    // lane 3: torque about zero, 3 divisions
    const sTq = perDiv(maxAbs(trace.torque_pct), 1.4);
    const zTq = b.y + 6.5 * div;
    line(ctx, b, n, (i) => trace!.torque_pct[i], (v) => zTq - (v / sTq) * div, C.ch3, 1.2);

    // zero markers on the left edge
    for (const [y, col] of [[zErr, C.ch2], [zTq, C.ch3]] as [number, string][]) {
      ctx.fillStyle = col;
      ctx.beginPath(); ctx.moveTo(b.x - 9, y - 5); ctx.lineTo(b.x - 1, y); ctx.lineTo(b.x - 9, y + 5); ctx.closePath(); ctx.fill();
      ctx.strokeStyle = col; ctx.globalAlpha = 0.35; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(b.x, Math.round(y) + 0.5); ctx.lineTo(b.x + b.w, Math.round(y) + 0.5); ctx.stroke();
      ctx.globalAlpha = 1;
    }

    let x = b.x;
    x += chLabel(ctx, x, 17, 'CMD', fmtScale(sCmd, unitLabel(unit)), C.ch1);
    x += chLabel(ctx, x, 17, 'ERR', fmtScale(sErr, errUnit(unit)), C.ch2);
    x += chLabel(ctx, x, 17, 'TRQ', fmtScale(sTq, '%'), C.ch3);
    if (caption) text(ctx, caption, b.x + b.w, 17, C.dim, FONT(11), 'right');

    const total = n * trace.dt;
    text(ctx, '0 s', b.x, h - 7, C.dim, FONT(11));
    text(ctx, `${trim(total, 2)} s`, b.x + b.w, h - 7, C.dim, FONT(11), 'right');
    if (ghost) text(ctx, 'faint line: baseline error', b.x + b.w / 2, h - 7, C.dim, FONT(11), 'center');
  }
</script>

<Canvas {draw} label="Trace of the last move: command, following error and torque" />
