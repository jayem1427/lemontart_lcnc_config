<script lang="ts">
  // Following-error spectrum on log-log axes, with the largest peak (called a
  // resonance only when the engine judged the move unstable) and any notch that is set.
  import Canvas from './Canvas.svelte';
  import { C, FONT, text } from '../lib/plot';
  import { errUnit, trim } from '../lib/fmt';
  import type { Spectrum, Unit } from '../lib/types';

  let { spectrum, resonance = null, judged = true, gains = {}, unit = 'mm' }: {
    spectrum: Spectrum | null;
    resonance?: { freq_hz: number; prominence: number } | null;
    /** false: the engine did not call this peak a resonance (the move was stable), so it is only marked as the largest peak. */
    judged?: boolean;
    gains?: Record<string, number>;
    unit?: Unit;
  } = $props();

  function draw(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const b = { x: 52, y: 12, w: w - 52 - 12, h: h - 12 - 28 };
    ctx.strokeStyle = C.gridHi; ctx.lineWidth = 1;
    ctx.strokeRect(b.x + 0.5, b.y + 0.5, b.w - 1, b.h - 1);
    const f = spectrum?.freq_hz ?? [], a = spectrum?.amp ?? [];
    if (f.length < 2) {
      text(ctx, 'No spectrum yet', b.x + b.w / 2, b.y + b.h / 2, C.dim, FONT(13), 'center', 'middle');
      return;
    }
    const f0 = Math.max(1, f[0]), f1 = f[f.length - 1];
    let aMax = 0;
    for (const v of a) if (v > aMax) aMax = v;
    aMax *= 1000;
    const top = Math.ceil(Math.log10(Math.max(aMax, 1e-6)) + 0.08);
    const bot = top - 4;
    const X = (hz: number) => b.x + (Math.log10(hz / f0) / Math.log10(f1 / f0)) * b.w;
    const Y = (v: number) => b.y + ((top - Math.log10(Math.max(v, 10 ** bot))) / (top - bot)) * b.h;

    // grid
    ctx.save();
    ctx.setLineDash([1, 3]); ctx.strokeStyle = C.grid;
    ctx.beginPath();
    for (const hz of [2, 5, 10, 20, 50, 100, 200, 500, 1000]) {
      if (hz <= f0 || hz >= f1) continue;
      const x = Math.round(X(hz)) + 0.5;
      ctx.moveTo(x, b.y); ctx.lineTo(x, b.y + b.h);
    }
    for (let d = bot + 1; d < top; d++) { const y = Math.round(Y(10 ** d)) + 0.5; ctx.moveTo(b.x, y); ctx.lineTo(b.x + b.w, y); }
    ctx.stroke();
    ctx.restore();
    for (const hz of [2, 5, 10, 20, 50, 100, 200, 500, 1000]) {
      if (hz < f0 || hz > f1) continue;
      text(ctx, String(hz), X(hz), b.y + b.h + 15, C.dim, FONT(11), 'center');
    }
    text(ctx, 'Hz', b.x + b.w, h - 2, C.dim, FONT(11), 'right');
    for (let d = bot; d <= top; d++) {
      text(ctx, trim(10 ** d, 4), b.x - 6, Y(10 ** d), C.dim, FONT(11), 'right', 'middle');
    }
    ctx.save(); ctx.translate(11, b.y + b.h / 2); ctx.rotate(-Math.PI / 2);
    text(ctx, errUnit(unit), 0, 0, C.dim, FONT(11), 'center', 'middle');
    ctx.restore();

    // notches that are set
    ctx.save();
    ctx.beginPath(); ctx.rect(b.x, b.y, b.w, b.h); ctx.clip();
    let notchRow = 0;
    for (const [k, v] of Object.entries(gains ?? {})) {
      if (!/notch/i.test(k) || !(v > 0) || v >= 5000 || v < f0 || v > f1) continue;
      const x0 = X(v * 0.92), x1 = X(v * 1.08);
      ctx.fillStyle = 'rgba(134, 224, 122, 0.16)';
      ctx.fillRect(x0, b.y, x1 - x0, b.h);
      ctx.strokeStyle = C.ch4; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(Math.round(X(v)) + 0.5, b.y); ctx.lineTo(Math.round(X(v)) + 0.5, b.y + b.h); ctx.stroke();
      const right = X(v) > b.x + b.w - 130;
      text(ctx, `notch ${trim(v, 1)} Hz`, X(v) + (right ? -6 : 6), b.y + b.h - 8 - 14 * notchRow++, C.ch4, FONT(11), right ? 'right' : 'left');
    }

    // spectrum
    ctx.beginPath();
    for (let i = 0; i < f.length; i++) {
      const x = X(Math.max(f[i], f0)), y = Y(a[i] * 1000);
      if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
    ctx.strokeStyle = C.ch2; ctx.lineWidth = 1.3; ctx.lineJoin = 'round';
    ctx.stroke();
    ctx.lineTo(b.x + b.w, b.y + b.h); ctx.lineTo(b.x, b.y + b.h); ctx.closePath();
    ctx.fillStyle = 'rgba(86, 214, 230, 0.10)'; ctx.fill();

    // resonance
    if (resonance && resonance.freq_hz >= f0 && resonance.freq_hz <= f1) {
      const x = Math.round(X(resonance.freq_hz)) + 0.5;
      const col = judged ? C.ringing : C.dim;
      ctx.strokeStyle = col; ctx.setLineDash(judged ? [5, 3] : [2, 4]); ctx.lineWidth = judged ? 1.5 : 1;
      ctx.beginPath(); ctx.moveTo(x, b.y); ctx.lineTo(x, b.y + b.h); ctx.stroke();
      ctx.setLineDash([]);
      const right = x > b.x + b.w - 170;
      const tx = x + (right ? -6 : 6), al = right ? 'right' : 'left';
      if (judged) {
        text(ctx, `resonance ${trim(resonance.freq_hz, 1)} Hz`, tx, b.y + 14, col, FONT(11, true), al);
        text(ctx, `${trim(resonance.prominence, 0)}× the floor`, tx, b.y + 28, col, FONT(11), al);
      } else {
        text(ctx, `largest peak ${trim(resonance.freq_hz, 1)} Hz`, tx, b.y + 14, col, FONT(11), al);
      }
    }
    ctx.restore();
  }
</script>

<Canvas {draw} label="Spectrum of the following error" />
