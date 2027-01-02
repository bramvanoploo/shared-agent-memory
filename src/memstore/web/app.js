(() => {
  "use strict";

  const PAGE_SIZE = 25;
  const API_KEY_STORAGE = "sam_api_key";
  const THEME_STORAGE = "sam_color_scheme";
  const MOBILE_MQ = window.matchMedia("(max-width: 959px)");
  const DARK_MQ = window.matchMedia("(prefers-color-scheme: dark)");

  class AuthError extends Error {
    constructor(message) {
      super(message);
      this.name = "AuthError";
    }
  }

  // Safe DOM helpers (zero innerHTML; Trusted Types compliant).
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") {
          node.className = v;
        } else if (k === "text") {
          node.textContent = v;
        } else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2), v);
        } else if (v === true) {
          node.setAttribute(k, "");
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (typeof child === "string" || typeof child === "number") {
        node.appendChild(document.createTextNode(String(child)));
      } else {
        node.appendChild(child);
      }
    }
    return node;
  }

  function svgIcon(name, cls = "icon icon-sm") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", cls);
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", `#${name}`);
    svg.appendChild(use);
    return svg;
  }

  function readStorage(key) {
    try {
      return localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function writeStorage(key, value) {
    try {
      if (value === null) {
        localStorage.removeItem(key);
      } else {
        localStorage.setItem(key, value);
      }
    } catch (_) {
      // Ignore storage quota/privacy mode errors.
    }
  }

  function formatDateShort(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function sincePresetToIso(preset) {
    if (!preset) return null;
    const msMap = { "24h": 86400e3, "7d": 7 * 86400e3, "30d": 30 * 86400e3, "90d": 90 * 86400e3 };
    const delta = msMap[preset];
    if (!delta) return null;
    return new Date(Date.now() - delta).toISOString();
  }

  function compareHybrid(a, b, sort) {
    const num = (v) => (typeof v === "number" ? v : 0);
    const str = (v) => (v || "").toLowerCase();
    switch (sort) {
      case "created_desc":
        return str(b.created_at).localeCompare(str(a.created_at)) || b.id - a.id;
      case "created_asc":
        return str(a.created_at).localeCompare(str(b.created_at)) || a.id - b.id;
      case "updated_desc":
        return str(b.updated_at).localeCompare(str(a.updated_at)) || b.id - a.id;
      case "updated_asc":
        return str(a.updated_at).localeCompare(str(b.updated_at)) || a.id - b.id;
      case "kind_asc":
        return str(a.kind).localeCompare(str(b.kind)) || b.id - a.id;
      case "project_asc": {
        const pa = a.project ? 0 : 1;
        const pb = b.project ? 0 : 1;
        if (pa !== pb) return pa - pb;
        return str(a.project).localeCompare(str(b.project)) || b.id - a.id;
      }
      case "id_desc":
        return b.id - a.id;
      case "id_asc":
        return a.id - b.id;
      default:
        return num(b.score) - num(a.score) || a.id - b.id;
    }
  }

  // Element refs.
  const dom = {
    themeMeta: document.querySelector('meta[name="color-scheme"]'),
    themeToggle: document.getElementById("theme-toggle"),
    signOutBtn: document.getElementById("sign-out-btn"),
    statusSummary: document.getElementById("status-summary"),
    searchForm: document.getElementById("search-form"),
    searchInput: document.getElementById("search-input"),
    searchClear: document.getElementById("search-clear"),
    searchMode: document.getElementById("search-mode"),
    filterStatus: document.getElementById("filter-status"),
    filterKind: document.getElementById("filter-kind"),
    filterProject: document.getElementById("filter-project"),
    filterTag: document.getElementById("filter-tag"),
    filterAgent: document.getElementById("filter-agent"),
    filterHost: document.getElementById("filter-host"),
    filterOs: document.getElementById("filter-os"),
    filterSince: document.getElementById("filter-since"),
    filterSort: document.getElementById("filter-sort"),
    activeFilters: document.getElementById("active-filters"),
    statusBanner: document.getElementById("status-banner"),
    resultsMeta: document.getElementById("results-meta"),
    clearFiltersBtn: document.getElementById("clear-filters-btn"),
    entryList: document.getElementById("entry-list"),
    emptyState: document.getElementById("empty-state"),
    emptyTitle: document.getElementById("empty-title"),
    emptyDesc: document.getElementById("empty-desc"),
    emptyClearBtn: document.getElementById("empty-clear-btn"),
    pagination: document.getElementById("pagination"),
    prevPage: document.getElementById("prev-page"),
    nextPage: document.getElementById("next-page"),
    pageInfo: document.getElementById("page-info"),
    detailEmpty: document.getElementById("detail-empty"),
    detailContent: document.getElementById("detail-content"),
    detailDialog: document.getElementById("detail-dialog"),
    detailDialogTitle: document.getElementById("detail-dialog-title"),
    detailDialogClose: document.getElementById("detail-dialog-close"),
    detailDialogBody: document.getElementById("detail-dialog-body"),
    authDialog: document.getElementById("auth-dialog"),
    authSubtitle: document.getElementById("auth-subtitle"),
    authForm: document.getElementById("auth-form"),
    apiKeyInput: document.getElementById("api-key-input"),
    authError: document.getElementById("auth-error"),
    authSubmit: document.getElementById("auth-submit"),
  };

  // App state.
  const state = {
    apiKey: readStorage(API_KEY_STORAGE) || "",
    query: "",
    mode: "hybrid",
    status: "active",
    kind: "",
    project: "",
    tag: "",
    agent: "",
    host: "",
    os: "",
    since: "",
    sort: "created_desc",
    page: 0,
    total: 0,
    entries: [],
    selectedId: null,
    selectedEntry: null,
    authRequired: false,
    listAbort: null,
    detailAbort: null,
    hybridCache: null,
  };

  // Theme toggle (two-state override per system preference).
  function effectiveScheme() {
    const saved = dom.themeMeta.content;
    if (saved === "light" || saved === "dark") return saved;
    return DARK_MQ.matches ? "dark" : "light";
  }

  function updateThemeButton() {
    const current = effectiveScheme();
    const label = current === "dark" ? "Switch to light theme" : "Switch to dark theme";
    dom.themeToggle.setAttribute("aria-label", label);
    dom.themeToggle.title = label;
  }

  dom.themeToggle.addEventListener("click", () => {
    const target = effectiveScheme() === "dark" ? "light" : "dark";
    const system = DARK_MQ.matches ? "dark" : "light";
    if (target === system) {
      writeStorage(THEME_STORAGE, null);
      dom.themeMeta.content = "light dark";
    } else {
      writeStorage(THEME_STORAGE, target);
      dom.themeMeta.content = target;
    }
    updateThemeButton();
  });

  DARK_MQ.addEventListener("change", updateThemeButton);
  window.addEventListener("storage", (e) => {
    if (e.key === THEME_STORAGE) {
      dom.themeMeta.content = e.newValue === "light" || e.newValue === "dark" ? e.newValue : "light dark";
      updateThemeButton();
    }
    if (e.key === API_KEY_STORAGE) {
      state.apiKey = e.newValue || "";
      updateAuthButton();
    }
  });
  updateThemeButton();

  // Safari fallback for <dialog closedby="any">.
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    dom.detailDialog.addEventListener("pointerdown", (e) => {
      pressedOutside = outside(e, dom.detailDialog);
    });
    dom.detailDialog.addEventListener("pointerup", (e) => {
      if (pressedOutside && outside(e, dom.detailDialog)) {
        dom.detailDialog.close();
      }
    });
  }

  dom.detailDialogClose.addEventListener("click", () => dom.detailDialog.close());

  // Prevent Esc from dismissing auth lock while unauthorized.
  dom.authDialog.addEventListener("cancel", (e) => {
    if (state.authRequired) {
      e.preventDefault();
    }
  });

  function updateAuthButton() {
    dom.signOutBtn.hidden = !state.apiKey;
  }

  function clearPrivateDom() {
    state.entries = [];
    state.total = 0;
    state.selectedId = null;
    state.selectedEntry = null;
    state.hybridCache = null;
    dom.entryList.replaceChildren();
    dom.detailContent.replaceChildren();
    dom.detailContent.hidden = true;
    dom.detailEmpty.hidden = false;
    dom.detailDialogBody.replaceChildren();
    if (dom.detailDialog.open) dom.detailDialog.close();
    dom.pagination.hidden = true;
    dom.emptyState.hidden = true;
    dom.statusSummary.textContent = "Locked";
    dom.resultsMeta.textContent = "Sign in to view memories";
  }

  function openAuthDialog(message, isError = false) {
    state.authRequired = true;
    clearPrivateDom();
    if (message) {
      dom.authSubtitle.textContent = message;
    }
    dom.authError.hidden = !isError;
    dom.authError.textContent = isError ? message : "";
    if (!dom.authDialog.open) {
      dom.authDialog.showModal();
    }
    dom.apiKeyInput.focus();
  }

  async function apiFetch(path, { method = "GET", body = null, signal = null, apiKeyOverride = null } = {}) {
    const key = apiKeyOverride !== null ? apiKeyOverride : state.apiKey;
    const headers = {};
    if (key) headers.Authorization = `Bearer ${key}`;
    if (body !== null) headers["Content-Type"] = "application/json";

    const res = await fetch(path, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : undefined,
      signal,
    });

    if (res.status === 401 && apiKeyOverride === null) {
      const hadKey = Boolean(state.apiKey);
      state.apiKey = "";
      writeStorage(API_KEY_STORAGE, null);
      updateAuthButton();
      const msg = hadKey
        ? "Your saved API key is no longer valid (the server key may have changed). Enter the current MEMORY_API_KEY to continue."
        : "This server requires MEMORY_API_KEY to access memory entries. It is stored in this browser until cleared or rotated.";
      openAuthDialog(msg, false);
      throw new AuthError("unauthorized");
    }

    return res;
  }

  dom.authForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const candidate = dom.apiKeyInput.value.trim();
    if (!candidate) return;
    dom.authSubmit.disabled = true;
    dom.authError.hidden = true;
    try {
      const res = await apiFetch("/api/facets", { apiKeyOverride: candidate });
      if (res.status === 401) {
        dom.authError.textContent = "Invalid API key. Check the key and try again.";
        dom.authError.hidden = false;
        dom.apiKeyInput.select();
        dom.apiKeyInput.focus();
        return;
      }
      if (!res.ok) {
        dom.authError.textContent = `Server returned HTTP ${res.status}. Try again.`;
        dom.authError.hidden = false;
        return;
      }
      state.apiKey = candidate;
      state.authRequired = false;
      writeStorage(API_KEY_STORAGE, candidate);
      updateAuthButton();
      dom.apiKeyInput.value = "";
      dom.authDialog.close();
      const facets = await res.json();
      applyFacets(facets);
      await fetchEntries();
    } catch (err) {
      dom.authError.textContent = "Could not reach the server. Check your connection and try again.";
      dom.authError.hidden = false;
    } finally {
      dom.authSubmit.disabled = false;
    }
  });

  dom.signOutBtn.addEventListener("click", async () => {
    state.apiKey = "";
    writeStorage(API_KEY_STORAGE, null);
    updateAuthButton();
    clearPrivateDom();
    await bootstrap();
  });

  function showBanner(text, variant = "warn", action = null) {
    dom.statusBanner.className = `banner banner-${variant}`;
    dom.statusBanner.replaceChildren(
      el("span", { class: "banner-text" }, svgIcon("icon-alert"), el("span", { text })),
      action
        ? el("button", { class: "btn btn-secondary btn-sm", type: "button", text: action.label, onclick: action.onClick })
        : null
    );
    dom.statusBanner.hidden = false;
  }

  function hideBanner() {
    dom.statusBanner.hidden = true;
    dom.statusBanner.replaceChildren();
  }

  function populateSelect(select, items, placeholder, selectedValue) {
    const options = [el("option", { value: "", text: placeholder })];
    let hasSelected = selectedValue === "";
    for (const item of items || []) {
      const label = `${item.value} (${item.count})`;
      options.push(el("option", { value: item.value, text: label }));
      if (item.value === selectedValue) hasSelected = true;
    }
    if (selectedValue && !hasSelected) {
      options.push(el("option", { value: selectedValue, text: selectedValue }));
    }
    select.replaceChildren(...options);
    select.value = selectedValue;
  }

  function applyFacets(data) {
    const byStatus = data.by_status || {};
    const parts = [
      `${byStatus.active || 0} active`,
      `${byStatus.superseded || 0} superseded`,
      `${byStatus.rejected || 0} rejected`,
    ];
    dom.statusSummary.textContent = parts.join(" · ");
    populateSelect(dom.filterKind, data.kinds, "Any kind", state.kind);
    populateSelect(dom.filterProject, data.projects, "Any project", state.project);
    populateSelect(dom.filterTag, data.tags, "Any tag", state.tag);
    populateSelect(dom.filterAgent, data.agents, "Any agent", state.agent);
    populateSelect(dom.filterHost, data.hosts, "Any host", state.host);
    populateSelect(dom.filterOs, data.os, "Any OS", state.os);
  }

  async function loadFacets() {
    const res = await apiFetch("/api/facets");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    applyFacets(data);
  }

  function syncSortOptions() {
    const relOpt = dom.filterSort.querySelector('option[value="relevance"]');
    const hasQuery = Boolean(state.query.trim());
    relOpt.hidden = !hasQuery;
    if (!hasQuery && state.sort === "relevance") {
      state.sort = "created_desc";
      dom.filterSort.value = "created_desc";
    }
  }

  function hasActiveFilters() {
    return Boolean(
      state.query.trim() ||
      state.status !== "active" ||
      state.kind ||
      state.project ||
      state.tag ||
      state.agent ||
      state.host ||
      state.os ||
      state.since
    );
  }

  function renderActiveChips() {
    const chips = [];
    const addChip = (label, clearFn) => {
      chips.push(
        el(
          "span",
          { class: "filter-chip" },
          el("span", { text: label }),
          el(
            "button",
            {
              class: "filter-chip-btn",
              type: "button",
              "aria-label": `Remove filter ${label}`,
              onclick: clearFn,
            },
            svgIcon("icon-close", "icon icon-sm")
          )
        )
      );
    };

    if (state.query.trim()) {
      addChip(`Search (${state.mode}): "${state.query.trim()}"`, () => {
        state.query = "";
        dom.searchInput.value = "";
        dom.searchClear.hidden = true;
        state.page = 0;
        syncSortOptions();
        fetchEntries();
      });
    }
    if (state.status !== "active") {
      addChip(`Status: ${state.status}`, () => {
        state.status = "active";
        dom.filterStatus.value = "active";
        state.page = 0;
        fetchEntries();
      });
    }
    const pairs = [
      ["kind", "Kind", dom.filterKind],
      ["project", "Project", dom.filterProject],
      ["tag", "Tag", dom.filterTag],
      ["agent", "Agent", dom.filterAgent],
      ["host", "Host", dom.filterHost],
      ["os", "OS", dom.filterOs],
      ["since", "Since", dom.filterSince],
    ];
    for (const [key, label, select] of pairs) {
      if (state[key]) {
        addChip(`${label}: ${state[key]}`, () => {
          state[key] = "";
          select.value = "";
          state.page = 0;
          fetchEntries();
        });
      }
    }

    dom.activeFilters.replaceChildren(...chips);
    dom.activeFilters.hidden = chips.length === 0;
    dom.clearFiltersBtn.hidden = !hasActiveFilters();
  }

  function clearAllFilters() {
    state.query = "";
    state.status = "active";
    state.kind = "";
    state.project = "";
    state.tag = "";
    state.agent = "";
    state.host = "";
    state.os = "";
    state.since = "";
    state.sort = "created_desc";
    state.page = 0;
    state.hybridCache = null;

    dom.searchInput.value = "";
    dom.searchClear.hidden = true;
    dom.filterStatus.value = "active";
    dom.filterKind.value = "";
    dom.filterProject.value = "";
    dom.filterTag.value = "";
    dom.filterAgent.value = "";
    dom.filterHost.value = "";
    dom.filterOs.value = "";
    dom.filterSince.value = "";
    dom.filterSort.value = "created_desc";
    syncSortOptions();
    hideBanner();
    fetchEntries();
  }

  function renderSkeletons() {
    dom.emptyState.hidden = true;
    dom.pagination.hidden = true;
    dom.entryList.replaceChildren(
      el("div", { class: "skeleton-card", "aria-hidden": "true" }),
      el("div", { class: "skeleton-card", "aria-hidden": "true" }),
      el("div", { class: "skeleton-card", "aria-hidden": "true" })
    );
  }

  function applyQuickFilter(key, value) {
    if (!value) return;
    if (key === "project") {
      state.project = value;
      dom.filterProject.value = value;
    } else if (key === "tag") {
      state.tag = value;
      dom.filterTag.value = value;
    }
    state.page = 0;
    if (dom.detailDialog.open) dom.detailDialog.close();
    fetchEntries();
  }

  function statusBadge(status) {
    const cls =
      status === "active"
        ? "badge badge-active"
        : status === "superseded"
          ? "badge badge-superseded"
          : "badge badge-rejected";
    return el("span", { class: cls, text: status });
  }

  function renderEntryCard(entry) {
    const isSelected = state.selectedId === entry.id;
    const tagNodes = [];
    for (const tag of (entry.tags || []).slice(0, 4)) {
      tagNodes.push(
        el("span", { class: "pill-btn", text: `#${tag}` })
      );
    }
    if ((entry.tags || []).length > 4) {
      tagNodes.push(el("span", { class: "entry-meta-inline", text: `+${entry.tags.length - 4}` }));
    }

    const metaParts = [];
    if (entry.source_agent) metaParts.push(entry.source_agent);
    if (entry.source_host) metaParts.push(entry.source_host);

    return el(
      "button",
      {
        type: "button",
        class: "entry-card",
        role: "listitem",
        "data-entry-id": String(entry.id),
        "aria-current": isSelected ? "true" : null,
        onclick: () => selectEntry(entry.id),
      },
      el(
        "div",
        { class: "entry-head" },
        el(
          "div",
          { class: "entry-head-left" },
          el("span", { class: "entry-id", text: `#${entry.id}` }),
          statusBadge(entry.status),
          el("span", { class: "badge badge-kind", text: entry.kind }),
          entry.project ? el("span", { class: "pill-btn pill-project", text: entry.project }) : null
        ),
        el("time", { class: "entry-date", datetime: entry.created_at, title: entry.created_at, text: formatDateShort(entry.created_at) })
      ),
      el("p", { class: "entry-claim", text: entry.claim }),
      entry.rationale ? el("p", { class: "entry-rationale", text: entry.rationale }) : null,
      (tagNodes.length || metaParts.length)
        ? el(
            "div",
            { class: "entry-foot" },
            el("div", { class: "entry-tags" }, ...tagNodes),
            metaParts.length ? el("span", { class: "entry-meta-inline", text: metaParts.join(" · ") }) : null
          )
        : null
    );
  }

  function renderEntriesList() {
    if (!state.entries.length) {
      dom.entryList.replaceChildren();
      dom.emptyState.hidden = false;
      dom.pagination.hidden = true;
      dom.emptyTitle.textContent = state.query.trim() ? "No matching memories" : "No memories found";
      dom.emptyDesc.textContent = state.query.trim()
        ? `Nothing matched "${state.query.trim()}" with the current filters.`
        : "Try adjusting or clearing your active filters.";
      dom.resultsMeta.textContent = "0 results";
      return;
    }

    dom.emptyState.hidden = true;
    dom.entryList.replaceChildren(...state.entries.map(renderEntryCard));

    const isHybrid = Boolean(state.query.trim()) && state.mode === "hybrid";
    if (isHybrid) {
      dom.resultsMeta.textContent = `${state.entries.length} hybrid match${state.entries.length === 1 ? "" : "es"} (semantic + keyword)`;
      dom.pagination.hidden = true;
      return;
    }

    const start = state.page * PAGE_SIZE + 1;
    const end = state.page * PAGE_SIZE + state.entries.length;
    dom.resultsMeta.textContent = `Showing ${start}–${end} of ${state.total}`;
    const totalPages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
    if (totalPages > 1) {
      dom.pagination.hidden = false;
      dom.pageInfo.textContent = `Page ${state.page + 1} of ${totalPages}`;
      dom.prevPage.disabled = state.page === 0;
      dom.nextPage.disabled = state.page + 1 >= totalPages;
    } else {
      dom.pagination.hidden = true;
    }
  }

  function buildFilterPayload() {
    const payload = { status: state.status };
    if (state.kind) payload.kind = state.kind;
    if (state.project) payload.project = state.project;
    if (state.tag) payload.tags = [state.tag];
    if (state.agent) payload.source_agent = state.agent;
    if (state.host) payload.source_host = state.host;
    if (state.os) payload.source_os = state.os;
    const sinceIso = sincePresetToIso(state.since);
    if (sinceIso) payload.since = sinceIso;
    return payload;
  }

  async function fetchEntries({ reuseHybrid = false } = {}) {
    if (state.authRequired) return;
    renderActiveChips();
    syncSortOptions();

    const trimmedQuery = state.query.trim();
    const isHybrid = Boolean(trimmedQuery) && state.mode === "hybrid";

    if (reuseHybrid && isHybrid && state.hybridCache) {
      state.entries = [...state.hybridCache].sort((a, b) => compareHybrid(a, b, state.sort));
      renderEntriesList();
      return;
    }

    if (state.listAbort) state.listAbort.abort();
    const controller = new AbortController();
    state.listAbort = controller;

    hideBanner();
    renderSkeletons();
    dom.resultsMeta.textContent = isHybrid ? "Running hybrid search…" : "Loading entries…";

    try {
      if (isHybrid) {
        const body = { query: trimmedQuery, limit: 50, ...buildFilterPayload() };
        const res = await apiFetch("/api/recall", { method: "POST", body, signal: controller.signal });
        if (res.status === 503) {
          state.entries = [];
          state.total = 0;
          state.hybridCache = null;
          renderEntriesList();
          showBanner(
            "Embedding service is currently unavailable (HTTP 503). You can switch to instant Keyword-only search.",
            "warn",
            {
              label: "Retry with Keyword search",
              onClick: () => {
                state.mode = "keyword";
                dom.searchMode.value = "keyword";
                fetchEntries();
              },
            }
          );
          return;
        }
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || `HTTP ${res.status}`);
        }
        const data = await res.json();
        state.hybridCache = data.results || [];
        state.entries = [...state.hybridCache].sort((a, b) => compareHybrid(a, b, state.sort));
        state.total = state.entries.length;
      } else {
        state.hybridCache = null;
        const body = {
          limit: PAGE_SIZE,
          offset: state.page * PAGE_SIZE,
          sort: state.sort,
          ...buildFilterPayload(),
        };
        if (trimmedQuery) body.q = trimmedQuery;
        const res = await apiFetch("/api/list", { method: "POST", body, signal: controller.signal });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || `HTTP ${res.status}`);
        }
        const data = await res.json();
        state.entries = data.results || [];
        state.total = typeof data.total === "number" ? data.total : state.entries.length;
      }

      renderEntriesList();

      if (state.selectedId && !state.entries.some((e) => e.id === state.selectedId) && !state.selectedEntry) {
        state.selectedId = null;
      }
    } catch (err) {
      if (err.name === "AbortError" || err instanceof AuthError) return;
      dom.entryList.replaceChildren();
      dom.emptyState.hidden = true;
      dom.resultsMeta.textContent = "Error loading entries";
      showBanner(`Could not load memories: ${err.message}`, "error");
    }
  }

  function renderDetailView(entry) {
    const copyBtn = el(
      "button",
      {
        class: "btn btn-secondary btn-sm",
        type: "button",
        onclick: async () => {
          try {
            await navigator.clipboard.writeText(entry.claim);
            copyBtn.replaceChildren(svgIcon("icon-check"), el("span", { text: "Copied" }));
            setTimeout(() => {
              copyBtn.replaceChildren(svgIcon("icon-copy"), el("span", { text: "Copy claim" }));
            }, 1500);
          } catch (_) {
            showBanner("Clipboard access was denied by the browser.", "info");
          }
        },
      },
      svgIcon("icon-copy"),
      el("span", { text: "Copy claim" })
    );

    const tagsSection =
      (entry.tags && entry.tags.length) || entry.project
        ? el(
            "div",
            { class: "detail-section" },
            el("h3", { class: "detail-heading", text: "Project & tags" }),
            el(
              "div",
              { class: "entry-tags" },
              entry.project
                ? el("button", {
                    class: "pill-btn pill-project",
                    type: "button",
                    title: `Filter by project ${entry.project}`,
                    onclick: () => applyQuickFilter("project", entry.project),
                    text: entry.project,
                  })
                : null,
              ...(entry.tags || []).map((tag) =>
                el("button", {
                  class: "pill-btn",
                  type: "button",
                  title: `Filter by tag ${tag}`,
                  onclick: () => applyQuickFilter("tag", tag),
                  text: `#${tag}`,
                })
              )
            )
          )
        : null;

    const metaPairs = [
      ["ID", `#${entry.id}`, true],
      ["Status", entry.status, false],
      ["Kind", entry.kind, false],
      ["Agent", entry.source_agent || "—", false],
      ["Host", entry.source_host || "—", false],
      [
        "OS",
        entry.source_os && entry.source_os_version
          ? `${entry.source_os} (${entry.source_os_version})`
          : entry.source_os || entry.source_os_version || "—",
        false,
      ],
      entry.source_session ? ["Session", entry.source_session, true] : null,
      entry.source_ref ? ["Ref", entry.source_ref, true] : null,
      ["Created", formatDateTime(entry.created_at), false, entry.created_at],
      ["Updated", formatDateTime(entry.updated_at), false, entry.updated_at],
    ].filter(Boolean);

    const metaGrid = el("dl", { class: "meta-grid" });
    for (const [label, value, isMono, title] of metaPairs) {
      metaGrid.appendChild(el("dt", { text: label }));
      metaGrid.appendChild(el("dd", { class: isMono ? "meta-mono" : null, title: title || null, text: value }));
    }

    const chain = entry.chain || [];
    const chainSection =
      chain.length > 1
        ? el(
            "div",
            { class: "detail-section" },
            el("h3", { class: "detail-heading" }, svgIcon("icon-chain"), el("span", { text: `Revision chain (${chain.length})` })),
            el(
              "div",
              { class: "chain-list" },
              ...chain.map((item) =>
                el(
                  "button",
                  {
                    type: "button",
                    class: "chain-item",
                    "aria-current": item.id === entry.id ? "true" : null,
                    onclick: () => selectEntry(item.id),
                  },
                  el(
                    "div",
                    { class: "chain-item-head" },
                    el("span", { class: "entry-id", text: `#${item.id}` }),
                    statusBadge(item.status),
                    el("span", { class: "entry-date", text: formatDateShort(item.created_at) })
                  ),
                  el("p", { class: "chain-item-claim", text: item.claim })
                )
              )
            )
          )
        : null;

    return el(
      "div",
      { class: "detail-content" },
      el(
        "div",
        { class: "detail-top" },
        el(
          "div",
          { class: "detail-badges" },
          el("span", { class: "entry-id", text: `#${entry.id}` }),
          statusBadge(entry.status),
          el("span", { class: "badge badge-kind", text: entry.kind })
        ),
        copyBtn
      ),
      el(
        "div",
        { class: "detail-section" },
        el("h3", { class: "detail-heading", text: "Claim" }),
        el("p", { class: "detail-claim", text: entry.claim })
      ),
      entry.rationale
        ? el(
            "div",
            { class: "detail-section" },
            el("h3", { class: "detail-heading", text: "Rationale" }),
            el("p", { class: "detail-rationale", text: entry.rationale })
          )
        : null,
      tagsSection,
      el(
        "div",
        { class: "detail-section" },
        el("h3", { class: "detail-heading", text: "Provenance" }),
        metaGrid
      ),
      chainSection
    );
  }

  function highlightSelectedCard() {
    for (const node of dom.entryList.querySelectorAll(".entry-card")) {
      const id = Number(node.getAttribute("data-entry-id"));
      if (id === state.selectedId) {
        node.setAttribute("aria-current", "true");
      } else {
        node.removeAttribute("aria-current");
      }
    }
  }

  async function selectEntry(id) {
    state.selectedId = id;
    highlightSelectedCard();

    if (state.detailAbort) state.detailAbort.abort();
    const controller = new AbortController();
    state.detailAbort = controller;

    if (MOBILE_MQ.matches) {
      dom.detailDialogTitle.textContent = `Memory #${id}`;
      dom.detailDialogBody.replaceChildren(el("p", { class: "results-meta", text: "Loading…" }));
      if (!dom.detailDialog.open) dom.detailDialog.showModal();
    } else {
      dom.detailEmpty.hidden = true;
      dom.detailContent.hidden = false;
      dom.detailContent.replaceChildren(el("p", { class: "results-meta", text: "Loading…" }));
    }

    try {
      const res = await apiFetch(`/api/entry/${id}?chain=1`, { signal: controller.signal });
      if (res.status === 404) {
        const msg = el("p", { class: "results-meta", text: `Entry #${id} was not found.` });
        if (MOBILE_MQ.matches) dom.detailDialogBody.replaceChildren(msg);
        else dom.detailContent.replaceChildren(msg);
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const entry = await res.json();
      state.selectedEntry = entry;
      const desktopView = renderDetailView(entry);
      dom.detailContent.replaceChildren(desktopView);
      dom.detailContent.hidden = false;
      dom.detailEmpty.hidden = true;
      if (MOBILE_MQ.matches) {
        dom.detailDialogTitle.textContent = `Memory #${entry.id}`;
        dom.detailDialogBody.replaceChildren(renderDetailView(entry));
      }
    } catch (err) {
      if (err.name === "AbortError" || err instanceof AuthError) return;
      const msg = el("p", { class: "results-meta", text: `Could not load entry #${id}: ${err.message}` });
      if (MOBILE_MQ.matches) dom.detailDialogBody.replaceChildren(msg);
      else dom.detailContent.replaceChildren(msg);
    }
  }

  // Event bindings.
  dom.searchForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const nextQuery = dom.searchInput.value;
    const hadQuery = Boolean(state.query.trim());
    state.query = nextQuery;
    state.page = 0;
    dom.searchClear.hidden = !nextQuery;
    if (nextQuery.trim() && !hadQuery) {
      state.sort = "relevance";
      dom.filterSort.value = "relevance";
    }
    syncSortOptions();
    fetchEntries();
  });

  dom.searchInput.addEventListener("input", () => {
    dom.searchClear.hidden = !dom.searchInput.value;
  });

  dom.searchClear.addEventListener("click", () => {
    dom.searchInput.value = "";
    dom.searchClear.hidden = true;
    state.query = "";
    state.page = 0;
    state.hybridCache = null;
    syncSortOptions();
    dom.searchInput.focus();
    fetchEntries();
  });

  dom.searchMode.addEventListener("change", () => {
    state.mode = dom.searchMode.value;
    state.page = 0;
    if (state.query.trim()) fetchEntries();
  });

  const filterBindings = [
    [dom.filterStatus, "status"],
    [dom.filterKind, "kind"],
    [dom.filterProject, "project"],
    [dom.filterTag, "tag"],
    [dom.filterAgent, "agent"],
    [dom.filterHost, "host"],
    [dom.filterOs, "os"],
    [dom.filterSince, "since"],
  ];
  for (const [select, key] of filterBindings) {
    select.addEventListener("change", () => {
      state[key] = select.value;
      state.page = 0;
      state.hybridCache = null;
      fetchEntries();
    });
  }

  dom.filterSort.addEventListener("change", () => {
    state.sort = dom.filterSort.value;
    state.page = 0;
    fetchEntries({ reuseHybrid: true });
  });

  dom.clearFiltersBtn.addEventListener("click", clearAllFilters);
  dom.emptyClearBtn.addEventListener("click", clearAllFilters);

  dom.prevPage.addEventListener("click", () => {
    if (state.page > 0) {
      state.page -= 1;
      fetchEntries();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  dom.nextPage.addEventListener("click", () => {
    const totalPages = Math.ceil(state.total / PAGE_SIZE);
    if (state.page + 1 < totalPages) {
      state.page += 1;
      fetchEntries();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
    if (dom.authDialog.open) return;
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    e.preventDefault();
    dom.searchInput.focus();
  });

  async function bootstrap() {
    updateAuthButton();
    try {
      await loadFacets();
      state.authRequired = false;
      await fetchEntries();
    } catch (err) {
      if (err instanceof AuthError) return;
      showBanner(`Could not connect to the memory service: ${err.message}`, "error");
      dom.statusSummary.textContent = "Unavailable";
      dom.resultsMeta.textContent = "Unavailable";
    }
  }

  bootstrap();
})();
