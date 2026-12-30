# Central Memory Service — Design

Date: 2026-12-30
Status: draft, pending approval
Owner: bram

## Intent and why

One shared memory across agents (Antigravity, OpenCode, pi, and any future agent)
and across sessions, on the homelab. Agents record decisions and conclusions as
they happen; any agent can later recall them with provenance, so "what did I or
another agent conclude about X?" has one answer regardless of which agent is
asked. Runs on 10.0.0.200 (`elite-nas`, TrueNAS), LAN-only, no cloud anywhere
in the path.

Today memory is fragmented: OpenCode has opencode-mem (capture DBs are empty;
learning was never configured), Hermes has its own tiny store (being uninstalled),
Antigravity and pi have none. Nothing lets one agent see what another concluded.

## Goals

- One central store, agent-agnostic: a remote MCP endpoint any MCP-speaking
  agent connects to with one config line.
- Decisions recallable with provenance: date, source agent, source session,
  status (active / superseded / rejected), and supersession chains, so an agent
  can investigate how a conclusion evolved, not just its end state.
- Hybrid retrieval (semantic + keyword BM25), working in Dutch and English.
- Switching agents loses nothing: memory lives server-side, not in any client.
- Portable: human-readable markdown export; DB covered by NAS snapshots.
- Cheap to run: two containers, one SQLite file, no vector-DB service.

## Non-goals (v1)

- Raw transcript/session storage (clients keep their own sessions).
- Automatic extraction of decisions from transcripts (candidate v2: an
  extraction pass over client session logs).
- File/document RAG (possible later as a separate collection in the same store).
- Auth, multi-user, reranker, GUI.

## Anti-goals

- No cloud memory services (Mem0 platform, Zep cloud, OpenAI memory).
- No per-agent private stores.
- No Qdrant/Chroma service at personal scale (<100k entries).
- The embedder must NOT go behind llama-swap: llama-swap evicts models on TTL,
  and memory recall must never stall on a model swap.

## Constraints

- TrueNAS `elite-nas`; docker stacks live in `/mnt/storage1/docker-stacks/`,
  appdata in `/mnt/storage1/appdata/`; user docker access needs sudo — deploy
  follows the existing llama-swap compose pattern.
- GPUs: V100S 32 GB (chat models via llama-swap `:9292`, ~24 GB used),
  P2200 5 GB (mostly idle) → embedder goes on the P2200.
- Clients and their MCP wiring (all verified on this machine):
  - OpenCode: `"type": "remote"` entries in `~/.config/opencode/opencode.json`.
  - pi 1.12.0: `pi mcp add memory --url <url>` (config `~/.pi/agent/mcp.json`).
  - Antigravity: `~/.gemini/config/mcp_config.json`, `mcpServers.<name>.url`.
- Embedding model is pinned: changing model or pooling invalidates all vectors
  → full re-embed required. Documented as an ops rule, not a feature.

## Approaches considered

- **A. Markdown decision log + ripgrep.** Zero infra, every agent can read it
  today. Rejected as the core: keyword-only recall, no status/dedup, lives on
  one machine, unwieldy past a few hundred entries. Borrowed for its
  portability: everything exports to markdown.
- **B. Self-hosted memory service on 10.0.0.200 (chosen).** SQLite + sqlite-vec
  + FTS5, pinned embedder container, MCP-over-HTTP. Hybrid retrieval with
  provenance; one endpoint for all agents; one file to back up.
- **C. Self-hosted Mem0/Letta.** Built-in extraction and API, but heavy,
  opinionated schema, and a third memory system stacked on the ones being
  retired — and it still wouldn't unify agents into one store.
- **D. Extend opencode-mem / Hermes memory.** Both are client-local with
  different schemas; integrating two moving parts is not one solution.
  opencode-mem's capture DBs are empty anyway; Hermes is being uninstalled.

Chose **B**, seeded with **A**: structured entries from day one, markdown as the
human-readable export/mirror.

## Architecture

All on 10.0.0.200.

### 1. `memory-service` (python:3.12-slim + code volume)

- MCP streamable-HTTP endpoint: `http://10.0.0.200:8787/mcp` (port verified
  free 2026-12-30).
