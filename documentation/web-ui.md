# Web interface

The service ships with a built-in web UI at `http://YOUR_SERVER:8787/` for
searching, filtering, sorting, inspecting, and managing memories from any
browser.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/web-ui-dark.png">
  <img alt="shared-agent-memory web interface showing search, filter dropdowns, memory list, provenance details, and revision chain" src="assets/web-ui-light.png">
</picture>

It is served as compiled static assets straight from the existing Starlette
app — **zero Node.js at runtime** and negligible (~0 MB) extra RAM/CPU at rest.

## Opening it on a LAN

Loopback (`http://localhost:8787/`) works out of the box. For LAN access, add
the address you browse to in `MEMORY_ALLOWED_HOSTS` (both bare and `host:*`
forms — see [configuration.md](configuration.md#host-allowlist-important)).
`allowed_origins` for browser `POST` requests is derived automatically from
that allowlist, while cross-origin requests remain rejected with `403`.

## Searching, filtering & sorting

- **Browse, filter & sort (empty search):** queries SQLite directly via
  `POST /api/list` and **never wakes `memory-embed`**.
- **Hybrid search (semantic + keyword):** default mode when you submit a query
  (Enter or **Search** button). Calls `POST /api/recall`, combining vector
  similarity with FTS5 keyword ranking, and pages results with **Previous** /
  **Next**. Typing alone never fires a search, so `memory-embed` only wakes
  when you explicitly submit; changing filters while a hybrid query is
  active falls back to keyword results until you submit again (changing the
  sort while hybrid results are displayed just re-sorts the cached results).
- **Keyword only:** instant SQLite FTS5 prefix+AND search via `POST /api/list`
  without waking `memory-embed`. Also offered as a one-click retry fallback if
  the embedder returns `503`.
- **Filters:** Status (`active` default, `superseded`, `rejected`, `all`),
  Kind, Project, Tag, Agent, Host, OS, and Since presets. Filter dropdowns
  populate exact non-null values and counts from `GET /api/facets` (all
  distinct tags, no cap). Click any project or tag pill in the detail pane to
  filter by it immediately.
- **Sorting:** Newest first (default), Oldest first, Recently updated, Least
  recently updated, Kind (A–Z), Project (A–Z), ID (high → low / low → high),
  and **Relevance** when searching.
- **Inspecting entries:** desktop uses a split master-detail pane (narrow
  screens use a slide-up detail dialog) showing the full claim, rationale,
  copy-claim button, provenance metadata, and clickable supersession chain
  (`GET /api/entry/{id}?chain=1`).

Press `/` anywhere outside an input field to focus the search box.

## Managing entries & validation

All create, edit, reject, and delete forms validate client-side with Zod
against the exact limits enforced by the backend store (and the server always
re-validates):

- `claim`: required, non-empty, max **20,000** characters
- `rationale`: optional, max **20,000** characters
- `kind`: required, max **64** characters (preset selector or custom value)
- `project` / `source_agent`: optional, max **256** characters (`source_agent`
  defaults to `web-ui`)
- `tags`: up to **32** unique tags, each 1–**64** characters
- Search query: max **2,000** characters

### Create (`+ New memory`)

Calls `POST /api/remember`. Duplicate normalized claims are merged cleanly with
a toast link to the existing entry; close semantic matches surface as a
non-blocking toast linking to the similar entry.

### Edit / Revise

Calls `POST /api/revise`. The modal displays a live banner explaining what
saving will do:

- **Active entry, metadata only (`tags` / `project`):** updates **in place**,
  preserving the entry ID and chain.
- **Active entry, content changed (`claim` / `rationale`):** creates a **new
  revision** that supersedes the current entry and preserves history.
- **Superseded or rejected entry:** `claim` and `rationale` inputs are locked
  to preserve history; only valid in-place `tags` and `project` updates are
  allowed.

Clearing `rationale` or `project` and saving clears that field on the entry.
Clearing `rationale` counts as a content change, so it creates a new
revision; leaving a field unchanged preserves its existing value.

### Reject & Delete

- **Reject:** opens a confirmation dialog and marks the entry `rejected` in
  place (`POST /api/revise` with `status="rejected"`). Rejected entries stay in
  history and are hidden from default `active` views.
- **Delete:** opens a destructive confirmation dialog and permanently removes
  the entry (`POST /api/forget`). If you delete the latest revision in a chain,
  its predecessor is restored to `active` when no conflicting active duplicate
  exists.

## Theme & animated background

- **Light & dark mode:** follows your OS `prefers-color-scheme` automatically,
  with a pre-paint bootstrap script (`/theme-bootstrap.js`) so reloads never
  flash the wrong theme. The header toggle pins the opposite theme in
  `localStorage` (reverting to system default when toggled back to match the OS).
- **WaveGrid background:** a subtle WebGL point-sprite canvas (with automatic
  Canvas 2D fallback) rendered in a dedicated Web Worker
  (`/splash-wave-grid.js`). It pauses automatically when the tab is hidden,
  blurred, or idle, and renders statically when `prefers-reduced-motion` is
  enabled.

## Authentication (`MEMORY_API_KEY`)

The UI checks `"auth_required"` on `GET /health` (which exposes only a
boolean, never the key):

- **No `MEMORY_API_KEY` configured:** no sign-in dialog and no **Sign out**
  button are rendered anywhere in the UI.
- **`MEMORY_API_KEY` configured:** the empty static shell loads first and
  presents a blocking password-style prompt before calling any `/api/*`
  endpoint. The verified key is stored in browser `localStorage` and sent as
  `Authorization: Bearer <key>`, and **Sign out** appears only while signed in.
  If the server key rotates and an API call returns `401`, the saved key is
  cleared, loaded data is wiped from view, and the sign-in prompt re-appears.

## Development & testing

Frontend source lives in `web/` (Svelte 5, Vite, Tailwind CSS v4, `bits-ui`,
Lucide icons, Zod, managed with `pnpm`) and builds directly into gitignored
`src/memstore/web/`.

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web dev       # dev server on :5173, proxies /api and /health to :8787
pnpm --dir web check     # svelte-check + TypeScript diagnostics
pnpm --dir web test      # Vitest unit tests
pnpm --dir web build     # compile static bundle into src/memstore/web/
pnpm --dir web test:e2e  # Playwright Chromium E2E tests against live uvicorn
```

Docker builds run `web/` compilation inside a `node:22-alpine` builder stage
and copy only the compiled static assets into the `python:3.12-slim` runtime
image (`deploy/Dockerfile`). Hatchling includes the compiled bundle in wheels
via `artifacts = ["src/memstore/web/**"]` in `pyproject.toml`.
