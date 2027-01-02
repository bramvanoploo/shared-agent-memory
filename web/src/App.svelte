<script lang="ts">
  import { onMount } from 'svelte';
  import { Dialog } from 'bits-ui';
  import {
    AlertCircle,
    ChevronLeft,
    ChevronRight,
    Database,
    Filter,
    LogOut,
    Moon,
    Plus,
    Search,
    Sun,
    X,
  } from '@lucide/svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import WaveGridBackground from '$lib/components/WaveGridBackground.svelte';
  import AuthGate from '$lib/components/AuthGate.svelte';
  import ConfirmModal from '$lib/components/ConfirmModal.svelte';
  import DetailPanel from '$lib/components/DetailPanel.svelte';
  import EntryFormModal from '$lib/components/EntryFormModal.svelte';
  import ToastStack from '$lib/components/ToastStack.svelte';
  import {
    ApiError,
    AuthError,
    createApiClient,
    EmbedderUnavailableError,
  } from '$lib/api';
  import { themeStore } from '$lib/theme.svelte';
  import type {
    FacetsResponse,
    MemoryEntry,
    RememberResponse,
    ReviseResponse,
    SearchMode,
    SortOption,
    StatusFilter,
    ToastMessage,
  } from '$lib/types';
  import { formatDateShort, sincePresetToIso } from '$lib/utils';
  import { searchQuerySchema } from '$lib/validation';

  const API_KEY_STORAGE = 'sam_api_key';
  const PAGE_SIZE = 25;
  const HYBRID_PAGE_SIZE = 50;

  function readSavedKey(): string {
    try {
      return localStorage.getItem(API_KEY_STORAGE) ?? '';
    } catch {
      return '';
    }
  }

  function writeSavedKey(val: string | null) {
    try {
      if (val) localStorage.setItem(API_KEY_STORAGE, val);
      else localStorage.removeItem(API_KEY_STORAGE);
    } catch {
      // Storage unavailable.
    }
  }

  // Boot & auth state.
  let booting = $state(true);
  let authRequired = $state(false);
  let authenticated = $state(false);
  let apiKey = $state('');
  let authBusy = $state(false);
  let authError = $state<string | null>(null);
  let authMessage = $state(
    'Enter the server MEMORY_API_KEY to access shared memories. It is stored in this browser until you sign out or the key changes.',
  );

  // Filters & search state.
  let searchDraft = $state('');
  let activeQuery = $state('');
  let searchMode = $state<SearchMode>('hybrid');
  let statusFilter = $state<StatusFilter>('active');
  let kindFilter = $state('');
  let projectFilter = $state('');
  let tagFilter = $state('');
  let agentFilter = $state('');
  let hostFilter = $state('');
  let osFilter = $state('');
  let sinceFilter = $state('');
  let sortOption = $state<SortOption>('created_desc');
  let page = $state(0);
  let hybridOffset = $state(0);

  // Data state.
  let facets = $state<FacetsResponse | null>(null);
  let entries = $state<MemoryEntry[]>([]);
  let hybridCache = $state<MemoryEntry[] | null>(null);
  let resultsHybrid = $state(false);
  let total = $state(0);
  let loadingList = $state(false);
  let banner = $state<{
    text: string;
    variant: 'warning' | 'destructive';
    retryKeyword?: boolean;
  } | null>(null);

  let selectedId = $state<number | null>(null);
  let selectedEntry = $state<MemoryEntry | null>(null);
  let loadingDetail = $state(false);
  let mobileDetailOpen = $state(false);
  let isMobileViewport = $state(false);

  // Management modals.
  let formOpen = $state(false);
  let formMode = $state<'create' | 'edit'>('create');
  let formEntry = $state<MemoryEntry | null>(null);

  let confirmOpen = $state(false);
  let confirmKind = $state<'reject' | 'delete'>('delete');
  let confirmTarget = $state<MemoryEntry | null>(null);
  let confirmBusy = $state(false);
  let confirmError = $state<string | null>(null);

  // Toasts.
  let toasts = $state<ToastMessage[]>([]);
  let toastSeq = 1;

  let listAbort: AbortController | null = null;
  let detailAbort: AbortController | null = null;
  let searchInputRef = $state<HTMLInputElement | null>(null);

  function pushToast(toast: Omit<ToastMessage, 'id'>) {
    const id = toastSeq++;
    toasts = [...toasts, { ...toast, id }];
    setTimeout(() => {
      dismissToast(id);
    }, toast.action ? 8000 : 4500);
  }

  function dismissToast(id: number) {
    toasts = toasts.filter((t) => t.id !== id);
  }

  function clearPrivateState() {
    entries = [];
    hybridCache = null;
    resultsHybrid = false;
    total = 0;
    facets = null;
    selectedId = null;
    selectedEntry = null;
    mobileDetailOpen = false;
    formOpen = false;
    formEntry = null;
    confirmOpen = false;
    toasts = [];
    banner = null;
  }

  function handleUnauthorized() {
    const hadKey = Boolean(apiKey);
    apiKey = '';
    writeSavedKey(null);
    authRequired = true;
    authenticated = false;
    clearPrivateState();
    authError = null;
    authMessage = hadKey
      ? 'Your saved API key is no longer valid (the server key may have changed). Enter the current MEMORY_API_KEY to continue.'
      : 'Enter the server MEMORY_API_KEY to access shared memories. It is stored in this browser until you sign out or the key changes.';
  }

  const api = createApiClient({
    getApiKey: () => apiKey,
    onUnauthorized: handleUnauthorized,
  });

  // Derived dropdown options.
  const searchModeOptions = [
    { value: 'hybrid', label: 'Hybrid (semantic)' },
    { value: 'keyword', label: 'Keyword only' },
  ];

  const statusOptions = [
    { value: 'active', label: 'Active' },
    { value: 'superseded', label: 'Superseded' },
    { value: 'rejected', label: 'Rejected' },
    { value: 'all', label: 'All statuses' },
  ];

  const sinceOptions = [
    { value: '', label: 'Any time' },
    { value: '24h', label: 'Last 24 hours' },
    { value: '7d', label: 'Last 7 days' },
    { value: '30d', label: 'Last 30 days' },
    { value: '90d', label: 'Last 90 days' },
  ];

  const sortOptions = $derived.by(() => {
    const base = [
      { value: 'created_desc', label: 'Newest first' },
      { value: 'created_asc', label: 'Oldest first' },
      { value: 'updated_desc', label: 'Recently updated' },
      { value: 'updated_asc', label: 'Least recently updated' },
      { value: 'kind_asc', label: 'Kind (A–Z)' },
      { value: 'project_asc', label: 'Project (A–Z)' },
      { value: 'id_desc', label: 'ID (high → low)' },
      { value: 'id_asc', label: 'ID (low → high)' },
    ];
    if (activeQuery.trim()) {
      return [{ value: 'relevance', label: 'Relevance' }, ...base];
    }
    return base;
  });

  function bucketOptions(
    buckets: { value: string; count: number }[] | undefined,
    placeholder: string,
    selected: string,
  ) {
    const list = [{ value: '', label: placeholder }];
    let found = selected === '';
    for (const b of buckets ?? []) {
      list.push({ value: b.value, label: `${b.value} (${b.count})` });
      if (b.value === selected) found = true;
    }
    if (selected && !found) {
      list.push({ value: selected, label: selected });
    }
    return list;
  }

  const kindOptions = $derived(bucketOptions(facets?.kinds, 'Any kind', kindFilter));
  const projectOptions = $derived(bucketOptions(facets?.projects, 'Any project', projectFilter));
  const tagOptions = $derived(bucketOptions(facets?.tags, 'Any tag', tagFilter));
  const agentOptions = $derived(bucketOptions(facets?.agents, 'Any agent', agentFilter));
  const hostOptions = $derived(bucketOptions(facets?.hosts, 'Any host', hostFilter));
  const osOptions = $derived(bucketOptions(facets?.os, 'Any OS', osFilter));

  const existingProjects = $derived((facets?.projects ?? []).map((p) => p.value));

  const summaryText = $derived.by(() => {
    if (!facets) return authRequired && !authenticated ? 'Locked' : 'Loading…';
    const s = facets.by_status ?? {};
    return `${s.active ?? 0} active · ${s.superseded ?? 0} superseded · ${s.rejected ?? 0} rejected`;
  });

  const activeChips = $derived.by(() => {
    const chips: { key: string; label: string; clear: () => void }[] = [];
    if (activeQuery.trim()) {
      chips.push({
        key: 'q',
        label: `Search (${resultsHybrid ? 'hybrid' : 'keyword'}): "${activeQuery.trim()}"`,
        clear: () => {
          searchDraft = '';
          activeQuery = '';
          if (sortOption === 'relevance') sortOption = 'created_desc';
          onFilterChange();
        },
      });
    }
    if (statusFilter !== 'active') {
      chips.push({
        key: 'status',
        label: `Status: ${statusFilter}`,
        clear: () => {
          statusFilter = 'active';
          onFilterChange();
        },
      });
    }
    const items: [string, string, string, () => void][] = [
      ['kind', 'Kind', kindFilter, () => (kindFilter = '')],
      ['project', 'Project', projectFilter, () => (projectFilter = '')],
      ['tag', 'Tag', tagFilter, () => (tagFilter = '')],
      ['agent', 'Agent', agentFilter, () => (agentFilter = '')],
      ['host', 'Host', hostFilter, () => (hostFilter = '')],
      ['os', 'OS', osFilter, () => (osFilter = '')],
      ['since', 'Since', sinceFilter, () => (sinceFilter = '')],
    ];
    for (const [key, label, value, reset] of items) {
      if (value) {
        chips.push({
          key,
          label: `${label}: ${value}`,
          clear: () => {
            reset();
            onFilterChange();
          },
        });
      }
    }
    return chips;
  });

  const isHybridResults = $derived(resultsHybrid);
  const totalPages = $derived(Math.max(1, Math.ceil(total / PAGE_SIZE)));

  function statusVariant(status: MemoryEntry['status']): 'success' | 'warning' | 'destructive' {
    if (status === 'active') return 'success';
    if (status === 'superseded') return 'warning';
    return 'destructive';
  }

  function compareHybrid(a: MemoryEntry, b: MemoryEntry, sort: SortOption): number {
    const str = (v: string | null | undefined) => (v ?? '').toLowerCase();
    switch (sort) {
      case 'created_desc':
        return str(b.created_at).localeCompare(str(a.created_at)) || b.id - a.id;
      case 'created_asc':
        return str(a.created_at).localeCompare(str(b.created_at)) || a.id - b.id;
      case 'updated_desc':
        return str(b.updated_at).localeCompare(str(a.updated_at)) || b.id - a.id;
      case 'updated_asc':
        return str(a.updated_at).localeCompare(str(b.updated_at)) || a.id - b.id;
      case 'kind_asc':
        return str(a.kind).localeCompare(str(b.kind)) || b.id - a.id;
      case 'project_asc': {
        const pa = a.project ? 0 : 1;
        const pb = b.project ? 0 : 1;
        if (pa !== pb) return pa - pb;
        return str(a.project).localeCompare(str(b.project)) || b.id - a.id;
      }
      case 'id_desc':
        return b.id - a.id;
      case 'id_asc':
        return a.id - b.id;
      default:
        return (b.score ?? 0) - (a.score ?? 0) || a.id - b.id;
    }
  }

  function filterParams() {
    return {
      status: statusFilter,
      kind: kindFilter || undefined,
      project: projectFilter || undefined,
      tags: tagFilter ? [tagFilter] : undefined,
      source_agent: agentFilter || undefined,
      source_host: hostFilter || undefined,
      source_os: osFilter || undefined,
      since: sincePresetToIso(sinceFilter),
    };
  }

  async function loadFacets() {
    const data = await api.facets();
    facets = data;
  }

  async function fetchEntries(opts?: { reuseHybrid?: boolean; keywordOnly?: boolean }) {
    if (authRequired && !authenticated) return;
    const trimmed = activeQuery.trim();
    const hybrid = !opts?.keywordOnly && Boolean(trimmed) && searchMode === 'hybrid';

    if (opts?.reuseHybrid && hybrid && hybridCache) {
      resultsHybrid = true;
      entries = [...hybridCache].sort((a, b) => compareHybrid(a, b, sortOption));
      return;
    }

    listAbort?.abort();
    const controller = new AbortController();
    listAbort = controller;

    banner = null;
    loadingList = true;
    resultsHybrid = hybrid;
    try {
      if (hybrid) {
        const res = await api.recall(
          { query: trimmed, limit: HYBRID_PAGE_SIZE, offset: hybridOffset, ...filterParams() },
          controller.signal,
        );
        hybridCache = res.results;
        entries = [...res.results].sort((a, b) => compareHybrid(a, b, sortOption));
        total = entries.length;
      } else {
        hybridCache = null;
        const res = await api.list(
          {
            limit: PAGE_SIZE,
            offset: page * PAGE_SIZE,
            sort: sortOption,
            q: trimmed || undefined,
            ...filterParams(),
          },
          controller.signal,
        );
        entries = res.results;
        total = res.total;
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      if (err instanceof AuthError) return;
      if (err instanceof EmbedderUnavailableError) {
        entries = [];
        total = 0;
        hybridCache = null;
        banner = {
          text: 'Embedding service is currently unavailable (HTTP 503). Switch to instant Keyword-only search.',
          variant: 'warning',
          retryKeyword: true,
        };
        return;
      }
      entries = [];
      total = 0;
      banner = {
        text: `Could not load memories: ${err instanceof Error ? err.message : 'unknown error'}`,
        variant: 'destructive',
      };
    } finally {
      if (listAbort === controller) loadingList = false;
    }
  }

  async function selectEntry(id: number, openMobile = isMobileViewport) {
    selectedId = id;
    if (openMobile) mobileDetailOpen = true;
    detailAbort?.abort();
    const controller = new AbortController();
    detailAbort = controller;
    loadingDetail = true;
    try {
      const data = await api.getEntry(id, true, controller.signal);
      if (selectedId === id) {
        selectedEntry = data;
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      if (err instanceof AuthError) return;
      if (err instanceof ApiError && err.status === 404) {
        selectedEntry = null;
        pushToast({ title: `Entry #${id} was not found`, variant: 'warning' });
        mobileDetailOpen = false;
      } else {
        pushToast({
          title: `Failed to load entry #${id}`,
          description: err instanceof Error ? err.message : undefined,
          variant: 'destructive',
        });
      }
    } finally {
      if (detailAbort === controller) loadingDetail = false;
    }
  }

  async function refreshAfterMutation(selectIdAfter?: number | null) {
    await Promise.all([loadFacets(), fetchEntries()]);
    if (selectIdAfter) {
      await selectEntry(selectIdAfter, false);
    } else if (selectIdAfter === null) {
      selectedId = null;
      selectedEntry = null;
      mobileDetailOpen = false;
    }
  }

  function handleSearchSubmit(e: SubmitEvent) {
    e.preventDefault();
    const check = searchQuerySchema.safeParse(searchDraft);
    if (!check.success) {
      banner = {
        text: check.error.issues[0]?.message ?? 'Invalid search query',
        variant: 'destructive',
      };
      return;
    }
    const hadQuery = Boolean(activeQuery.trim());
    activeQuery = searchDraft;
    page = 0;
    hybridOffset = 0;
    hybridCache = null;
    if (activeQuery.trim() && !hadQuery) {
      sortOption = 'relevance';
    } else if (!activeQuery.trim() && sortOption === 'relevance') {
      sortOption = 'created_desc';
    }
    void fetchEntries();
  }

  function clearSearch() {
    searchDraft = '';
    activeQuery = '';
    page = 0;
    hybridOffset = 0;
    hybridCache = null;
    if (sortOption === 'relevance') sortOption = 'created_desc';
    searchInputRef?.focus();
    void fetchEntries();
  }

  function clearAllFilters() {
    searchDraft = '';
    activeQuery = '';
    statusFilter = 'active';
    kindFilter = '';
    projectFilter = '';
    tagFilter = '';
    agentFilter = '';
    hostFilter = '';
    osFilter = '';
    sinceFilter = '';
    sortOption = 'created_desc';
    page = 0;
    hybridOffset = 0;
    hybridCache = null;
    banner = null;
    void fetchEntries();
  }

  function onFilterChange() {
    page = 0;
    hybridOffset = 0;
    hybridCache = null;
    if (activeQuery.trim()) searchMode = 'keyword';
    void fetchEntries();
  }

  function applyQuickFilter(kind: 'project' | 'tag', value: string) {
    if (kind === 'project') projectFilter = value;
    else tagFilter = value;
    mobileDetailOpen = false;
    onFilterChange();
  }

  // Auth handlers.
  async function handleUnlock(candidate: string) {
    authBusy = true;
    authError = null;
    try {
      const f = await api.facets({ apiKeyOverride: candidate, skipAuthCallback: true });
      apiKey = candidate;
      writeSavedKey(candidate);
      authenticated = true;
      facets = f;
      await fetchEntries();
    } catch (err) {
      if (err instanceof AuthError) {
        authError = 'Invalid API key. Check the key and try again.';
      } else {
        authError = err instanceof Error ? err.message : 'Could not reach the server.';
      }
    } finally {
      authBusy = false;
    }
  }

  async function handleSignOut() {
    apiKey = '';
    writeSavedKey(null);
    authenticated = false;
    clearPrivateState();
    authError = null;
    authMessage =
      'Enter the server MEMORY_API_KEY to access shared memories. It is stored in this browser until you sign out or the key changes.';
  }

  // Management handlers.
  function openCreateModal() {
    formMode = 'create';
    formEntry = null;
    formOpen = true;
  }

  function openEditModal(entry: MemoryEntry) {
    formMode = 'edit';
    formEntry = entry;
    formOpen = true;
  }

  function openRejectModal(entry: MemoryEntry) {
    confirmKind = 'reject';
    confirmTarget = entry;
    confirmError = null;
    confirmOpen = true;
  }

  function openDeleteModal(entry: MemoryEntry) {
    confirmKind = 'delete';
    confirmTarget = entry;
    confirmError = null;
    confirmOpen = true;
  }

  async function handleCreated(res: RememberResponse) {
    if (res.deduplicated) {
      pushToast({
        title: `Matched existing entry #${res.id}`,
        description: 'Identical claim was deduplicated and merged.',
        variant: 'default',
        action: { label: `View #${res.id}`, onClick: () => void selectEntry(res.id) },
      });
    } else if (res.similar && res.similar.length > 0) {
      const top = res.similar[0];
      pushToast({
        title: `Created memory #${res.id}`,
        description: `Similar active entry found: #${top.id} — "${top.claim.slice(0, 72)}"`,
        variant: 'success',
        action: { label: `Inspect #${top.id}`, onClick: () => void selectEntry(top.id) },
      });
    } else {
      pushToast({
        title: `Created memory #${res.id}`,
        variant: 'success',
      });
    }
    await refreshAfterMutation(res.id);
  }

  async function handleRevised(res: ReviseResponse, isNewRevision: boolean) {
    if (isNewRevision && res.created) {
      pushToast({
        title: `Saved new revision #${res.id}`,
        description: 'Previous version is now marked superseded.',
        variant: 'success',
      });
    } else {
      pushToast({
        title: `Updated entry #${res.id} in place`,
        variant: 'success',
      });
    }
    await refreshAfterMutation(res.id);
  }

  async function handleConfirmAction() {
    if (!confirmTarget || confirmBusy) return;
    const target = confirmTarget;
    confirmBusy = true;
    confirmError = null;
    try {
      if (confirmKind === 'reject') {
        await api.revise({ id: target.id, status: 'rejected', source_agent: 'web-ui' });
        confirmOpen = false;
        pushToast({ title: `Marked entry #${target.id} as rejected`, variant: 'warning' });
        await refreshAfterMutation(target.id);
      } else {
        await api.forget(target.id);
        confirmOpen = false;
        pushToast({ title: `Deleted entry #${target.id}`, variant: 'default' });
        await refreshAfterMutation(selectedId === target.id ? null : selectedId);
      }
    } catch (err) {
      if (err instanceof AuthError) {
        confirmOpen = false;
        return;
      }
      confirmError = err instanceof Error ? err.message : 'Action failed';
    } finally {
      confirmBusy = false;
    }
  }

  async function bootstrap() {
    booting = true;
    try {
      const h = await api.health();
      authRequired = Boolean(h.auth_required);
      if (!authRequired) {
        // Server is open: never keep stale keys or show auth UI.
        apiKey = '';
        authenticated = false;
        await Promise.all([loadFacets(), fetchEntries()]);
      } else {
        const saved = readSavedKey();
        if (!saved) {
          authenticated = false;
          return;
        }
        apiKey = saved;
        try {
          const f = await api.facets({ skipAuthCallback: true });
          facets = f;
          authenticated = true;
          await fetchEntries();
        } catch (err) {
          if (err instanceof AuthError) {
            handleUnauthorized();
          } else {
            banner = {
              text: `Could not connect: ${err instanceof Error ? err.message : 'unknown error'}`,
              variant: 'destructive',
            };
          }
        }
      }
    } catch (err) {
      banner = {
        text: `Could not reach memory service: ${err instanceof Error ? err.message : 'unknown error'}`,
        variant: 'destructive',
      };
    } finally {
      booting = false;
    }
  }

  onMount(() => {
    themeStore.init();
    const mq = window.matchMedia('(max-width: 1023px)');
    isMobileViewport = mq.matches;
    const onMq = (ev: MediaQueryListEvent) => {
      isMobileViewport = ev.matches;
    };
    mq.addEventListener('change', onMq);

    const onKey = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return;
      if (formOpen || confirmOpen || (authRequired && !authenticated)) return;
      const tag = document.activeElement?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      e.preventDefault();
      searchInputRef?.focus();
    };
    window.addEventListener('keydown', onKey);

    void bootstrap();

    return () => {
      mq.removeEventListener('change', onMq);
      window.removeEventListener('keydown', onKey);
    };
  });
</script>

<div class="relative min-h-dvh bg-background text-foreground">
  <WaveGridBackground />

  {#if authRequired && !authenticated && !booting}
    <AuthGate message={authMessage} error={authError} busy={authBusy} onsubmit={handleUnlock} />
  {/if}

  <div class="relative z-10 flex min-h-dvh flex-col">
    <!-- Top bar -->
    <header class="sticky top-0 z-30 border-b border-border/80 bg-card/85 backdrop-blur-md">
      <div class="mx-auto flex max-w-[1400px] items-center justify-between gap-3 px-4 py-2.5 sm:px-6">
        <div class="flex min-w-0 items-center gap-2.5">
          <div class="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary">
            <Database class="size-4" />
          </div>
          <div class="min-w-0">
            <h1 class="truncate text-sm font-semibold tracking-tight text-foreground">
              shared-agent-memory
            </h1>
            <p class="truncate text-[11px] text-muted-foreground" data-testid="status-summary">
              {summaryText}
            </p>
          </div>
        </div>

        <div class="flex shrink-0 items-center gap-2">
          {#if !authRequired || authenticated}
            <Button onclick={openCreateModal} data-testid="new-memory-btn">
              <Plus class="size-3.5" />
              <span class="hidden sm:inline">New memory</span>
              <span class="sm:hidden">New</span>
            </Button>
          {/if}

          <Button
            variant="outline"
            size="icon"
            onclick={() => themeStore.toggle()}
            aria-label={themeStore.isDark ? 'Switch to light theme' : 'Switch to dark theme'}
            title={themeStore.isDark ? 'Switch to light theme' : 'Switch to dark theme'}
            data-testid="theme-toggle"
          >
            {#if themeStore.isDark}
              <Sun class="size-4" />
            {:else}
              <Moon class="size-4" />
            {/if}
          </Button>

          {#if authRequired && authenticated}
            <Button
              variant="ghost"
              size="sm"
              onclick={handleSignOut}
              data-testid="sign-out-btn"
              aria-label="Sign out and clear saved API key"
            >
              <LogOut class="size-3.5" />
              <span class="hidden sm:inline">Sign out</span>
            </Button>
          {/if}
        </div>
      </div>
    </header>

    <!-- Search & filters -->
    <main class="mx-auto flex w-full max-w-[1400px] flex-1 flex-col gap-4 px-4 py-4 sm:px-6">
      <Card class="bg-card/90 p-3.5 backdrop-blur-xs">
        <form class="flex flex-wrap gap-2" role="search" onsubmit={handleSearchSubmit}>
          <div class="relative min-w-0 flex-1 basis-full sm:basis-auto">
            <Search
              class="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
            />
            <label for="search-input" class="sr-only">Search memories</label>
            <Input
              id="search-input"
              type="search"
              bind:ref={searchInputRef}
              bind:value={searchDraft}
              placeholder="Search memories… (/ to focus)"
              class="pl-8 pr-8"
              autocomplete="off"
              spellcheck={false}
            />
            {#if searchDraft}
              <button
                type="button"
                onclick={clearSearch}
                aria-label="Clear search query"
                class="absolute right-1.5 top-1/2 inline-flex size-5 -translate-y-1/2 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <X class="size-3" />
              </button>
            {/if}
          </div>

          <Select
            id="search-mode"
            ariaLabel="Search mode"
            class="min-w-[152px] flex-1 sm:flex-none"
            options={searchModeOptions}
            bind:value={searchMode}
            onchange={() => {
              if (!activeQuery.trim()) return;
              if (searchMode === 'keyword') {
                onFilterChange();
              } else {
                page = 0;
                hybridOffset = 0;
              }
            }}
          />

          <Button type="submit" data-testid="search-submit">Search</Button>
        </form>

        <div class="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-5 lg:grid-cols-9">
          <div class="min-w-0 space-y-1">
            <label for="filter-status" class="block text-[11px] font-medium text-muted-foreground">
              Status
            </label>
            <Select
              id="filter-status"
              options={statusOptions}
              bind:value={statusFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-kind" class="block text-[11px] font-medium text-muted-foreground">
              Kind
            </label>
            <Select
              id="filter-kind"
              options={kindOptions}
              bind:value={kindFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-project" class="block text-[11px] font-medium text-muted-foreground">
              Project
            </label>
            <Select
              id="filter-project"
              options={projectOptions}
              bind:value={projectFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-tag" class="block text-[11px] font-medium text-muted-foreground">
              Tag
            </label>
            <Select
              id="filter-tag"
              options={tagOptions}
              bind:value={tagFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-agent" class="block text-[11px] font-medium text-muted-foreground">
              Agent
            </label>
            <Select
              id="filter-agent"
              options={agentOptions}
              bind:value={agentFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-host" class="block text-[11px] font-medium text-muted-foreground">
              Host
            </label>
            <Select
              id="filter-host"
              options={hostOptions}
              bind:value={hostFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-os" class="block text-[11px] font-medium text-muted-foreground">
              OS
            </label>
            <Select
              id="filter-os"
              options={osOptions}
              bind:value={osFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="min-w-0 space-y-1">
            <label for="filter-since" class="block text-[11px] font-medium text-muted-foreground">
              Since
            </label>
            <Select
              id="filter-since"
              options={sinceOptions}
              bind:value={sinceFilter}
              onchange={onFilterChange}
            />
          </div>
          <div class="col-span-2 min-w-0 space-y-1 sm:col-span-1">
            <label for="filter-sort" class="block text-[11px] font-medium text-muted-foreground">
              Sort
            </label>
            <Select
              id="filter-sort"
              options={sortOptions}
              bind:value={sortOption}
              onchange={() => {
                page = 0;
                if (resultsHybrid) {
                  if (hybridCache) void fetchEntries({ reuseHybrid: true });
                } else {
                  void fetchEntries({ keywordOnly: true });
                }
              }}
            />
          </div>
        </div>

        {#if activeChips.length > 0}
          <div class="mt-3 flex flex-wrap items-center gap-1.5" data-testid="active-filters">
            {#each activeChips as chip (chip.key)}
              <span
                class="inline-flex items-center gap-1 rounded-full border border-primary/25 bg-primary/10 py-0.5 pl-2.5 pr-1 text-[11px] font-medium text-primary"
              >
                <span>{chip.label}</span>
                <button
                  type="button"
                  onclick={chip.clear}
                  aria-label={`Remove filter ${chip.label}`}
                  class="inline-flex size-4 cursor-pointer items-center justify-center rounded-full hover:bg-primary/20"
                >
                  <X class="size-2.5" />
                </button>
              </span>
            {/each}
            <Button variant="ghost" size="sm" onclick={clearAllFilters} data-testid="clear-filters-btn">
              Clear filters
            </Button>
          </div>
        {/if}

        {#if banner}
          <div
            role="alert"
            data-testid="status-banner"
            class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-xs {banner.variant ===
            'destructive'
              ? 'border-destructive/30 bg-destructive/10 text-destructive'
              : 'border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-300'}"
          >
            <span class="flex items-center gap-2">
              <AlertCircle class="size-3.5 shrink-0" />
              <span>{banner.text}</span>
            </span>
            {#if banner.retryKeyword}
              <Button
                variant="outline"
                size="sm"
                onclick={() => {
                  searchMode = 'keyword';
                  page = 0;
                  hybridOffset = 0;
                  void fetchEntries();
                }}
              >
                Retry with Keyword search
              </Button>
            {/if}
          </div>
        {/if}
      </Card>

      <!-- Master-detail workspace -->
      <div class="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1fr)_440px]">
        <!-- List pane -->
        <section class="flex min-w-0 flex-col gap-2.5" aria-label="Memory entries">
          <div class="flex min-h-7 items-center justify-between px-0.5">
            <p class="text-[11px] text-muted-foreground" data-testid="results-meta">
              {#if loadingList}
                {isHybridResults ? 'Running hybrid search…' : 'Loading entries…'}
              {:else if entries.length === 0}
                0 results
              {:else if isHybridResults}
                {entries.length} hybrid match{entries.length === 1 ? '' : 'es'} (semantic + keyword)
              {:else}
                Showing {page * PAGE_SIZE + 1}–{page * PAGE_SIZE + entries.length} of {total}
              {/if}
            </p>
          </div>

          {#if loadingList}
            <div class="flex flex-col gap-2">
              {#each [0, 1, 2] as i (i)}
                <div class="h-24 animate-pulse rounded-lg border border-border bg-card/70"></div>
              {/each}
            </div>
          {:else if entries.length === 0}
            <Card class="flex flex-col items-center gap-2 bg-card/90 px-6 py-12 text-center">
              <Filter class="size-6 text-muted-foreground" />
              <h2 class="text-sm font-semibold text-foreground">
                {activeQuery.trim() ? 'No matching memories' : 'No memories found'}
              </h2>
              <p class="max-w-sm text-xs text-muted-foreground">
                {#if activeQuery.trim()}
                  Nothing matched "{activeQuery.trim()}" with the current filters.
                {:else}
                  Try adjusting your filters or create your first memory.
                {/if}
              </p>
              <div class="mt-2 flex gap-2">
                {#if activeChips.length > 0}
                  <Button variant="outline" size="sm" onclick={clearAllFilters}>
                    Clear filters
                  </Button>
                {/if}
                {#if !authRequired || authenticated}
                  <Button size="sm" onclick={openCreateModal}>
                    <Plus class="size-3.5" />
                    <span>New memory</span>
                  </Button>
                {/if}
              </div>
            </Card>
          {:else}
            <div class="flex flex-col gap-2" data-testid="entry-list">
              {#each entries as entry (entry.id)}
                <button
                  type="button"
                  data-entry-id={entry.id}
                  aria-current={selectedId === entry.id ? 'true' : undefined}
                  onclick={() => void selectEntry(entry.id)}
                  class="flex w-full cursor-pointer flex-col gap-2 rounded-lg border p-3.5 text-left backdrop-blur-xs transition-colors {selectedId ===
                  entry.id
                    ? 'border-primary bg-primary/10'
                    : 'border-border bg-card/90 hover:border-foreground/30 hover:bg-card'}"
                >
                  <div class="flex flex-wrap items-center justify-between gap-1.5">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span class="font-mono text-[11px] font-semibold text-muted-foreground">
                        #{entry.id}
                      </span>
                      <Badge variant={statusVariant(entry.status)}>{entry.status}</Badge>
                      <Badge variant="outline">{entry.kind}</Badge>
                      {#if entry.project}
                        <span
                          class="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary"
                        >
                          {entry.project}
                        </span>
                      {/if}
                    </div>
                    <time
                      class="whitespace-nowrap text-[11px] text-muted-foreground"
                      datetime={entry.created_at}
                      title={entry.created_at}
                    >
                      {formatDateShort(entry.created_at)}
                    </time>
                  </div>

                  <p class="line-clamp-3 break-words text-[13px] font-medium leading-snug text-foreground">
                    {entry.claim}
                  </p>

                  {#if entry.rationale}
                    <p class="line-clamp-2 break-words text-xs leading-relaxed text-muted-foreground">
                      {entry.rationale}
                    </p>
                  {/if}

                  {#if entry.tags.length > 0 || entry.source_agent || entry.source_host}
                    <div class="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                      <div class="flex flex-wrap gap-1">
                        {#each entry.tags.slice(0, 4) as tag (tag)}
                          <span
                            class="rounded-full border border-border bg-secondary/70 px-2 py-0.5 font-mono text-[10px] text-muted-foreground"
                          >
                            #{tag}
                          </span>
                        {/each}
                        {#if entry.tags.length > 4}
                          <span class="text-[11px] text-muted-foreground">
                            +{entry.tags.length - 4}
                          </span>
                        {/if}
                      </div>
                      {#if entry.source_agent || entry.source_host}
                        <span class="whitespace-nowrap text-[11px] text-muted-foreground">
                          {[entry.source_agent, entry.source_host].filter(Boolean).join(' · ')}
                        </span>
                      {/if}
                    </div>
                  {/if}
                </button>
              {/each}
            </div>

            {#if !isHybridResults && totalPages > 1}
              <nav class="flex items-center justify-between pt-2" aria-label="Pagination">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page === 0}
                  onclick={() => {
                    page -= 1;
                    void fetchEntries();
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                  }}
                >
                  <ChevronLeft class="size-3.5" />
                  <span>Previous</span>
                </Button>
                <span class="text-[11px] text-muted-foreground">
                  Page {page + 1} of {totalPages}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page + 1 >= totalPages}
                  onclick={() => {
                    page += 1;
                    void fetchEntries();
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                  }}
                >
                  <span>Next</span>
                  <ChevronRight class="size-3.5" />
                </Button>
              </nav>
            {/if}
          {/if}

          {#if isHybridResults && !loadingList && (entries.length > 0 || hybridOffset > 0)}
            <nav
              class="flex items-center justify-between pt-2"
              aria-label="Hybrid result pagination"
              data-testid="hybrid-pagination"
            >
              <Button
                variant="outline"
                size="sm"
                disabled={hybridOffset === 0}
                onclick={() => {
                  hybridOffset = Math.max(0, hybridOffset - HYBRID_PAGE_SIZE);
                  void fetchEntries();
                  window.scrollTo({ top: 0, behavior: 'smooth' });
                }}
              >
                <ChevronLeft class="size-3.5" />
                <span>Previous</span>
              </Button>
              <span class="text-[11px] text-muted-foreground">
                Match page {Math.floor(hybridOffset / HYBRID_PAGE_SIZE) + 1}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={entries.length < HYBRID_PAGE_SIZE}
                onclick={() => {
                  hybridOffset += HYBRID_PAGE_SIZE;
                  void fetchEntries();
                  window.scrollTo({ top: 0, behavior: 'smooth' });
                }}
              >
                <span>Next</span>
                <ChevronRight class="size-3.5" />
              </Button>
            </nav>
          {/if}
        </section>

        <!-- Desktop detail pane -->
        <aside class="sticky top-[69px] hidden max-h-[calc(100dvh-85px)] overflow-y-auto lg:block">
          <Card class="bg-card/90 p-5 backdrop-blur-xs">
            {#if loadingDetail && !selectedEntry}
              <p class="py-12 text-center text-xs text-muted-foreground">Loading…</p>
            {:else if selectedEntry}
              <DetailPanel
                entry={selectedEntry}
                onfilterproject={(p) => applyQuickFilter('project', p)}
                onfiltertag={(t) => applyQuickFilter('tag', t)}
                onselectentry={(id) => void selectEntry(id, false)}
                onedit={openEditModal}
                onreject={openRejectModal}
                ondelete={openDeleteModal}
                ontoast={pushToast}
              />
            {:else}
              <div class="flex flex-col items-center gap-2 py-12 text-center">
                <Database class="size-6 text-muted-foreground" />
                <p class="text-sm font-medium text-foreground">Select a memory</p>
                <p class="max-w-[28ch] text-xs text-muted-foreground">
                  Choose an entry from the list to inspect its full claim, rationale, provenance, and revision history.
                </p>
              </div>
            {/if}
          </Card>
        </aside>
      </div>
    </main>
  </div>

  <!-- Mobile detail dialog -->
  <Dialog.Root bind:open={mobileDetailOpen}>
    <Dialog.Portal>
      <Dialog.Overlay class="fixed inset-0 z-50 bg-black/50 backdrop-blur-[2px] lg:hidden" />
      <Dialog.Content
        data-testid="mobile-detail-dialog"
        class="fixed bottom-0 left-0 right-0 z-[60] flex max-h-[88dvh] flex-col overflow-hidden rounded-t-xl border border-border bg-card text-card-foreground shadow-xl focus:outline-none lg:hidden"
      >
        <div class="flex items-center justify-between border-b border-border px-4 py-3">
          <Dialog.Title class="text-sm font-semibold text-foreground">
            {selectedEntry ? `Memory #${selectedEntry.id}` : 'Memory details'}
          </Dialog.Title>
          <Dialog.Close
            class="inline-flex size-8 cursor-pointer items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
            aria-label="Close memory details"
          >
            <X class="size-4" />
          </Dialog.Close>
        </div>
        <div class="overflow-y-auto p-4">
          {#if loadingDetail && !selectedEntry}
            <p class="py-8 text-center text-xs text-muted-foreground">Loading…</p>
          {:else if selectedEntry}
            <DetailPanel
              entry={selectedEntry}
              onfilterproject={(p) => applyQuickFilter('project', p)}
              onfiltertag={(t) => applyQuickFilter('tag', t)}
              onselectentry={(id) => void selectEntry(id, true)}
              onedit={(e) => {
                mobileDetailOpen = false;
                openEditModal(e);
              }}
              onreject={(e) => {
                mobileDetailOpen = false;
                openRejectModal(e);
              }}
              ondelete={(e) => {
                mobileDetailOpen = false;
                openDeleteModal(e);
              }}
              ontoast={pushToast}
            />
          {/if}
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>

  <!-- Create / Edit modal -->
  <EntryFormModal
    bind:open={formOpen}
    mode={formMode}
    entry={formEntry}
    {existingProjects}
    {api}
    onclose={() => (formOpen = false)}
    oncreated={(res) => void handleCreated(res)}
    onrevised={(res, isNew) => void handleRevised(res, isNew)}
    onselectsimilar={(id) => void selectEntry(id)}
  />

  <!-- Reject / Delete confirmation modal -->
  <ConfirmModal
    bind:open={confirmOpen}
    title={confirmKind === 'delete'
      ? `Delete memory #${confirmTarget?.id ?? ''}?`
      : `Reject memory #${confirmTarget?.id ?? ''}?`}
    description={confirmKind === 'delete'
      ? 'This permanently removes the entry from SQLite, FTS, and vector indexes. If this is the latest revision in a chain, its predecessor may be restored to active.'
      : 'This marks the entry as rejected in place. Rejected entries stay in history and are hidden from default active searches.'}
    confirmLabel={confirmKind === 'delete' ? 'Delete permanently' : 'Mark rejected'}
    destructive={confirmKind === 'delete'}
    busy={confirmBusy}
    error={confirmError}
    onconfirm={() => void handleConfirmAction()}
    oncancel={() => {
      confirmOpen = false;
      confirmError = null;
    }}
  />

  <ToastStack {toasts} ondismiss={dismissToast} />
</div>
