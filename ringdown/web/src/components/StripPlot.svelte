<script lang="ts">
  // Rolling strip chart for data that arrives outside the reactive graph.
  import Canvas from './Canvas.svelte';
  import { C, FONT, chLabel, graticule, line, perDiv, text } from '../lib/plot';
  import { trim } from '../lib/fmt';
  import type { Ring } from '../lib/live.svelte';

  interface Lane { name: string; unit: string; color: string; ring: Ring | undefined; scale?: number; zero?: 'mid' | 'bottom'; k?: number }

  let { lanes, seconds, stacked = false, label = 'Strip chart' }: {
    lanes: Lane[]; seconds: number; stacked?: boolean; label?: string;
  } = $props();

  function draw(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const NX = 12, NY = stacked ? lanes.length * 2 : 4;
    const b = { x: 10, y: 28, w: w - 20, h: h - 28 - 22 };
    graticule(ctx, b, NX, NY);
    const div = b.h / NY;
    let lx = b.x;
    lanes.forEach((ln, li) => {
      const r = ln.ring;
      const n = r?.n ?? 0;
      const k = ln.k ?? 1;
      let maxAbs = 0, mean = 0;
      for (let i = 0; i < n; i++) { const v = r!.at(i) * k; mean += v; if (Math.abs(v) > maxAbs) maxAbs = Math.abs(v); }
      mean = n ? mean / n : 0;
      const mid = ln.zero !== 'bottom';
      // gravity-loaded torque sits off zero: centre the lane on a round value near the mean
      let centre = 0;
      let span = maxAbs;
      if (mid && n) {
        let dev = 0;
        for (let i = 0; i < n; i++) dev = Math.max(dev, Math.abs(r!.at(i) * k - mean));
        if (Math.abs(mean) > 3 * dev && Math.abs(mean) > 1e-9) {
          const s0 = perDiv(dev, 0.8);
          centre = Math.round(mean / s0) * s0;
          span = Math.max(dev, Math.abs(mean - centre) + dev);
        }
      }
      const divs = stacked ? (mid ? 0.9 : 1.8) : (mid ? 1.8 : 3.6);
      const s = ln.scale ?? perDiv(span, divs);
      const y0 = stacked ? b.y + div * (li * 2 + (mid ? 1 : 2)) : b.y + (mid ? b.h / 2 : b.h);
      const lane = stacked ? { x: b.x, y: b.y + div * li * 2, w: b.w, h: div * 2 } : b;
      if (n > 1) {
        // right-aligned: newest sample at the right edge
        const cap = r!.data.length;
        const used = (n / cap) * b.w;
        const box = { x: lane.x + b.w - used, y: lane.y, w: used, h: lane.h };
        line(ctx, box, n, (i) => r!.at(i) * k, (v) => y0 - ((v - centre) / s) * div, ln.color, 1.3);
      }
      if (mid) {
        ctx.fillStyle = ln.color;
        ctx.beginPath(); ctx.moveTo(b.x - 9, y0 - 5); ctx.lineTo(b.x - 1, y0); ctx.lineTo(b.x - 9, y0 + 5); ctx.closePath(); ctx.fill();
      }
      const off = centre ? `, centre ${trim(centre, 3)} ${ln.unit}` : '';
      lx += chLabel(ctx, lx, 17, ln.name, `${trim(s, 6)} ${ln.unit}/div${off}`, ln.color);
    });
    text(ctx, `${trim(seconds / NX, 2)} s/div`, b.x + b.w, h - 6, C.dim, FONT(11), 'right');
    text(ctx, `−${trim(seconds, 0)} s`, b.x, h - 6, C.dim, FONT(11));
    text(ctx, 'now', b.x + b.w - 90, h - 6, C.dim, FONT(11), 'right');
  }
</script>

<Canvas {draw} live {label} />
