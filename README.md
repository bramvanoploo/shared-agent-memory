# shared-agent-memory

One shared memory for all your AI agents. OpenCode, pi, Antigravity, or anything
that speaks MCP — every agent recalls and records into the same store, so a
decision made in one session is available to the next, on any machine, to any
agent.

- **One brain, many agents.** A single SQLite database serves every agent via
  MCP (streamable HTTP) and a small REST API.
- **Provenance built in.** Every entry records which agent and session wrote
  it, plus optional rationale and tags.
- **Supersession, not deletion-by-overwrite.** When a decision changes, `revise`
  creates a successor entry and flips the old one to `superseded` — history stays
  queryable, nothing is silently lost.
- **Hybrid recall.** Vector search (local embeddings) fused with FTS5 keyword
  search via RRF, so both semantic and exact-match queries work.
- **Dedup on write.** Identical claims (normalized hash) from different agents
  collapse to one entry instead of drifting into contradictions.
- **Self-hosted, LAN-first.** No cloud, no telemetry. Embeddings are computed by
  your own embedder. Optional API-key auth for when you expose it beyond a
  trusted LAN — otherwise keep it on a LAN or behind WireGuard/Tailscale.

## Quick start

You need Docker. The bundled embedder wants an NVIDIA GPU — see
[Embedder](#embedder) below if you have none, or want to pin a specific one.

```bash
git clone https://github.com/bramvanoploo/shared-agent-memory
cd shared-agent-memory

# 1. One-time: download the embedding model (~639 MB) into ./models
bash scripts/download-model.sh ./models

# 2. (Optional) uncomment MEMORY_ALLOWED_HOSTS in compose.yaml and set it to
#    your server's address — the default allowlist is loopback only

# 3. Start the service + embedder
docker compose up -d --build
```

The service listens on `http://localhost:8787` (MCP at `/mcp`, REST at `/api/*`,
health at `/health`).

### The compose file

This is the repo's `compose.yaml`, verbatim — already in your clone if you
followed the steps above. Copy it if you want to review or adapt it; the
`build:` context expects the rest of the repo (Dockerfile, `pyproject.toml`)
to be present, and for a no-build setup see the pull-only example below.

<!-- keep in sync with compose.yaml -->
```yaml
# Shared agent memory service + optional bundled embedder.
#
# The values below are placeholders — replace them with your own (host
# allowlist, GPU device id). See the README for every setting.
#
# IMPORTANT: memory-embed must stay on the CUDA 12 image (tag `server-cuda`).
# The `cuda13` tags drop Pascal (sm_61) — such GPUs fail to init CUDA.
#
# Deploy (from a clone of this repo on the deploy host):
#   bash scripts/download-model.sh ./models   # one-time
#   docker compose up -d --build
services:
  memory-embed:
    image: ghcr.io/ggml-org/llama.cpp:server-cuda
    container_name: memory-embed
    restart: unless-stopped
    # Optional GPU pinning. Left out by default: the container then gets no
    # GPU access (unless your Docker daemon uses the nvidia runtime by default,
    # in which case it sees *all* GPUs). Find your GPU's device id with
    # `nvidia-smi -L` — a GPU-... UUID (an index like "0" works too) — then
    # uncomment and edit. Details: README → Embedder → Pinning a GPU.
    # deploy:
    #   resources:
    #     reservations:
    #       devices:
    #         - driver: nvidia
    #           device_ids: ["GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"]
    #           capabilities: [gpu]
    volumes:
      - ./models:/models:ro
    # Host port intentionally not published: the service reaches the
    # embedder over the compose network (http://memory-embed:8080), so
    # exposing 8921 would only offer an unauthenticated GPU endpoint.
    # ports:
    #   - "8921:8080"
    # Image entrypoint is already /app/llama-server — no binary name here.
    command:
      - --embedding
      - -m
      - /models/Qwen3-Embedding-0.6B-Q8_0.gguf
      - --host
      - "0.0.0.0"
      - --port
      - "8080"
      - -ngl
      - "99"
      - -c
      - "2048"
      - --parallel
      - "1"
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 30s
      timeout: 5s
      retries: 10
      start_period: 30s

  shared-agent-memory:
    # Built from source on purpose: `git pull && docker compose up -d --build`
    # on the deploy host picks up changes directly. The GHCR image (published
    # on v* tags) is for people who want to run without a build step.
    build:
      context: .
      dockerfile: deploy/Dockerfile
    container_name: shared-agent-memory
    restart: unless-stopped
    ports:
      - "8787:8787"
    volumes:
      # Database + any state: survives on the mounted volume.
      - ./data:/data
    environment:
      # Host allowlist (DNS-rebinding protection): set the address your clients
      # use, bare + host:* form. Loopback is always allowed (healthcheck +
      # local CLI), so no configuration is needed for local use. For a LAN
      # deployment, uncomment and set your server's address:
      # MEMORY_ALLOWED_HOSTS: 192.168.1.50,192.168.1.50:*
      EMBED_URL: http://memory-embed:8080
      EMBED_MODEL: qwen3-embedding-0.6b
      # Optional: require `Authorization: Bearer <key>` on every request
      # except /health. Generate one with: openssl rand -hex 32
      # MEMORY_API_KEY: change-me
    depends_on:
      memory-embed:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8787/health', timeout=5)"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 15s
```

### Pull-only deployment (no build)

A ready-to-run example for the published image lives in
[docker-compose.example.yml](docker-compose.example.yml) — it runs the GHCR
image plus the bundled embedder:

```bash
bash scripts/download-model.sh ./models                        # one-time, ~639 MB
docker compose -f docker-compose.example.yml up -d
```

Set `MEMORY_ALLOWED_HOSTS` in it to the address your clients use (the built-in
allowlist is loopback only), or point `EMBED_URL` at an embeddings server you
already run and drop the bundled one.

The image is published to GHCR on version tags:

```bash
docker pull ghcr.io/bramvanoploo/shared-agent-memory:latest
```

## Configuration

Settings resolve as: **environment variable → config file (optional) → built-in
default.** Environment variables are the normal way to configure — set them in
`compose.yaml` or `docker run -e`. Everything has a sane default except the host
allowlist (see below).

Optionally, a TOML config file can be mounted and pointed at with `MEMORY_CONFIG`
(see [config.example.toml](config.example.toml) for the keys); env vars still win
over it.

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

Setting `MEMORY_MIRROR_DIR` keeps SQLite as the source of truth and additionally
mirrors every entry to `memory-md/<kind>/<slug>.md` and/or
`memory-json/<kind>/<slug>.json` (chosen by `MEMORY_MIRROR_FORMAT`:
`md`, `json`, or `both`) in that directory, regenerated after every write and
once at startup, so switching modes catches up. Entries sharing a slug merge
into one file (md: `---`-separated blocks; json: an array); the entry id lives
in each block/element. The mirror is one-way: edits to the mirror files are
not imported back.

**Host allowlist (important):** the service rejects requests whose `Host`/`Origin`
headers don't match an allowlisted host — DNS-rebinding protection. The default
is loopback-only, which is right for local use. For a LAN deployment, **add** the
address clients actually use, in **both** bare and `host:*` form (MCP clients
send `Host` with and without the port):

```toml
allowed_hosts = ["192.168.1.50", "192.168.1.50:*"]
```

Configured hosts are added on top of loopback, which is always allowed (the
container healthcheck, `bin/mem` and `scripts/selfcheck.py` call it). That
doesn't weaken the protection: a browser can never forge a loopback `Host`
against a remote address.

### API key (optional)

By default the service is open — fine on a trusted LAN or behind
WireGuard/Tailscale. To require a bearer token, set `MEMORY_API_KEY` in the
compose environment (or `docker run -e`). Generate a key with:

```bash
openssl rand -hex 32
```

With a key set, every request except `/health` must carry
`Authorization: Bearer <key>`:

```bash
curl -H "Authorization: Bearer $MEMORY_API_KEY" http://YOUR_SERVER:8787/api/export
MEMORY_API_KEY=<key> bin/mem recall "anything"
```

MCP clients send the same header — in OpenCode (`opencode.json`):

```json
"memory": {
  "type": "remote",
  "url": "http://YOUR_SERVER:8787/mcp",
  "headers": { "Authorization": "Bearer {env:MEMORY_API_KEY}" }
}
```

The key is env-var only — it never goes in the TOML config file.

The service probes the embedder's real vector dimension once at startup and
refuses to start on a mismatch, so a wrong `embed_dim` fails loudly, not subtly.

## Volumes

| Container path | Host path (compose default) | Purpose                 |
|----------------|-----------------------------|-------------------------|
| `/data`        | `./data`                    | SQLite database + state |

On a NAS, point this at your appdata directory (e.g. edit the `volumes:` line
in `compose.yaml`, or symlink `./data` to it).

## Wiring up an agent (MCP)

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

## REST API

```
POST /api/remember   {claim, kind?, rationale?, source_agent?, source_session?, supersedes_id?, tags?}
POST /api/recall     {query, limit?, include_superseded?, ...}
POST /api/revise     {id, claim?, rationale?, tags?, status?}
POST /api/forget     {id}
GET  /api/export     → Markdown dump of all entries
GET  /health
```

A stdlib-only CLI wraps these: `MEMORY_URL=http://YOUR_SERVER:8787 bin/mem --help`.

## Embedder

The service needs an OpenAI-compatible embeddings endpoint. The bundled compose
runs [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server
--embedding` with **Qwen3-Embedding-0.6B** (multilingual, 1024-dim).
`EMBED_URL` can point at any compatible server instead (e.g. an existing
llama-swap or Ollama instance), in which case drop the `memory-embed` service
from the compose file.

### GPU vendors

The bundled embedder image is vendor-specific: llama.cpp publishes one image per
GPU stack, and the base `server` image is CPU-only. Pick the variant that matches
your hardware, then expose the hardware to the container:

| Hardware | Image tag | Expose to the container |
|----------|-----------|-------------------------|
| NVIDIA, modern (Turing/sm_75+) | `server-cuda13` | `deploy:` block, `driver: nvidia`, `device_ids` (see below) |
| NVIDIA, older (Pascal sm_61 / Volta sm_70) | `server-cuda` (CUDA 12) | same — the cuda13 tags drop these cards |
| AMD | `server-rocm` | `devices: ["/dev/kfd", "/dev/dri"]` |
| Intel | `server-intel` | `devices: ["/dev/dri"]` |
| Any vendor (fallback) | `server-vulkan` | `devices: ["/dev/dri"]` |
| No GPU | `server` (CPU) | nothing |

GPU variants also need `-ngl 99` back in the command (offload layers to the
GPU); the base image runs without it. The service itself is backend-agnostic:
`EMBED_URL` is plain HTTP, and vectors from the same GGUF model stay valid across
backends — no re-embed when you switch. llama.cpp does not CI-test its GPU
images beyond building them.

### Pinning a GPU (optional)

The compose file requests no GPU by default, so the embedder container gets no
GPU access — unless your Docker daemon uses the nvidia runtime by default, in
which case it sees *every* GPU, which is rarely what you want when other
workloads share them. To give the embedder one specific GPU, find its device
id:

```console
$ nvidia-smi -L
GPU 0: NVIDIA Quadro P2200 (UUID: GPU-1a2b3c4d-1234-...)
```

(`nvidia-smi --query-gpu=index,name,uuid --format=csv` works too.) Then
uncomment the `deploy:` block under `memory-embed` in `compose.yaml` and put
the UUID in `device_ids` — an index like `"0"` works there as well. List
several ids to spread layers across multiple GPUs. No GPU to give? Run the
embedder elsewhere and set `EMBED_URL` to it.

## Development

```bash
uv sync
uv run pytest        # 84 tests
```

## License

GPL-2.0 — see [LICENSE](LICENSE).
