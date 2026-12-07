<script lang="ts">
  // A canvas that keeps itself crisp and redraws when its size, the fonts, or
  // anything `draw` reads changes. `live` redraws on a timer for data that
  // lives outside the reactive graph.
  import { onMount } from 'svelte';

  let { draw, live = false, label = '', decorative = false }: {
    draw: (ctx: CanvasRenderingContext2D, w: number, h: number) => void;
    live?: boolean;
    label?: string;
    /** The parent describes the picture itself; hide the canvas from assistive tech. */
    decorative?: boolean;
  } = $props();

  let el = $state<HTMLCanvasElement>(null!);
  let size = $state({ w: 0, h: 0 });
  let fonts = $state(0);

  function paint() {
    if (!el || !size.w || !size.h) return;
    const dpr = window.devicePixelRatio || 1;
    const W = Math.round(size.w * dpr), H = Math.round(size.h * dpr);
    if (el.width !== W || el.height !== H) { el.width = W; el.height = H; }
    const ctx = el.getContext('2d')!;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size.w, size.h);
    draw(ctx, size.w, size.h);
  }

  onMount(() => {
    const ro = new ResizeObserver((entries) => {
      const r = entries[0].contentRect;
      size = { w: Math.floor(r.width), h: Math.floor(r.height) };
    });
    ro.observe(el);
    document.fonts?.ready.then(() => fonts++);
    let timer = 0;
    if (live) timer = window.setInterval(() => { if (!document.hidden) paint(); }, 66);
    return () => { ro.disconnect(); clearInterval(timer); };
  });

  $effect(() => { size; fonts; paint(); });
</script>

{#if decorative}
  <div class="cv" aria-hidden="true"><canvas bind:this={el}></canvas></div>
{:else}
  <div class="cv" role="img" aria-label={label}><canvas bind:this={el}></canvas></div>
{/if}

<style>
  .cv { width: 100%; height: 100%; }
  canvas { display: block; width: 100%; height: 100%; }
</style>