- REST JSON for the CLI and ops: `/api/remember`, `/api/recall`, `/api/revise`,
  `/api/forget`, `/health`.
- Storage: `/mnt/storage1/appdata/memory-service/memory.db` (WAL mode),
  `sqlite-vec` `vec0` virtual table + FTS5; retrieval = RRF fusion of vector
  cosine and BM25.
- Calls the embedder for vectors; dedup on content hash (same claim text
  updates instead of duplicating).
- Compose file in `/mnt/storage1/docker-stacks/memory-service/`, following the
  llama-swap stack pattern; `restart: unless-stopped`.

### 2. `memory-embed` (llama.cpp cuda image, always-on)

- `llama-server --embedding` with **Qwen3-Embedding-0.6B Q8_0 GGUF** (~0.7 GB,
  multilingual: Dutch + English), pinned on the P2200.
- OpenAI-compatible `/v1/embeddings` on port 8921 (verify free at deploy).
- Model file pinned under `/mnt/scratch/ai-models/embeddings/`.
- NOT behind llama-swap (see anti-goals).

### 3. `mem` CLI (small script)

- Wraps the REST API for terminal use: `mem remember|recall|revise|forget|export`.
- No import/backfill command in v1: the store starts empty and agents fill it.
  The optional export of opencode-mem's 678 user prompts is a one-off
  throwaway script, not part of the service; re-embedding after a future model
  change is an ops script, not CLI.

## Data model

`entries`:

| field | notes |
|---|---|
| id | integer PK |
| kind | decision \| fact \| preference \| lesson \| context |
| claim | the memory itself (the text that gets embedded) |
| rationale | why — optional but strongly encouraged |
| status | active \| superseded \| rejected |
| supersedes_id | → earlier entry this replaces |
| tags | list (project, topic) |
| source_agent | opencode \| pi \| antigravity \| manual \| ... |
| source_session | client session id if known |
| source_ref | file/line, URL, or free text |
| content_hash | dedup key (normalized claim text) |
| created_at / updated_at | timestamps |

Revision & supersession contract:

- `revise(id, claim?, rationale?, tags?, status?)`:
  - status-only change → updates the entry in place.
  - claim/rationale change → creates a NEW entry with `supersedes_id = id`,
    inheriting `kind` and (unless `tags` is passed) `tags` from the old entry;
    `source_agent`/`source_session` record the *revising* caller (provenance of
    the editing act); the old entry flips to `status=superseded`.
- `remember(..., supersedes_id=X)` → new entry, and X flips to
  `status=superseded` in the same transaction.
- `forget(id)` → hard delete; any successor's `supersedes_id` pointing at it is
  set to NULL (`ON DELETE SET NULL`) — the successor stays valid, the history
  pointer is lost.

Dedup: content hash of the normalized claim text (trim, collapse whitespace,
casefold). Dedup matches only against `status=active` entries. On a hash hit,
return the existing `id`, bump `updated_at`, fill `rationale` only if the
existing one is empty, and union `tags`. The original `created_at` and first
source are never overwritten (first provenance wins). Superseded entries are
excluded from dedup, so re-recording a superseded claim creates a new entry.

## MCP tools (4)

- `remember(claim, rationale?, kind?, tags?, supersedes_id?, source_agent?, source_session?)` → `{id, status, deduplicated}` — each agent's instruction block bakes in its `source_agent` (the MCP Python SDK v2 does not expose `clientInfo` to tool handlers); omitted → `unknown` (see Provenance).
- `recall(query, limit?=8, tags?, include_superseded?=false, since?)` → entries ordered by fusion score. Default returns `status=active` only; `include_superseded=true` adds superseded AND rejected entries (full-history view).
- `revise(id, claim?, rationale?, tags?, status?)` — per the revision contract above.
- `forget(id)` — hard delete; dangling `supersedes_id` pointers are nulled.

## Provenance

The MCP Python SDK (v2) does not expose the connecting client's `clientInfo` to
tool handlers (`Context.client_id` was removed — it never carried real
identity). So `source_agent` comes from the explicit tool parameter, and each
agent's global instruction block bakes in its name (`opencode` / `pi` /
`antigravity`). Omitted → `unknown`. `source_session` is best-effort: agents
pass it when they know their session id (OpenCode sessions have ids).
First-provenance-wins on dedup keeps the original source even if another agent
re-records the same claim.

