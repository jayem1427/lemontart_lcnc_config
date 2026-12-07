<script lang="ts">
  import { onMount } from 'svelte';
  import { api, msg } from '../lib/api';
  import { live } from '../lib/live.svelte';
  import { AXIS_NAMES, blankAxis, scanCache, setupDraft as sd } from '../lib/draft.svelte';
  import { trim, unitLabel } from '../lib/fmt';
  import TravelBar from '../components/TravelBar.svelte';
  import type { AxisSetup, LimitInput } from '../lib/types';

  const _props: { arg?: string } = $props();

  let loading = $state(false);
  let saving = $state(false);
  let iniPath = $state('');
  let importing = $state(false);
  let importError = $state('');

  // scale helper
  let encCounts = $state(131072);
  let lead = $state(10);
  let ratio = $state(1);

  const draft = $derived(sd.draft);
  const axis = $derived<AxisSetup | undefined>(draft?.axes[sd.selected]);
  const liveAxis = $derived(axis ? live.axes.find((a) => a.slave === axis.slave) : undefined);
  const u = $derived(unitLabel(axis?.unit));

  const warningsFor = (name: string) => sd.warnings.filter((w) => w.startsWith(name + ':')).map((w) => w.slice(name.length + 1).trim());
  const generalWarnings = $derived(sd.warnings.filter((w) => !draft?.axes.some((a) => w.startsWith(a.name + ':'))));

  const computed = $derived.by(() => {
    if (!axis || !(encCounts > 0)) return NaN;
    if (axis.unit === 'mm') return lead > 0 ? (encCounts * (ratio > 0 ? ratio : 1)) / lead : NaN;
    return ratio > 0 ? (encCounts * ratio) / 360 : NaN;
  });

  const slaveChoices = $derived.by(() => {
    const set = new Set<number>();
    scanCache.slaves?.forEach((s) => s.profile_id && set.add(s.position));
    live.axes.forEach((a) => set.add(a.slave));
    draft?.axes.forEach((a) => set.add(a.slave));
    return [...set].sort((a, b) => a - b);
  });

  async function load(force = false) {
    if (sd.draft && !force) return;
    loading = true;
    try {
      sd.load(await api.getSetup());
      sd.error = '';
    } catch (e) { sd.error = msg(e); } finally { loading = false; }
  }
  onMount(() => load());

  function localProblems(): string {
    for (const a of draft?.axes ?? []) {
      const nums: [string, unknown][] = [
        ['scale', a.counts_per_unit], ['negative travel', a.travel_neg], ['positive travel', a.travel_pos],
        ['max velocity', a.max_vel], ['max acceleration', a.max_accel], ['max jerk', a.max_jerk],
        ['following error trip', a.ferr_trip],
      ];
      for (const [what, v] of nums) if (typeof v !== 'number' || !Number.isFinite(v)) return `${a.name || 'Axis'}: ${what} needs a number.`;
    }
    return '';
  }

  async function save() {
    if (!draft) return;
    sd.savedNote = '';
    const problem = localProblems();
    if (problem) { sd.error = problem; return; }
    saving = true;
    try {
      const body = JSON.parse(JSON.stringify(draft));
      for (const a of body.axes) {
        a.stimulus = Object.fromEntries(Object.entries(a.stimulus ?? {}).filter(([, v]) => typeof v === 'number' && Number.isFinite(v as number)));
      }
      const out = await api.putSetup(body);
      sd.load(out.setup);
      sd.warnings = out.warnings;
      sd.error = '';
      sd.savedNote = out.warnings.length ? `Saved, with ${out.warnings.length} thing${out.warnings.length === 1 ? '' : 's'} to check.` : 'Saved. No warnings.';
      live.loadSetup();
    } catch (e) { sd.error = msg(e); } finally { saving = false; }
  }

  async function discard() {
    sd.warnings = []; sd.savedNote = ''; sd.importNotes = [];
    await load(true);
  }

  async function importIni() {
    importing = true; importError = ''; sd.importNotes = [];
    const from = live.log.length ? live.log[live.log.length - 1] : null;
    try {
      const setup = await api.importLinuxcnc(iniPath);
      const keepIface = draft?.interface;
      sd.draft = JSON.parse(JSON.stringify(setup));
      if (sd.draft && !sd.draft.interface && keepIface) sd.draft.interface = keepIface;
      sd.selected = 0;
      sd.warnings = []; sd.savedNote = '';
      // The importer reports what it could not carry over as log lines.
      const i = from ? live.log.indexOf(from) : -1;
      sd.importNotes = live.log.slice(i + 1).filter((l) => l.level !== 'info').map((l) => l.message.replace(/^Import:\s*/, ''));
    } catch (e) { importError = msg(e); } finally { importing = false; }
  }

  function addAxis() {
    if (!draft) return;
    const used = new Set(draft.axes.map((a) => a.name));
    const usedSlaves = new Set(draft.axes.map((a) => a.slave));
    const name = AXIS_NAMES.find((n) => !used.has(n)) ?? `J${draft.axes.length}`;
    const slave = slaveChoices.find((s) => !usedSlaves.has(s)) ?? (Math.max(-1, ...usedSlaves) + 1);
    draft.axes.push(blankAxis(name, slave));
    sd.selected = draft.axes.length - 1;
  }
  function removeAxis() {
    if (!draft || !axis) return;
    draft.axes.splice(sd.selected, 1);
    sd.selected = Math.max(0, sd.selected - 1);
  }
  function addLimit() {
    if (!axis) return;
    const used = new Set(axis.limit_inputs.map((l) => l.bit));
    const bit = [0, 1, 2, 3, 4].find((b) => !used.has(b)) ?? 0;
    axis.limit_inputs.push({ bit, active_high: true, side: 'both', label: '' } as LimitInput);
  }
  const diCount = $derived(Math.max(5, liveAxis?.di.length ?? 0));
  const mapped = (bit: number) => axis?.limit_inputs.find((l) => l.bit === bit);
