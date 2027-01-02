# API

## MCP

Point any MCP client at the streamable-HTTP endpoint. Example for OpenCode
(`~/.config/opencode/opencode.json`):

```json
{
  "mcp": {
    "shared-agent-memory": {
      "type": "remote",
      "url": "http://YOUR_SERVER:8787/mcp",
      "headers": {
        "X-Memory-Agent": "opencode",
        "X-Memory-Host": "brams-mbp",
        "X-Memory-OS": "macos",
        "X-Memory-OS-Version": "macOS 15.3"
      }
    }
  }
}
```

The `headers` block is optional — any `X-Memory-Agent`, `X-Memory-Host`,
`X-Memory-OS`, or `X-Memory-OS-Version` header acts as a fallback whenever a
`remember` or `revise` call omits the corresponding argument (explicit tool
arguments always win). `X-Memory-Project` applies to `remember` only —
omitting `project` on `revise` always inherits the existing entry's project.
Setting them once per machine avoids relying on the model to pass machine
metadata on every write.

The six MCP tools are `remember`, `recall`, `revise`, `forget`, `get`, and
`list`:

- **`remember`** — store a decision/conclusion/fact (`claim`, optional
  `rationale`, `kind`, `project`, `tags`, `supersedes_id`, `source_agent`,
  `source_session`, `source_host`, `source_os`, `source_os_version`). If
  `project` is omitted, it falls back to `X-Memory-Project` or the first
  `project:<name>` tag. Identical normalized claims are deduplicated; close
  semantic matches (cosine distance `< 0.12`) are returned under `similar` as
  non-blocking hints.
- **`recall`** — hybrid search over `claim` and `rationale` (vector search
  fused with weighted FTS5: `claim` 2×, `rationale` 1×). Filters (`project`,
  `tags`, `since`, `include_superseded`) apply before ranking.
- **`revise`** — edit an entry. Changing `claim` or `rationale` creates a
  successor (old entry becomes `superseded`); `status`/`tags`/`project`-only
  edits update in place. Accepts `project`, `source_agent`, `source_session`,
  `source_host`, `source_os`, and `source_os_version` (omitted or `null`
  `project` inherits the existing entry's project; omitted or `null` fields
  are unchanged).
- **`forget`** — permanently delete an entry by `id`.
- **`get`** — fetch a single entry by `id` without calling the embedder; pass
  `include_chain=true` to include the full supersession history chain.
- **`list`** — browse entries newest-first without calling the embedder; filter
  by `kind`, `project`, `tags`, `since`, `source_agent`, `source_host`,
  `source_os`, or `status` (`active`, `superseded`, `rejected`, or `all`), with
  `limit` and keyset pagination via `cursor`.

Agents should pass their name as `source_agent` and record *why* something
changed, not just what.

### Agent setup prompt

Connecting the MCP server alone is not enough for consistent, automatic use:
many harnesses ignore or bury MCP `instructions`, and lazy-loaded tools hide
their descriptions until the agent decides to inspect them. An always-on global
rule fixes both frequency and write quality (whereas an on-demand skill only
fires when the agent thinks to load it).

Paste this prompt once into each agent so it updates its own instructions:

```text
Configure yourself to use the `shared-agent-memory` MCP server automatically in future sessions.

1. Locate your own **user-level global** instructions file that is always loaded across all projects (not a repo-local file, unless you genuinely have no global instructions file). Check your existing config/docs if needed. If you cannot verify which file is always loaded, or if you would need to create a new file, ask me to confirm the exact path before writing.
2. Check whether that file already contains a `<!-- shared-agent-memory -->` block or an older shared-memory rule. If it does, update it in place; otherwise append it. Do not modify or remove any other instructions.
3. Replace `<your-harness-name>` below with your actual harness name (for example `opencode`, `pi`, `claude-code`, or `antigravity`).

<!-- shared-agent-memory -->
## Shared memory (MCP server `shared-agent-memory`)
Tools: `remember`, `recall`, `revise`, `forget`, `get`, `list`.
- Before significant work or non-trivial choices: `recall` relevant context.
- Record durable decisions, preferences, root causes, environment quirks, and corrections with `remember` — skip session logs, transient debug steps, or facts already obvious in code or git history.
- Always pass `rationale` (why), `source_agent="<your-harness-name>"`, `source_session` if known, `project="<repo-name>"` for repo-scoped entries, and concise tags (also keep `project:<name>` if you want tag filtering). Pass `source_host`, `source_os`, and `source_os_version` when not already set via `X-Memory-*` MCP headers.
- When a decision changes, or if `remember` returns `similar` hints for the same topic, use `revise` so history chains via supersession instead of drifting into duplicates.
- Never store secrets, tokens, or credentials. Use `forget` to remove anything that should not be remembered.
<!-- /shared-agent-memory -->

4. After editing, tell me the exact file path you updated and show the diff.
```

