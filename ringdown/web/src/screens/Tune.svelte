<script lang="ts">
  import { api, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { tuneCfg as cfg } from '../lib/draft.svelte';
  import { PHASES, PHASE_TEXT, STATUS_TEXT, clock, duration, num, trim, unitLabel } from '../lib/fmt';
  import Dialog from '../components/Dialog.svelte';
  import RunCharts from '../components/RunCharts.svelte';
  import SummaryTable from '../components/SummaryTable.svelte';

  const _props: { arg?: string } = $props();

  const PROFILES = [
    { id: 'conservative', name: 'Conservative', speed: 120, pos: 250, step: 1.15, margin: 0.5, db: '6 dB' },
    { id: 'balanced', name: 'Balanced', speed: 200, pos: 400, step: 1.25, margin: 0.55, db: '5 dB' },
    { id: 'aggressive', name: 'Aggressive', speed: 400, pos: 800, step: 1.4, margin: 0.65, db: '3.7 dB' },
  ] as const;

  const STEPS: [string, string][] = [
    ['Preflight', 'Checks the drive mode and that the stroke fits. Saves a backup of every parameter.'],
    ['Baseline', 'One warm-up move, then three scored moves with the gains as they are.'],
    ['Speed gain', 'Raises the speed loop gain step by step until the axis rings, then settles at the margin below that.'],
    ['Notch', 'If the ringing step shows a clear resonance, puts a notch filter on it and tries again.'],
    ['Position gain', 'Same ladder for the position loop.'],
    ['Integral', 'Tightens the speed integral while it helps.'],
    ['Feedforward', 'Adjusts torque feedforward, only if the drive already has it switched on.'],
    ['Verify', 'Measures the final gains and one second at standstill. Backs off or reverts if it is not clean.'],
  ];

  let confirmOpen = $state(false);
  let atMachine = $state(false);
  let startError = $state('');
  let starting = $state(false);
  let cancelError = $state('');
  let cancelling = $state(false);
  let now = $state(Date.now());
  let picked = $state<{ axis: string; label: string } | null>(null);
  let logEl = $state<HTMLElement | null>(null);

  $effect(() => {
    const t = setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(t);
  });

  const setupOf = (name: string) => live.setup?.axes.find((a) => a.name === name);
  const run = $derived(live.tune);
  const running = $derived(!!run && !run.finished);
  const runAxes = $derived(run?.request?.axes ?? [...new Set([...Object.keys(run?.progress ?? {}), ...(run?.measurements ?? []).map((m) => m.axis)])]);

  // keep the selection valid as axes arm and disarm
  $effect(() => {
    const ok = cfg.axes.filter((n) => live.axis(n)?.armed && live.axis(n)?.tunable !== false);
    if (ok.length !== cfg.axes.length) cfg.axes = ok;
  });

  function toggle(name: string) {
    cfg.axes = cfg.axes.includes(name) ? cfg.axes.filter((n) => n !== name) : live.axes.map((a) => a.name).filter((n) => n === name || cfg.axes.includes(n));
  }

  const showDrive = $derived.by(() => { live.axisNames; return live.axes.some((a) => a.profile_name); });
  const blocker = $derived(
    !live.connected ? 'Connect to a bus first.'
      : live.stopLatched ? 'A stop is latched. Clear it first.'
      : !live.axes.some((a) => a.tunable !== false) ? 'None of these drives has a gain map, so there is nothing to tune. They can still be jogged and monitored.'
      : !live.axes.some((a) => a.armed && a.tunable !== false) ? 'No axis is armed. Arm the axes you want to tune on the Jog screen.'
      : !cfg.axes.length ? 'Choose at least one axis.'
      : '',
  );

  const plan = $derived(cfg.axes.map((name) => {
    const s = setupOf(name);
    const a = live.axis(name);
    const stroke = s?.stimulus?.stroke;
    const travel = a?.travel ?? [-(s?.travel_neg ?? 0), s?.travel_pos ?? 0];
    return {
      name, unit: s?.unit ?? 'mm', stroke, feed: s?.stimulus?.feed, cycles: s?.stimulus?.cycles, travel,
      vertical: !!s?.vertical, short: stroke !== undefined && stroke > travel[1],
      noLimit: !!s && !s.limit_inputs.length,
    };
  }));

  function openConfirm() { atMachine = false; startError = ''; confirmOpen = true; }

  async function start() {
    starting = true; startError = '';
    try {
      picked = null;
      await api.tune(cfg.request());
      confirmOpen = false;
    } catch (e) { startError = msg(e); } finally { starting = false; }
  }

  async function cancel() {
    cancelling = true; cancelError = '';
    try { await api.cancelTune(); } catch (e) { cancelError = msg(e); } finally { cancelling = false; }
  }

  function phaseState(axis: string, p: string): 'done' | 'now' | 'skip' | 'todo' {
    const seen = run?.phases[axis] ?? [];
    const cur = run?.progress[axis]?.phase;
    if (running && cur === p) return 'now';
    if (seen.includes(p)) return 'done';
    const last = Math.max(-1, ...seen.map((s) => PHASES.indexOf(s)));
    if (!running || PHASES.indexOf(p) < last) return 'skip';
    return 'todo';
  }

  const lines = $derived(run ? live.log.filter((l) => l.wall >= run.startedWall - 300) : []);
  $effect(() => {
    lines.length;
    if (logEl && logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 80) queueMicrotask(() => logEl && (logEl.scrollTop = logEl.scrollHeight));
  });

  const elapsed = $derived(run ? ((run.finished ? run.finishedWall : now) - run.startedWall) / 1000 : 0);
  const active = $derived(live.status?.tune.axis ?? '');
  const statusClass = (s?: string) => (s === 'improved' ? 'ok' : s === 'failed' ? 'bad' : s === 'margin_limited' || s === 'cancelled' ? 'warn' : 'info');
</script>

{#if run}
  <div class="page run">
    <div class="runhead">
      <div class="title">
        {#if running}
          <h1>Tuning {runAxes.join(', ')}</h1>
          <p class="now">
            {#if active && run.progress[active]}
              <strong>{active}, {PHASE_TEXT[run.progress[active].phase]?.toLowerCase() ?? run.progress[active].phase}.</strong> {run.progress[active].message}
            {:else if run.history === 'loading'}Reading the run so far.{:else}Starting.{/if}
          </p>
        {:else}
          <h1>Run finished <span class="tag big {statusClass(run.finished?.status)}">{STATUS_TEXT[run.finished?.status ?? ''] ?? run.finished?.status}</span></h1>
          <p class="now">
            {#if run.finished?.status === 'dry_run'}Nothing was written to the drives.
            {:else if run.finished?.status === 'cancelled' || run.finished?.status === 'failed'}The gains from before the run are back on the drives.
            {:else}The new gains are on the drives and stored by them. To undo, restore the backup from before this run on the Drive parameters screen.{/if}
            {#if run.finished?.error}<br />{run.finished.error}{/if}
          </p>
        {/if}
      </div>
      <dl class="clock">
        <div><dt>Elapsed</dt><dd class="num">{duration(elapsed)}</dd></div>
        {#if running && run.estimate}<div><dt>Estimate</dt><dd class="num">{duration(run.estimate)}</dd></div>{/if}
        {#if run.request}<div><dt>Profile</dt><dd>{run.request.profile}{run.request.dry_run ? ', dry run' : ''}</dd></div>{/if}
      </dl>
      {#if running}
        <button class="cancel" onclick={cancel} disabled={cancelling}>
          <span>Cancel run</span>
          <small>stops the move, restores the gains</small>
        </button>
      {:else}
        <div class="done-acts">
          <button class="btn primary" onclick={() => live.dismissTune()}>Set up another run</button>
          <a class="btn" href="#/runs/{encodeURIComponent(run.runId)}">Open the run record</a>
        </div>
      {/if}
    </div>
    {#if cancelError}<p class="note error">{cancelError}</p>{/if}
    {#if run.history === 'partial' && running}
      <p class="note">This page joined the run part way through and could not read the earlier steps back from the server, so only what happens from here on is shown. The whole run will be under Runs when it finishes.</p>
    {/if}

    <div class="timeline" aria-label="Phases">
      {#each runAxes as ax}
        <div class="tl">
          <span class="ax">{ax}</span>
          <ol>
            {#each PHASES as p}
              {@const st = phaseState(ax, p)}
              {@const pr = run.progress[ax]}
              <li class={st} aria-current={st === 'now' ? 'step' : undefined}>
                {PHASE_TEXT[p]}
                {#if st === 'now' && pr?.of}<span class="num">{pr.step}/{pr.of}</span>{/if}
              </li>
            {/each}
          </ol>
        </div>
      {/each}
    </div>

    {#if run.finished && Object.keys(run.finished.summary).length}
      <section class="section summary">
        <h2>Before and after</h2>
        <SummaryTable summary={run.finished.summary} unitOf={(a) => live.unitOf(a)} order={runAxes} />
      </section>
    {/if}

    <RunCharts measurements={run.measurements} axes={runAxes} unitOf={(a) => live.unitOf(a)} bind:picked asideTitle="Event log">
      {#snippet aside()}
        <div class="log" bind:this={logEl} role="log" aria-label="Run events">
          {#each lines as l}
            <div class="ln {l.level}"><span class="num t">{clock(l.wall)}</span><span>{l.message}</span></div>
          {:else}
            <p class="muted small">Waiting for the first event.</p>
          {/each}
        </div>
      {/snippet}
    </RunCharts>
  </div>
{:else}
  <div class="page">
    <div class="page-head">
      <h1>Tune</h1>
      <p>Moves each axis back and forth, raises the gains until it starts to ring, then settles at a margin below that.</p>
    </div>

    <div class="cfg">
      <div class="stack">
        <section class="section">
          <h2>Axes</h2>
          {#if !live.connected}
            <div class="empty"><p>No bus connected.</p><a class="btn primary" href="#/connect">Go to Connect</a></div>
          {:else}
            <table class="data axes">
              <thead><tr><th>Tune</th><th>Axis</th>{#if showDrive}<th>Drive</th>{/if}<th>State</th><th class="r">Stroke</th><th class="r">Feed</th><th class="r">Cycles</th><th class="r">Travel window</th></tr></thead>
              <tbody>
                {#each live.axes as a (a.name)}
                  {@const s = setupOf(a.name)}
                  {@const u = unitLabel(s?.unit)}
                  {@const fixed = a.tunable === false}
                  <tr class:off={!a.armed || fixed}>
                    <td><input type="checkbox" class="ck" checked={cfg.axes.includes(a.name)} disabled={!a.armed || fixed} onchange={() => toggle(a.name)} aria-label="Tune {a.name}" /></td>
                    <td class="nm">{a.name}</td>
                    {#if showDrive}<td class="drv">{a.profile_name ?? ''}</td>{/if}
                    <td>{#if fixed}<span class="tag" title="This drive's profile has no gain map, so there is nothing for a run to adjust.">jog and monitor only</span>{:else if a.armed}<span class="tag ok">armed</span>{:else}<a href="#/jog">Arm it on Jog</a>{/if}</td>
                    <td class="r num">{s?.stimulus?.stroke ? trim(s.stimulus.stroke, 3) : 'auto'}<span class="unit">{u}</span></td>
                    <td class="r num">{s?.stimulus?.feed ? trim(s.stimulus.feed, 0) : 'auto'}<span class="unit">{u}/min</span></td>
                    <td class="r num">{s?.stimulus?.cycles ?? 'auto'}</td>
                    <td class="r num">{num(a.travel[0], 1)} to {num(a.travel[1], 1, true)}<span class="unit">{u}</span></td>
                  </tr>
                {/each}
              </tbody>
            </table>
            <p class="small muted">Stroke, feed and travel come from Machine setup. The stroke starts toward positive from where the axis is armed.</p>
          {/if}
        </section>

        <section class="section">
          <h2>How</h2>
          <div class="how">
            <div class="field"><span>Several axes</span>
              <div class="seg">
                <button aria-pressed={cfg.mode === 'sequential'} onclick={() => (cfg.mode = 'sequential')}>One at a time</button>
                <button aria-pressed={cfg.mode === 'simultaneous'} onclick={() => (cfg.mode = 'simultaneous')}>All together</button>
              </div>
            </div>
            <p class="small muted">
              {#if cfg.mode === 'sequential'}Each axis is tuned in turn while the others hold position.
              {:else}All chosen axes move in the same step, so a gain change on one that upsets another shows up.{/if}
            </p>
          </div>

          <table class="data prof" aria-label="Profile">
            <thead><tr><th>Profile</th><th class="r">Speed gain cap</th><th class="r">Position gain cap</th><th class="r">Step</th><th class="r">Settles at</th></tr></thead>
            <tbody>
              {#each PROFILES as p}
                <tr class="pick" aria-selected={cfg.profile === p.id} onclick={() => (cfg.profile = p.id)}>
                  <td><label class="check"><input type="radio" name="profile" value={p.id} bind:group={cfg.profile} /> {p.name}</label></td>
                  <td class="r num">{p.speed}<span class="unit">Hz</span></td>
                  <td class="r num">{p.pos}<span class="unit">rad/s</span></td>
                  <td class="r num">&times;{p.step}</td>
                  <td class="r"><span class="num">{p.margin}</span> &times; the ringing gain <span class="muted">({p.db})</span></td>
                </tr>
              {/each}
            </tbody>
          </table>

          <label class="check"><input type="checkbox" bind:checked={cfg.dryRun} /> Dry run: move and measure, write nothing to the drives</label>

          <details class="adv">
            <summary>Advanced options</summary>
            <div class="advgrid">
              <label class="field"><span>Margin override</span><input class="input num" type="number" step="0.05" min="0.2" max="0.9" bind:value={cfg.margin} placeholder="profile" /></label>
              <label class="field"><span>Baseline repeats</span><input class="input num" type="number" min="1" max="10" bind:value={cfg.repeats} placeholder="3" /></label>
              <label class="field"><span>Reject steps with Ms above</span><input class="input num" type="number" step="0.1" min="1.1" max="5" bind:value={cfg.msMax} placeholder="report only" /></label>
              <label class="check"><input type="checkbox" bind:checked={cfg.noNotch} /> Never place a notch</label>
              <label class="check"><input type="checkbox" bind:checked={cfg.noFf} /> Leave feedforward alone</label>
            </div>
          </details>
        </section>
      </div>

      <section class="section what">
        <h2>What a run does</h2>
        <ol class="steps">
          {#each STEPS as [name, text]}<li><strong>{name}.</strong> {text}</li>{/each}
        </ol>
        <p class="small muted">Cancel, an error or a failed final check puts the original gains back. Every step is recorded under Runs.</p>
        <div class="go">
          <button class="btn primary big" onclick={openConfirm} disabled={!!blocker}>Review and start</button>
          {#if blocker}<p class="note">{blocker}</p>{/if}
        </div>
      </section>
    </div>
  </div>
{/if}

<Dialog bind:open={confirmOpen} title={cfg.axes.length === 1 ? `${cfg.axes[0]} is about to move` : `${cfg.axes.join(', ')} are about to move`}>
  <table class="data">
    <thead><tr><th>Axis</th><th class="r">Stroke</th><th class="r">Feed</th><th class="r">Cycles</th><th class="r">Never leaves</th></tr></thead>
    <tbody>
      {#each plan as p}
        <tr>
          <td class="nm">{p.name}</td>
          <td class="r num">{p.stroke ? '+' + trim(p.stroke, 3) : 'auto'}<span class="unit">{unitLabel(p.unit)}</span></td>
          <td class="r num">{p.feed ? trim(p.feed, 0) : 'auto'}<span class="unit">{unitLabel(p.unit)}/min</span></td>
          <td class="r num">{p.cycles ?? 'auto'}</td>
          <td class="r num">{num(p.travel[0], 1)} to {num(p.travel[1], 1, true)}<span class="unit">{unitLabel(p.unit)}</span></td>
        </tr>
      {/each}
    </tbody>
  </table>
  <ul class="facts">
    <li>Distances are from where each axis is armed now. Each move is repeated for every gain step, for a few minutes per axis.</li>
    <li>{PROFILES.find((p) => p.id === cfg.profile)?.name} profile, {cfg.mode === 'sequential' ? 'one axis at a time' : 'all axes together'}.
      {cfg.dryRun ? 'Dry run: nothing is written.' : 'Gains are written to the drives, which store them. A backup is saved first.'}</li>
    {#each plan.filter((p) => p.vertical) as p}<li><strong>{p.name} is vertical.</strong> Make sure nothing is under the tool.</li>{/each}
    {#each plan.filter((p) => p.short) as p}<li><strong>{p.name}: the stroke is longer than its positive travel.</strong> The engine shortens it or refuses.</li>{/each}
    {#each plan.filter((p) => p.noLimit) as p}<li><strong>{p.name} has no limit input.</strong> Only the travel window protects it.</li>{/each}
    {#each plan.filter((p) => !p.stroke) as p}<li>{p.name}: no stroke is set in Machine setup, so the engine picks its default for this axis.</li>{/each}
  </ul>
  <label class="check agree"><input type="checkbox" bind:checked={atMachine} /> I am at the machine, the path is clear, and I can reach the E-stop.</label>
  {#if startError}<p class="note error">{startError}</p>{/if}
  {#snippet footer()}
    <button class="btn" onclick={() => (confirmOpen = false)}>Back</button>
    <button class="btn primary big" onclick={start} disabled={!atMachine || starting}>{starting ? 'Starting…' : 'Start: the axes move now'}</button>
  {/snippet}
</Dialog>

<style>
  .cfg { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(320px, 1fr); gap: 28px; align-items: start; }
  .axes .nm, :global(.dlg) .nm { font-size: 22px; font-weight: 600; line-height: 1; }
  .axes tr.off td { color: var(--ink-3); }
  .axes .drv { font-size: 14px; color: var(--ink-2); max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ck { width: 20px; height: 20px; accent-color: var(--blue); display: block; }
  .how { display: flex; gap: 16px; align-items: flex-end; margin-bottom: 10px; }
  .how p { padding-bottom: 6px; }
  .prof { margin-bottom: 10px; }
  .prof .check { min-height: 26px; font-weight: 600; }
  .adv { margin-top: 6px; border-top: 1px solid var(--rule); padding-top: 8px; }
  .adv summary { cursor: pointer; font-weight: 500; width: max-content; padding: 2px 4px; }
  .advgrid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 14px; margin-top: 8px; align-items: end; }
  .steps { margin: 0; padding-left: 22px; display: grid; gap: 5px; font-size: 15.5px; }
  .steps li::marker { font-family: var(--num); font-size: 13px; color: var(--ink-3); }
  .what { display: grid; gap: 10px; }
  .go { display: grid; gap: 8px; justify-items: start; margin-top: 4px; }
  .facts { margin: 0; padding-left: 18px; display: grid; gap: 4px; }
  .agree { font-weight: 600; padding: 8px 10px; background: var(--amber-wash); border-left: 4px solid var(--amber-fill); }

  .run { display: grid; gap: 10px; align-content: start; padding-top: 12px; }
  .runhead { display: flex; align-items: center; gap: 20px; min-height: 64px; }
  .title { flex: 1; min-width: 0; }
  .title h1 { display: flex; align-items: center; gap: 12px; }
  .tag.big { height: 28px; font-size: 16px; padding: 0 10px; }
  .now { color: var(--ink-2); margin-top: 2px; font-size: 16px; }
  .now strong { color: var(--ink); font-weight: 600; }
  .clock { display: flex; gap: 18px; margin: 0; }
  .clock dt { font-size: 13.5px; color: var(--ink-3); }
  .clock dd { margin: 0; font-size: 16px; white-space: nowrap; }
  .cancel {
    flex: none; width: 250px; height: 64px; border: 0; border-radius: var(--r); cursor: pointer;
    background: var(--stop); color: #fff; display: grid; align-content: center; justify-items: center; gap: 1px;
    box-shadow: inset 0 -4px 0 var(--stop-deep);
  }
  .cancel span { font-size: 24px; font-weight: 700; line-height: 1; }
  .cancel small { font-size: 13.5px; opacity: 0.9; }
  .cancel:hover { background: var(--stop-deep); }
  .cancel:disabled { opacity: 0.6; cursor: wait; }
  .cancel:focus-visible { box-shadow: var(--focus); }
  .done-acts { display: flex; gap: 8px; }
  .done-acts a { text-decoration: none; }

  .timeline { display: grid; gap: 4px; }
  .tl { display: grid; grid-template-columns: 26px 1fr; align-items: center; gap: 6px; }
  .tl .ax { font-size: 22px; font-weight: 600; line-height: 1; }
  .tl ol { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(9, minmax(0, 1fr)); gap: 3px; }
  .tl li {
    height: 26px; display: flex; align-items: center; justify-content: center; gap: 6px; padding: 0 4px;
    font-size: 14px; font-weight: 500; white-space: nowrap; overflow: hidden;
    border: 1px solid var(--edge); color: var(--ink-3); background: transparent;
    clip-path: polygon(0 0, calc(100% - 8px) 0, 100% 50%, calc(100% - 8px) 100%, 0 100%, 8px 50%);
  }
  .tl li:first-child { clip-path: polygon(0 0, calc(100% - 8px) 0, 100% 50%, calc(100% - 8px) 100%, 0 100%); }
  .tl li.todo { background: var(--panel-raised); }
  .tl li.done { background: var(--ink); border-color: var(--ink); color: #fff; }
  .tl li.now { background: var(--blue); border-color: var(--blue); color: #fff; font-weight: 600; }
  .tl li.skip { background: repeating-linear-gradient(135deg, transparent 0 5px, rgba(0, 0, 0, 0.07) 5px 10px); color: var(--ink-3); }
  .tl li .num { font-size: 12px; }

  .summary { margin-top: 2px; }
  .log { height: 100%; overflow: auto; background: var(--well); border: 1px solid var(--edge); border-radius: var(--r); padding: 6px 10px; font-size: 14.5px; }
  .ln { display: grid; grid-template-columns: 62px 1fr; gap: 8px; padding: 1px 0; line-height: 1.3; }
  .ln .t { font-size: 12px; color: var(--ink-3); padding-top: 2px; }
  .ln.step { color: var(--ink); }
  .ln.info, .ln.meas { color: var(--ink-2); }
  .ln.warn { color: var(--amber); font-weight: 500; }
  .ln.error { color: var(--stop-deep); font-weight: 600; }

  .run { --plot-h: clamp(170px, calc((100vh - 424px) / 2), 340px); }

  @media (max-width: 1500px) {
    .cfg { grid-template-columns: minmax(0, 1.6fr) minmax(300px, 1fr); gap: 20px; }
    .cancel { width: 210px; height: 58px; }
    .tl li { font-size: 13px; }
    .steps { font-size: 15px; gap: 3px; }
  }
</style>
