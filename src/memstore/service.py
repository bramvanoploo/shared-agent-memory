"""MCP tools + REST API + health on one Starlette app.

The MCP server (streamable-HTTP transport at /mcp) and the REST endpoints
share one Store instance. Store calls run in a threadpool so blocking
SQLite/embedder work never stalls the event loop.
"""

import hmac
import json
import os
import sqlite3
import tomllib

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import (
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from memstore.embed import EmbedderError, build_store
from memstore.store import EmbeddingDimensionError, Store

_INSTRUCTIONS = (
    "Shared memory across agents (OpenCode, pi, Antigravity). "
    "Use recall at the start of significant work; remember decisions and conclusions "
    "with rationale and tags; always pass your agent name as source_agent; "
    "revise when a decision changes; never store secrets."
)

# Host/Origin allowlist for DNS-rebinding protection. Default is loopback
# only; LAN deployments add their own address via config (`allowed_hosts`)
# or the MEMORY_ALLOWED_HOSTS env var (comma-separated). MCP clients send
# Host with and without the port, so list both forms per host.
_DEFAULT_ALLOWED_HOSTS = [
    "localhost",
    "localhost:*",
    "127.0.0.1",
    "127.0.0.1:*",
    "[::1]",
    "[::1]:*",
]


def _load_config() -> dict:
    """Load the optional TOML config (MEMORY_CONFIG, default
    /config/config.toml). A missing file is fine: env vars and defaults
    still apply."""
    path = os.environ.get("MEMORY_CONFIG", "/config/config.toml")
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}


def _setting(cfg: dict, env_name: str, key: str, cast, default):
    """Resolve one setting: env var wins over config file wins over default."""
    raw = os.environ.get(env_name)
    if raw is None:
        raw = cfg.get(key)
    if raw is None:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError) as e:
        raise SystemExit(f"invalid value for {env_name}/{key}: {raw!r} ({e})")


def _allowed_hosts(cfg: dict) -> list[str]:
    """Deployment allowlist: configured hosts (env wins over TOML) with the
    loopback defaults always kept. The container healthcheck, bin/mem and
    selfcheck all call localhost/127.0.0.1, and a browser can never forge a
    loopback Host against a remote address — so this doesn't weaken the
    DNS-rebinding protection the list exists for."""
    hosts_env = os.environ.get("MEMORY_ALLOWED_HOSTS")
    if hosts_env is not None:
        hosts = [h.strip() for h in hosts_env.split(",") if h.strip()]
    else:
        hosts = list(cfg.get("allowed_hosts") or [])
    return hosts + [h for h in _DEFAULT_ALLOWED_HOSTS if h not in hosts]


