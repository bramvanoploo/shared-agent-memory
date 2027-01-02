<script lang="ts">
  import { AlertCircle, CheckCircle2, Info, X } from '@lucide/svelte';
  import type { ToastMessage } from '$lib/types';

  type Props = {
    toasts: ToastMessage[];
    ondismiss: (id: number) => void;
  };

  let { toasts, ondismiss }: Props = $props();
</script>

{#if toasts.length > 0}
  <div
    class="pointer-events-none fixed bottom-4 right-4 z-[80] flex w-[min(380px,calc(100vw-32px))] flex-col gap-2"
    aria-live="polite"
  >
    {#each toasts as toast (toast.id)}
      <div
        role="status"
        class="pointer-events-auto flex items-start gap-2.5 rounded-lg border bg-card p-3 text-card-foreground shadow-lg {toast.variant ===
        'destructive'
          ? 'border-destructive/40'
          : toast.variant === 'warning'
            ? 'border-amber-500/40'
            : toast.variant === 'success'
              ? 'border-emerald-500/40'
              : 'border-border'}"
      >
        {#if toast.variant === 'success'}
          <CheckCircle2 class="mt-0.5 size-4 shrink-0 text-emerald-500" />
        {:else if toast.variant === 'warning'}
          <AlertCircle class="mt-0.5 size-4 shrink-0 text-amber-500" />
        {:else if toast.variant === 'destructive'}
          <AlertCircle class="mt-0.5 size-4 shrink-0 text-destructive" />
        {:else}
          <Info class="mt-0.5 size-4 shrink-0 text-primary" />
        {/if}
        <div class="min-w-0 flex-1">
          <p class="text-xs font-medium text-foreground">{toast.title}</p>
          {#if toast.description}
            <p class="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
              {toast.description}
            </p>
          {/if}
          {#if toast.action}
            <button
              type="button"
              class="mt-1.5 cursor-pointer text-[11px] font-medium text-primary hover:underline"
              onclick={() => {
                toast.action?.onClick();
                ondismiss(toast.id);
              }}
            >
              {toast.action.label}
            </button>
          {/if}
        </div>
        <button
          type="button"
          class="inline-flex size-6 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
          aria-label="Dismiss notification"
          onclick={() => ondismiss(toast.id)}
        >
          <X class="size-3.5" />
        </button>
      </div>
    {/each}
  </div>
{/if}
