# Configuration

Settings resolve as: **environment variable → config file (optional) → built-in
default.** Environment variables are the normal way to configure — set them in
`docker-compose.yml` or `docker run -e`. Everything has a sane default except the host
allowlist (see below).

Optionally, a TOML config file can be mounted and pointed at with `MEMORY_CONFIG`
(see [config.example.toml](../config.example.toml) for the keys); env vars still
win over it.

| Setting        | Config key      | Env var               | Default                  |
|----------------|-----------------|-----------------------|--------------------------|
| Database path  | `db_path`       | `MEMORY_DB`           | `/data/memory.db`        |
| Embedder URL   | `embed_url`     | `EMBED_URL`           | `http://127.0.0.1:8921`  |
| Embedder model | `embed_model`   | `EMBED_MODEL`         | `qwen3-embedding-0.6b`   |
| Embed dim      | `embed_dim`     | `EMBED_DIM`           | `1024`                   |
| Listen port    | `port`          | `MEMORY_PORT`         | `8787`                   |
| Host allowlist | `allowed_hosts` | `MEMORY_ALLOWED_HOSTS`| loopback only            |
| Mirror dir     | `mirror_dir`    | `MEMORY_MIRROR_DIR`   | none — no mirror         |
| Mirror format  | `mirror_format` | `MEMORY_MIRROR_FORMAT`| `md` (or `json`, `both`) |
| API key (optional) | —           | `MEMORY_API_KEY`      | none — service is open   |
| Config path    | —               | `MEMORY_CONFIG`       | `/config/config.toml`    |

The bundled `memory-embed` compose service also accepts two environment
variables (these configure the embedder container, not `shared-agent-memory`
itself):

| Setting | Env var | Default |
|---------|---------|---------|
| Auto-unload idle model | `EMBED_AUTO_OFFLOAD` | `true` |
| Idle unload delay (seconds) | `EMBED_SLEEP_IDLE_SECONDS` | `300` |

## Markdown/JSON mirror

Setting `MEMORY_MIRROR_DIR` keeps SQLite as the source of truth and additionally
mirrors every entry to `memory-md/<kind>/<project>_<slug>.md` and/or
`memory-json/<kind>/<project>_<slug>.json` (or `<slug>.<ext>` when no project is
set; chosen by `MEMORY_MIRROR_FORMAT`: `md`, `json`, or `both`) in that directory,
synced on startup and incrementally on each write. Entries sharing a filename
merge into one file (md: `---`-separated blocks; json: an array); the entry id
lives in each block/element. The mirror is one-way: edits to the mirror files are
not imported back.

## Host allowlist (important)

The service rejects requests whose `Host`/`Origin` headers don't match an
allowlisted host — DNS-rebinding protection. The default is loopback-only,
which is right for local use. For a LAN deployment, **add** the address clients
actually use, in **both** bare and `host:*` form (MCP clients send `Host` with
and without the port):

```toml
allowed_hosts = ["192.168.1.50", "192.168.1.50:*"]
```

Configured hosts are added on top of loopback, which is always allowed (the
container healthcheck, `bin/mem` and `scripts/selfcheck.py` call it). That
doesn't weaken the protection: a browser can never forge a loopback `Host`
against a remote address.

## API key (optional)

By default the service is open — fine on a trusted LAN or behind
WireGuard/Tailscale. To require a bearer token, set `MEMORY_API_KEY` in the
compose environment (or `docker run -e`). Generate a key with:

```bash
openssl rand -hex 32
```

With a key set, every request except `/health` (which includes
`"auth_required": true|false`) and the empty static web UI shell
(`GET`/`HEAD` on `/`, `/theme-bootstrap.js`, `/splash-wave-grid.js`,
`/favicon.svg`, and `/assets/*`, containing no database content) must carry
`Authorization: Bearer <key>`:

```bash
curl -H "Authorization: Bearer $MEMORY_API_KEY" http://YOUR_SERVER:8787/api/export
MEMORY_API_KEY=<key> bin/mem recall "anything"
```

When `MEMORY_API_KEY` is unset, the web UI shows no sign-in or sign-out
controls. When a key is set (or rotated), it prompts for the key before calling
any `/api/*` endpoint, stores the verified key in that browser's `localStorage`,
and shows **Sign out** only while signed in.

MCP clients send the same header — in OpenCode (`opencode.json`):

```json
"shared-agent-memory": {
  "type": "remote",
  "url": "http://YOUR_SERVER:8787/mcp",
  "headers": { "Authorization": "Bearer {env:MEMORY_API_KEY}" }
}
```

The key is env-var only — it never goes in the TOML config file.

## Volumes

| Container path | Host path (compose default) | Purpose                 |
|----------------|-----------------------------|-------------------------|
| `/data`        | `./data`                    | SQLite database + state |

On a NAS, point this at your appdata directory (e.g. edit the `volumes:` line
in `docker-compose.yml`, or symlink `./data` to it).

## Backups

Copying `memory.db` directly while the service runs in WAL mode can capture an
inconsistent file. Use the online backup endpoint instead — it calls Python's
`sqlite3.Connection.backup()` under the store lock for a consistent snapshot
with zero downtime (protected by `MEMORY_API_KEY` and the host allowlist):

```bash
MEMORY_URL=http://YOUR_SERVER:8787 bin/mem backup ./memory-backup.db
# or via curl:
curl -H "Authorization: Bearer $MEMORY_API_KEY" \
  http://YOUR_SERVER:8787/api/backup -o memory-backup.db
```

`bin/mem backup` writes to a temporary file and atomically renames it on
success.
