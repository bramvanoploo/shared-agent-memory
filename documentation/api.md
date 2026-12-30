# API

## MCP

Point any MCP client at the streamable-HTTP endpoint. Example for OpenCode
(`~/.config/opencode/opencode.json`):

```json
{
  "mcp": {
    "memory": {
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
