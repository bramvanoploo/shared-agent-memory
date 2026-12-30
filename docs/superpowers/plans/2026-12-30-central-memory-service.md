# Central Memory Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One shared, agent-agnostic memory service on 10.0.0.200 (MCP + REST over one SQLite file) so OpenCode, pi, and Antigravity can record and recall decisions across sessions and agents.

**Architecture:** A Python service container serves four MCP tools (`remember`/`recall`/`revise`/`forget`) plus REST `/api/*` and `/health` from one Starlette app, backed by SQLite (WAL) with `sqlite-vec` vector search and FTS5 keyword search fused by RRF. A separate always-on `llama-server --embedding` container serves pinned Qwen3-Embedding-0.6B on the idle P2200 (never behind llama-swap). A thin `mem` CLI wraps REST for terminal use.

**Tech Stack:** Python 3.12 (uv locally, container), `mcp` Python SDK (v2: `mcp.server.MCPServer`, streamable-http), `sqlite-vec`, FTS5 (stdlib sqlite), `uvicorn`, `httpx`/`pytest` (dev), bash CLI with stdlib `urllib`.

**Spec:** `~/memory-service/docs/superpowers/specs/2026-12-30-central-memory-design.md`

## Global Constraints

- Service listens on port **8787** (verified free 2026-12-30); MCP endpoint `http://10.0.0.200:8787/mcp`; REST `/api/remember`, `/api/recall`, `/api/revise`, `/api/forget`; `/health`.
- Embedder: **Qwen3-Embedding-0.6B Q8_0 GGUF**, `llama-server --embedding`, port **8921** (verify free at deploy), model pinned under `/mnt/scratch/ai-models/embeddings/`, GPU = P2200 (V100S UUID is in llama-swap config; P2200 UUID via `nvidia-smi --query-gpu=uuid,name --format=csv`). Embedder is NOT behind llama-swap.
- Storage on NAS: `/mnt/storage1/appdata/memory-service/memory.db` (WAL, `busy_timeout=5000`); code stack dir `/mnt/storage1/docker-stacks/memory-service/`; embedding vectors `float[1024]` (assert actual dim from embedder at startup; Qwen3-Embedding-0.6B default = 1024).
- LAN-only bind `0.0.0.0` on 10.0.0.200, **no auth in v1**, no cloud anywhere.
- Dedup: sha256 of normalized claim (trim, collapse whitespace, casefold); matches `status=active` only; on hit return existing id with `deduplicated=true`, bump `updated_at`, fill `rationale` only if empty, union tags; original `created_at`/source never overwritten.
- `recall` defaults to `status=active` only; `include_superseded=true` adds `superseded` AND `rejected`.
- Revision: content edit (`claim`/`rationale` changed) → NEW entry with `supersedes_id`, inherits `kind` and `tags` (unless `tags` passed), `source_*` = revising caller; old entry flips to `superseded` (same transaction). Status-only edit → in-place update.
- `forget(id)` → hard delete; successors' `supersedes_id` set NULL (`ON DELETE SET NULL`); returns false for unknown id.
- Exactly four MCP tools: `remember`, `recall`, `revise`, `forget`. CLI `mem`: `remember|recall|revise|forget|export` — no import/backfill command.
- Local dev: `uv` with Python 3.12 (`uv python pin 3.12`; system python is 3.14 — container is 3.12-slim regardless). Repo `~/memory-service`, `git init`. Never tag/version-bump/publish.
- Deploy to NAS requires sudo (bram's docker access is root-only; `sudo -n` fails) → user runs the sudo steps; everything verifiable via LAN HTTP is verified by the agent.

## Review Focus

Five failure modes the spec implies but no single tool signature covers; each gets a test in the owning task:

1. `recall` on an empty store or zero hits must return `[]`, not raise (Task 2, test 7).
2. Default `recall` must hide `superseded` AND `rejected`; `include_superseded=true` shows both (Task 2, test 5).
3. `revise` with content change must preserve the old entry as `superseded` and inherit `kind`/`tags`; status-only edit must not duplicate (Task 2, test 4).
4. Embedder down/slow must produce a clean error (503 / tool error), never a hang or traceback leak (Task 3 tests 3–4; Task 4 test 4).
5. Concurrent writers (three agents at once) must not surface `database is locked` (Task 2, test 9).

E2E (real embedder, Dutch + English claims, all three agents) is pinned in Task 9.

## File Structure

```
~/memory-service/
  pyproject.toml                  # uv project: mcp, sqlite-vec, uvicorn; dev: pytest, httpx
  src/memstore/__init__.py
  src/memstore/store.py           # Store: schema, remember/recall/revise/forget/export_markdown
  src/memstore/embed.py           # EmbedderClient + EmbedderError + build_store factory
  src/memstore/service.py         # MCPServer tools + REST/health on one Starlette app + main()
  bin/mem                         # CLI (stdlib only: argparse, urllib, json)
  scripts/selfcheck.py            # E2E against a running service (REST)
  scripts/download-model.sh       # one-off: find + download Qwen3-Embedding-0.6B GGUF Q8_0
  deploy/Dockerfile               # python:3.12-slim image for memory-service
  deploy/compose.yaml             # NAS stack: memory-service + memory-embed
  deploy/.env.example
  tests/conftest.py               # shared fixtures: fake embed, tmp store, test server
  tests/test_store.py
  tests/test_embed.py
  tests/test_service.py
  tests/test_cli.py
  docs/...                        # spec (exists), this plan, opencode-mem prompts export
```

---

### Task 1: Scaffold repo and project

**Files:**
- Create: `pyproject.toml`, `src/memstore/__init__.py`, `tests/test_smoke.py`, `.gitignore`

**Interfaces:**
- Consumes: nothing.
- Produces: `uv run pytest` works; `uv run python -c "import memstore"` works; package skeleton for Tasks 2–5.

- [ ] **Step 1: git init + uv project**

```bash
cd ~/memory-service && git init
uv python pin 3.12
uv init --lib --name memstore --src . 2>/dev/null || true   # manual pyproject if init layout differs
```

Write `pyproject.toml` manually if uv init produces an unexpected layout:

```toml
[project]
name = "memstore"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["mcp>=2", "sqlite-vec", "uvicorn"]

[dependency-groups]
dev = ["pytest", "httpx"]

[tool.pytest.ini_options]
testpaths = ["tests"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/memstore"]
```

`.gitignore`: `.venv/`, `__pycache__/`, `*.db`, `*.db-wal`, `*.db-shm`, `uv.lock` is COMMITTED (reproducible deploys).

- [ ] **Step 2: Install deps**

Run: `cd ~/memory-service && uv sync`
Expected: resolves `mcp`, `sqlite-vec`, `uvicorn` on Python 3.12; `uv run python -c "import sqlite_vec, mcp; print('ok')"` → `ok`.

- [ ] **Step 3: Smoke test**

`tests/test_smoke.py`:

```python
def test_import():
    import memstore
    assert memstore is not None
```

Run: `uv run pytest tests/test_smoke.py -v` → PASS.

- [ ] **Step 4: Commit**

```bash
git add -A && git commit -m "chore: scaffold memstore project (uv, pytest, deps)"
```

---

### Task 2: Store — schema, dedup, supersession, hybrid recall (TDD core)

**Files:**
- Create: `src/memstore/store.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: nothing external. Embedding is injected: `embed: Callable[[str], list[float]]`.
- Produces (Tasks 3–5 depend on these exact names):
  - `class EmbeddingDimensionError(Exception)`
  - `class Store:`
    - `__init__(self, db_path: str | Path, embed: Callable[[str], list[float]], dim: int = 1024)` — creates schema (idempotent), `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, loads sqlite-vec via `import sqlite_vec; sqlite_vec.load(db)`.
    - `remember(self, claim: str, *, rationale: str | None = None, kind: str = "decision", tags: Sequence[str] = (), supersedes_id: int | None = None, source_agent: str | None = None, source_session: str | None = None, source_ref: str | None = None) -> dict` → `{"id": int, "status": str, "deduplicated": bool}`
    - `recall(self, query: str, *, limit: int = 8, tags: Sequence[str] | None = None, include_superseded: bool = False, since: str | None = None) -> list[dict]` — each dict: `id, kind, claim, rationale, status, supersedes_id, tags (list), source_agent, source_session, source_ref, created_at, updated_at, score`
    - `revise(self, entry_id: int, *, claim: str | None = None, rationale: str | None = None, tags: Sequence[str] | None = None, status: str | None = None, source_agent: str | None = None, source_session: str | None = None) -> dict` → same shape as `remember` result plus `"created": bool` (True when a successor entry was created)
    - `forget(self, entry_id: int) -> bool`
    - `export_markdown(self, path: Path) -> int` — human-readable dump of all entries (grouped by kind, status shown, supersession chain as `supersedes #id`), returns entry count
    - `close(self)`

  Schema: `entries` table (id INTEGER PK AUTOINCREMENT, kind TEXT NOT NULL, claim TEXT NOT NULL, rationale TEXT, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','superseded','rejected')), supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL, tags TEXT NOT NULL DEFAULT '[]' (JSON array), source_agent TEXT, source_session TEXT, source_ref TEXT, content_hash TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL — ISO-8601 UTC); index on content_hash; `vec_entries` vec0 virtual table (`entry_id INTEGER PRIMARY KEY, embedding float[<dim>] distance_metric=cosine`); `fts_entries` FTS5 (`claim`, rowid = entry id), kept in sync explicitly in remember/revise/forget (no triggers — explicit is easier to test).

- [ ] **Step 1: Write failing tests for remember + exact-match recall**

`tests/test_store.py` with a `FakeEmbed` fixture in `tests/conftest.py`:

```python
# tests/conftest.py
import hashlib

class FakeEmbed:
    """Deterministic 8-dim: planted strings get orthogonal vectors; others hash-based."""
    PLANTED = {
        "homelab memory": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "kitchen sink": [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    def __call__(self, text: str) -> list[float]:
        if text in self.PLANTED:
            return self.PLANTED[text]
        h = hashlib.sha256(text.encode()).digest()
        return [(b / 255.0) for b in h[:8]]

@pytest.fixture
def store(tmp_path):
    from memstore.store import Store
    s = Store(tmp_path / "test.db", FakeEmbed(), dim=8)
    yield s
    s.close()
```

Tests (write ALL of these first; they fail — `memstore.store` doesn't exist):

```python
def test_remember_returns_active_id(store):
    r = store.remember("We decided to run the memory service on port 8787.", rationale="llama-swap owns 9292", tags=["homelab"])
    assert r["status"] == "active" and isinstance(r["id"], int) and r["deduplicated"] is False

def test_recall_exact_keyword(store):
    store.remember("The embedder model is Qwen3-Embedding-0.6B pinned on the P2200.")
    hits = store.recall("P2200 embedder")
    assert hits and "P2200" in hits[0]["claim"]
```

- [ ] **Step 2: Run tests, verify they fail**

Run: `uv run pytest tests/test_store.py -v` → FAIL (ModuleNotFoundError / ImportError).

- [ ] **Step 3: Implement Store schema + remember + recall (FTS path first)**

`src/memstore/store.py`: DDL above; `remember` computes `content_hash = sha256(normalize(claim))` where `normalize = " ".join(claim.split()).casefold()`; inserts entry + vec row (embed via injected fn; raise `EmbeddingDimensionError` if `len(vec) != dim`) + FTS row; returns dict. `recall`: FTS5 `bm25()` match → join entries; (vector path added in test 3's implementation step); status filter `active` unless `include_superseded`; tags filter (JSON containment: entry tag matches if in requested list); `since` compares `created_at >= since`. Empty result → `[]`. Thread safety: use thread-local `sqlite3` connections (or one connection with `check_same_thread=False` + a `threading.Lock` around writes) so `test_concurrent_writers` passes; WAL + `busy_timeout` covers the multi-process case.

- [ ] **Step 4: Run tests, verify pass**

Run: `uv run pytest tests/test_store.py -v` → PASS (2 tests). Commit: `git add -A && git commit -m "feat(store): schema, remember, keyword recall"`.

- [ ] **Step 5: Add failing tests for vector path, RRF fusion, semantic recall**

```python
def test_recall_semantic_planted(store):
    store.remember("homelab memory", source_ref="planted")   # vec [1,0,...]
    store.remember("kitchen sink", source_ref="planted2")
    hits = store.recall("homelab memory")
    assert hits[0]["source_ref"] == "planted"
```

(Uses the same dim=8 fixture. Fusion test: an entry matching only via FTS and an entry matching only via vector both appear in results; RRF `score` present and decreasing.)

- [ ] **Step 6: Implement vector search + RRF fusion**

`recall` runs both: vec KNN (`SELECT entry_id, distance FROM vec_entries WHERE embedding MATCH ? AND k = 20` with JSON-serialized query vector) and FTS (limit 20), merges with RRF `score = Σ 1/(60 + rank)` per result list, then applies status/tags/since filters and `limit`. Pure-Python merge; no new deps.

- [ ] **Step 7: Run tests → PASS. Commit:** `feat(store): vector search + RRF fusion`.

- [ ] **Step 8: Add failing tests for dedup, supersession, revise, forget**

```python
def test_dedup_same_claim(store):
    a = store.remember("We use SQLite for memory.", rationale="single file", source_agent="opencode")
    b = store.remember("we  use SQLITE for memory.", rationale="simpler ops", source_agent="pi")
    assert b["id"] == a["id"] and b["deduplicated"] is True
    row = store.recall("SQLite")[0]
    assert row["source_agent"] == "opencode"          # first provenance wins
    assert row["rationale"] == "single file"           # existing non-empty rationale kept

def test_dedup_fills_empty_fields(store):
    store.remember("Decision X stands.")
    r = store.remember("decision x stands.", rationale="added later", tags=["a"], source_agent="pi")
    assert r["deduplicated"] is True

def test_supersession_remember(store):
    old = store.remember("We use Qdrant.", kind="decision", tags=["storage"])
    new = store.remember("We use SQLite instead.", supersedes_id=old["id"])
    hits = store.recall("Qdrant")                      # default: active only
    assert all(h["id"] != old["id"] for h in hits)
    all_hits = store.recall("Qdrant", include_superseded=True)
    by_id = {h["id"]: h for h in all_hits}
    assert by_id[old["id"]]["status"] == "superseded"
    assert by_id[new["id"]]["supersedes_id"] == old["id"]

def test_revise_content_creates_successor(store):
    old = store.remember("Original claim.", kind="fact", tags=["t1"], source_agent="opencode")
    r = store.revise(old["id"], claim="Revised claim.", rationale="changed", source_agent="pi")
    assert r["created"] is True and r["id"] != old["id"]
    succ = store.recall("Revised claim")[0]
    assert succ["supersedes_id"] == old["id"] and succ["kind"] == "fact" and succ["tags"] == ["t1"]
    assert succ["source_agent"] == "pi"                # revising caller recorded
    assert store.recall("Original claim", include_superseded=True)[0]["status"] == "superseded"

def test_revise_status_only_in_place(store):
    old = store.remember("Rejected idea.")
    r = store.revise(old["id"], status="rejected")
    assert r["created"] is False and r["id"] == old["id"]
    assert store.recall("Rejected idea") == []
    assert store.recall("Rejected idea", include_superseded=True)[0]["status"] == "rejected"

def test_forget_nulls_successor_pointer(store):
    old = store.remember("Old.")
    new = store.remember("New.", supersedes_id=old["id"])
    assert store.forget(old["id"]) is True
    assert store.forget(old["id"]) is False            # unknown id
    succ = [h for h in store.recall("New.", include_superseded=True) if h["id"] == new["id"]]
    assert succ and succ[0]["supersedes_id"] is None

def test_recall_empty_store(store):
    assert store.recall("anything") == []

def test_tags_filter(store):
    store.remember("tagged thing", tags=["homelab", "ai"])
    assert store.recall("tagged thing", tags=["homelab"])
    assert store.recall("tagged thing", tags=["other"]) == []

def test_concurrent_writers(store):
    import threading
    errs = []
    def w(i):
        try:
            store.remember(f"concurrent claim {i}" * 3)
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=w, args=(i,)) for i in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errs                                   # no "database is locked"
```

Also: `test_export_markdown` (writes file, contains claims + `supersedes #`, returns count).

- [ ] **Step 9: Run → verify the new ones fail, implement dedup/supersession/revise/forget/export**

Revision rule in `revise`: if `claim` or `rationale` differs from stored → call internal `_remember_new` with `supersedes_id=entry_id`, inheriting `kind` and `tags` (unless `tags` arg passed), recording caller as source; flip old to `superseded`; sync vec + FTS of the old entry (vec row: keep — old entry stays queryable only via include_superseded; FTS row: update claim text if edited; old claim text remains in FTS so history searches work). Status-only → UPDATE in place (+ updated_at). All multi-statement operations in one transaction (`with db:`).

- [ ] **Step 10: Run full suite → PASS. Commit:** `feat(store): dedup, supersession, revise, forget, export`.

---

### Task 3: EmbedderClient (HTTP to llama-server)

**Files:**
- Create: `src/memstore/embed.py`, `tests/test_embed.py`

**Interfaces:**
- Consumes: OpenAI-compatible `POST {base_url}/v1/embeddings` with `{"model": <str>, "input": [texts]}` → `{"data": [{"embedding": [...], "index": i}, ...]}`.
- Produces (Task 4 depends):
  - `class EmbedderError(Exception)`
  - `class EmbedderClient:` `__init__(self, base_url: str, model: str = "qwen3-embedding-0.6b", timeout: float = 10.0)`; `embed(self, texts: list[str]) -> list[list[float]]` (sorted by `index`; raises `EmbedderError` on non-200, timeout, connection error, shape mismatch); `embed_one(self, text: str) -> list[float]`
  - `def build_store(self, db_path: str | Path, dim: int = 1024) -> "Store"` — returns `Store(db_path, self.embed_one, dim)`

- [ ] **Step 1: Write failing tests** against a stub `http.server` in a thread (fixture in test file): returns fixed embeddings for a known request; second fixture server returns 500; third never responds (use tiny timeout).

```python
def test_embed_returns_vectors(client):        # stub server → vectors sorted by index
def test_embed_server_error_raises(client500):  # pytest.raises(EmbedderError)
def test_embed_timeout_raises(client_slow):     # pytest.raises(EmbedderError), < timeout+2s
def test_build_store_wires_embedder(tmp_path, client):
    s = build_store(tmp_path / "x.db", dim=2); s.remember("hi"); assert s.recall("hi")
```

- [ ] **Step 2: Run → FAIL (module missing).**
- [ ] **Step 3: Implement `embed.py`** — stdlib `urllib.request` only (no httpx in prod deps); JSON encode/decode; validate `len(data) == len(texts)` and each vector length after Store's dim check.
- [ ] **Step 4: Run → PASS. Commit:** `feat(embed): OpenAI-compatible embedder client`.

---

### Task 4: Service — MCP tools + REST + health on one Starlette app

**Files:**
- Create: `src/memstore/service.py`, `tests/test_service.py`
- Modify: `tests/conftest.py` (add `server_url` fixture: uvicorn in thread on port 0 serving `create_app(store, embedder)` with FakeEmbed + tmp db; yields base URL)

**Interfaces:**
- Consumes: `Store` (Task 2), `EmbedderClient` (Task 3).
- Produces:
  - `def build_mcp(server: MCPServer, store: Store) -> None` — registers the four tools. Tool names exactly `remember`, `recall`, `revise`, `forget`. Each tool's docstring instructs the calling agent (this is what the agent sees): remember → "Record a decision/conclusion… always pass your agent name as source_agent"; recall → "Search memory; returns active entries with provenance; include_superseded for history"; revise/forget → contract as spec'd.
  - `def create_app(store: Store, mcp_server: MCPServer | None = None) -> Starlette` — starts from `mcp_server.streamable_http_app()` (mounts `/mcp`), then adds routes: `POST /api/remember`, `POST /api/recall`, `POST /api/revise`, `POST /api/forget` (JSON body, same field names as tool params; `forget` body `{"id": int}`), `GET /health` → `{"ok": true, "entries": <count>}`. Error contract: bad input → 400 `{"error": "..."}`; embedder failure (`EmbedderError`) → 503 `{"error": "embedder unavailable"}`; unexpected → 500 `{"error": "internal"}` (no traceback in body).
  - `def main() -> None` — env `MEMORY_DB` (default `/mnt/storage1/appdata/memory-service/memory.db`), `EMBED_URL` (default `http://127.0.0.1:8921`), `MEMORY_PORT` (default 8787), `EMBED_MODEL`; builds `EmbedderClient` + `Store` + app; `uvicorn.run(app, host="0.0.0.0", port=...)`. Module runnable via `python -m memstore.service`.

- [ ] **Step 1: Write failing tests** (httpx `TestClient` / async client against `create_app`):

```python
def test_health(app): ...                       # GET /health → 200 {"ok": true}
def test_rest_roundtrip(app): ...               # POST /api/remember → id; POST /api/recall → claim back
def test_rest_validation(app): ...              # /api/remember {} → 400 json error
def test_embedder_down_503(app_broken_embed):    # EmbedderClient pointed at closed port → POST /api/remember → 503, body has "error"
def test_mcp_tools_registered(app): ...          # tool manager lists exactly remember/recall/revise/forget
```

- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement `service.py`.** SDK usage (verified against docs 2026-12-30): `from mcp.server import MCPServer` (v2; fall back to `from mcp.server.fastmcp import FastMCP` if the installed mcp version differs — check `uv run python -c "import mcp; print(mcp.__version__)"` first and use the matching API). Tools are plain Python functions registered with `@server.tool()`; each delegates to `Store` and returns a dict (SDK serializes). REST handlers parse JSON with `starlette` request; map `EmbedderError` → 503. `create_app` uses `mcp_server.streamable_http_app()`; if that method doesn't exist in the installed version, use the documented equivalent and note it in the commit message.
- [ ] **Step 4: Run → PASS. Commit:** `feat(service): MCP tools + REST + health`.
- [ ] **Step 5: Real MCP round-trip test** — in `tests/test_service.py`, start the app with uvicorn in a thread (port 0), connect with the SDK's streamable-http client (`mcp.client.streamable_http` — verify import path against installed SDK), `list_tools()` → 4 names, `call_tool("remember", {...})` then `call_tool("recall", {...})` → entry back. This proves the exact transport pi/OpenCode/Antigravity will use, before any NAS deploy.
- [ ] **Step 6: Run full suite → PASS. Commit:** `test(service): real MCP streamable-http round-trip`.

---

### Task 5: `mem` CLI

**Files:**
- Create: `bin/mem` (shebang `#!/usr/bin/env python3`, stdlib only), `tests/test_cli.py`

**Interfaces:**
- Consumes: REST API (Task 4). Env `MEMORY_URL` (default `http://10.0.0.200:8787`).
- Produces: commands `mem remember --claim "..." [--rationale R] [--kind K] [--tags a,b] [--agent A] [--session S]`, `mem recall "query" [--limit N] [--tags a,b] [--all] [--since ISO]`, `mem revise ID [--claim C] [--rationale R] [--status S] [--tags a,b]`, `mem forget ID`, `mem export PATH`. Exit 0 on success; 1 with one-line stderr message on HTTP/connection error. `recall` prints `[#id] (status, created_at, source_agent) claim` lines.

- [ ] **Step 1: Write failing test** — subprocess `uv run python bin/mem ...` against the `server_url` fixture (Task 4 conftest): remember→recall shows the entry; forget→recall empty; connection-refused URL → exit 1 + stderr.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement `bin/mem`** (argparse subcommands; `urllib.request` JSON calls; no third-party imports).
- [ ] **Step 4: Run → PASS. Commit:** `feat(cli): mem remember/recall/revise/forget/export`.

---

### Task 6: Deploy to NAS (user-assisted sudo steps)

**Files:**
- Create: `deploy/Dockerfile`, `deploy/compose.yaml`, `deploy/.env.example`, `scripts/download-model.sh`, `scripts/selfcheck.py`
- Remote: `/mnt/storage1/docker-stacks/memory-service/`, `/mnt/storage1/appdata/memory-service/`, `/mnt/scratch/ai-models/embeddings/`

**Interfaces:**
- Consumes: everything from Tasks 1–5 (image runs `python -m memstore.service`).
- Produces: live service at `http://10.0.0.200:8787` + embedder at `http://10.0.0.200:8921`.

- [ ] **Step 1: `deploy/Dockerfile`** — `FROM python:3.12-slim`; `COPY . /code`; `RUN pip install --no-cache-dir /code` (project installs `memstore`); `CMD ["python", "-m", "memstore.service"]`. (No GPU needed for the service itself.)
- [ ] **Step 2: `deploy/compose.yaml`** — two services:
  - `memory-service`: build from Dockerfile, `restart: unless-stopped`, ports `8787:8787`, volumes `/mnt/storage1/appdata/memory-service:/data`, env `MEMORY_DB=/data/memory.db`, `EMBED_URL=http://memory-embed:8080` (in-network; host port 8921 published for CLI/ops).
  - `memory-embed`: llama.cpp CUDA image (verify available tag first: `sudo docker images` on NAS for an existing llama.cpp/sd-server image to reuse, else official `ghcr.io/ggml-org/llama.cpp:server-cuda` — confirm the tag exists before writing it), `restart: unless-stopped`, GPU = P2200 by UUID (`nvidia-smi --query-gpu=uuid,name --format=csv,noheader` on the NAS, pick the P2200 line), ports `8921:8080`, volume `/mnt/scratch/ai-models:/models:ro`, command `llama-server --embedding -m /models/embeddings/<file>.gguf --host 0.0.0.0 --port 8080 -c 2048`.
- [ ] **Step 3: `scripts/download-model.sh`** — query `https://huggingface.co/api/models?search=Qwen3-Embedding-0.6B+GGUF` (known API endpoint; do NOT guess a repo URL), pick a reputable repo offering Q8_0, resolve the file list via `https://huggingface.co/api/models/<repo>/tree/main`, download to `/mnt/scratch/ai-models/embeddings/`. Run as bram (verify `/mnt/scratch/ai-models` is writable by bram first: `ssh bram@10.0.0.200 'ls -ld /mnt/scratch/ai-models'`).
- [ ] **Step 4: USER STEP (sudo)** — hand the user exact commands: copy `deploy/` to `/mnt/storage1/docker-stacks/memory-service/` (dir is root-owned), `sudo docker build`, `sudo docker compose up -d` (or TrueNAS UI equivalent — match how llama-swap is managed). Wait for user confirmation.
- [ ] **Step 5: Verify from this machine (agent does this):**
  - `curl -s http://10.0.0.200:8921/v1/embeddings -d '{"input":["hallo"],"model":"qwen3-embedding-0.6b"}'` → 1024-dim vector (note actual dim; if ≠1024, set `dim` accordingly and re-run tests).
  - `curl -s http://10.0.0.200:8787/health` → ok.
  - `scripts/selfcheck.py` against production: remember → recall (semantic paraphrase in Dutch AND English) → revise → supersession chain → dedup → forget → 4-thread concurrent writes → export to /tmp. All assertions pass.
- [ ] **Step 6: USER STEP (ops note)** — enable TrueNAS periodic snapshots on the dataset holding `/mnt/storage1/appdata/memory-service/` (backup story from spec); confirm with user.
- [ ] **Step 7: Commit:** `feat(deploy): NAS compose stack, model download, selfcheck`.

---

### Task 7: Wire OpenCode, pi, Antigravity + instruction blocks

**Files:**
- Modify: `~/.config/opencode/opencode.json` (add `mcp.memory` — back up first, pattern exists: `"type": "remote"`), `~/.pi/agent/mcp.json` (via `pi mcp add memory --url http://10.0.0.200:8787/mcp`), `~/.gemini/config/mcp_config.json` (add `mcpServers.memory: {"url": "http://10.0.0.200:8787/mcp"}`)
- Modify: `~/.config/opencode/AGENTS.md` (append memory section), `~/.pi/agent/AGENTS.md` (exists — append), Antigravity global rules (locate: check `~/.gemini/GEMINI.md`, `~/.gemini/ANTIGRAVITY.md`, or Antigravity settings for a global rules file; create the global one if Antigravity documents that path — verify before creating)

Instruction block (same shape per agent; agent name baked in — this IS the provenance mechanism):

```markdown
<!-- central-memory -->
## Central memory (memory-service on 10.0.0.200)
MCP server `memory` provides: remember, recall, revise, forget.
- At the start of significant work: `recall` relevant context.
- When you reach a decision or conclusion: `remember` it with rationale and tags.
  Always pass source_agent="<AGENT>" and source_session=<session id if known>.
- When a decision changes: `revise` it — the service chains supersession.
- Never store secrets. `forget` anything that shouldn't be remembered.
```

- [ ] **Step 1: Back up every config file before editing** (`cp file file.bak-pre-memory`).
- [ ] **Step 2: Edit the three MCP configs; validate each parses** (`python3 -m json.tool`).
- [ ] **Step 3: Append instruction blocks to the three agent instruction files** (bake `opencode` / `pi` / `antigravity`).
- [ ] **Step 4: Verify connectivity:**
  - `pi mcp list` → `memory: connected, 4 tools`.
  - OpenCode: `opencode mcp list` (if the command exists; else restart-note for user) → memory present.
  - Antigravity: config parses; GUI check deferred to user smoke in Task 9.
- [ ] **Step 5: Commit nothing in repo** (config changes live in `~`); instead note changes in the final report. If `~/.config/opencode` is a git repo, commit there per its own convention — check first.

---

### Task 8: Retire opencode-mem

**Files:**
- Modify: `~/.config/opencode/opencode.json` (remove opencode-mem plugin registration — locate it in the `"plugins"` array seen in the file), delete `~/.config/opencode/opencode-mem.jsonc`, delete `~/.opencode-mem/`
- Create: `docs/opencode-mem-prompts-export.md` (one-time export of the 678 `user_prompts` rows)

- [ ] **Step 1: Export first** — python one-liner reading `~/.opencode-mem/data/user-prompts.db` → markdown (timestamp + prompt text), saved to `docs/opencode-mem-prompts-export.md`; verify row count matches 678.
- [ ] **Step 2: Back up** `opencode.json` (`cp` → `.bak-pre-memretire`), remove the opencode-mem entry + the jsonc config; validate JSON.
- [ ] **Step 3: `rm -rf ~/.opencode-mem`** (only after Step 1 verified).
- [ ] **Step 4: Verify OpenCode still loads** (config valid; `opencode` CLI starts or at least parses config — check `opencode --version` / config subcommand).
- [ ] **Step 5: Commit** the export file: `docs: export opencode-mem user prompts before retirement`.

---

### Task 9: End-to-end verification + final review

- [x] **Step 1: Agent smoke tests:**
  - pi (non-interactive): `pi -p "Use the memory tool recall for 'port 8787' and tell me what you find"` → returns the selfcheck entry. (Verify pi's non-interactive flag at runtime.)
  - OpenCode: `opencode run "Use the memory recall tool for 'port 8787'..."` (verify CLI invocation at runtime).
  - Antigravity: hand user a one-line prompt to paste in the GUI (no CLI smoke available); user confirms. ✅ confirmed by user 2026-12-30 (recalled seed entries via streamable-HTTP).
- [x] **Step 2: Re-run `scripts/selfcheck.py` against production** (fresh run, new claims) — all pass. ✅ 8/8 on 2026-12-30 after the a874b31 rebuild; Host 421 / Origin 403 / Content-Type 400 guards verified live.
- [x] **Step 3: Whole-branch review** — fresh reviewer (external model, NOT strata) reads the full diff + spec + plan; report findings; fix anything real. ✅ external DeepSeek review; no criticals; fix pass committed a874b31 (49/49 tests).
- [x] **Step 4: Final report to user** — what's live, where, how each agent uses it, backup/snapshot status, opencode-mem retired (export path), what was skipped (v2 extraction pass, re-embed script, auth). ✅ delivered 2026-12-30, incl. Antigravity-history backfill (entries 80-88) and deferred-item ledger.

**Task 9 complete 2026-12-30.**

---

## Out of scope (v1, per spec)

- Automatic extraction from transcripts (v2 candidate).
- Re-embed ops script for future model changes.
- Auth / bearer token (comes with any LAN-exposure work).
- File/document RAG collections.
- Homepage widget for the new stack (optional per spec; skipped).
