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

- **Provenance built in.** Every entry records which agent, session, host, and
  OS wrote it, plus optional rationale and tags.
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

Under the hood: writes are deduped (with non-blocking near-duplicate hints)
and embedded (1024-dim vectors via Qwen3-Embedding-0.6B), stored in SQLite;
recall fuses vector search (sqlite-vec) with weighted FTS5 keyword search over
both `claim` and `rationale`. The same data is exposed through a built-in web
interface, MCP tools (`remember`/`recall`/`revise`/`forget`/`get`/`list`), a
REST API (including stats and online SQLite backup), and a CLI.

## Web interface

Open `http://localhost:8787/` to browse, search, filter, sort, inspect revision
chains, and create, edit, reject, or delete memories with automatic dark/light
mode and optional `MEMORY_API_KEY` login gating.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="documentation/assets/web-ui-dark.png">
  <img alt="shared-agent-memory web interface showing search, filter dropdowns, memory list, provenance details, and revision chain" src="documentation/assets/web-ui-light.png">
</picture>

- **Zero runtime overhead:** compiled Svelte 5 static assets served directly
  from the existing server (no Node.js at runtime).
- **Hybrid + keyword search:** hybrid semantic search runs only on explicit
  submit; browsing, filtering, and keyword-only search stay on SQLite and
  never wake `memory-embed`. Changing filters while a hybrid query is
  active falls back to keyword mode until you submit again; changing the
  sort while hybrid results are displayed just re-sorts the cached results.
- **Safe editing & optional auth:** client-side Zod validation mirrors backend
  limits, live banners warn when edits create a new revision, and sign-in /
  sign-out controls appear only when `MEMORY_API_KEY` is configured.

See [documentation/web-ui.md](documentation/web-ui.md) for the full guide.

## Quick start

