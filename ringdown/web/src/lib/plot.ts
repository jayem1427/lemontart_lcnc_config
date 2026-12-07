// Small canvas helpers shared by the plots. Colours mirror styles/app.css.
import { nice, trim } from './fmt';

export const C = {
  screen: '#101c22', grid: '#2c424d', gridHi: '#4a6573', ink: '#dde8eb', dim: '#8ba4ad',
  ch1: '#f3d34a', ch2: '#56d6e6', ch3: '#f27db8', ch4: '#86e07a',
  stable: '#7be0a0', ringing: '#f5b84a', hf: '#c79bff', fault: '#ff6b5e',
};
export const VERDICT_COLOR: Record<string, string> = { stable: C.stable, ringing: C.ringing, hf: C.hf, fault: C.fault };

export const FONT = (px = 12, bold = false) => `${bold ? '700 ' : ''}${px}px "B612", sans-serif`;
export const SANS = (px = 13, weight = 500) => `${weight} ${px}px "Barlow Semi Condensed", sans-serif`;

export interface Box { x: number; y: number; w: number; h: number }

/** Scope graticule: dotted divisions, brighter frame. */
export function graticule(ctx: CanvasRenderingContext2D, b: Box, nx: number, ny: number) {
  ctx.save();
  ctx.lineWidth = 1;
  ctx.strokeStyle = C.grid;
  ctx.setLineDash([1, 3]);
  ctx.beginPath();
  for (let i = 1; i < nx; i++) {
    const x = Math.round(b.x + (b.w * i) / nx) + 0.5;
    ctx.moveTo(x, b.y); ctx.lineTo(x, b.y + b.h);
  }
  for (let j = 1; j < ny; j++) {
    const y = Math.round(b.y + (b.h * j) / ny) + 0.5;
    ctx.moveTo(b.x, y); ctx.lineTo(b.x + b.w, y);
  }
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.strokeStyle = C.gridHi;
  ctx.strokeRect(Math.round(b.x) + 0.5, Math.round(b.y) + 0.5, Math.round(b.w) - 1, Math.round(b.h) - 1);
  ctx.restore();
}

/** Polyline through (i -> x, v -> y), clipped to the box. Min/max per pixel when dense. */
export function line(
  ctx: CanvasRenderingContext2D, b: Box, n: number, get: (i: number) => number,
  yOf: (v: number) => number, color: string, width = 1.5, alpha = 1,
) {
  if (n < 2) return;
  ctx.save();
  ctx.beginPath(); ctx.rect(b.x, b.y, b.w, b.h); ctx.clip();
  ctx.strokeStyle = color; ctx.lineWidth = width; ctx.globalAlpha = alpha; ctx.lineJoin = 'round';
  ctx.beginPath();
  const per = n / b.w;
  if (per <= 2) {
    for (let i = 0; i < n; i++) {
      const x = b.x + (b.w * i) / (n - 1);
      const y = yOf(get(i));
      if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
  } else {
    for (let px = 0; px < b.w; px++) {
      const i0 = Math.floor(px * per), i1 = Math.min(n, Math.floor((px + 1) * per) + 1);
      let lo = Infinity, hi = -Infinity;
      for (let i = i0; i < i1; i++) { const v = get(i); if (v < lo) lo = v; if (v > hi) hi = v; }
      const x = b.x + px + 0.5;
      if (px) ctx.lineTo(x, yOf(lo)); else ctx.moveTo(x, yOf(lo));
      ctx.lineTo(x, yOf(hi));
    }
  }
  ctx.stroke();
  ctx.restore();
}

/** Units per division so that `span` fits in `divs` divisions. */
export function perDiv(span: number, divs: number): number {
  return nice(Math.max(span, 1e-12) / divs);
}

export function text(
  ctx: CanvasRenderingContext2D, s: string, x: number, y: number, color: string,
  font = FONT(), align: CanvasTextAlign = 'left', baseline: CanvasTextBaseline = 'alphabetic',
) {
  ctx.font = font; ctx.fillStyle = color; ctx.textAlign = align; ctx.textBaseline = baseline;
  ctx.fillText(s, x, y);
}

/** Channel readout the way a scope prints it: name, then units per division. */
export function chLabel(ctx: CanvasRenderingContext2D, x: number, y: number, name: string, scale: string, color: string): number {
  ctx.font = FONT(11, true);
  const w1 = ctx.measureText(name).width;
  ctx.fillStyle = color;
  ctx.fillRect(x, y - 11, w1 + 10, 15);
  text(ctx, name, x + 5, y, C.screen, FONT(11, true));
  text(ctx, scale, x + w1 + 16, y, color, FONT(11));
  return w1 + 16 + ctx.measureText(scale).width + 18;
}

export const fmtScale = (v: number, unit: string) => `${trim(v, 6)} ${unit}/div`;

export function marker(ctx: CanvasRenderingContext2D, x: number, y: number, verdict: string, r = 5) {
  const col = VERDICT_COLOR[verdict] ?? C.dim;
  ctx.save();
  ctx.fillStyle = col; ctx.strokeStyle = col; ctx.lineWidth = 2;
  ctx.beginPath();
  if (verdict === 'ringing') { ctx.moveTo(x, y - r - 1); ctx.lineTo(x + r + 1, y + r); ctx.lineTo(x - r - 1, y + r); ctx.closePath(); ctx.fill(); }
  else if (verdict === 'hf') { ctx.moveTo(x, y - r - 1); ctx.lineTo(x + r + 1, y); ctx.lineTo(x, y + r + 1); ctx.lineTo(x - r - 1, y); ctx.closePath(); ctx.fill(); }
  else if (verdict === 'fault') { ctx.moveTo(x - r, y - r); ctx.lineTo(x + r, y + r); ctx.moveTo(x + r, y - r); ctx.lineTo(x - r, y + r); ctx.stroke(); }
  else { ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill(); }
  ctx.restore();
}
