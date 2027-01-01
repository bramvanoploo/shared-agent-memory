# Embedder

The service needs an OpenAI-compatible embeddings endpoint. The bundled compose
runs [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server
--embedding` with **Qwen3-Embedding-0.6B** (multilingual, 1024-dim).

The model is pinned: `EMBED_MODEL=qwen3-embedding-0.6b`, `EMBED_DIM=1024`, and
the service probes the embedder's real vector dimension once at startup and
refuses to start on a mismatch — a wrong `embed_dim` fails loudly, not subtly.
Switching to a different model changes the vector space and requires a full
re-embed.

## Idle memory offloading & low-RAM options

The bundled compose files enable automatic idle offloading by default using
two environment variables on `memory-embed`:

- `EMBED_AUTO_OFFLOAD` (default `true`) — toggles `--sleep-idle-seconds` on or
  off (`true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off`).
- `EMBED_SLEEP_IDLE_SECONDS` (default `300`) — seconds of inactivity before
  unloading the model (only used when `EMBED_AUTO_OFFLOAD` is enabled).

After 5 minutes with no embedding requests, `llama-server` unloads the model
and its KV cache — dropping idle RAM from ~750–900 MB down to ~20–40 MB (and
freeing VRAM when GPU-offloaded). The next `remember`, `recall`, or `revise`
request automatically wakes and reloads the model (~0.2–0.5s on SSD, longer on
cold spinning HDD), and `EmbedderClient` defaults to a 30s request timeout so
cold wakes succeed without retries. `GET /health` explicitly bypasses sleep, so
container healthchecks do not keep the model resident or reset the idle timer.

To keep the model loaded permanently, set `EMBED_AUTO_OFFLOAD=false` (in your
`.env`, shell, or `memory-embed.environment:`). To adjust the unload delay,
set `EMBED_SLEEP_IDLE_SECONDS` (for example, `60`).

Other ways to reduce embedder memory further:

- **External idle-unloading server:** Point `EMBED_URL` at an existing
  `llama-swap` or Ollama instance that unloads idle models, and remove the
  `memory-embed` service from compose.
- **Smaller embedding model:** Switch to a smaller GGUF model and run
  `python -m memstore.reembed` (below) to rebuild `vec_entries`.

## External embedders

`EMBED_URL` can point at any OpenAI-compatible embeddings server instead (e.g.
an existing llama-swap or Ollama instance), in which case drop the
`memory-embed` service from the compose file. The service itself is
backend-agnostic: `EMBED_URL` is plain HTTP. Vectors from the same GGUF model
stay valid across backends — no re-embed when you switch hardware or images.

## GPU vendors

llama.cpp publishes one image per GPU stack, and the base `server` image is
CPU-only. Pick the variant that matches your hardware (README → Hardware shows
how to apply each in the compose file), then expose the hardware:

| Hardware | Image tag | Expose to the container |
|----------|-----------|-------------------------|
| NVIDIA, modern (Turing/sm_75+) | `server-cuda13` | `deploy:` block, `driver: nvidia`, `device_ids` (see Pinning a GPU) |
| NVIDIA, older (Pascal sm_61 / Volta sm_70) | `server-cuda` (CUDA 12) | same — the cuda13 tags drop these cards |
| AMD | `server-rocm` | `devices: ["/dev/kfd", "/dev/dri"]` |
| Intel | `server-intel` | `devices: ["/dev/dri"]` |
| Any vendor (fallback) | `server-vulkan` | `devices: ["/dev/dri"]` |
| No GPU | `server` (CPU) | nothing |

GPU variants need `-ngl 99` in the command (offload layers to the GPU); the base
image runs without it. llama.cpp does not CI-test its GPU images beyond
building them. The memory service image itself is multi-arch
(`linux/amd64` + `linux/arm64`); on arm64 the bundled embedder runs CPU-only.

## Pinning a GPU (optional)

The compose file requests no GPU by default, so the embedder container gets no
GPU access — unless your Docker daemon uses the nvidia runtime by default, in
which case it sees *every* GPU, which is rarely what you want when other
workloads share them. To give the embedder one specific GPU, find its device id:

```console
$ nvidia-smi -L
GPU 0: NVIDIA Quadro P2200 (UUID: GPU-1a2b3c4d-1234-...)
```

(`nvidia-smi --query-gpu=index,name,uuid --format=csv` works too.) Then
uncomment the `deploy:` block under `memory-embed` in `docker-compose.yml` and put
the UUID in `device_ids` — an index like `"0"` works there as well. List
several ids to spread layers across multiple GPUs. No GPU to give? Run the
embedder elsewhere and set `EMBED_URL` to it.

## Re-embedding (switching models)

Switching to a different embedding model changes the vector space (and often
the dimension). Stop the running `shared-agent-memory` service first, start the
new embedder, and run:

```bash
python -m memstore.reembed \
  --db /data/memory.db \
  --embed-url http://memory-embed:8080 \
  --embed-model new-model-name
```

Defaults for `--db`, `--embed-url`, and `--embed-model` come from the same
`MEMORY_CONFIG` / env vars as the service. The command:

1. Probes the new embedder to detect the output dimension.
2. Takes an automatic SQLite backup (`<db>.bak.<timestamp>`) via
   `sqlite3.backup()` unless `--no-backup` is passed.
3. Re-embeds every entry (including `rationale`) in batches (`--batch-size`,
   default `32`).
4. Replaces `vec_entries` inside a single transaction (rolling back on error),
   ensures `fts_entries` indexes `(claim, rationale)`, and updates the schema
   version.

Use `--dry-run` to probe the new dimension and report how many entries would be
re-embedded without embedding entry texts, taking a backup, or writing to the
database.

After it completes, update `EMBED_MODEL` and `EMBED_DIM` and start the service
again.
