<script lang="ts">
  import { Lock, AlertCircle } from '@lucide/svelte';
  import Button from './ui/Button.svelte';
  import Card from './ui/Card.svelte';
  import Input from './ui/Input.svelte';

  type Props = {
    message?: string;
    error?: string | null;
    busy?: boolean;
    onsubmit: (apiKey: string) => void;
  };

  let {
    message = 'Enter the server MEMORY_API_KEY to access shared memories. It is stored in this browser until you sign out or the key changes.',
    error = null,
    busy = false,
    onsubmit,
  }: Props = $props();

  let keyInput = $state('');

  function handleSubmit(e: SubmitEvent) {
    e.preventDefault();
    const trimmed = keyInput.trim();
    if (!trimmed || busy) return;
    onsubmit(trimmed);
  }
</script>

<div
  class="fixed inset-0 z-50 flex items-center justify-center bg-background/60 p-4 backdrop-blur-xs"
  data-testid="auth-gate"
>
  <Card class="w-full max-w-md border-border/90 p-6 shadow-xl">
    <div class="mb-5 flex items-start gap-3">
      <div
        class="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary"
      >
        <Lock class="size-4.5" />
      </div>
      <div class="min-w-0">
        <h1 class="text-base font-semibold tracking-tight text-foreground">API key required</h1>
        <p class="mt-1 text-xs leading-relaxed text-muted-foreground" data-testid="auth-message">
          {message}
        </p>
      </div>
    </div>

    <form class="space-y-4" onsubmit={handleSubmit}>
      <div class="space-y-1.5">
        <label for="api-key-input" class="block text-xs font-medium text-foreground">
          API key
        </label>
        <Input
          id="api-key-input"
          type="password"
          autocomplete="current-password"
          placeholder="Paste MEMORY_API_KEY…"
          bind:value={keyInput}
          disabled={busy}
          autofocus
          required
        />
      </div>

      {#if error}
        <div
          role="alert"
          data-testid="auth-error"
          class="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive"
        >
          <AlertCircle class="mt-0.5 size-3.5 shrink-0" />
          <span>{error}</span>
        </div>
      {/if}

      <div class="flex justify-end">
        <Button type="submit" disabled={busy || !keyInput.trim()} data-testid="auth-submit">
          {busy ? 'Unlocking…' : 'Unlock'}
        </Button>
      </div>
    </form>
  </Card>
</div>
