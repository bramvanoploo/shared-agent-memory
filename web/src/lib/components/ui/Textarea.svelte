<script lang="ts">
  import type { HTMLTextareaAttributes } from 'svelte/elements';
  import { cn } from '$lib/utils';

  type Props = HTMLTextareaAttributes & {
    value?: string;
    ref?: HTMLTextAreaElement | null;
  };

  let {
    class: className = '',
    value = $bindable(''),
    ref = $bindable(null),
    ...restProps
  }: Props = $props();
</script>

<textarea
  bind:this={ref}
  bind:value
  class={cn(
    'flex min-h-[84px] w-full resize-y rounded-md border border-input bg-background px-2.5 py-2 text-xs leading-relaxed text-foreground placeholder:text-muted-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50',
    className,
  )}
  {...restProps}
></textarea>