You need Docker and (for GPU embedding) a supported GPU — CPU works too, see
[Hardware](#hardware).

```bash
# 1. Copy the example compose file (pulls the published image — no build step;
#    also available on Docker Hub as bramvanoploo/shared-agent-memory)
curl -O https://raw.githubusercontent.com/bramvanoploo/shared-agent-memory/main/docker-compose.example.yml
mv docker-compose.example.yml docker-compose.yml

# 2. One-time: download the embedding model (~639 MB) into ./models
curl -O https://raw.githubusercontent.com/bramvanoploo/shared-agent-memory/main/scripts/download-model.sh
bash download-model.sh ./models

# 3. (Optional) uncomment MEMORY_ALLOWED_HOSTS in docker-compose.yml and set it
#    to your server's address — the default allowlist is loopback only

# 4. Start the service + embedder
docker compose up -d
```

The service listens on `http://localhost:8787` (web UI at `/`, MCP at
`/mcp`, REST at `/api/*`, health at `/health`).

Want to build from source instead? Clone the repo and run
`docker compose up -d --build` — the repo's [compose.yaml](compose.yaml) builds
the service image locally from `deploy/Dockerfile`.

## Tell your agents to use it (important)

Pointing an agent at `/mcp` is not enough on its own — many harnesses ignore or
bury MCP `instructions`, and lazy-loaded tools hide their descriptions until
inspected. Once the MCP server is connected (see
[documentation/api.md](documentation/api.md#mcp)), paste this prompt into each
agent so it adds the rule to its own always-loaded global instructions:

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

## The compose file

This is [docker-compose.example.yml](docker-compose.example.yml), verbatim —
save it as `docker-compose.yml` and adjust the commented options for your setup.
The default embedder image is the base CPU variant; for GPU hardware see
[Hardware](#hardware) below.

<!-- keep in sync with docker-compose.example.yml -->
```yaml
# Example: run the published image — no build step needed.
#
#   docker compose -f docker-compose.example.yml up -d
#
# The bundled memory-embed service runs CPU-only on the base image. For a GPU,
# pick the vendor variant, expose the hardware, and add `-ngl 99` to command
# per README → Hardware (table: documentation/embedder.md).
# Want to use an external embedder instead? Point EMBED_URL at any
# OpenAI-compatible embeddings endpoint you already run (llama-swap,
# Ollama, ...) and delete the memory-embed service below.
# One-time model download for the bundled embedder (~639 MB):
#   bash scripts/download-model.sh ./models

services:
  memory-embed:
    image: ghcr.io/ggml-org/llama.cpp:server
    container_name: memory-embed
    restart: unless-stopped
    # Uncomment if you have an NVIDIA GPU (device IDs: `nvidia-smi -L`):
    # deploy:
    #   resources:
    #     reservations:
    #       devices:
    #         - driver: nvidia
    #           device_ids: ["0"]
    #           capabilities: [gpu]
    volumes:
      - ./models:/models:ro
    # Host port intentionally not published: the service reaches the
    # embedder over the compose network (http://memory-embed:8080), so
    # exposing 8921 would only offer an unauthenticated GPU endpoint.
    # Uncomment only if you need direct host access to the embedder:
    # ports:
    #   - "8921:8080"
    environment:
      # Auto-unload the model from RAM/VRAM when idle ("true" | "false").
      EMBED_AUTO_OFFLOAD: ${EMBED_AUTO_OFFLOAD:-true}
      # Seconds of inactivity before unloading (when EMBED_AUTO_OFFLOAD=true).
      EMBED_SLEEP_IDLE_SECONDS: ${EMBED_SLEEP_IDLE_SECONDS:-300}
    # Forwards `command:` args to /app/llama-server and appends
    # --sleep-idle-seconds only when EMBED_AUTO_OFFLOAD is enabled.
    entrypoint:
      - /bin/sh
      - -c
      - |
        case "$${EMBED_AUTO_OFFLOAD:-true}" in
          1|[Tt][Rr][Uu][Ee]|[Yy][Ee][Ss]|[Oo][Nn])
            exec /app/llama-server "$$@" --sleep-idle-seconds "$${EMBED_SLEEP_IDLE_SECONDS:-300}" ;;
          0|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]|[Oo][Ff][Ff])
            exec /app/llama-server "$$@" ;;
          *)
            echo "invalid EMBED_AUTO_OFFLOAD: $$EMBED_AUTO_OFFLOAD (expected true or false)" >&2; exit 1 ;;
        esac
      - _
    command:
      - --embedding
      - -m
      - /models/Qwen3-Embedding-0.6B-Q8_0.gguf
      - --host
      - "0.0.0.0"
      - --port
      - "8080"
      - -c
      - "2048"
      - --parallel
      - "1"
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 60s
      timeout: 5s
      retries: 10
      start_period: 30s

  shared-agent-memory:
    image: ghcr.io/bramvanoploo/shared-agent-memory:latest
    container_name: shared-agent-memory
    restart: unless-stopped
    ports:
      - "8787:8787"
    volumes:
      - ./data:/data
    environment:
      # Host allowlist: loopback is always allowed (healthcheck + local CLI).
      # Add the address your clients use, bare + host:* form:
      # MEMORY_ALLOWED_HOSTS: 192.168.1.50,192.168.1.50:*
      EMBED_URL: http://memory-embed:8080
      EMBED_MODEL: qwen3-embedding-0.6b
      # Optional: require `Authorization: Bearer <key>` on every request
      # except /health. Generate one with: openssl rand -hex 32
      # MEMORY_API_KEY: change-me
      # Optional: mirror entries to markdown and/or JSON files on every write
      # (md | json | both). One-way export; SQLite stays the source of truth.
      # MEMORY_MIRROR_DIR: /data/memory
      # MEMORY_MIRROR_FORMAT: both
    depends_on:
      memory-embed:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import http.client, sys; c = http.client.HTTPConnection('127.0.0.1', 8787, timeout=5); c.request('GET', '/health'); sys.exit(0 if c.getresponse().status == 200 else 1)"]
      interval: 60s
      timeout: 10s
      retries: 3
      start_period: 15s
```

## Hardware

The embedder runs on your hardware — pick the llama.cpp image variant that
matches your GPU (or keep the default CPU image). For a GPU, change three
things under `memory-embed` in the compose file: the `image:` line, how the
hardware is exposed, and add `-ngl 99` to `command:` (to offload layers to the
GPU). See [documentation/embedder.md](documentation/embedder.md#gpu-vendors)
for the full vendor table (`server-cuda13`, `server-cuda`, `server-rocm`,
`server-intel`, `server-vulkan`, `server`) and caveats.

NVIDIA example — change the image tag, uncomment/edit `deploy:`, and add
`-ngl 99` to `command:`:

```yaml
image: ghcr.io/ggml-org/llama.cpp:server-cuda13
deploy:
  resources:
    reservations:
      devices:
        - driver: nvidia
          device_ids: ["0"]        # or the GPU-... UUID from `nvidia-smi -L`
          capabilities: [gpu]
command:
  - -ngl
  - "99"
  # ...keep the existing --embedding, -m, --host, --port, -c, --parallel flags
```

AMD/Intel/Vulkan example — drop the `deploy:` block, expose the devices, and
add `-ngl 99` to `command:`:

```yaml
image: ghcr.io/ggml-org/llama.cpp:server-rocm   # or server-intel / server-vulkan
devices:
  - "/dev/kfd"    # AMD only
  - "/dev/dri"
command:
  - -ngl
  - "99"
  # ...keep the existing --embedding, -m, --host, --port, -c, --parallel flags
```

You can also run the embedder elsewhere entirely (llama-swap, Ollama, …) and
set `EMBED_URL` to it, dropping the `memory-embed` service — see
[documentation/embedder.md](documentation/embedder.md).

## Documentation

- [documentation/web-ui.md](documentation/web-ui.md) — built-in web interface,
  search modes, entry management, theme, and dev build
- [documentation/configuration.md](documentation/configuration.md) — every
  setting, host allowlist, API key, markdown/JSON mirror, volumes, online backups
- [documentation/embedder.md](documentation/embedder.md) — model pinning, GPU
  pinning, external embedders, backend compatibility, re-embedding
- [documentation/api.md](documentation/api.md) — MCP wiring, REST API, CLI
- [documentation/dependencies.md](documentation/dependencies.md) — credits

## Development

```bash
uv sync
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
pnpm --dir web test      # 27 unit tests
pnpm --dir web test:e2e  # 8 Playwright E2E tests (Chromium; CI runs them too)
uv run pytest            # 171 tests
```

## License

GPL-2.0 — see [LICENSE](LICENSE).
