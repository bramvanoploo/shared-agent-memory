<script lang="ts">
  import { onMount } from 'svelte';

  interface Props {
    class?: string;
  }

  let { class: className = '' }: Props = $props();

  let canvasEl = $state<HTMLCanvasElement | null>(null);

  onMount(() => {
    const api = (
      globalThis as unknown as {
        __MEMSTORE_WAVE_GRID__?: {
          start: (el: HTMLCanvasElement, opts: Record<string, unknown>) => () => void;
        };
      }
    ).__MEMSTORE_WAVE_GRID__;
    if (!canvasEl || !api) return;
    return api.start(canvasEl, {});
  });
</script>

<canvas
  bind:this={canvasEl}
  data-testid="wave-grid-background"
  aria-hidden="true"
  class="pointer-events-none fixed inset-0 z-0 h-full w-full {className}"
></canvas>
