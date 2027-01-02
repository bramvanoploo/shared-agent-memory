<script lang="ts">
  import { Ban, Check, Copy, GitBranch, Pencil, Trash2 } from '@lucide/svelte';
  import Badge from './ui/Badge.svelte';
  import Button from './ui/Button.svelte';
  import type { MemoryEntry, ToastMessage } from '$lib/types';
  import { formatDateShort, formatDateTime } from '$lib/utils';

  type Props = {
    entry: MemoryEntry;
    onfilterproject: (project: string) => void;
    onfiltertag: (tag: string) => void;
    onselectentry: (id: number) => void;
    onedit: (entry: MemoryEntry) => void;
    onreject: (entry: MemoryEntry) => void;
    ondelete: (entry: MemoryEntry) => void;
    ontoast: (toast: Omit<ToastMessage, 'id'>) => void;
  };

  let {
    entry,
    onfilterproject,
    onfiltertag,
    onselectentry,
    onedit,
    onreject,
    ondelete,
    ontoast,
  }: Props = $props();

  let copied = $state(false);

  function statusVariant(status: MemoryEntry['status']): 'success' | 'warning' | 'destructive' {
    if (status === 'active') return 'success';
    if (status === 'superseded') return 'warning';
    return 'destructive';
  }

  function legacyCopy(text: string): boolean {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.top = '-9999px';
    document.body.appendChild(textarea);
    textarea.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } catch {
      ok = false;
    }
    textarea.remove();
    return ok;
  }

  async function copyClaim() {
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(entry.claim);
        ok = true;
      }
    } catch {
      ok = false;
    }
    if (!ok) ok = legacyCopy(entry.claim);
    if (!ok) {
      ontoast({
        title: 'Copy failed',
        description: 'Clipboard access is unavailable in this browser.',
        variant: 'destructive',
      });
      return;
    }
    copied = true;
    setTimeout(() => {
      copied = false;
    }, 1500);
    ontoast({ title: 'Copied claim to clipboard', variant: 'success' });
  }

  const osLabel = $derived(
    entry.source_os && entry.source_os_version
      ? `${entry.source_os} (${entry.source_os_version})`
      : entry.source_os || entry.source_os_version || '—',
  );
</script>

