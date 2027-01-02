<script lang="ts">
  import { Dialog } from 'bits-ui';
  import { AlertTriangle, X } from '@lucide/svelte';
  import Button from './ui/Button.svelte';

  type Props = {
    open: boolean;
    title: string;
    description: string;
    confirmLabel: string;
    destructive?: boolean;
    busy?: boolean;
    error?: string | null;
    onconfirm: () => void;
    oncancel: () => void;
  };

  let {
    open = $bindable(false),
    title,
    description,
    confirmLabel,
    destructive = false,
    busy = false,
    error = null,
    onconfirm,
    oncancel,
  }: Props = $props();
</script>

<Dialog.Root bind:open onOpenChange={(next) => { if (!next) oncancel(); }}>
  <Dialog.Portal>
    <Dialog.Overlay class="fixed inset-0 z-50 bg-black/50 backdrop-blur-[2px]" />
    <Dialog.Content
      data-testid="confirm-modal"
      class="fixed left-1/2 top-1/2 z-[60] w-[min(420px,calc(100vw-24px))] -translate-x-1/2 -translate-y-1/2 rounded-lg border border-border bg-card p-5 text-card-foreground shadow-xl focus:outline-none"
    >
      <div class="flex items-start gap-3">
        <div
          class="flex size-9 shrink-0 items-center justify-center rounded-lg {destructive
            ? 'bg-destructive/15 text-destructive'
            : 'bg-amber-500/15 text-amber-600 dark:text-amber-400'}"
        >
          <AlertTriangle class="size-4.5" />
        </div>
        <div class="min-w-0 flex-1">
          <Dialog.Title class="text-sm font-semibold text-foreground">{title}</Dialog.Title>
          <Dialog.Description class="mt-1 text-xs leading-relaxed text-muted-foreground">
            {description}
          </Dialog.Description>
        </div>
        <Dialog.Close
          class="inline-flex size-7 cursor-pointer items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
          aria-label="Close confirmation"
        >
          <X class="size-4" />
        </Dialog.Close>
      </div>

      {#if error}
        <p
          role="alert"
          class="mt-3 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive"
        >
          {error}
        </p>
      {/if}

      <div class="mt-5 flex justify-end gap-2">
        <Button variant="outline" onclick={() => { open = false; oncancel(); }} disabled={busy}>
          Cancel
        </Button>
        <Button
          variant={destructive ? 'destructive' : 'default'}
          onclick={onconfirm}
          disabled={busy}
          data-testid="confirm-action-btn"
        >
          {busy ? 'Working…' : confirmLabel}
        </Button>
      </div>
    </Dialog.Content>
  </Dialog.Portal>
</Dialog.Root>
