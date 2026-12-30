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

The four tools are `remember`, `recall`, `revise`, and `forget`. Agents should
pass their name as `source_agent` and record *why* something changed, not just
what.

## REST

```
POST /api/remember   {claim, kind?, rationale?, source_agent?, source_session?, supersedes_id?, tags?}
POST /api/recall     {query, limit?, include_superseded?, ...}
POST /api/revise     {id, claim?, rationale?, tags?, status?}
POST /api/forget     {id}
GET  /api/export     → Markdown dump of all entries
GET  /health
```

## CLI

A stdlib-only CLI wraps these: `MEMORY_URL=http://YOUR_SERVER:8787 bin/mem --help`.