> Want to scope memory to a single repo instead? Change **user-level global**
> in step 1 to **this repository's**.

## REST

```
GET  /                     → Web UI (Svelte 5 bundle; prompts for MEMORY_API_KEY only when set)
GET  /theme-bootstrap.js   → Pre-paint theme bootstrap script
GET  /splash-wave-grid.js  → Interactive WaveGrid background renderer / Web Worker
GET  /favicon.svg          → Web UI icon
GET  /assets/{path}        → Immutable hashed Vite UI assets (.js, .css, .svg, .ico, .png, .webp, .woff2)
POST /api/remember         {claim, kind?, rationale?, project?, source_agent?, source_session?,
                            source_host?, source_os?, source_os_version?,
                            supersedes_id?, tags?}
                           → {id, status, deduplicated, similar?}
POST /api/recall           {query, limit?, offset?, project?, kind?, tags?, since?,
                            source_agent?, source_host?, source_os?, status?,
                            include_superseded?} → {results}
POST /api/revise           {id, claim?, rationale?, project?, tags?, status?, source_agent?,
                            source_session?, source_host?, source_os?, source_os_version?}
POST /api/forget           {id}
GET  /api/entry/{id}       (?chain=1 to include supersession chain)
POST /api/list             {limit?, cursor? {created_at, id}, offset?, sort?, q?, kind?, project?,
                            tags?, since?, source_agent?, source_host?, source_os?, status?}
                           → {results, next_cursor?, total}
GET  /api/facets           → {total, by_status, kinds, projects, agents, hosts, os, tags}
GET  /api/stats            → {total, by_status, by_kind, by_agent, by_host, by_os, by_project, top_tags}
GET  /api/export           → Markdown dump of all entries
GET  /api/backup           → Consistent SQLite snapshot (application/vnd.sqlite3)
GET  /health               → {ok, entries, auth_required}
```

`POST /api/list` accepts optional `sort` (`created_desc` [default], `created_asc`,
`updated_desc`, `updated_asc`, `id_desc`, `id_asc`, `kind_asc`, `project_asc`, or
`relevance` when `q` is provided), `q` (SQLite FTS5 keyword prefix+AND search —
never calls the embedder), and `offset` (`int >= 0`). `cursor` cannot be combined
with `offset`, a non-default `sort`, or a non-empty `q`.

`POST /api/recall` accepts `offset` (`int >= 0`, default `0`) to page through
hybrid results; an offset beyond the ranked candidate pool returns an empty
`results` list. It returns `{results}` without a `total`, because the candidate
pool is capped and no exact count exists.

`POST /api/revise` distinguishes omitted from explicitly cleared fields on
REST only: omitting `rationale` or `project` inherits the existing value, while
sending `null` (or an empty/whitespace-only string) clears it. `source_agent` is
updated when supplied; omitted or `null` leaves it unchanged. MCP and CLI keep
`None`/omitted meaning inherit/unchanged.

`GET /api/facets` returns exact non-null distinct values with counts for each
filter dimension, including every distinct tag (uncapped), used by the web UI
dropdowns without colliding with `/api/stats`'s display labels.

`POST /api/remember` and `POST /api/revise` also honor `X-Memory-Agent`,
`X-Memory-Host`, `X-Memory-OS`, and `X-Memory-OS-Version` headers as fallbacks
when the corresponding JSON field is omitted. `X-Memory-Project` applies to
`POST /api/remember` only; omitting `project` on `POST /api/revise` always
inherits the existing entry's project.

## CLI

A stdlib-only CLI wraps these. After `pip install memstore`, the `mem` command
is on PATH; from a checkout, `MEMORY_URL=http://YOUR_SERVER:8787 bin/mem
--help` also works. On `remember` and `revise`, auto-detected hostname, OS, and
OS/distro version are sent via `X-Memory-*` headers (override with `--host`,
`--os`, `--os-version`).

```bash
bin/mem remember --claim "..." --rationale "..." --kind decision --project P --tags a,b --agent opencode [--host H] [--os O] [--os-version V]
bin/mem recall "query" [--limit 8] [--project P] [--tags a,b] [--since 2026-01-01] [--all]
bin/mem show <id> [--chain]
bin/mem list [--limit 20] [--cursor created_at|id] [--kind K] [--project P] [--tags a,b] [--since ISO] [--agent A] [--host H] [--os O] [--status active]
bin/mem revise <id> [--claim "..."] [--rationale "..."] [--project P] [--status rejected] [--tags a,b] [--host H] [--os O] [--os-version V]
bin/mem forget <id>
bin/mem stats
bin/mem export memory.md
bin/mem backup memory-backup.db
```
