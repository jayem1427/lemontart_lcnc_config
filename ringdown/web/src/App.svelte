<script lang="ts">
  import { live } from './lib/live.svelte';
  import { jitterLevel, stopReason, trim } from './lib/fmt';
  import Readouts from './components/Readouts.svelte';
  import Connect from './screens/Connect.svelte';
  import Setup from './screens/Setup.svelte';
  import Jog from './screens/Jog.svelte';
  import Tune from './screens/Tune.svelte';
  import Params from './screens/Params.svelte';
  import Limits from './screens/Limits.svelte';
  import Runs from './screens/Runs.svelte';

  const ROUTES = [
    { id: 'connect', label: 'Connect', view: Connect },
    { id: 'setup', label: 'Machine setup', view: Setup },
    { id: 'jog', label: 'Jog', view: Jog },
    { id: 'tune', label: 'Tune', view: Tune },
    { id: 'params', label: 'Drive parameters', view: Params },
    { id: 'limits', label: 'Limits', view: Limits },
    { id: 'runs', label: 'Runs', view: Runs },
  ];

  const parse = () => {
    const [id, arg] = location.hash.replace(/^#\/?/, '').split('/');
    return { id: ROUTES.some((r) => r.id === id) ? id : 'connect', arg: arg ? decodeURIComponent(arg) : '' };
  };
  let route = $state(parse());
  window.addEventListener('hashchange', () => (route = parse()));
  const current = $derived(ROUTES.find((r) => r.id === route.id)!);
  const View = $derived(current.view);

  const bus = $derived(live.status?.bus);
  const jit = $derived(bus ? jitterLevel(bus.jitter_us_max, bus.cycle_us) : 'ok');
  const fallback = $derived(live.status?.fallback ? live.status.fallback_reason || 'The real-time core is not loaded.' : '');
  let fallbackSeen = $state('');

  $effect(() => { document.title = `${current.label} | Ringdown`; });
</script>

<div class="shell">
  <header class="bar">
    <a class="mark" href="#/connect" aria-label="Ringdown">
      <svg viewBox="0 0 54 24" width="54" height="24" aria-hidden="true">
        <path d="M1 12 C4 -9 7 -9 10 12 S15.500 29 18 12 S22.500 0 25 12 S29 20 31 12 S34.500 7.500 36.500 12 S39.500 14.800 41 12 S43.500 10.800 45 12 H53"
          fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" />
      </svg>
      <span>Ringdown</span>
    </a>
    <nav aria-label="Screens">
      {#each ROUTES as r}
        <a href="#/{r.id}" aria-current={r.id === route.id ? 'page' : undefined}>
          {r.label}
          {#if r.id === 'tune' && live.tuning}<span class="dot" title="A run is in progress"></span>{/if}
        </a>
      {/each}
    </nav>
    <div class="bus">
      {#if !live.wsUp}
        <span class="tag bad">Server not answering</span>
      {:else if live.connected && bus}
        <span class="lamp green" class:on={bus.in_op && bus.wkc_ok}></span>
        <span class="if num" title="Network interface">{live.status?.interface}</span>
        <span class="tag {bus.in_op ? 'ok' : 'bad'}">{bus.in_op ? 'OP' : 'not in OP'}</span>
        {#if live.status?.sim}<span class="tag" title="Simulated drives. Nothing moves.">simulator</span>{/if}
        {#if bus.realtime === false}<span class="tag warn" title="The cycle loop is not running with real-time scheduling, so timing is not guaranteed.">not real-time</span>{/if}
        <span class="kv jit {jit}" title={`Cycle jitter: worst and RMS, against a ${trim(bus.cycle_us, 0)} µs cycle.` + (jit === 'ok' ? '' : jit === 'warn' ? ' The worst case is over a quarter of the cycle.' : ' The worst case is over half the cycle: cycles are being missed.')}>
          <span class="lbl">jitter</span>
          <span class="num w">{trim(bus.jitter_us_max, 0)}</span><span class="unit">worst</span>
          <span class="num">{trim(bus.jitter_us_rms, bus.jitter_us_rms < 10 ? 1 : 0)}</span><span class="unit">rms &micro;s</span>
        </span>
      {:else}
        <span class="lamp"></span><span class="muted">Not connected</span>
      {/if}
    </div>
    <button class="stop" class:idle={!live.connected} onclick={() => live.stop()} aria-keyshortcuts="Escape"
      title="Stop all motion and latch (Esc)">
      <span>Stop</span><kbd>Esc</kbd>
    </button>
  </header>

  <Readouts />

  {#if !live.wsUp && live.everUp}
    <div class="banner warn" role="status">
      <strong>Lost contact with the Ringdown server.</strong>
      <span>Values on screen are stale. Trying again every few seconds. If an axis is moving, use the machine's E-stop.</span>
    </div>
  {/if}
  {#if fallback && fallbackSeen !== fallback}
    <div class="notice" role="status">
      <strong>Simulator only.</strong>
      <span>The real-time core is not loaded, so real drives cannot be opened from this session.</span>
      <details><summary>Why</summary><p>{fallback}</p></details>
      <span class="spacer"></span>
      <button class="btn sm quiet" onclick={() => (fallbackSeen = fallback)}>Dismiss</button>
    </div>
  {/if}
  {#if live.stopError}
    <div class="banner stopped" role="alert">
      <strong>{live.stopError}</strong>
      <span class="spacer"></span>
      <button class="btn sm" onclick={() => (live.stopError = '')}>Dismiss</button>
    </div>
  {/if}
  {#if live.stopLatched}
    <div class="banner stopped" role="alert">
      <span class="hazard" aria-hidden="true"></span>
      <strong>Stop latched: {stopReason(bus?.stop_reason)}.</strong>
      <span>All motion is refused until the stop is cleared. Check the machine first.</span>
      <span class="spacer"></span>
      <button class="btn" onclick={() => live.clearStop()}>Clear stop</button>
    </div>
  {/if}

  <main>
    {#key route.id}
      <View arg={route.arg} />
    {/key}
  </main>
</div>

<style>
  .shell { height: 100%; display: flex; flex-direction: column; }
  main { flex: 1; min-height: 0; }

  .bar {
    height: var(--bar-h); flex: none; display: flex; align-items: stretch; gap: 0;
    padding-left: 18px; background: var(--panel-raised); border-bottom: 1px solid var(--edge);
  }
  .mark { display: flex; align-items: center; gap: 8px; color: var(--ink); text-decoration: none; margin-right: 22px; }
  .mark span { font-size: 21px; font-weight: 700; letter-spacing: 0.005em; }
  .mark svg { color: var(--blue); }

  nav { display: flex; align-items: stretch; min-width: 0; }
  nav a {
    position: relative; display: flex; align-items: center; gap: 6px; padding: 0 13px;
    color: var(--ink-2); text-decoration: none; font-size: 16px; font-weight: 500; white-space: nowrap;
  }
  nav a:hover { color: var(--ink); background: var(--panel); }
  nav a[aria-current='page'] { color: var(--ink); font-weight: 600; }
  nav a[aria-current='page']::after { content: ''; position: absolute; left: 8px; right: 8px; bottom: -1px; height: 4px; background: var(--ink); }
  nav a:focus-visible { box-shadow: inset 0 0 0 2px var(--blue); border-radius: 0; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--amber-fill); border: 1px solid var(--amber); }

  .bus { margin-left: auto; display: flex; align-items: center; gap: 10px; padding: 0 16px; font-size: 15px; white-space: nowrap; min-width: 0; }
  .bus .if { font-size: 13.5px; overflow: hidden; text-overflow: ellipsis; }
  .kv .num { font-size: 14px; }
  .notice {
    flex: none; display: flex; align-items: baseline; gap: 10px; padding: 5px 16px 5px 20px; font-size: 15px;
    background: var(--amber-wash); border-bottom: 1px solid #e2c988; box-shadow: inset 4px 0 0 var(--amber-fill);
  }
  .notice .spacer { flex: 1; }
  .notice details { min-width: 0; }
  .notice summary { cursor: pointer; color: var(--blue); width: max-content; }
  .notice details[open] { flex-basis: 100%; order: 9; }
  .notice details p { font-size: 14px; color: var(--ink-2); max-width: 110ch; padding: 2px 0 4px; }
  .notice:has(details[open]) { flex-wrap: wrap; }
  .jit { display: inline-flex; align-items: baseline; gap: 0; padding: 2px 7px; border-radius: 2px; border: 1px solid transparent; }
  .jit .lbl { color: var(--ink-3); font-size: 14px; margin-right: 6px; }
  .jit .unit { margin: 0 7px 0 3px; }
  .jit .unit:last-child { margin-right: 0; }
  .jit.warn { background: var(--amber-wash); border-color: #e2c988; }
  .jit.warn .w { color: var(--amber); font-weight: 700; }
  .jit.bad { background: var(--red-wash); border-color: #e0a79f; }
  .jit.bad .w { color: var(--stop-deep); font-weight: 700; }

  .stop {
    flex: none; width: 148px; border: 0; border-left: 5px solid var(--amber-fill);
    background: var(--stop); color: #fff; cursor: pointer;
    display: flex; align-items: center; justify-content: center; gap: 12px;
    font-size: 22px; font-weight: 700; letter-spacing: 0.02em;
  }
  .stop:hover { background: var(--stop-deep); }
  .stop:active { background: #7d150d; }
  .stop:focus-visible { box-shadow: inset 0 0 0 3px #fff; border-radius: 0; }
  .stop kbd { font: 400 12px var(--num); border: 1px solid rgba(255, 255, 255, 0.6); border-radius: 2px; padding: 2px 5px; }
  .stop.idle { background: var(--panel-raised); color: var(--stop-deep); border-left: 1px solid var(--edge); box-shadow: inset 0 -4px 0 var(--stop); }
  .stop.idle kbd { border-color: var(--stop-deep); }
  .stop.idle:hover { background: var(--red-wash); }

  .banner { flex: none; display: flex; align-items: center; gap: 12px; padding: 8px 24px; font-size: 16px; }
  .banner .spacer { flex: 1; }
  .banner.stopped { background: var(--stop); color: #fff; position: relative; padding-left: 52px; min-height: 52px; }
  .banner.stopped strong { font-size: 18px; font-weight: 600; }
  .banner.warn { background: var(--amber-fill); color: var(--ink); }
  .hazard { position: absolute; left: 0; top: 0; bottom: 0; width: 36px;
    background: repeating-linear-gradient(135deg, #111 0 9px, var(--amber-fill) 9px 18px); }

  @media (max-width: 1500px) {
    .bar { padding-left: 12px; }
    .mark { margin-right: 10px; }
    .mark span { font-size: 19px; }
    nav a { padding: 0 9px; font-size: 15px; }
    .bus { padding: 0 10px; gap: 7px; }
    .bus .if { max-width: 96px; }
    .jit .lbl { display: none; }
    .stop { width: 120px; font-size: 20px; }
  }
</style>
