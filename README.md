# shared-agent-memory

One shared memory for all your AI agents. OpenCode, pi, Antigravity, or anything
that speaks MCP — every agent recalls and records into the same store, so a
decision made in one session is available to the next, on any machine, to any
agent.

## What it solves

Agents forget. A decision made in one session is lost in the next, agents
contradict each other, and the same fact gets written five times with drifting
wording. This project gives all your agents **one brain**: a single self-hosted
SQLite store, served over MCP and a small REST API.

- **Provenance built in.** Every entry records which agent and session wrote
  it, plus optional rationale and tags.
- **Supersession, not overwrite.** When a decision changes, `revise` creates a
  successor entry and flips the old one to `superseded` — history stays
  queryable, nothing is silently lost.
- **Hybrid recall.** Vector search (local embeddings) fused with FTS5 keyword
  search via RRF, so both semantic and exact-match queries work.
- **Dedup on write.** Identical claims (normalized hash) collapse to one entry
  instead of drifting into contradictions.
- **Self-hosted, LAN-first.** No cloud, no telemetry. Embeddings are computed
  by your own embedder.
- **No multi-user support.** No accounts, per-user isolation, or per-user
  permissions — one shared store for all your agents, with an optional single
  global API key. Not a service for untrusted users.

## How it works, in one example

1. In session 1, your agent calls `remember`:
   *"the memory service runs on the NAS, deploy with docker compose"* with
   rationale *"NAS is always on, LAN is trusted"*.
2. Next week, in a different agent on a different machine, it calls `recall`
   with *"where does memory run"* — hybrid search returns that entry with its
   rationale and provenance, even though the wording never matches.
3. The NAS changes: the agent calls `revise`. The old entry becomes
   `superseded`, a new entry takes its place — `recall` shows the current
   truth, `include_superseded` shows the history.

Under the hood: writes are deduped and embedded (1024-dim vectors via
Qwen3-Embedding-0.6B), stored in SQLite; recall fuses vector search (sqlite-vec)
with FTS5 keyword search. The same data is exposed as MCP tools
(`remember`/`recall`/`revise`/`forget`) and a REST API.

## Quick start

You need Docker and (for GPU embedding) a supported GPU — CPU works too, see
[Hardware](#hardware).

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

Prefer no build step? A pull-only example lives in
[docker-compose.example.yml](docker-compose.example.yml) — it runs the published
GHCR image (`ghcr.io/bramvanoploo/shared-agent-memory:latest`).

## The compose file

This is the repo's `compose.yaml`, verbatim — already in your clone if you
followed the steps above. The default embedder image is CUDA 12; for other
hardware see [Hardware](#hardware) below.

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
    # uncomment and edit. Details: documentation/embedder.md → Pinning a GPU.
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

## Hardware

The embedder runs on your hardware — pick the llama.cpp image variant that
matches your GPU (or none), and change two things in the compose file: the
`image:` line and how the hardware is exposed. GPU variants also need `-ngl 99`
kept in the command (offload layers); the CPU image runs without it.

| Hardware | Image | Apply in the compose file |
|----------|-------|---------------------------|
| NVIDIA, modern (Turing/sm_75+) | `server-cuda13` | see snippet below |
| NVIDIA, older (Pascal sm_61 / Volta sm_70) | `server-cuda` (CUDA 12, the default) | see snippet below — the cuda13 tags drop these cards |
| AMD | `server-rocm` | `devices: ["/dev/kfd", "/dev/dri"]` (no `deploy:` block) |
| Intel | `server-intel` | `devices: ["/dev/dri"]` (no `deploy:` block) |
| Any vendor (fallback) | `server-vulkan` | `devices: ["/dev/dri"]` (no `deploy:` block) |
| No GPU | `server` (CPU) | nothing — and drop `-ngl` from the command |

NVIDIA example — change the image tag and uncomment/edit the `deploy:` block
under `memory-embed`:

```yaml
image: ghcr.io/ggml-org/llama.cpp:server-cuda13
deploy:
  resources:
    reservations:
      devices:
        - driver: nvidia
          device_ids: ["0"]        # or the GPU-... UUID from `nvidia-smi -L`
          capabilities: [gpu]
```

For AMD/Intel/Vulkan, drop the `deploy:` block and add instead:

```yaml
image: ghcr.io/ggml-org/llama.cpp:server-rocm   # or server-intel / server-vulkan
devices:
  - "/dev/kfd"    # AMD only
  - "/dev/dri"
```

Notes: the service image is published for `linux/amd64` and `linux/arm64`
(the arm64 embedder runs CPU-only — no GPU passthrough on most arm64 setups).
The service is backend-agnostic (`EMBED_URL` is plain HTTP) and vectors
from the same GGUF model stay valid across backends — switching hardware needs
**no re-embed**. llama.cpp does not CI-test its GPU images beyond building
them. You can also run the embedder elsewhere entirely (llama-swap, Ollama, …)
and set `EMBED_URL` to it, dropping the `memory-embed` service — see
[documentation/embedder.md](documentation/embedder.md).

## Documentation

- [documentation/configuration.md](documentation/configuration.md) — every
  setting, host allowlist, API key, markdown/JSON mirror, volumes
- [documentation/embedder.md](documentation/embedder.md) — model pinning, GPU
  pinning, external embedders, backend compatibility
- [documentation/api.md](documentation/api.md) — MCP wiring, REST API, CLI
- [documentation/dependencies.md](documentation/dependencies.md) — credits

## Development

```bash
uv sync
uv run pytest        # 84 tests
```

## License

GPL-2.0 — see [LICENSE](LICENSE).
