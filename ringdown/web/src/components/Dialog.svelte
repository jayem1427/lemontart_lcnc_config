<script lang="ts">
  import type { Snippet } from 'svelte';

  let { open = $bindable(false), title, children, footer }: {
    open?: boolean; title: string; children: Snippet; footer?: Snippet;
  } = $props();

  let el: HTMLDialogElement;

  $effect(() => {
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  });
</script>

<dialog class="dlg" bind:this={el} onclose={() => (open = false)} aria-labelledby="dlg-title">
  {#if open}
    <div class="dlg-head"><h1 id="dlg-title">{title}</h1></div>
    <div class="dlg-body">{@render children()}</div>
    {#if footer}<div class="dlg-foot">{@render footer()}</div>{/if}
  {/if}
</dialog>
