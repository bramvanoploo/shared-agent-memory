import asyncio
import json
import threading
import time

import pytest
from starlette.testclient import TestClient


@pytest.fixture
def app(store):
    from memstore.service import create_app

    return create_app(store)


def test_health(app):
    r = TestClient(app, base_url="http://localhost").get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["entries"] == 0


def test_rest_roundtrip(app):
    c = TestClient(app, base_url="http://localhost")
    r = c.post(
        "/api/remember",
        json={"claim": "We run memory on 8787.", "source_agent": "opencode"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["id"] and body["status"] == "active" and body["deduplicated"] is False
    r2 = c.post("/api/recall", json={"query": "8787 memory"})
    assert r2.status_code == 200
    results = r2.json()["results"]
    assert results and results[0]["claim"] == "We run memory on 8787."


def test_health_counts(store):
    from memstore.service import create_app

    c = TestClient(create_app(store), base_url="http://localhost")
    c.post("/api/remember", json={"claim": "counted entry."})
    assert c.get("/health").json()["entries"] == 1


def test_rest_validation(app):
    r = TestClient(app, base_url="http://localhost").post("/api/remember", json={})
    assert r.status_code == 400 and "error" in r.json()
    r2 = TestClient(app, base_url="http://localhost").post("/api/recall", json={})
    assert r2.status_code == 400 and "error" in r2.json()


def test_rest_revise_and_forget(app):
    c = TestClient(app, base_url="http://localhost")
    rid = c.post("/api/remember", json={"claim": "revise me.", "kind": "fact"}).json()["id"]
    r = c.post("/api/revise", json={"id": rid, "claim": "revise me no more."})
    assert r.status_code == 200 and r.json()["created"] is True
    assert c.post("/api/forget", json={"id": r.json()["id"]}).json()["forgotten"] is True
    assert c.post("/api/forget", json={"id": 999999}).json()["forgotten"] is False
    assert c.post("/api/revise", json={"id": 999999}).status_code == 404


def test_embedder_down_503(tmp_path):
    from memstore.embed import EmbedderClient
    from memstore.service import create_app
    from memstore.store import Store

    broken = Store(tmp_path / "b.db", EmbedderClient("http://127.0.0.1:1").embed_one, dim=8)
    r = TestClient(create_app(broken), base_url="http://localhost").post("/api/remember", json={"claim": "x"})
    assert r.status_code == 503 and "error" in r.json()


def test_rest_dim_mismatch_is_503_not_500(tmp_path):
    from memstore.service import create_app
    from memstore.store import Store

    broken = Store(tmp_path / "dim.db", lambda t: [0.1, 0.2], dim=8)
    try:
        r = TestClient(create_app(broken), base_url="http://localhost").post(
            "/api/remember", json={"claim": "wrong size."}
        )
        assert r.status_code == 503
    finally:
        broken.close()


def test_rest_body_size_cap(app):
    # 1 MiB + 1 byte body must be rejected before parsing.
    r = TestClient(app, base_url="http://localhost").post(
        "/api/remember",
        content=b'{"claim":"' + b"x" * (1024 * 1024 + 1) + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 400


def test_mcp_tools_registered(store):
    from mcp.server import MCPServer

    from memstore.service import build_mcp

    server = MCPServer("memory")
    build_mcp(server, store)
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == ["forget", "recall", "remember", "revise"]


@pytest.fixture
def live_url(store):
    """Real uvicorn server on an ephemeral port; yields the base URL."""
    import uvicorn

    from memstore.service import create_app

    srv = uvicorn.Server(
        uvicorn.Config(
            create_app(store, allowed_hosts=["192.168.1.50", "192.168.1.50:*"]),
            host="127.0.0.1",
            port=0,
            log_level="error",
        )
    )
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.started
    port = srv.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


def test_mcp_host_allowlist(live_url):
    """LAN clients (Host: 192.168.1.50:8787) must get through; foreign hosts stay rejected."""
    import httpx

    r = httpx.get(live_url + "/mcp", headers={"Host": "192.168.1.50:8787"}, timeout=10)
    assert r.status_code != 421, f"LAN host rejected: {r.status_code}"
    # OpenCode's MCP client sends the Host header without the port
    r3 = httpx.get(live_url + "/mcp", headers={"Host": "192.168.1.50"}, timeout=10)
    assert r3.status_code != 421, f"portless LAN host rejected: {r3.status_code}"
    r2 = httpx.get(live_url + "/mcp", headers={"Host": "evil.example.com"}, timeout=10)
    assert r2.status_code == 421, "foreign host must stay rejected (DNS-rebinding protection)"


def test_mcp_roundtrip(store):
    """Real streamable-HTTP client against the real app — the transport pi/OpenCode/Antigravity use."""
    import uvicorn

    from memstore.service import create_app

    srv = uvicorn.Server(uvicorn.Config(create_app(store), host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.started, "server did not start"
    port = srv.servers[0].sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"

    async def run():
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with streamable_http_client(url) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert sorted(t.name for t in tools.tools) == [
                    "forget",
                    "recall",
                    "remember",
                    "revise",
                ]
                res = await session.call_tool(
                    "remember", {"claim": "MCP roundtrip works.", "source_agent": "opencode"}
                )
                assert not res.is_error
                assert json.loads(res.content[0].text)["status"] == "active"
                res2 = await session.call_tool("recall", {"query": "MCP roundtrip"})
                assert not res2.is_error
                payload = json.loads(res2.content[0].text)
                assert any(h["claim"] == "MCP roundtrip works." for h in payload["results"])
                # expected errors come back as is_error with a clean, actionable message
                res3 = await session.call_tool("revise", {"id": 999999})
                assert res3.is_error and "no entry 999999" in res3.content[0].text
                res4 = await session.call_tool("revise", {"id": 999999, "status": "bogus"})
                assert res4.is_error and "status must be" in res4.content[0].text

    try:
        asyncio.run(run())
    finally:
        srv.should_exit = True
        thread.join(timeout=5)


def test_security_wrapper_covers_api_routes(app):
    """Host/Origin/Content-Type checks must guard /api/* and /health too,
    not only the SDK's own /mcp handler."""
    c = TestClient(app, base_url="http://localhost")
    assert c.get("/health", headers={"Host": "evil.example.com"}).status_code == 421
    r = c.post(
        "/api/remember", json={"claim": "x"}, headers={"Host": "evil.example.com"}
    )
    assert r.status_code == 421
    r = c.post(
        "/api/remember",
        json={"claim": "x"},
        headers={"Origin": "http://evil.example.com"},
    )
    assert r.status_code == 403
    r = c.post(
        "/api/remember",
        content=b'{"claim": "x"}',
        headers={"Content-Type": "text/plain"},
    )
    assert r.status_code == 400


def test_rest_boundary_validation(app):
    """Malformed input must be a 400 with a clean error, never a 500/traceback."""
    c = TestClient(app, base_url="http://localhost")

    def post(path, payload):
        return c.post(path, json=payload).status_code

    # remember
    assert post("/api/remember", {"claim": 123}) == 400
    assert post("/api/remember", {"claim": "   "}) == 400
    assert post("/api/remember", {"claim": "ok", "tags": "nope"}) == 400
    assert post("/api/remember", {"claim": "ok", "tags": [1]}) == 400
    assert post("/api/remember", {"claim": "ok", "supersedes_id": True}) == 400
    assert post("/api/remember", {"claim": "ok", "supersedes_id": 999999}) == 400
    # recall
    assert post("/api/recall", {"query": "x", "limit": 0}) == 400
    assert post("/api/recall", {"query": "x", "limit": 101}) == 400
    assert post("/api/recall", {"query": "x", "limit": "8"}) == 400
    assert post("/api/recall", {"query": "x", "include_superseded": "yes"}) == 400
    assert post("/api/recall", {"query": "x", "since": "not-a-date"}) == 400
    # revise
    assert post("/api/revise", {}) == 400
    assert post("/api/revise", {"id": True}) == 400
    assert post("/api/revise", {"id": "1"}) == 400
    assert post("/api/revise", {"id": 1, "status": "bogus"}) == 400
    assert post("/api/revise", {"id": 1, "claim": "x", "status": "active"}) == 400
    assert post("/api/revise", {"id": 1, "claim": "  "}) == 400
    # forget
    assert post("/api/forget", {}) == 400
    assert post("/api/forget", {"id": "1"}) == 400
    # malformed bodies
    hdr = {"Content-Type": "application/json"}
    assert c.post("/api/remember", content=b"[1,2]", headers=hdr).status_code == 400
    assert c.post("/api/remember", content=b"{oops", headers=hdr).status_code == 400
    # valid forms still pass (empty store: recall short-circuits before embedding)
    assert c.post("/api/recall", json={"query": "x", "since": "2026-01-01"}).status_code == 200
    assert (
        c.post("/api/recall", json={"query": "x", "include_superseded": False}).status_code
        == 200
    )
