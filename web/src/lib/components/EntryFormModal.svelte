<script lang="ts">
  import { Dialog } from 'bits-ui';
  import { AlertCircle, GitBranch, Info, Plus, X } from '@lucide/svelte';
  import Button from './ui/Button.svelte';
  import Input from './ui/Input.svelte';
  import Select from './ui/Select.svelte';
  import Textarea from './ui/Textarea.svelte';
  import type { MemoryEntry, RememberResponse, ReviseResponse } from '$lib/types';
  import {
    buildReviseSchema,
    createEntrySchema,
    isContentRevision,
    KIND_PRESETS,
    MAX_CLAIM_CHARS,
    MAX_KIND_CHARS,
    MAX_META_CHARS,
    MAX_RATIONALE_CHARS,
    MAX_TAGS,
    validateTag,
  } from '$lib/validation';
  import { ApiError, EmbedderUnavailableError, type ApiClient } from '$lib/api';

  const CUSTOM_KIND_VALUE = '__custom__';

  type Props = {
    open: boolean;
    mode: 'create' | 'edit';
    entry?: MemoryEntry | null;
    existingProjects: string[];
    api: ApiClient;
    onclose: () => void;
    oncreated: (res: RememberResponse) => void;
    onrevised: (res: ReviseResponse, isNewRevision: boolean) => void;
    onselectsimilar?: (id: number) => void;
  };

  let {
    open = $bindable(false),
    mode,
    entry = null,
    existingProjects,
    api,
    onclose,
    oncreated,
    onrevised,
    onselectsimilar,
  }: Props = $props();

  let claim = $state('');
  let rationale = $state('');
  let kindSelect = $state<string>('decision');
  let customKind = $state('');
  let project = $state('');
  let sourceAgent = $state('web-ui');
  let tags = $state<string[]>([]);
  let tagDraft = $state('');

  let fieldErrors = $state<Record<string, string>>({});
  let tagError = $state<string | null>(null);
  let formError = $state<string | null>(null);
  let submitting = $state(false);

  const kindOptions = [
    { value: 'decision', label: 'decision' },
    { value: 'preference', label: 'preference' },
    { value: 'fact', label: 'fact' },
    { value: 'root_cause', label: 'root_cause' },
    { value: 'note', label: 'note' },
    { value: CUSTOM_KIND_VALUE, label: 'Custom…' },
  ];

  const isLockedContent = $derived(mode === 'edit' && entry !== null && entry.status !== 'active');

  const willCreateRevision = $derived(
    mode === 'edit' && entry !== null && entry.status === 'active'
      ? isContentRevision({ claim: entry.claim, rationale: entry.rationale }, { claim, rationale })
      : false,
  );

  const effectiveKind = $derived(
    kindSelect === CUSTOM_KIND_VALUE ? customKind : kindSelect,
  );

  $effect(() => {
    if (!open) return;
    fieldErrors = {};
    tagError = null;
    formError = null;
    tagDraft = '';
    submitting = false;

    if (mode === 'edit' && entry) {
      claim = entry.claim;
      rationale = entry.rationale ?? '';
      if ((KIND_PRESETS as readonly string[]).includes(entry.kind)) {
        kindSelect = entry.kind;
        customKind = '';
      } else {
        kindSelect = CUSTOM_KIND_VALUE;
        customKind = entry.kind;
      }
      project = entry.project ?? '';
      sourceAgent = entry.source_agent ?? 'web-ui';
      tags = [...(entry.tags ?? [])];
    } else {
      claim = '';
      rationale = '';
      kindSelect = 'decision';
      customKind = '';
      project = '';
      sourceAgent = 'web-ui';
      tags = [];
    }
  });

  function tryAddTag(raw: string): boolean {
    const cleaned = raw.trim();
    if (!cleaned) return true;
    const res = validateTag(cleaned, tags);
    if (!res.ok) {
      tagError = res.error;
      return false;
    }
    tags = [...tags, res.value];
    tagError = null;
    tagDraft = '';
    return true;
  }

  function handleTagKeydown(e: KeyboardEvent) {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault();
      if (tagDraft.trim()) {
        tryAddTag(tagDraft);
      }
    } else if (e.key === 'Backspace' && !tagDraft && tags.length > 0) {
      tags = tags.slice(0, -1);
      tagError = null;
    }
  }

  function removeTag(tag: string) {
    tags = tags.filter((t) => t !== tag);
    tagError = null;
  }

  async function handleSubmit(e: SubmitEvent) {
    e.preventDefault();
    if (submitting) return;
    fieldErrors = {};
    formError = null;

    // Validate/flush any pending tag typed into the chip input before submit.
    if (tagDraft.trim()) {
      const ok = tryAddTag(tagDraft);
      if (!ok) return;
    }

    submitting = true;
    try {
      if (mode === 'create') {
        const parsed = createEntrySchema.safeParse({
          claim,
          rationale,
          kind: effectiveKind,
          project,
          source_agent: sourceAgent,
          tags,
        });
        if (!parsed.success) {
          const errs: Record<string, string> = {};
          for (const issue of parsed.error.issues) {
            const key = String(issue.path[0] ?? 'form');
            if (!errs[key]) errs[key] = issue.message;
          }
          fieldErrors = errs;
          return;
        }
        const res = await api.remember({
          claim: parsed.data.claim.trim(),
          rationale: parsed.data.rationale?.trim() || null,
          kind: parsed.data.kind,
          project: parsed.data.project || null,
          source_agent: parsed.data.source_agent || 'web-ui',
          tags: parsed.data.tags,
        });
        open = false;
        oncreated(res);
      } else if (entry) {
        const schema = buildReviseSchema({
          status: entry.status,
          claim: entry.claim,
          rationale: entry.rationale,
        });
        const parsed = schema.safeParse({ claim, rationale, project, tags });
        if (!parsed.success) {
          const errs: Record<string, string> = {};
          for (const issue of parsed.error.issues) {
            const key = String(issue.path[0] ?? 'form');
            if (!errs[key]) errs[key] = issue.message;
          }
          fieldErrors = errs;
          return;
        }
        const creatingRevision = willCreateRevision;
        const payload: Parameters<ApiClient['revise']>[0] = {
          id: entry.id,
          tags: parsed.data.tags,
          source_agent: sourceAgent.trim() || 'web-ui',
        };
        if (creatingRevision) {
          payload.claim = parsed.data.claim.trim();
          payload.rationale = parsed.data.rationale?.trim() || null;
        }
        if (parsed.data.project && parsed.data.project !== (entry.project ?? '')) {
          payload.project = parsed.data.project;
        }
        const res = await api.revise(payload);
        open = false;
        onrevised(res, creatingRevision);
      }
    } catch (err) {
      if (err instanceof EmbedderUnavailableError) {
        formError =
          'Embedding service is unavailable (HTTP 503). Wait for it to start and try again.';
      } else if (err instanceof ApiError) {
        if (err.status === 401) return; // Handled by AuthGate.
        formError = err.message;
      } else {
        formError = err instanceof Error ? err.message : 'Request failed';
      }
    } finally {
      submitting = false;
    }
  }