</script>

<div class="page">
  <div class="page-head">
    <h1>Machine setup</h1>
    {#if draft}
      <label class="field inline"><span>Name</span><input class="input" bind:value={draft.name} style="width: 220px" /></label>
      <label class="field inline"><span>Bus cycle</span>
        <select class="input num" bind:value={draft.cycle_us} style="width: 116px">
          {#each [500, 1000, 2000, 4000] as c}<option value={c}>{c} &micro;s</option>{/each}
        </select>
      </label>
    {/if}
    <span class="spacer"></span>
    {#if sd.dirty}<span class="tag warn">Unsaved changes</span>{/if}
    <button class="btn" onclick={discard} disabled={!sd.dirty || saving}>Discard changes</button>
    <button class="btn primary" onclick={save} disabled={!draft || saving || (!sd.dirty && !sd.warnings.length && !!sd.savedNote)}>{saving ? 'Saving…' : 'Save setup'}</button>
  </div>

  {#if sd.error}<p class="note error gap">{sd.error}</p>{/if}
  {#if sd.savedNote && !sd.dirty}<p class="note gap" class:ok={!sd.warnings.length} class:warn={sd.warnings.length > 0}>{sd.savedNote}</p>{/if}
  {#if generalWarnings.length}
    <div class="note warn gap"><ul>{#each generalWarnings as w}<li>{w}</li>{/each}</ul></div>
  {/if}

  <div class="import">
    <label class="field grow"><span>Start from a LinuxCNC config</span>
      <input class="input num" style="text-align:left" bind:value={iniPath} placeholder="/home/you/linuxcnc/configs/mill/mill.ini" spellcheck="false"
        onkeydown={(e) => { if (e.key === 'Enter' && iniPath.trim()) importIni(); }} />
    </label>
    <button class="btn" onclick={importIni} disabled={importing || !iniPath.trim()}>{importing ? 'Reading…' : 'Import INI'}</button>
    {#if draft?.source && draft.source !== 'manual'}<span class="small muted src">Imported from {draft.source}. Review, then save.</span>{/if}
  </div>
  {#if importError}<p class="note error gap">{importError}</p>{/if}
  {#if sd.importNotes.length}
    <div class="note warn gap"><div><strong>The import left these for you to check</strong><ul>{#each sd.importNotes as n}<li>{n}</li>{/each}</ul></div></div>
  {/if}

  {#if loading && !draft}
    <p class="empty">Reading the saved setup.</p>
  {:else if draft}
    <div class="body">
      <div class="axes">
        <div class="tabs" role="tablist" aria-label="Axes" aria-orientation="vertical">
          {#each draft.axes as a, i}
            {@const n = warningsFor(a.name).length}
            <button role="tab" aria-selected={i === sd.selected} onclick={() => (sd.selected = i)}>
              <span class="nm">{a.name || '?'}</span>
              <span class="sub">drive {a.slave}</span>
              {#if n}<span class="tag warn" title="{n} warning(s)">{n}</span>{/if}
            </button>
          {/each}
        </div>
        <button class="btn sm" onclick={addAxis}>Add axis</button>
        {#if axis}<button class="btn sm quiet" onclick={removeAxis}>Remove {axis.name}</button>{/if}
      </div>

      {#if !axis}
        <p class="empty">No axes yet. Add one, or connect to a bus so the drives found there become axes.</p>
      {:else}
        <div class="form" role="tabpanel">
          {#if warningsFor(axis.name).length}
            <div class="note warn span"><ul>{#each warningsFor(axis.name) as w}<li>{w}</li>{/each}</ul></div>
          {/if}

          <section class="section">
            <h2>Drive and units</h2>
            <div class="g2">
              <label class="field"><span>Axis name</span><input class="input" bind:value={axis.name} maxlength="8" /></label>
              <label class="field"><span>Drive (bus position)</span>
                <select class="input num" bind:value={axis.slave}>
                  {#each slaveChoices as s}<option value={s}>{s}</option>{/each}
                </select>
              </label>
            </div>
            <div class="g2">
              <div class="field"><span>Unit</span>
                <div class="seg">
                  <button aria-pressed={axis.unit === 'mm'} onclick={() => (axis.unit = 'mm')}>mm, linear</button>
                  <button aria-pressed={axis.unit === 'deg'} onclick={() => (axis.unit = 'deg')}>deg, rotary</button>
                </div>
              </div>
              <div class="field"><span>Direction</span>
                <div class="seg">
                  <button aria-pressed={axis.direction === 1} onclick={() => (axis.direction = 1)}>Normal</button>
                  <button aria-pressed={axis.direction === -1} onclick={() => (axis.direction = -1)}>Reversed</button>
                </div>
              </div>
            </div>
            <label class="check"><input type="checkbox" bind:checked={axis.vertical} /> Vertical axis, loaded by gravity</label>
            {#if axis.vertical}<p class="small muted">Test moves start upward, and holding torque is not counted as noise.</p>{/if}

            <h2 class="sub-h">Scale</h2>
            <label class="field"><span>Encoder counts per {axis.unit === 'mm' ? 'mm' : 'degree'}</span>
              <div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.counts_per_unit} /><span class="unit">counts/{u}</span></div>
            </label>
            <div class="calc">
              <div class="g3">
                <label class="field"><span>Counts per motor rev</span><input class="input num" type="number" min="1" bind:value={encCounts} /></label>
                {#if axis.unit === 'mm'}
                  <label class="field"><span>Screw lead</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={lead} /><span class="unit">mm/rev</span></div></label>
                  <label class="field"><span>Motor revs / screw rev</span><input class="input num" type="number" step="any" min="0" bind:value={ratio} /></label>
                {:else}
                  <label class="field wide"><span>Motor revs per table rev</span><input class="input num" type="number" step="any" min="0" bind:value={ratio} /></label>
                {/if}
              </div>
              <div class="row">
                <span class="num res">{Number.isFinite(computed) ? trim(computed, 4) : '--'}<span class="unit">counts/{u}</span></span>
                <span class="grow"></span>
                <button class="btn sm" disabled={!Number.isFinite(computed)} onclick={() => (axis.counts_per_unit = Number(computed.toFixed(6)))}>Use this scale</button>
              </div>
            </div>
          </section>

          <section class="section">
            <h2>Travel from the armed position</h2>
            <p class="small muted lead">There is no homing. Where the axis sits when you arm it becomes zero, and every move stays inside this window.</p>
            <div class="g2">
              <label class="field"><span>Toward negative</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.travel_neg} /><span class="unit">{u}</span></div></label>
              <label class="field"><span>Toward positive</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.travel_pos} /><span class="unit">{u}</span></div></label>
            </div>
            <TravelBar travel={[-(axis.travel_neg || 0), axis.travel_pos || 0]} rel={0} unit={axis.unit} live={false} />

            <h2 class="sub-h">Motion limits</h2>
            <div class="g3">
              <label class="field"><span>Velocity</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.max_vel} /><span class="unit">{u}/s</span></div></label>
              <label class="field"><span>Acceleration</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.max_accel} /><span class="unit">{u}/s&sup2;</span></div></label>
              <label class="field"><span>Jerk</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.max_jerk} /><span class="unit">{u}/s&sup3;</span></div></label>
            </div>
            {#if axis.unit === 'mm' && axis.max_vel > 0}
              <p class="small muted">Velocity is {trim(axis.max_vel * 0.06, 2)} m/min. Acceleration is {trim(axis.max_accel / 9806.65, 2)} g.</p>
            {/if}

            <h2 class="sub-h">Test move for tuning</h2>
            <div class="g3">
              <label class="field"><span>Stroke</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.stimulus.stroke} placeholder="auto" /><span class="unit">{u}</span></div></label>
              <label class="field"><span>Feed</span><div class="with-unit"><input class="input num" type="number" step="any" min="0" bind:value={axis.stimulus.feed} placeholder="auto" /><span class="unit">{u}/min</span></div></label>
              <label class="field"><span>Cycles</span><input class="input num" type="number" min="1" max="20" bind:value={axis.stimulus.cycles} placeholder="auto" /></label>
            </div>
          </section>

          <section class="section">
            <h2>Limit inputs</h2>
            <p class="small muted lead">
              {#if liveAxis}Press a switch by hand and watch which input lights.{:else}Connect to the bus to see the drive's inputs live.{/if}
            </p>
            <div class="di" class:dead={!liveAxis} aria-label="Drive digital inputs, live">
              {#each Array(diCount) as _, bit}
                {@const m = mapped(bit)}
                <div class="dibit" class:mapped={!!m}>
                  <span class="lamp" class:on={liveAxis?.di[bit]} class:red={!!m}></span>
                  <span class="num">DI{bit + 1}</span>
                  <span class="use">{m ? (m.side === 'both' ? 'both ends' : m.side === 'neg' ? 'negative' : 'positive') : ''}</span>
                </div>
              {/each}
            </div>

            {#each axis.limit_inputs as li, i}
              <div class="lim">
                <label class="field"><span>Input</span>
                  <select class="input num" bind:value={li.bit}>{#each Array(diCount) as _, b}<option value={b}>DI{b + 1}</option>{/each}</select>
                </label>
                <label class="field"><span>End</span>
                  <select class="input" bind:value={li.side}>
                    <option value="neg">Negative</option><option value="pos">Positive</option><option value="both">Both ends</option>
                  </select>
                </label>
                <label class="field"><span>Tripped when</span>
                  <select class="input" bind:value={li.active_high}><option value={true}>Input on</option><option value={false}>Input off</option></select>
                </label>
                <label class="field lbl"><span>Label</span><input class="input" bind:value={li.label} placeholder="e.g. X end stops" /></label>
                <button class="btn sm quiet rm" onclick={() => axis.limit_inputs.splice(i, 1)} aria-label="Remove this limit input">Remove</button>
              </div>
            {/each}
            {#if !axis.limit_inputs.length}
              <p class="note warn">No limit input. Only the travel window protects this axis.</p>
            {/if}
            <div><button class="btn sm" onclick={addLimit} disabled={axis.limit_inputs.length >= diCount}>Add a limit input</button></div>

            <h2 class="sub-h">Following error trip</h2>
            <label class="field"><span>Stop when the error exceeds</span>
              <div class="with-unit" style="max-width: 190px"><input class="input num" type="number" step="any" min="0" bind:value={axis.ferr_trip} /><span class="unit">{u}</span></div>
            </label>
            <p class="small muted">Checked by this PC every cycle, on top of the drive's own window (0x6065).</p>
          </section>
        </div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .field.inline { display: flex; align-items: center; gap: 8px; }
  .gap { margin-bottom: 10px; }
  .import { display: flex; align-items: flex-end; gap: 10px; margin-bottom: 12px; max-width: 980px; }
  .import .src { align-self: center; padding-top: 18px; }

  .body { display: grid; grid-template-columns: 150px minmax(0, 1fr); gap: 22px; align-items: start; }
  .axes { display: grid; gap: 8px; }
  .tabs { display: grid; border-top: 2px solid var(--ink); }
  .tabs button {
    display: grid; grid-template-columns: 30px 1fr auto; align-items: center; gap: 6px; text-align: left;
    padding: 7px 8px; border: 0; border-bottom: 1px solid var(--rule); background: transparent; cursor: pointer;
  }
  .tabs button:hover { background: var(--panel-raised); }
  .tabs button[aria-selected='true'] { background: var(--well); box-shadow: inset 4px 0 0 var(--blue); }
  .tabs .nm { font-size: 24px; font-weight: 600; line-height: 1; }
  .tabs .sub { font-size: 13.5px; color: var(--ink-2); }
  .tabs .tag { height: 20px; padding: 0 6px; }

  .form { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0 24px; align-items: start; }
  .form .span { grid-column: 1 / -1; margin-bottom: 12px; }
  .form .section { display: grid; gap: 9px; align-content: start; }
  .form .section > h2 { margin: 0; }
  .sub-h { margin-top: 8px !important; padding-top: 9px; border-top: 1px solid var(--rule); }
  .lead { margin-top: -4px; }
  .g2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .g3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; align-items: end; }
  .g3 .wide { grid-column: span 2; }
  .seg { width: 100%; }
  .seg button { flex: 1; padding: 0 6px; }
  .calc { background: var(--panel-raised); border: 1px solid var(--rule); border-radius: var(--r); padding: 8px 10px; display: grid; gap: 8px; }
  .calc .field > span { font-size: 13px; }
  .calc .res { font-size: 16px; }

  .di { display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px; }
  .dibit { display: grid; justify-items: center; gap: 3px; padding: 7px 2px 5px; border: 1px solid var(--rule); border-radius: var(--r); background: var(--panel-raised); font-size: 12.5px; min-height: 62px; align-content: start; }
  .dibit.mapped { border-color: var(--ink-2); background: var(--well); }
  .dibit .lamp { width: 16px; height: 16px; }
  .dibit .use { font-family: var(--sans); font-size: 12.5px; color: var(--ink-2); line-height: 1; }
  .di.dead .lamp { opacity: 0.45; }
  .lim { display: grid; grid-template-columns: 74px 1fr 1fr; gap: 6px 8px; align-items: end; padding: 8px 0 2px; border-top: 1px solid var(--rule); }
  .lim .lbl { grid-column: 1 / 3; }
  .lim .rm { justify-self: end; }

  @media (max-width: 1500px) {
    .body { grid-template-columns: 128px minmax(0, 1fr); gap: 16px; }
    .form { gap: 0 16px; }
    .g3 { gap: 6px; }
    .with-unit { gap: 4px; }
    .with-unit .unit { min-width: 0; font-size: 12.5px; }
  }
</style>