## Write discipline (the part that makes or breaks it)

Global instruction files per agent, same short block:

> At the start of significant work, `recall` relevant context. When you reach a
> decision or conclusion, `remember` it with rationale and tags — plus your
> session id if you know it. When a decision changes, `revise` it; the service
> chains supersession automatically. Never store secrets; `forget` anything
> that shouldn't be remembered.

- OpenCode: `~/.config/opencode/AGENTS.md` (exists; append a memory section).
- pi: `~/.pi/agent/AGENTS.md` (pi reads AGENTS.md; verify exact path at wiring).
- Antigravity: global rules file (verify exact path under `~/.gemini/` at wiring).

v2 candidate (not v1): periodic extraction pass over client session logs so
raw sessions become decisions without manual logging.

## Retirement of existing memory

- **opencode-mem: obsolete.** Its `ai_sessions`, `user_profiles`, `skills`
  tables are empty (0 rows); only `user_prompts` has 678 rows of raw prompts.
  Plan: optionally export those 678 prompts to a markdown file once, then
  uninstall the plugin + config (`~/.config/opencode/opencode-mem.jsonc`,
  plugin registration) and remove `~/.opencode-mem/`.
- **Hermes:** user uninstalls it; out of scope for this design.

## Ops

- Backup: NAS snapshots of `/mnt/storage1/appdata/memory-service/` (covers DB
  + WAL). `mem export` writes the markdown mirror on demand.
- Health: `/health` endpoint; homepage widget label optional (matches the
  llama-swap homepage setup).
- Logs: container stdout.

## Security / privacy

- LAN-only bind on 10.0.0.200; no port forwarding.
- No auth in v1. shortcut: consistent with the LAN-only llama-swap exposure;
  add a bearer token before ever exposing this beyond the LAN.
- Embeddings computed locally on the P2200; nothing leaves the network.
- No `sensitivity` field in v1: nothing enforces it in a LAN-only,
  locally-embedded deployment, and a dead column is false comfort. It returns
  with auth/exposure work. `forget()` is the erasure path.

## Testing (self-check)

- Script against a temp DB: remember→recall round-trip (paraphrase matches
  semantically, exact terms match via BM25), supersession chain, dedup on
  identical claims, forget removes, REST + CLI round-trip.
- End-to-end smoke after wiring: one real `recall` from each of the three agents.

## Left to the builder (explicitly)

- P2200 GPU UUID and confirmation that 8921 is free at deploy time.
- Antigravity's exact global rules file path; whether antigravity-cli and the
  IDE both read `~/.gemini/config/mcp_config.json` (observed dirs:
  `~/.gemini/antigravity/mcp/`, `~/.gemini/antigravity-cli/mcp/`).
- opencode-mem's exact plugin registration path for a clean uninstall.
- Python dependency strategy in compose (small baked Dockerfile vs volume +
  pip at start); prefer baked if the NAS build is smooth, else volume+start.
- llama.cpp image tag consistent with images already on the NAS.

## Calls made during the builder check (2026-12-30)

The reviewer raised seven questions; all were settled without user input and
are recorded here so they can be checked while reading:

1. Provenance: `source_agent` comes from the explicit parameter baked into each
   agent's instruction block — the MCP Python SDK v2 removed `Context.client_id`
   and does not expose `clientInfo` to tool handlers; `source_session`
   best-effort from the agent.
2. Supersession contract made explicit: content edits create successor entries,
   status-only edits update in place, `remember`+`supersedes_id` flips the old
   entry in the same transaction.
3. Dedup: normalized-claim hash, active entries only, first provenance wins,
   duplicate updates `updated_at`, fills empty rationale, unions tags.
4. `sensitivity` removed from v1 (unenforceable LAN-only); returns with auth.
5. `recall` defaults to active-only; `include_superseded` includes superseded
   and rejected.
6. `forget` nulls dangling `supersedes_id` pointers (ON DELETE SET NULL).
7. CLI has no backfill/import in v1; store starts empty; the 678-prompt export
   is an optional one-off script.

## Size

Small-to-medium project: ~400–600 lines of Python + compose + client wiring +
instruction blocks + self-check script. One to two work sessions.