<div class="flex flex-col gap-5" data-testid="detail-panel">
  <div class="flex flex-wrap items-start justify-between gap-2">
    <div class="flex flex-wrap items-center gap-1.5">
      <span class="font-mono text-xs font-semibold text-muted-foreground">#{entry.id}</span>
      <Badge variant={statusVariant(entry.status)}>{entry.status}</Badge>
      <Badge variant="outline">{entry.kind}</Badge>
    </div>

    <div class="flex flex-wrap items-center gap-1.5">
      <Button variant="outline" size="sm" onclick={copyClaim} title="Copy claim">
        {#if copied}
          <Check class="size-3.5 text-emerald-500" />
          <span>Copied</span>
        {:else}
          <Copy class="size-3.5" />
          <span>Copy</span>
        {/if}
      </Button>
      <Button
        variant="outline"
        size="sm"
        onclick={() => onedit(entry)}
        data-testid="detail-edit-btn"
      >
        <Pencil class="size-3.5" />
        <span>Edit</span>
      </Button>
      {#if entry.status !== 'rejected'}
        <Button
          variant="outline"
          size="sm"
          onclick={() => onreject(entry)}
          data-testid="detail-reject-btn"
        >
          <Ban class="size-3.5" />
          <span>Reject</span>
        </Button>
      {/if}
      <Button
        variant="ghost"
        size="sm"
        class="text-destructive hover:bg-destructive/10 hover:text-destructive"
        onclick={() => ondelete(entry)}
        data-testid="detail-delete-btn"
        aria-label="Delete memory"
        title="Delete memory permanently"
      >
        <Trash2 class="size-3.5" />
      </Button>
    </div>
  </div>

  <section class="space-y-1.5">
    <h3 class="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">Claim</h3>
    <p class="whitespace-pre-wrap break-words text-sm font-medium leading-relaxed text-foreground">
      {entry.claim}
    </p>
  </section>

  {#if entry.rationale}
    <section class="space-y-1.5">
      <h3 class="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
        Rationale
      </h3>
      <p class="whitespace-pre-wrap break-words text-xs leading-relaxed text-muted-foreground">
        {entry.rationale}
      </p>
    </section>
  {/if}

  {#if entry.project || entry.tags.length > 0}
    <section class="space-y-2">
      <h3 class="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
        Project &amp; tags
      </h3>
      <div class="flex flex-wrap gap-1.5">
        {#if entry.project}
          <button
            type="button"
            onclick={() => onfilterproject(entry.project!)}
            class="cursor-pointer rounded-full border border-primary/25 bg-primary/10 px-2.5 py-0.5 text-[11px] font-medium text-primary transition-colors hover:bg-primary/20"
            title={`Filter by project ${entry.project}`}
          >
            {entry.project}
          </button>
        {/if}
        {#each entry.tags as tag (tag)}
          <button
            type="button"
            onclick={() => onfiltertag(tag)}
            class="cursor-pointer rounded-full border border-border bg-secondary px-2 py-0.5 font-mono text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-foreground"
            title={`Filter by tag ${tag}`}
          >
            #{tag}
          </button>
        {/each}
      </div>
    </section>
  {/if}

  <section class="space-y-2 border-t border-border pt-4">
    <h3 class="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
      Provenance
    </h3>
    <dl class="grid grid-cols-[96px_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-xs">
      <dt class="text-muted-foreground">Agent</dt>
      <dd class="truncate text-foreground">{entry.source_agent || '—'}</dd>
      <dt class="text-muted-foreground">Host</dt>
      <dd class="truncate text-foreground">{entry.source_host || '—'}</dd>
      <dt class="text-muted-foreground">OS</dt>
      <dd class="break-words text-foreground">{osLabel}</dd>
      {#if entry.source_session}
        <dt class="text-muted-foreground">Session</dt>
        <dd class="break-all font-mono text-[11px] text-foreground">{entry.source_session}</dd>
      {/if}
      {#if entry.source_ref}
        <dt class="text-muted-foreground">Ref</dt>
        <dd class="break-all font-mono text-[11px] text-foreground">{entry.source_ref}</dd>
      {/if}
      <dt class="text-muted-foreground">Created</dt>
      <dd class="text-foreground" title={entry.created_at}>{formatDateTime(entry.created_at)}</dd>
      <dt class="text-muted-foreground">Updated</dt>
      <dd class="text-foreground" title={entry.updated_at}>{formatDateTime(entry.updated_at)}</dd>
    </dl>
  </section>

  {#if entry.chain && entry.chain.length > 1}
    <section class="space-y-2 border-t border-border pt-4" data-testid="revision-chain">
      <h3
        class="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground"
      >
        <GitBranch class="size-3.5" />
        <span>Revision chain ({entry.chain.length})</span>
      </h3>
      <div class="flex flex-col gap-1.5">
        {#each entry.chain as item (item.id)}
          <button
            type="button"
            onclick={() => onselectentry(item.id)}
            aria-current={item.id === entry.id ? 'true' : undefined}
            class="w-full cursor-pointer rounded-md border p-2.5 text-left transition-colors {item.id ===
            entry.id
              ? 'border-primary bg-primary/10'
              : 'border-border bg-background hover:border-foreground/30 hover:bg-accent/60'}"
          >
            <div class="mb-1 flex flex-wrap items-center gap-1.5">
              <span class="font-mono text-[11px] font-semibold text-muted-foreground">
                #{item.id}
              </span>
              <Badge variant={statusVariant(item.status)}>{item.status}</Badge>
              <span class="text-[11px] text-muted-foreground">
                {formatDateShort(item.created_at)}
              </span>
            </div>
            <p class="line-clamp-2 text-xs text-foreground">{item.claim}</p>
          </button>
        {/each}
      </div>
    </section>
  {/if}
</div>
