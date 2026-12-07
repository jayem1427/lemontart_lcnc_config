<script lang="ts">
  import { onMount } from 'svelte';
  import { api, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { AXIS_NAMES, blankAxis, scanCache } from '../lib/draft.svelte';
  import { hex, num, revision, trim } from '../lib/fmt';
  import type { MachineSetup, NetInterface, Slave } from '../lib/types';

  const _props: { arg?: string } = $props();

  let interfaces = $state<NetInterface[]>([]);
  let selected = $state('');
  let loadError = $state('');
  let scanning = $state(false);
  let scanError = $state('');
  let working = $state(false);
  let connectError = $state('');

  const slaves = $derived(scanCache.iface === selected ? scanCache.slaves : null);
  const drives = $derived((slaves ?? []).filter((s) => s.profile_id));
  const bus = $derived(live.status?.bus);
  const connectedHere = $derived(live.connected && live.status?.interface === selected);

  onMount(async () => {
    try {
      interfaces = await api.interfaces();
      selected = live.status?.interface || scanCache.iface || live.setup?.interface
        || interfaces.find((i) => i.is_sim)?.name || interfaces[0]?.name || '';
      if (!interfaces.some((i) => i.name === selected)) selected = interfaces[0]?.name ?? '';
    } catch (e) { loadError = msg(e); }
  });

  async function scan() {
    scanning = true; scanError = ''; connectError = '';
    try {
      const found = await api.scan(selected);
      scanCache.iface = selected;
      scanCache.slaves = found;
    } catch (e) {
      scanError = msg(e);
      scanCache.slaves = null;
    } finally { scanning = false; }
  }

  const axisFor = (pos: number) =>
    (live.connected ? live.axes.find((a) => a.slave === pos)?.name : live.setup?.axes.find((a) => a.slave === pos)?.name) ?? '';

  async function connect() {
    working = true; connectError = '';
    try {
      const base: MachineSetup = live.setup ? JSON.parse(JSON.stringify(live.setup))
        : { name: 'Untitled machine', interface: '', cycle_us: 1000, axes: [], source: 'manual' };
      base.interface = selected;
      if (slaves) {
        const have = new Set(drives.map((d) => d.position));
        base.axes = base.axes.filter((a) => have.has(a.slave));
        if (!base.axes.length) base.axes = drives.map((d, i) => blankAxis(AXIS_NAMES[i] ?? `J${i}`, d.position));
      }
      await api.connect(base);
      await live.loadSetup();
    } catch (e) { connectError = msg(e); } finally { working = false; }
  }

  async function disconnect() {
    working = true; connectError = '';
    try { await api.disconnect(); } catch (e) { connectError = msg(e); } finally { working = false; }
  }

  // What to draw on the rail: the scan if there is one, else what the live state knows.
  const modules = $derived.by((): (Partial<Slave> & { position: number })[] => {
    if (slaves) return slaves;
    if (live.connected) return live.axes.map((a) => ({ position: a.slave }));
    return [];
  });
</script>

<div class="page">
  <div class="page-head">
    <h1>Connect</h1>
    <p>Ringdown is its own EtherCAT master. One master per network card: stop LinuxCNC or any other master on this card first.</p>
  </div>

  {#if loadError}<p class="note error">{loadError}</p>{/if}

  <div class="cols">
    <section class="section">
      <h2>Network interface</h2>
      <div class="ifs" role="radiogroup" aria-label="Network interface">
        {#each interfaces as i (i.name)}
          <label class="if" class:on={selected === i.name} class:locked={live.connected}>
            <input type="radio" name="iface" value={i.name} bind:group={selected} disabled={live.connected} />
            <span class="nm num">{i.name}</span>
            <span class="ds">{i.description}</span>
            <span class="mac num">{i.is_sim ? 'no hardware, nothing moves' : i.mac}</span>
          </label>
        {/each}
      </div>
      <div class="row acts">
        <button class="btn" class:primary={!slaves && !live.connected} onclick={scan} disabled={!selected || scanning || live.connected}>
          {scanning ? 'Scanning…' : slaves ? 'Scan again' : 'Scan bus'}
        </button>
        {#if live.connected}
          <button class="btn" onclick={disconnect} disabled={working || live.tuning}>Disconnect</button>
        {:else}
          <button class="btn primary" onclick={connect} disabled={working || !selected || (slaves !== null && !drives.length)}>
            {working ? 'Connecting…' : 'Connect'}
          </button>
        {/if}
      </div>
      {#if live.connected}<p class="small muted">Disconnect to pick another interface. Disconnecting disables every drive.</p>{/if}
      {#if scanError}<p class="note error">{scanError}</p>{/if}
      {#if connectError}<p class="note error">{connectError}</p>{/if}
    </section>

    <section class="section">
      <div class="section-head">
        <h2>Bus</h2>
        {#if slaves}<span class="muted">{slaves.length} {slaves.length === 1 ? 'slave' : 'slaves'} on {selected}, in bus order</span>{/if}
      </div>

      {#if slaves && !slaves.length}
        <p class="note warn">No slaves answered on {selected}. Check that the drives have power, the cable goes to the first drive's IN port, and that this is the right network card.</p>
      {:else if !modules.length}
        <p class="empty">Nothing scanned yet. Pick an interface and scan to see which drives are on the bus, in the order the cable visits them.</p>
      {:else}
        <div class="rail">
          <div class="master">
            <span class="k">This PC</span>
            <span class="num v">{selected}</span>
          </div>
          {#each modules as s (s.position)}
            {@const ax = axisFor(s.position)}
            <i class="wire" aria-hidden="true"></i>
            <article class="mod" class:generic={s.profile_id === 'generic-cia402'} class:none={slaves && !s.profile_id}>
              <header>
                <span class="pos num" title="Position on the bus">{s.position}</span>
                {#if connectedHere}
                  <span class="tag ok">OP</span>
                {:else if s.state}
                  <span class="tag">{s.state}</span>
                {/if}
              </header>
              <div class="nm">{s.name ?? 'Drive'}</div>
              {#if s.profile_id === 'a6ec' || (s.profile_id && s.profile_id !== 'generic-cia402')}
                <div class="prof">{s.profile_name ?? s.profile_id}</div>
                {#if s.tunable === false}<div class="prof warn">No gain map for this drive: jog and monitor only.</div>{/if}
              {:else if s.profile_id === 'generic-cia402'}
                <div class="prof warn">Unknown CiA402 drive. Generic profile: tuning parameters are not mapped.</div>
              {:else if slaves}
                <div class="prof warn">Not a CiA402 drive. Left alone.</div>
              {/if}
              {#if s.vendor_id !== undefined}
                <dl class="num">
                  <dt>vendor</dt><dd>{hex(s.vendor_id!)}</dd>
                  <dt>product</dt><dd>{hex(s.product_code!)}</dd>
                  <dt>revision</dt><dd>{revision(s.revision!)}</dd>
                  <dt>serial</dt><dd>{s.serial ? hex(s.serial) : 'none'}</dd>
                  <dt>clock</dt><dd>{s.has_dc ? 'DC' : 'no DC'}</dd>
                </dl>
              {/if}
              <footer>
                {#if ax}Axis <strong>{ax}</strong>{:else}<span class="muted">No axis assigned</span>{/if}
              </footer>
            </article>
          {/each}
        </div>
      {/if}

      {#if live.connected && bus}
        <div class="screen health" aria-label="Bus health">
          <div><span class="k">State</span><span class="v" class:bad={!bus.in_op}>{bus.in_op ? 'OP' : 'not in OP'}</span></div>
          <div><span class="k">Cycle</span><span class="v num">{trim(bus.cycle_us, 0)}<span class="unit">&micro;s</span></span></div>
          <div><span class="k">Jitter, worst</span><span class="v num">{num(bus.jitter_us_max, 1)}<span class="unit">&micro;s</span></span></div>
          <div><span class="k">Jitter, RMS</span><span class="v num">{num(bus.jitter_us_rms, 1)}<span class="unit">&micro;s</span></span></div>
          <div><span class="k">Working counter</span><span class="v" class:bad={!bus.wkc_ok}>{bus.wkc_ok ? 'OK' : 'wrong'}</span></div>
          <div><span class="k">Mode</span><span class="v">{live.status?.sim ? (live.status?.fallback ? 'Simulator, no real-time core' : 'Simulator') : 'Hardware'}</span></div>
        </div>
        <div class="row next">
          <a class="btn primary" href="#/setup">Check the machine setup</a>
          <a class="btn" href="#/jog">Arm and jog</a>
        </div>
      {/if}
    </section>
  </div>
</div>

<style>
  .cols { display: grid; grid-template-columns: 370px minmax(0, 1fr); gap: 28px; align-items: start; }
  .ifs { display: grid; gap: 6px; }
  .if {
    display: grid; grid-template-columns: 22px 1fr; column-gap: 8px; row-gap: 1px; align-items: center;
    padding: 8px 10px; border: 1px solid var(--rule); border-radius: var(--r); background: var(--panel-raised); cursor: pointer;
  }
  .if:hover { border-color: var(--ink-3); }
  .if.on { border-color: var(--ink); background: var(--well); box-shadow: inset 4px 0 0 var(--blue); }
  .if.locked { cursor: default; }
  .if.locked:not(.on) { opacity: 0.55; }
  .if input { grid-row: 1 / 4; width: 16px; height: 16px; margin: 0; accent-color: var(--blue); }
  .if .nm { font-size: 15px; font-weight: 700; }
  .if .ds { grid-column: 2; font-size: 15px; }
  .if .mac { grid-column: 2; font-size: 12.5px; color: var(--ink-3); }
  .acts { margin: 12px 0 8px; }
  .note { margin-top: 8px; }

  .rail { display: flex; align-items: stretch; overflow-x: auto; padding: 4px 2px 12px; }
  .master {
    flex: none; align-self: center; display: grid; gap: 2px; padding: 10px 12px;
    background: var(--ink); color: #fff; border-radius: var(--r); min-width: 96px;
  }
  .master .k { font-size: 13px; color: #b9c2c5; }
  .master .v { font-size: 13.5px; }
  .wire { flex: 1 1 14px; min-width: 14px; max-width: 40px; align-self: center; height: 4px; background: var(--ink);
    position: relative; }
  .wire::after { content: ''; position: absolute; right: -1px; top: -4px; border-left: 8px solid var(--ink);
    border-top: 6px solid transparent; border-bottom: 6px solid transparent; }
  .mod {
    flex: 0 1 196px; min-width: 150px; display: flex; flex-direction: column;
    background: var(--well); border: 1px solid var(--ink-2); border-top: 6px solid var(--ink); border-radius: var(--r);
  }
  .mod.generic { border-top-color: var(--amber-fill); }
  .mod.none { border-top-color: var(--edge); background: var(--panel-raised); }
  .mod header { display: flex; align-items: center; justify-content: space-between; padding: 6px 10px 0; }
  .mod .pos { font-size: 30px; font-weight: 700; line-height: 1; }
  .mod .nm { padding: 4px 10px 0; font-weight: 600; font-size: 15.5px; line-height: 1.2; }
  .mod .prof { padding: 1px 10px 0; font-size: 14px; color: var(--ink-2); line-height: 1.25; }
  .mod .prof.warn { color: var(--amber); }
  .mod dl { margin: 8px 10px; display: grid; grid-template-columns: auto 1fr; gap: 1px 10px; font-size: 12px; }
  .mod dt { color: var(--ink-3); font-family: var(--sans); font-size: 13px; }
  .mod dd { margin: 0; text-align: right; }
  .mod footer { margin-top: auto; padding: 6px 10px; border-top: 1px solid var(--rule); font-size: 15px; }
  .mod footer strong { font-size: 17px; }

  .health { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); margin-top: 6px; }
  .health > div { padding: 9px 14px 10px; display: grid; gap: 3px; border-right: 1px solid #000; }
  .health > div:last-child { border-right: 0; }
  .health .k { font-size: 13.5px; color: var(--screen-dim); }
  .health .v { font-size: 20px; font-weight: 600; line-height: 1.1; white-space: nowrap; }
  .health .v.num { font-weight: 400; font-size: 19px; }
  .health .v.bad { color: var(--v-fault); }
  .next { margin-top: 14px; }
  .next .btn { text-decoration: none; }

  @media (max-width: 1500px) {
    .cols { grid-template-columns: 300px minmax(0, 1fr); gap: 20px; }
    .mod dl { margin: 6px 8px; gap: 1px 6px; }
    .health .v { font-size: 17px; } .health .v.num { font-size: 16px; }
    .health > div { padding: 8px 10px; }
  }
</style>