</script>

<Dialog.Root bind:open onOpenChange={(next) => { if (!next) onclose(); }}>
  <Dialog.Portal>
    <Dialog.Overlay class="fixed inset-0 z-50 bg-black/50 backdrop-blur-[2px]" />
    <Dialog.Content
      data-testid="entry-form-modal"
      class="fixed left-1/2 top-1/2 z-[60] flex max-h-[90dvh] w-[min(600px,calc(100vw-24px))] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-lg border border-border bg-card text-card-foreground shadow-xl focus:outline-none"
    >
      <div class="flex items-center justify-between border-b border-border px-5 py-3.5">
        <div>
          <Dialog.Title class="text-sm font-semibold text-foreground">
            {mode === 'create' ? 'New memory' : `Edit memory #${entry?.id ?? ''}`}
          </Dialog.Title>
          <Dialog.Description class="mt-0.5 text-[11px] text-muted-foreground">
            {mode === 'create'
              ? 'Store a durable decision, fact, preference, or root cause.'
              : 'Update metadata in place or revise content to preserve history.'}
          </Dialog.Description>
        </div>
        <Dialog.Close
          class="inline-flex size-8 cursor-pointer items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label="Close modal"
        >
          <X class="size-4" />
        </Dialog.Close>
      </div>

      <form class="flex min-h-0 flex-1 flex-col" onsubmit={handleSubmit} novalidate>
        <div class="space-y-4 overflow-y-auto px-5 py-4">
          {#if mode === 'edit' && entry}
            {#if isLockedContent}
              <div
                class="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300"
                data-testid="edit-locked-banner"
              >
                <Info class="mt-0.5 size-3.5 shrink-0" />
                <span>
                  This entry is <strong>{entry.status}</strong>. Claim and rationale are locked to preserve history; you can still update tags and project in place.
                </span>
              </div>
            {:else if willCreateRevision}
              <div
                class="flex items-start gap-2 rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-xs text-foreground"
                data-testid="revision-mode-banner"
              >
                <GitBranch class="mt-0.5 size-3.5 shrink-0 text-primary" />
                <span>
                  <strong>Creates a new revision.</strong> Entry #{entry.id} will be marked superseded and linked in the revision chain.
                </span>
              </div>
            {:else}
              <div
                class="flex items-start gap-2 rounded-md border border-border bg-secondary/50 px-3 py-2 text-xs text-muted-foreground"
                data-testid="inplace-mode-banner"
              >
                <Info class="mt-0.5 size-3.5 shrink-0" />
                <span>
                  <strong>Updates in place.</strong> Editing only tags or project keeps entry #{entry.id} unchanged in the chain.
                </span>
              </div>
            {/if}
          {/if}

          <div class="space-y-1.5">
            <div class="flex items-center justify-between">
              <label for="form-claim" class="text-xs font-medium text-foreground">
                Claim <span class="text-destructive">*</span>
              </label>
              <span class="text-[11px] tabular-nums text-muted-foreground">
                {claim.length.toLocaleString()} / {MAX_CLAIM_CHARS.toLocaleString()}
              </span>
            </div>
            <Textarea
              id="form-claim"
              bind:value={claim}
              disabled={isLockedContent || submitting}
              placeholder="What decision, fact, or conclusion should be remembered?"
              rows={3}
              aria-invalid={fieldErrors.claim ? 'true' : undefined}
            />
            {#if fieldErrors.claim}
              <p class="text-[11px] text-destructive" role="alert" data-testid="error-claim">
                {fieldErrors.claim}
              </p>
            {/if}
          </div>

          <div class="space-y-1.5">
            <div class="flex items-center justify-between">
              <label for="form-rationale" class="text-xs font-medium text-foreground">
                Rationale
              </label>
              <span class="text-[11px] tabular-nums text-muted-foreground">
                {rationale.length.toLocaleString()} / {MAX_RATIONALE_CHARS.toLocaleString()}
              </span>
            </div>
            <Textarea
              id="form-rationale"
              bind:value={rationale}
              disabled={isLockedContent || submitting}
              placeholder="Why was this decided? Trade-offs, context, or root cause."
              rows={3}
              aria-invalid={fieldErrors.rationale ? 'true' : undefined}
            />
            {#if fieldErrors.rationale}
              <p class="text-[11px] text-destructive" role="alert" data-testid="error-rationale">
                {fieldErrors.rationale}
              </p>
            {/if}
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {#if mode === 'create'}
              <div class="space-y-1.5">
                <label for="form-kind" class="block text-xs font-medium text-foreground">
                  Kind <span class="text-destructive">*</span>
                </label>
                <Select
                  id="form-kind"
                  options={kindOptions}
                  bind:value={kindSelect}
                  disabled={submitting}
                />
                {#if kindSelect === CUSTOM_KIND_VALUE}
                  <Input
                    id="form-custom-kind"
                    bind:value={customKind}
                    disabled={submitting}
                    maxlength={MAX_KIND_CHARS + 5}
                    placeholder="Custom kind (e.g. convention)"
                  />
                {/if}
                {#if fieldErrors.kind}
                  <p class="text-[11px] text-destructive" role="alert" data-testid="error-kind">
                    {fieldErrors.kind}
                  </p>
                {/if}
              </div>
            {:else if entry}
              <div class="space-y-1.5">
                <span class="block text-xs font-medium text-foreground">Kind</span>
                <div
                  class="flex h-8 items-center rounded-md border border-border bg-secondary/50 px-2.5 text-xs text-muted-foreground"
                >
                  {entry.kind}
                </div>
              </div>
            {/if}

            <div class="space-y-1.5">
              <label for="form-project" class="block text-xs font-medium text-foreground">
                Project
              </label>
              <Input
                id="form-project"
                bind:value={project}
                disabled={submitting}
                placeholder="e.g. shared-agent-memory"
                aria-invalid={fieldErrors.project ? 'true' : undefined}
              />
              {#if existingProjects.length > 0}
                <div class="flex flex-wrap gap-1 pt-0.5">
                  {#each existingProjects.slice(0, 6) as p (p)}
                    <button
                      type="button"
                      class="cursor-pointer rounded-full border border-border bg-secondary/60 px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-foreground"
                      onclick={() => (project = p)}
                    >
                      {p}
                    </button>
                  {/each}
                </div>
              {/if}
              {#if mode === 'edit' && entry?.project}
                <p class="text-[11px] text-muted-foreground">
                  Leaving project blank keeps <span class="font-medium">{entry.project}</span>.
                </p>
              {/if}
              {#if fieldErrors.project}
                <p class="text-[11px] text-destructive" role="alert" data-testid="error-project">
                  {fieldErrors.project}
                </p>
              {/if}
            </div>
          </div>

          <div class="space-y-1.5">
            <div class="flex items-center justify-between">
              <label for="form-tags" class="text-xs font-medium text-foreground">Tags</label>
              <span class="text-[11px] tabular-nums text-muted-foreground">
                {tags.length} / {MAX_TAGS}
              </span>
            </div>
            <div class="flex gap-2">
              <Input
                id="form-tags"
                bind:value={tagDraft}
                disabled={submitting}
                placeholder="Type a tag and press Enter or comma"
                onkeydown={handleTagKeydown}
                aria-invalid={tagError ? 'true' : undefined}
              />
              <Button
                variant="outline"
                onclick={() => tryAddTag(tagDraft)}
                disabled={submitting || !tagDraft.trim()}
                data-testid="add-tag-btn"
              >
                <Plus class="size-3.5" />
                <span>Add</span>
              </Button>
            </div>
            {#if tagError}
              <p class="text-[11px] text-destructive" role="alert" data-testid="error-tag">
                {tagError}
              </p>
            {/if}
            {#if fieldErrors.tags}
              <p class="text-[11px] text-destructive" role="alert">{fieldErrors.tags}</p>
            {/if}
            {#if tags.length > 0}
              <div class="flex flex-wrap gap-1.5 pt-1" data-testid="form-tag-list">
                {#each tags as tag (tag)}
                  <span
                    class="inline-flex items-center gap-1 rounded-full border border-border bg-secondary px-2 py-0.5 font-mono text-[11px] text-foreground"
                  >
                    #{tag}
                    <button
                      type="button"
                      class="cursor-pointer rounded-full p-0.5 text-muted-foreground hover:bg-background hover:text-foreground"
                      aria-label={`Remove tag ${tag}`}
                      onclick={() => removeTag(tag)}
                    >
                      <X class="size-2.5" />
                    </button>
                  </span>
                {/each}
              </div>
            {/if}
          </div>

          <div class="space-y-1.5">
            <label for="form-agent" class="block text-xs font-medium text-foreground">
              Source agent
            </label>
            <Input
              id="form-agent"
              bind:value={sourceAgent}
              disabled={submitting}
              placeholder="web-ui"
              maxlength={MAX_META_CHARS + 5}
              aria-invalid={fieldErrors.source_agent ? 'true' : undefined}
            />
            {#if fieldErrors.source_agent}
              <p class="text-[11px] text-destructive" role="alert">{fieldErrors.source_agent}</p>
            {/if}
          </div>

          {#if formError}
            <div
              role="alert"
              data-testid="form-error"
              class="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive"
            >
              <AlertCircle class="mt-0.5 size-3.5 shrink-0" />
              <span>{formError}</span>
            </div>
          {/if}
        </div>

        <div class="flex items-center justify-end gap-2 border-t border-border px-5 py-3">
          <Button variant="outline" onclick={() => { open = false; onclose(); }} disabled={submitting}>
            Cancel
          </Button>
          <Button type="submit" disabled={submitting} data-testid="form-submit">
            {#if submitting}
              Saving…
            {:else if mode === 'create'}
              Create memory
            {:else if willCreateRevision}
              Save new revision
            {:else}
              Save changes
            {/if}
          </Button>
        </div>
      </form>
    </Dialog.Content>
  </Dialog.Portal>
</Dialog.Root>
