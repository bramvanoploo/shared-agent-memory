# API

## MCP

Point any MCP client at the streamable-HTTP endpoint. Example for OpenCode
(`~/.config/opencode/opencode.json`):

```json
{
  "mcp": {
    "shared-agent-memory": {
      "type": "remote",
      "url": "http://YOUR_SERVER:8787/mcp"
    }
  }
}
```

The six MCP tools are `remember`, `recall`, `revise`, `forget`, `get`, and
`list`:

- **`remember`** — store a decision/conclusion/fact (`claim`, optional
  `rationale`, `kind`, `tags`, `supersedes_id`, `source_agent`,
  `source_session`). Identical normalized claims are deduplicated; close
  semantic matches (cosine distance `< 0.12`) are returned under `similar` as
  non-blocking hints.
- **`recall`** — hybrid search over `claim` and `rationale` (vector search
  fused with weighted FTS5: `claim` 2×, `rationale` 1×). Filters (`tags`,
  `since`, `include_superseded`) apply before ranking.
- **`revise`** — edit an entry. Changing `claim` or `rationale` creates a
  successor (old entry becomes `superseded`); `status`/`tags`-only edits update
  in place.
- **`forget`** — permanently delete an entry by `id`.
- **`get`** — fetch a single entry by `id` without calling the embedder; pass
  `include_chain=true` to include the full supersession history chain.
- **`list`** — browse entries newest-first without calling the embedder; filter
  by `kind`, `tags`, `since`, `source_agent`, or `status` (`active`,
  `superseded`, `rejected`, or `all`), with `limit` and `offset`.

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
- Always pass `rationale` (why), `source_agent="<your-harness-name>"`, `source_session` if known, and concise tags (use `project:<name>` for repo-scoped entries).
- When a decision changes, or if `remember` returns `similar` hints for the same topic, use `revise` so history chains via supersession instead of drifting into duplicates.
- Never store secrets, tokens, or credentials. Use `forget` to remove anything that should not be remembered.
<!-- /shared-agent-memory -->

4. After editing, tell me the exact file path you updated and show the diff.
```

> Want to scope memory to a single repo instead? Change **user-level global**
> in step 1 to **this repository's**.

## REST

```
POST /api/remember         {claim, kind?, rationale?, source_agent?, source_session?, supersedes_id?, tags?}
                           → {id, status, deduplicated, similar?}
POST /api/recall           {query, limit?, tags?, since?, include_superseded?}
POST /api/revise           {id, claim?, rationale?, tags?, status?}
POST /api/forget           {id}
GET  /api/entry/{id}       (?chain=1 to include supersession chain)
POST /api/list             {limit?, offset?, kind?, tags?, since?, source_agent?, status?}
GET  /api/stats            → {total, by_status, by_kind, by_agent, top_tags}
GET  /api/export           → Markdown dump of all entries
GET  /api/backup           → Consistent SQLite snapshot (application/vnd.sqlite3)
GET  /health
```

## CLI

A stdlib-only CLI wraps these: `MEMORY_URL=http://YOUR_SERVER:8787 bin/mem --help`.

```bash
bin/mem remember --claim "..." --rationale "..." --kind decision --tags a,b --agent opencode
bin/mem recall "query" [--limit 8] [--tags a,b] [--since 2026-01-01] [--all]
bin/mem show <id> [--chain]
bin/mem list [--limit 20] [--offset 0] [--kind K] [--tags a,b] [--since ISO] [--agent A] [--status active]
bin/mem revise <id> [--claim "..."] [--rationale "..."] [--status rejected] [--tags a,b]
bin/mem forget <id>
bin/mem stats
bin/mem export memory.md
bin/mem backup memory-backup.db
```
