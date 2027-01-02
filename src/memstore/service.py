"""MCP tools + REST API + health on one Starlette app.

The MCP server (streamable-HTTP transport at /mcp) and the REST endpoints
share one Store instance. Store calls run in a threadpool so blocking
SQLite/embedder work never stalls the event loop.
"""

import hmac
import json
import os
import sqlite3
import tempfile
import tomllib
from pathlib import Path

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import (
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, FileResponse, Response
from starlette.routing import Route

from memstore.embed import EmbedderClient, EmbedderError, build_store
from memstore.store import _UNSET, EmbeddingDimensionError, Store

_INSTRUCTIONS = (
    "Shared memory across agents (OpenCode, pi, Antigravity). "
    "Use recall at the start of significant work, list to browse recent entries, "
    "and get to inspect an entry or its supersession chain; remember decisions "
    "and conclusions with rationale and tags; always pass your agent name as "
    "source_agent; revise when a decision changes; never store secrets."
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

_WEB_DIR = Path(__file__).resolve().parent / "web"
_PUBLIC_UI_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/theme-bootstrap.js": ("theme-bootstrap.js", "text/javascript; charset=utf-8"),
    "/splash-wave-grid.js": ("splash-wave-grid.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
_ASSET_MEDIA_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}
_UI_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "worker-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
}


def _is_public_ui_request(method: str, path: str) -> bool:
    if method not in ("GET", "HEAD"):
        return False
    if path in _PUBLIC_UI_FILES:
        return True
    if path.startswith("/assets/"):
        rel = path[len("/assets/") :]
        return bool(rel) and ".." not in rel.split("/")
    return False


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
        if scope["type"] == "http":
            path = scope["path"]
            method = scope.get("method", "")
            if path != "/health" and not _is_public_ui_request(method, path):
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


def _cursor_tuple(cursor):
    """Validate a cursor dict and return the (created_at, id) tuple for the store."""
    if cursor is None:
        return None
    if not isinstance(cursor, dict):
        raise ValueError("cursor must be an object with created_at and id")
    created_at, entry_id = cursor.get("created_at"), cursor.get("id")
    if not isinstance(created_at, str) or not isinstance(entry_id, int) or isinstance(entry_id, bool):
        raise ValueError("cursor must have a created_at string and an integer id")
    return (created_at, entry_id)


def _list_with_cursor(store, limit, cursor, **kwargs):
    cursor = _cursor_tuple(cursor)
    effective_limit = max(1, min(100, limit))
    rows = store.list_entries(limit=effective_limit, cursor=cursor, **kwargs)
    next_cursor = None
    if len(rows) == effective_limit:
        next_cursor = {"created_at": rows[-1]["created_at"], "id": rows[-1]["id"]}
    return {"results": rows, "next_cursor": next_cursor}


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


def _ctx_headers(ctx: Context | None):
    if ctx is None:
        return None
    try:
        return ctx.headers
    except ValueError:
        return None


def _header_fallback(headers, name: str) -> str | None:
    if not headers:
        return None
    val = headers.get(name)
    if val is None:
        return None
    val = val.strip()
    return val or None


def _resolve_provenance(
    headers,
    *,
    source_agent: str | None = None,
    source_host: str | None = None,
    source_os: str | None = None,
    source_os_version: str | None = None,
) -> dict[str, str | None]:
    return {
        "source_agent": (
            source_agent
            if source_agent is not None
            else _header_fallback(headers, "x-memory-agent")
        ),
        "source_host": (
            source_host
            if source_host is not None
            else _header_fallback(headers, "x-memory-host")
        ),
        "source_os": (
            source_os
            if source_os is not None
            else _header_fallback(headers, "x-memory-os")
        ),
        "source_os_version": (
            source_os_version
            if source_os_version is not None
            else _header_fallback(headers, "x-memory-os-version")
        ),
    }


def build_mcp(server: MCPServer, store: Store) -> None:
    """Register the six memory tools on an MCP server."""

    @server.tool()
    async def remember(
        claim: str,
        rationale: str | None = None,
        kind: str = "decision",
        tags: list[str] | None = None,
        supersedes_id: int | None = None,
        source_agent: str | None = None,
        source_session: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        source_os_version: str | None = None,
        project: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Record a decision, conclusion, or fact in shared memory so other agents and future
        sessions can recall it. Pass rationale (why), project (if repo-scoped), and tags
        (topics). ALWAYS pass source_agent with your agent name (e.g. "opencode", "pi",
        "antigravity") and source_session if known. Optional project, source_host, source_os
        (e.g. "macos", "linux", "windows"), and source_os_version (e.g. "macOS 15.3",
        "Ubuntu 24.04") fall back to X-Memory-* HTTP headers when omitted; project also falls
        back to a `project:<name>` tag. If this replaces an earlier memory, pass its id as
        supersedes_id. Identical claims are deduplicated automatically; close semantic matches
        are returned under `similar` as non-blocking hints."""
        headers = _ctx_headers(ctx)
        prov = _resolve_provenance(
            headers,
            source_agent=source_agent,
            source_host=source_host,
            source_os=source_os,
            source_os_version=source_os_version,
        )
        resolved_project = (
            project
            if project is not None
            else _header_fallback(headers, "x-memory-project")
        )
        return await _call(
            store.remember,
            claim,
            rationale=rationale,
            kind=kind,
            tags=tags or [],
            supersedes_id=supersedes_id,
            source_session=source_session,
            project=resolved_project,
            **prov,
        )

    @server.tool()
    async def recall(
        query: str,
        limit: int = 8,
        tags: list[str] | None = None,
        include_superseded: bool = False,
        since: str | None = None,
        project: str | None = None,
    ) -> dict:
        """Search shared memory (hybrid semantic + keyword). Returns matching entries with
        claim, rationale, project, provenance (source_agent, source_host, source_os,
        source_os_version, created_at), status and tags. Default returns active entries
        only; pass include_superseded=true to see superseded/rejected history. Call this at
        the start of significant work to recover context from earlier sessions and agents."""
        return {
            "results": await _call(
                store.recall,
                query,
                limit=limit,
                tags=tags,
                include_superseded=include_superseded,
                since=since,
                project=project,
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
        source_host: str | None = None,
        source_os: str | None = None,
        source_os_version: str | None = None,
        project: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Update an existing memory entry. Changing claim or rationale creates a successor
        entry (the old one becomes 'superseded', chain preserved); status-only edits
        (e.g. status="rejected") update in place. Pass your agent name as source_agent
        (source_agent, source_host, source_os, and source_os_version fall back to
        X-Memory-* HTTP headers when omitted; omitting project always inherits the
        existing entry's project)."""
        prov = _resolve_provenance(
            _ctx_headers(ctx),
            source_agent=source_agent,
            source_host=source_host,
            source_os=source_os,
            source_os_version=source_os_version,
        )
        return await _call(
            store.revise,
            id,
            claim=claim,
            rationale=_UNSET if rationale is None else rationale,
            tags=tags,
            status=status,
            source_session=source_session,
            project=_UNSET if project is None else project,
            **prov,
        )

    @server.tool()
    async def get(id: int, include_chain: bool = False) -> dict:
        """Fetch a single memory entry by id without calling the embedder. Pass
        include_chain=true to include the full supersession history chain."""
        entry = await _call(store.get, id, include_chain=include_chain)
        if entry is None:
            raise ToolError(f"no entry {id}")
        return entry

    @server.tool(name="list")
    async def list_entries(
        limit: int = 20,
        cursor: dict | None = None,
        kind: str | None = None,
        tags: list[str] | None = None,
        since: str | None = None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        project: str | None = None,
        status: str = "active",
    ) -> dict:
        """Browse memory entries without a search query (newest first, no embedder
        call). Filter by kind, project, tags, since (ISO-8601), source_agent,
        source_host, source_os, or status ('active', 'superseded', 'rejected', or 'all').
        Pass the `next_cursor` dict from a previous page as `cursor` to fetch the next page."""
        return await _call(
            _list_with_cursor,
            store,
            limit=limit,
            cursor=cursor,
            kind=kind,
            tags=tags,
            since=since,
            source_agent=source_agent,
            source_host=source_host,
            source_os=source_os,
            project=project,
            status=status,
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


def _opt_str(body: dict, key: str, default=None):
    if key not in body:
        return default
    v = body[key]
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
        chunks = bytearray()
        try:
            async for chunk in request.stream():
                chunks.extend(chunk)
                if len(chunks) > 1024 * 1024:
                    raise _BadRequest("request body too large")
        except _BadRequest:
            raise
        except Exception:  # noqa: BLE001 — unreadable body is a client error
            raise _BadRequest("request body must be valid JSON")
        try:
            body = json.loads(bytes(chunks))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _BadRequest("request body must be valid JSON")
        if not isinstance(body, dict):
            raise _BadRequest("request body must be a JSON object")
        return body

    # Optional bearer-token auth (env var only — never in the TOML config).
    api_key = os.environ.get("MEMORY_API_KEY", "")

    async def health(request: Request) -> Response:
        count = await run_in_threadpool(store.count)
        return JSONResponse({"ok": True, "entries": count, "auth_required": bool(api_key)})

    async def api_remember(request: Request) -> Response:
        try:
            body = await _json_body(request)
            claim = _req_str(body, "claim")
            kind = _opt_str(body, "kind")
            if kind is None:
                kind = "decision"
            supersedes_id = _opt_id(body, "supersedes_id")
            tags = _opt_tags(body, "tags") or []
            prov = _resolve_provenance(
                request.headers,
                source_agent=_opt_str(body, "source_agent"),
                source_host=_opt_str(body, "source_host"),
                source_os=_opt_str(body, "source_os"),
                source_os_version=_opt_str(body, "source_os_version"),
            )
            project = _opt_str(body, "project")
            if project is None:
                project = _header_fallback(request.headers, "x-memory-project")
            result = await run_in_threadpool(
                store.remember,
                claim,
                rationale=_opt_str(body, "rationale"),
                kind=kind,
                tags=tags,
                supersedes_id=supersedes_id,
                source_session=_opt_str(body, "source_session"),
                source_ref=_opt_str(body, "source_ref"),
                project=project,
                **prov,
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
            offset = body.get("offset", 0)
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise _BadRequest("offset must be a non-negative integer")
            status = body.get("status")
            if status is not None and not isinstance(status, str):
                raise _BadRequest("status must be a string")
            results = await run_in_threadpool(
                store.recall,
                query,
                limit=limit,
                offset=offset,
                tags=_opt_tags(body, "tags"),
                include_superseded=_opt_bool(body, "include_superseded"),
                since=_opt_str(body, "since"),
                project=_opt_str(body, "project"),
                kind=_opt_str(body, "kind"),
                source_agent=_opt_str(body, "source_agent"),
                source_host=_opt_str(body, "source_host"),
                source_os=_opt_str(body, "source_os"),
                status=status,
            )
        except _BadRequest as e:
            return _bad(e.msg)
        except EmbedderError:
            return JSONResponse({"error": "embedder unavailable"}, status_code=503)
        except EmbeddingDimensionError:
            return JSONResponse({"error": "embedding dimension mismatch"}, status_code=503)
        except ValueError as e:  # e.g. invalid `since` or `status`
            return _bad(str(e))
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse({"results": results})

    async def api_revise(request: Request) -> Response:
        try:
            body = await _json_body(request)
            entry_id = _opt_id(body, "id", required=True)
            prov = _resolve_provenance(
                request.headers,
                source_agent=_opt_str(body, "source_agent"),
                source_host=_opt_str(body, "source_host"),
                source_os=_opt_str(body, "source_os"),
                source_os_version=_opt_str(body, "source_os_version"),
            )
            rationale = _opt_str(body, "rationale", default=_UNSET)
            if rationale is not _UNSET and (rationale is None or not rationale.strip()):
                rationale = None
            project = _opt_str(body, "project", default=_UNSET)
            if project is not _UNSET and (project is None or not project.strip()):
                project = None
            result = await run_in_threadpool(
                store.revise,
                entry_id,
                claim=_opt_str(body, "claim"),
                rationale=rationale,
                tags=_opt_tags(body, "tags"),
                status=_opt_str(body, "status"),
                source_session=_opt_str(body, "source_session"),
                project=project,
                **prov,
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

    async def api_get(request: Request) -> Response:
        entry_id = request.path_params["entry_id"]
        raw_chain = request.query_params.get("chain", "").strip().lower()
        if raw_chain in ("", "0", "false", "no"):
            include_chain = False
        elif raw_chain in ("1", "true", "yes"):
            include_chain = True
        else:
            return _bad("chain must be a boolean")
        try:
            entry = await run_in_threadpool(
                store.get, entry_id, include_chain=include_chain
            )
        except ValueError as e:
            return _bad(str(e))
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        if entry is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(entry)

    async def api_list(request: Request) -> Response:
        try:
            body = await _json_body(request)
            limit = body.get("limit", 20)
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
                raise _BadRequest("limit must be an integer between 1 and 100")
            offset = body.get("offset", 0)
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise _BadRequest("offset must be a non-negative integer")
            sort = body.get("sort", "created_desc")
            if not isinstance(sort, str):
                raise _BadRequest("sort must be a string")
            q = _opt_str(body, "q")
            status = body.get("status", "active")
            if status is not None and not isinstance(status, str):
                raise _BadRequest("status must be a string")
            cursor = _cursor_tuple(body.get("cursor"))
            rows, total = await run_in_threadpool(
                lambda: store.list_entries_page(
                    limit=limit,
                    cursor=cursor,
                    offset=offset,
                    sort=sort,
                    q=q,
                    kind=_opt_str(body, "kind"),
                    tags=_opt_tags(body, "tags"),
                    since=_opt_str(body, "since"),
                    source_agent=_opt_str(body, "source_agent"),
                    source_host=_opt_str(body, "source_host"),
                    source_os=_opt_str(body, "source_os"),
                    project=_opt_str(body, "project"),
                    status=status,
                )
            )
            next_cursor = None
            if (
                offset == 0
                and sort == "created_desc"
                and not (q and q.strip())
                and len(rows) == limit
            ):
                next_cursor = {"created_at": rows[-1]["created_at"], "id": rows[-1]["id"]}
            payload = {"results": rows, "next_cursor": next_cursor, "total": total}
        except _BadRequest as e:
            return _bad(e.msg)
        except ValueError as e:
            return _bad(str(e))
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse(payload)

    async def api_facets(request: Request) -> Response:
        try:
            data = await run_in_threadpool(store.facets)
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse(data)

    def _serve_ui_file(path: Path, media_type: str, cache_control: str, request: Request) -> Response:
        try:
            content = path.read_bytes()
        except OSError:
            return JSONResponse({"error": "not found"}, status_code=404)
        body = b"" if request.method == "HEAD" else content
        headers = {**_UI_SECURITY_HEADERS, "Cache-Control": cache_control}
        return Response(body, media_type=media_type, headers=headers)

    async def ui_public(request: Request) -> Response:
        entry = _PUBLIC_UI_FILES.get(request.url.path)
        if entry is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        filename, media_type = entry
        target = _WEB_DIR / filename
        if not target.is_file():
            if filename == "index.html":
                return JSONResponse(
                    {"error": "web UI not built; run pnpm --dir web build"},
                    status_code=503,
                )
            return JSONResponse({"error": "not found"}, status_code=404)
        return await run_in_threadpool(_serve_ui_file, target, media_type, "no-cache", request)

    async def ui_asset(request: Request) -> Response:
        rel = request.path_params["asset_path"]
        assets_root = (_WEB_DIR / "assets").resolve()
        try:
            target = (assets_root / rel).resolve()
        except (OSError, ValueError):
            return JSONResponse({"error": "not found"}, status_code=404)
        if not target.is_relative_to(assets_root) or not target.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        media_type = _ASSET_MEDIA_TYPES.get(target.suffix.lower())
        if media_type is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return await run_in_threadpool(
            _serve_ui_file,
            target,
            media_type,
            "public, max-age=31536000, immutable",
            request,
        )

    async def api_stats(request: Request) -> Response:
        try:
            data = await run_in_threadpool(store.stats)
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "internal"}, status_code=500)
        return JSONResponse(data)

    async def api_backup(request: Request) -> Response:
        tmp_path: str | None = None

        def _cleanup(path: str) -> None:
            try:
                os.unlink(path)
            except OSError:
                pass

        try:
            fd, tmp_path = tempfile.mkstemp(suffix=".db")
            os.close(fd)
            await run_in_threadpool(store.backup, tmp_path)
            return FileResponse(
                tmp_path,
                media_type="application/vnd.sqlite3",
                filename="memory-backup.db",
                background=BackgroundTask(_cleanup, tmp_path),
            )
        except Exception:  # noqa: BLE001
            if tmp_path is not None:
                _cleanup(tmp_path)
            return JSONResponse({"error": "internal"}, status_code=500)

    # Attach REST routes to the MCP app's own router: mounting it would skip
    # its lifespan (the session manager's task group), breaking /mcp.
    effective_hosts = allowed_hosts or _DEFAULT_ALLOWED_HOSTS
    allowed_origins = [
        f"{scheme}://{host}"
        for host in effective_hosts
        for scheme in ("http", "https")
    ]
    settings = TransportSecuritySettings(
        allowed_hosts=effective_hosts,
        allowed_origins=allowed_origins,
    )
    app = mcp_server.streamable_http_app(transport_security=settings)
    app.router.routes.extend(
        [
            Route("/", ui_public, methods=["GET", "HEAD"]),
            Route("/theme-bootstrap.js", ui_public, methods=["GET", "HEAD"]),
            Route("/splash-wave-grid.js", ui_public, methods=["GET", "HEAD"]),
            Route("/favicon.svg", ui_public, methods=["GET", "HEAD"]),
            Route("/assets/{asset_path:path}", ui_asset, methods=["GET", "HEAD"]),
            Route("/health", health, methods=["GET"]),
            Route("/api/remember", api_remember, methods=["POST"]),
            Route("/api/recall", api_recall, methods=["POST"]),
            Route("/api/revise", api_revise, methods=["POST"]),
            Route("/api/forget", api_forget, methods=["POST"]),
            Route("/api/entry/{entry_id:int}", api_get, methods=["GET"]),
            Route("/api/list", api_list, methods=["POST"]),
            Route("/api/facets", api_facets, methods=["GET"]),
            Route("/api/stats", api_stats, methods=["GET"]),
            Route("/api/export", api_export, methods=["GET"]),
            Route("/api/backup", api_backup, methods=["GET"]),
        ]
    )
    # The SDK only applies transport security inside /mcp; wrap the whole app
    # so /api/* and /health get the same Host/Origin/Content-Type checks.
    app = _TransportSecurity(app, TransportSecurityMiddleware(settings))
    # Optional bearer-token auth (env var only — never in the TOML config).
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
    # Fail fast on embedder misconfiguration before opening the DB so a typo
    # in EMBED_DIM never poisons a fresh memory.db on disk.
    try:
        probe = EmbedderClient(embed_url, model=embed_model).embed_one("dimension probe")
    except EmbedderError as e:
        raise SystemExit(f"embedder unreachable at {embed_url}: {e}")
    if len(probe) != dim:
        raise SystemExit(
            f"embedder returns {len(probe)}-dim vectors but embed_dim={dim}"
        )
    store = build_store(
        db_path,
        dim=dim,
        base_url=embed_url,
        model=embed_model,
        mirror_dir=mirror_dir,
        mirror_format=mirror_format,
    )
    try:
        uvicorn.run(
            create_app(store, allowed_hosts=allowed_hosts), host="0.0.0.0", port=port
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()