class _TransportSecurity:
    """Apply the SDK's transport security (Host/Origin allowlist + POST
    Content-Type check) to the whole app. The SDK only runs these checks
    inside its own /mcp handler; /api/* and /health would otherwise be
    reachable by DNS-rebound or cross-site requests."""

    def __init__(self, app, security: TransportSecurityMiddleware):
        self.app = app
        self.security = security

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            error = await self.security.validate_request(
                Request(scope, receive), is_post=(scope.get("method") == "POST")
            )
            if error is not None:
                await error(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _ApiKey:
    """Optional bearer-token auth. When MEMORY_API_KEY is set, every request
    except /health (which container healthchecks poll) must carry
    `Authorization: Bearer <key>`; anything else gets a 401."""

    def __init__(self, app, api_key: str):
        self.app = app
        self.expected = ("Bearer " + api_key).encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/health":
            auth = next(
                (v for k, v in scope["headers"] if k.lower() == b"authorization"),
                b"",
            )
            if not hmac.compare_digest(auth, self.expected):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(
                    scope, receive, send
                )
                return
        await self.app(scope, receive, send)


async def _call(fn, /, *args, **kwargs):
    """Run a store call off the event loop; map expected failures to ToolError
    so agents get actionable messages (the SDK genericizes unexpected ones)."""
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except (ValueError, LookupError, EmbeddingDimensionError, EmbedderError) as e:
        raise ToolError(str(e)) from None
    except sqlite3.IntegrityError:
        raise ToolError("invalid supersedes_id (no such entry)") from None
    except sqlite3.OperationalError as e:
        raise ToolError(str(e)) from None


def build_mcp(server: MCPServer, store: Store) -> None:
    """Register the four memory tools on an MCP server."""

    @server.tool()
    async def remember(
        claim: str,
        rationale: str | None = None,
        kind: str = "decision",
        tags: list[str] | None = None,
        supersedes_id: int | None = None,
        source_agent: str | None = None,
        source_session: str | None = None,
    ) -> dict:
        """Record a decision, conclusion, or fact in shared memory so other agents and future
        sessions can recall it. Pass rationale (why) and tags (topics). ALWAYS pass
        source_agent with your agent name (e.g. "opencode", "pi", "antigravity") and
        source_session if known. If this replaces an earlier memory, pass its id as
        supersedes_id. Identical claims are deduplicated automatically."""
        return await _call(
            store.remember,
            claim,
            rationale=rationale,
            kind=kind,
            tags=tags or [],
            supersedes_id=supersedes_id,
            source_agent=source_agent,
            source_session=source_session,
        )

    @server.tool()
    async def recall(
        query: str,
        limit: int = 8,
        tags: list[str] | None = None,
        include_superseded: bool = False,
        since: str | None = None,
    ) -> dict:
        """Search shared memory (hybrid semantic + keyword). Returns matching entries with
        claim, rationale, provenance (source_agent, created_at), status and tags.
        Default returns active entries only; pass include_superseded=true to see
        superseded/rejected history. Call this at the start of significant work to
        recover context from earlier sessions and agents."""
        return {
            "results": await _call(
                store.recall,
                query,
                limit=limit,
                tags=tags,
                include_superseded=include_superseded,
                since=since,
            )
        }

    @server.tool()
    async def revise(
        id: int,
        claim: str | None = None,
        rationale: str | None = None,
        tags: list[str] | None = None,
        status: str | None = None,
        source_agent: str | None = None,
        source_session: str | None = None,
    ) -> dict:
        """Update an existing memory entry. Changing claim or rationale creates a successor
        entry (the old one becomes 'superseded', chain preserved); status-only edits
        (e.g. status="rejected") update in place. Pass your agent name as source_agent."""
        return await _call(
            store.revise,
            id,
            claim=claim,
            rationale=rationale,
            tags=tags,
            status=status,
            source_agent=source_agent,
            source_session=source_session,
        )

    @server.tool()
    async def forget(id: int) -> dict:
        """Permanently delete a memory entry by id (successors keep their chain, pointer
        nulled). Use for anything that should not be remembered, e.g. secrets or wrong data."""
        return {"forgotten": await _call(store.forget, id)}


class _BadRequest(Exception):
    def __init__(self, msg: str):
        self.msg = msg


def _bad(msg: str) -> Response:
    return JSONResponse({"error": msg}, status_code=400)


def _req_str(body: dict, key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v.strip():
        raise _BadRequest(f"{key} (non-empty string) required")
    return v


def _opt_str(body: dict, key: str) -> str | None:
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise _BadRequest(f"{key} must be a string")
    return v


def _opt_tags(body: dict, key: str) -> list[str] | None:
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, list) or not all(isinstance(t, str) for t in v):
        raise _BadRequest(f"{key} must be a list of strings")
    return v


def _opt_bool(body: dict, key: str) -> bool:
    v = body.get(key, False)
    if not isinstance(v, bool):
        raise _BadRequest(f"{key} must be a boolean")
    return v


def _opt_id(body: dict, key: str, *, required: bool = False) -> int | None:
    v = body.get(key)
    if v is None:
        if required:
            raise _BadRequest(f"{key} (integer) required")
        return None
    if not isinstance(v, int) or isinstance(v, bool):
        raise _BadRequest(f"{key} must be an integer")
    return v


def create_app(
    store: Store,
    mcp_server: MCPServer | None = None,
    allowed_hosts: list[str] | None = None,
):
    """Build the app: /mcp (streamable-HTTP), /api/* REST, /health — all behind
    the MCP transport-security checks (Host/Origin allowlist, POST Content-Type)."""
    if mcp_server is None:
        mcp_server = MCPServer("shared-agent-memory", instructions=_INSTRUCTIONS)
        build_mcp(mcp_server, store)

    async def _json_body(request: Request) -> dict:
        try:
            raw = await request.body()
        except Exception:  # noqa: BLE001 — unreadable body is a client error
            raise _BadRequest("request body must be valid JSON")
        if len(raw) > 1024 * 1024:
            raise _BadRequest("request body too large")
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _BadRequest("request body must be valid JSON")
        if not isinstance(body, dict):
            raise _BadRequest("request body must be a JSON object")
        return body

    async def health(request: Request) -> Response:
        count = await run_in_threadpool(store.count)
        return JSONResponse({"ok": True, "entries": count})

    async def api_remember(request: Request) -> Response:
        try:
            body = await _json_body(request)
            claim = _req_str(body, "claim")
            kind = _opt_str(body, "kind") or "decision"
            supersedes_id = _opt_id(body, "supersedes_id")
            tags = _opt_tags(body, "tags") or []
            result = await run_in_threadpool(
                store.remember,
                claim,
                rationale=_opt_str(body, "rationale"),
                kind=kind,
                tags=tags,
                supersedes_id=supersedes_id,
                source_agent=_opt_str(body, "source_agent"),
                source_session=_opt_str(body, "source_session"),
                source_ref=_opt_str(body, "source_ref"),
            )
        except _BadRequest as e:
            return _bad(e.msg)
        except EmbedderError:
            return JSONResponse({"error": "embedder unavailable"}, status_code=503)
        except EmbeddingDimensionError:
            return JSONResponse({"error": "embedding dimension mismatch"}, status_code=503)
        except ValueError as e:  # store-level validation (e.g. empty claim)
            return _bad(str(e))
        except sqlite3.IntegrityError:
            return _bad("invalid supersedes_id (no such entry)")
        except Exception:  # noqa: BLE001 — no traceback in the response body
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse(result)

    async def api_recall(request: Request) -> Response:
        try:
            body = await _json_body(request)
            query = _req_str(body, "query")
            limit = body.get("limit", 8)
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
                raise _BadRequest("limit must be an integer between 1 and 100")
            results = await run_in_threadpool(
                store.recall,
                query,
                limit=limit,
                tags=_opt_tags(body, "tags"),
                include_superseded=_opt_bool(body, "include_superseded"),
                since=_opt_str(body, "since"),
            )
        except _BadRequest as e:
            return _bad(e.msg)
        except EmbedderError:
            return JSONResponse({"error": "embedder unavailable"}, status_code=503)
        except EmbeddingDimensionError:
            return JSONResponse({"error": "embedding dimension mismatch"}, status_code=503)
        except ValueError as e:  # e.g. invalid `since`
            return _bad(str(e))
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse({"results": results})

    async def api_revise(request: Request) -> Response:
        try:
            body = await _json_body(request)
            entry_id = _opt_id(body, "id", required=True)
            result = await run_in_threadpool(
                store.revise,
                entry_id,
                claim=_opt_str(body, "claim"),
                rationale=_opt_str(body, "rationale"),
                tags=_opt_tags(body, "tags"),
                status=_opt_str(body, "status"),
                source_agent=_opt_str(body, "source_agent"),
                source_session=_opt_str(body, "source_session"),
            )
        except _BadRequest as e:
            return _bad(e.msg)
        except LookupError:
            return JSONResponse({"error": "not found"}, status_code=404)
        except EmbedderError:
            return JSONResponse({"error": "embedder unavailable"}, status_code=503)
        except EmbeddingDimensionError:
            return JSONResponse({"error": "embedding dimension mismatch"}, status_code=503)
        except ValueError as e:  # invalid status / claim+status combo / empty claim
            return _bad(str(e))
        except sqlite3.IntegrityError:
            return _bad("constraint violation")
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse(result)

    async def api_forget(request: Request) -> Response:
        try:
            body = await _json_body(request)
            entry_id = _opt_id(body, "id", required=True)
            forgotten = await run_in_threadpool(store.forget, entry_id)
        except _BadRequest as e:
            return _bad(e.msg)
        except Exception:  # noqa: BLE001 — was unmapped (traceback); now JSON
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse({"forgotten": forgotten})

    async def api_export(request: Request) -> Response:
        try:
            text = await run_in_threadpool(store.export_markdown_text)
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return Response(text, media_type="text/markdown; charset=utf-8")

    # Attach REST routes to the MCP app's own router: mounting it would skip
    # its lifespan (the session manager's task group), breaking /mcp.
    settings = TransportSecuritySettings(
        allowed_hosts=allowed_hosts or _DEFAULT_ALLOWED_HOSTS
    )
    app = mcp_server.streamable_http_app(transport_security=settings)
    app.router.routes.extend(
        [
            Route("/health", health, methods=["GET"]),
            Route("/api/remember", api_remember, methods=["POST"]),
            Route("/api/recall", api_recall, methods=["POST"]),
            Route("/api/revise", api_revise, methods=["POST"]),
            Route("/api/forget", api_forget, methods=["POST"]),
            Route("/api/export", api_export, methods=["GET"]),
        ]
    )
    # The SDK only applies transport security inside /mcp; wrap the whole app
    # so /api/* and /health get the same Host/Origin/Content-Type checks.
    app = _TransportSecurity(app, TransportSecurityMiddleware(settings))
    # Optional bearer-token auth (env var only — never in the TOML config).
    api_key = os.environ.get("MEMORY_API_KEY", "")
    if api_key:
        app = _ApiKey(app, api_key)
    return app


def main() -> None:
    cfg = _load_config()
    # /data/memory.db matches the container's volume layout and the Dockerfile
    # ENV; override via config (`db_path`) or MEMORY_DB when running elsewhere.
    db_path = _setting(cfg, "MEMORY_DB", "db_path", str, "/data/memory.db")
    embed_url = _setting(cfg, "EMBED_URL", "embed_url", str, "http://127.0.0.1:8921")
    embed_model = _setting(
        cfg, "EMBED_MODEL", "embed_model", str, "qwen3-embedding-0.6b"
    )
    dim = _setting(cfg, "EMBED_DIM", "embed_dim", int, 1024)
    mirror_dir = _setting(cfg, "MEMORY_MIRROR_DIR", "mirror_dir", str, "") or None
    mirror_format = _setting(cfg, "MEMORY_MIRROR_FORMAT", "mirror_format", str, "md")
    port = _setting(cfg, "MEMORY_PORT", "port", int, 8787)
    allowed_hosts = _allowed_hosts(cfg)
    store = build_store(
        db_path,
        dim=dim,
        base_url=embed_url,
        model=embed_model,
        mirror_dir=mirror_dir,
        mirror_format=mirror_format,
    )
    # Fail fast on embedder misconfiguration: probe the real dimension once at
    # startup instead of discovering it on the first write/recall.
    try:
        probe = store.embed("dimension probe")
    except EmbedderError as e:
        raise SystemExit(f"embedder unreachable at {embed_url}: {e}")
    if len(probe) != dim:
        raise SystemExit(
            f"embedder returns {len(probe)}-dim vectors but embed_dim={dim}"
        )
    uvicorn.run(
        create_app(store, allowed_hosts=allowed_hosts), host="0.0.0.0", port=port
    )


if __name__ == "__main__":
    main()
