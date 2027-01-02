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


def test_clamped_limit_cursor(store):
    from memstore.service import _list_with_cursor

    for i in range(101):
        store.remember(f"clamped cursor entry {i}")
    page = _list_with_cursor(store, 1000, None)
    assert len(page["results"]) == 100
    assert page["next_cursor"] is not None
    page0 = _list_with_cursor(store, 0, None)
    assert len(page0["results"]) == 1
    assert page0["next_cursor"] is not None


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


def test_recall_embedder_down_and_dim_mismatch_503(tmp_path):
    from memstore.embed import EmbedderClient
    from memstore.service import create_app
    from memstore.store import Store

    # Seed one entry: recall skips the embedder entirely on an empty store.
    s = Store(tmp_path / "rdown.db", lambda t: [0.1] * 8, dim=8)
    try:
        s.remember("seed entry.")
        s.embed = EmbedderClient("http://127.0.0.1:1").embed_one
        r = TestClient(create_app(s), base_url="http://localhost").post(
            "/api/recall", json={"query": "anything"}
        )
        assert r.status_code == 503

        s.embed = lambda t: [0.1, 0.2]
        r = TestClient(create_app(s), base_url="http://localhost").post(
            "/api/recall", json={"query": "anything"}
        )
        assert r.status_code == 503
    finally:
        s.close()


def test_revise_embedder_down_and_dim_mismatch_503(tmp_path):
    from memstore.embed import EmbedderClient
    from memstore.service import create_app
    from memstore.store import Store

    s = Store(tmp_path / "rv.db", lambda t: [0.1] * 8, dim=8)
    try:
        eid = s.remember("revise me.")["id"]
        s.embed = EmbedderClient("http://127.0.0.1:1").embed_one
        r = TestClient(create_app(s), base_url="http://localhost").post(
            "/api/revise", json={"id": eid, "claim": "revise me no more."}
        )
        assert r.status_code == 503

        s.embed = lambda t: [0.1, 0.2]
        r = TestClient(create_app(s), base_url="http://localhost").post(
            "/api/revise", json={"id": eid, "claim": "revise me no more."}
        )
        assert r.status_code == 503
    finally:
        s.close()


def test_list_status_must_be_string(app):
    r = TestClient(app, base_url="http://localhost").post("/api/list", json={"status": 123})
    assert r.status_code == 400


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
    assert sorted(t.name for t in tools) == [
        "forget",
        "get",
        "list",
        "recall",
        "remember",
        "revise",
    ]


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
                    "get",
                    "list",
                    "recall",
                    "remember",
                    "revise",
                ]
                res = await session.call_tool(
                    "remember", {"claim": "MCP roundtrip works.", "source_agent": "opencode"}
                )
                assert not res.is_error
                created = json.loads(res.content[0].text)
                assert created["status"] == "active"
                res_get = await session.call_tool(
                    "get", {"id": created["id"], "include_chain": True}
                )
                assert not res_get.is_error
                got = json.loads(res_get.content[0].text)
                assert got["claim"] == "MCP roundtrip works."
                assert [e["id"] for e in got["chain"]] == [created["id"]]
                res_get_miss = await session.call_tool("get", {"id": 999999})
                assert res_get_miss.is_error and "no entry 999999" in res_get_miss.content[0].text
                res_list = await session.call_tool("list", {"source_agent": "opencode"})
                assert not res_list.is_error
                assert any(
                    h["claim"] == "MCP roundtrip works."
                    for h in json.loads(res_list.content[0].text)["results"]
                )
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


def test_rest_rejects_empty_kind(app):
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/remember", json={"claim": "ok", "kind": ""}).status_code == 400
    assert c.post("/api/remember", json={"claim": "ok"}).status_code == 200


def test_main_probes_embedder_before_creating_db(tmp_path, monkeypatch):
    from memstore import service
    from memstore.embed import EmbedderClient, EmbedderError

    db_path = tmp_path / "never_created.db"
    monkeypatch.setenv("MEMORY_DB", str(db_path))
    monkeypatch.setenv("MEMORY_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("EMBED_DIM", "1024")

    monkeypatch.setattr(EmbedderClient, "embed_one", lambda self, text: [0.1] * 8)
    with pytest.raises(SystemExit, match="embed_dim=1024"):
        service.main()
    assert not db_path.exists()

    def fail_probe(self, text):
        raise EmbedderError("connection refused")

    monkeypatch.setattr(EmbedderClient, "embed_one", fail_probe)
    with pytest.raises(SystemExit, match="unreachable"):
        service.main()
    assert not db_path.exists()


def test_rest_get_list_stats_backup(app, tmp_path):
    import sqlite3

    c = TestClient(app, base_url="http://localhost")
    r1 = c.post(
        "/api/remember",
        json={"claim": "First entry.", "kind": "fact", "tags": ["ops"], "source_agent": "pi"},
    ).json()
    r2 = c.post(
        "/api/revise",
        json={"id": r1["id"], "claim": "Second entry.", "source_agent": "opencode"},
    ).json()

    # GET /api/entry/{id}
    g = c.get(f"/api/entry/{r2['id']}")
    assert g.status_code == 200 and g.json()["claim"] == "Second entry."
    assert "chain" not in g.json()
    gc = c.get(f"/api/entry/{r2['id']}?chain=1")
    assert gc.status_code == 200
    assert [e["id"] for e in gc.json()["chain"]] == [r1["id"], r2["id"]]
    assert c.get("/api/entry/999999").status_code == 404
    assert c.get(f"/api/entry/{r2['id']}?chain=nope").status_code == 400

    # POST /api/list
    lst = c.post("/api/list", json={"status": "all", "kind": "fact"})
    assert lst.status_code == 200
    assert [e["id"] for e in lst.json()["results"]] == [r2["id"], r1["id"]]
    assert c.post("/api/list", json={"limit": 0}).status_code == 400
    assert c.post("/api/list", json={"cursor": {"created_at": 123, "id": 1}}).status_code == 400
    assert c.post("/api/list", json={"status": "invalid"}).status_code == 400
    # Keyset pagination: page 2 starts strictly older than page 1's last row.
    page1 = c.post("/api/list", json={"status": "all", "kind": "fact", "limit": 1}).json()
    assert [e["id"] for e in page1["results"]] == [r2["id"]]
    assert page1["next_cursor"] == {
        "created_at": page1["results"][0]["created_at"],
        "id": r2["id"],
    }
    page2 = c.post(
        "/api/list",
        json={"status": "all", "kind": "fact", "limit": 1, "cursor": page1["next_cursor"]},
    ).json()
    assert [e["id"] for e in page2["results"]] == [r1["id"]]

    # GET /api/stats
    st = c.get("/api/stats")
    assert st.status_code == 200
    body = st.json()
    assert body["total"] == 2
    assert body["by_status"] == {"active": 1, "superseded": 1}

    # GET /api/backup
    bk = c.get("/api/backup")
    assert bk.status_code == 200
    assert bk.headers["content-type"] == "application/vnd.sqlite3"
    bk_path = tmp_path / "dl.db"
    bk_path.write_bytes(bk.content)
    con = sqlite3.connect(str(bk_path))
    try:
        assert con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 2
    finally:
        con.close()


def test_rest_provenance_headers_and_overrides(app):
    c = TestClient(app, base_url="http://localhost")
    hdrs = {
        "X-Memory-Agent": "opencode",
        "X-Memory-Host": "brams-mbp",
        "X-Memory-OS": "macos",
        "X-Memory-OS-Version": "macOS 15.3",
        "X-Memory-Project": "shared-agent-memory",
    }
    # Headers act as fallback when JSON omits provenance fields.
    r1 = c.post("/api/remember", json={"claim": "From headers."}, headers=hdrs)
    assert r1.status_code == 200
    e1 = c.get(f"/api/entry/{r1.json()['id']}").json()
    assert e1["source_agent"] == "opencode"
    assert e1["source_host"] == "brams-mbp"
    assert e1["source_os"] == "macos"
    assert e1["source_os_version"] == "macOS 15.3"
    assert e1["project"] == "shared-agent-memory"

    # Explicit JSON fields win over headers; omitted ones still fall back.
    r2 = c.post(
        "/api/remember",
        json={"claim": "Partial override.", "source_host": "nas", "source_os": "linux", "project": "other-proj"},
        headers=hdrs,
    )
    assert r2.status_code == 200
    e2 = c.get(f"/api/entry/{r2.json()['id']}").json()
    assert e2["source_agent"] == "opencode"
    assert e2["source_host"] == "nas"
    assert e2["source_os"] == "linux"
    assert e2["source_os_version"] == "macOS 15.3"
    assert e2["project"] == "other-proj"

    # Revise also honors header fallback.
    r3 = c.post(
        "/api/revise",
        json={"id": r2.json()["id"], "claim": "Revised with headers."},
        headers={
            "X-Memory-Agent": "pi",
            "X-Memory-Host": "desktop",
            "X-Memory-OS": "linux",
            "X-Memory-OS-Version": "Ubuntu 24.04",
            "X-Memory-Project": "shared-agent-memory",
        },
    )
    assert r3.status_code == 200
    e3 = c.get(f"/api/entry/{r3.json()['id']}").json()
    assert e3["source_agent"] == "pi"
    assert e3["source_host"] == "desktop"
    assert e3["source_os"] == "linux"
    assert e3["source_os_version"] == "Ubuntu 24.04"
    # X-Memory-Project must NOT override an existing entry's project on revise.
    assert e3["project"] == "other-proj"

    # List/recall filters + stats
    by_host = c.post("/api/list", json={"source_host": "brams-mbp"}).json()["results"]
    assert [e["id"] for e in by_host] == [e1["id"]]
    by_os = c.post("/api/list", json={"source_os": "linux"}).json()["results"]
    assert [e["id"] for e in by_os] == [e3["id"]]
    by_proj = c.post("/api/list", json={"project": "shared-agent-memory"}).json()["results"]
    assert [e["id"] for e in by_proj] == [e1["id"]]
    rec_proj = c.post("/api/recall", json={"query": "headers", "project": "shared-agent-memory"}).json()["results"]
    assert [e["id"] for e in rec_proj] == [e1["id"]]
    st = c.get("/api/stats").json()
    assert st["by_host"] == {"brams-mbp": 1, "desktop": 1, "nas": 1}
    assert st["by_os"] == {"linux": 2, "macos": 1}
    assert st["by_project"] == {"other-proj": 2, "shared-agent-memory": 1}


def test_mcp_provenance_headers_and_overrides(store):
    import httpx
    import uvicorn

    from memstore.service import create_app

    srv = uvicorn.Server(uvicorn.Config(create_app(store), host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.started
    port = srv.servers[0].sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"

    async def run():
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {
            "X-Memory-Agent": "antigravity",
            "X-Memory-Host": "brams-mbp",
            "X-Memory-OS": "macos",
            "X-Memory-OS-Version": "macOS 15.3",
            "X-Memory-Project": "shared-agent-memory",
        }
        async with httpx.AsyncClient(headers=headers) as http_client:
            async with streamable_http_client(url, http_client=http_client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    r1 = await session.call_tool("remember", {"claim": "MCP header provenance."})
                    assert not r1.is_error
                    id1 = json.loads(r1.content[0].text)["id"]
                    e1 = json.loads((await session.call_tool("get", {"id": id1})).content[0].text)
                    assert e1["source_agent"] == "antigravity"
                    assert e1["source_host"] == "brams-mbp"
                    assert e1["source_os"] == "macos"
                    assert e1["source_os_version"] == "macOS 15.3"
                    assert e1["project"] == "shared-agent-memory"

                    # Explicit arg overrides header; omitted args still fall back.
                    r2 = await session.call_tool(
                        "remember",
                        {
                            "claim": "MCP explicit override.",
                            "source_host": "nas",
                            "source_os": "linux",
                            "project": "other-proj",
                        },
                    )
                    assert not r2.is_error
                    id2 = json.loads(r2.content[0].text)["id"]
                    e2 = json.loads((await session.call_tool("get", {"id": id2})).content[0].text)
                    assert e2["source_agent"] == "antigravity"
                    assert e2["source_host"] == "nas"
                    assert e2["source_os"] == "linux"
                    assert e2["source_os_version"] == "macOS 15.3"
                    assert e2["project"] == "other-proj"

                    # Revise falls back to machine/agent headers, but inherits existing project.
                    r3 = await session.call_tool(
                        "revise", {"id": id2, "claim": "MCP revised with headers."}
                    )
                    assert not r3.is_error
                    id3 = json.loads(r3.content[0].text)["id"]
                    e3 = json.loads((await session.call_tool("get", {"id": id3})).content[0].text)
                    assert e3["project"] == "other-proj"

                    # MCP list and recall filter by project.
                    listed = json.loads(
                        (
                            await session.call_tool(
                                "list", {"project": "shared-agent-memory"}
                            )
                        ).content[0].text
                    )["results"]
                    assert [e["id"] for e in listed] == [id1]
                    recalled = json.loads(
                        (
                            await session.call_tool(
                                "recall",
                                {"query": "MCP", "project": "shared-agent-memory"},
                            )
                        ).content[0].text
                    )["results"]
                    assert [e["id"] for e in recalled] == [id1]
                    id3 = json.loads(r3.content[0].text)["id"]
                    e3 = json.loads((await session.call_tool("get", {"id": id3})).content[0].text)
                    assert e3["source_host"] == "brams-mbp"
                    assert e3["source_os"] == "macos"

                    # List filters by host/os over MCP.
                    lst = json.loads(
                        (await session.call_tool("list", {"source_host": "brams-mbp"})).content[0].text
                    )["results"]
                    assert {e["id"] for e in lst} == {id1, id3}

    try:
        asyncio.run(run())
    finally:
        srv.should_exit = True
        thread.join(timeout=5)


def test_mcp_authenticated_full_tool_lifecycle(store, monkeypatch):
    """Streamable-HTTP MCP with MEMORY_API_KEY: auth enforcement + forget + in-place revise + recall filters."""
    import httpx
    import uvicorn

    from memstore.service import create_app

    monkeypatch.setenv("MEMORY_API_KEY", "mcp-secret")
    srv = uvicorn.Server(uvicorn.Config(create_app(store), host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.started
    port = srv.servers[0].sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"

    # Unauthenticated POST /mcp must be rejected with 401.
    unauth = httpx.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        timeout=5,
    )
    assert unauth.status_code == 401

    async def run():
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        auth_headers = {"Authorization": "Bearer mcp-secret"}
        async with httpx.AsyncClient(headers=auth_headers) as http_client:
            async with streamable_http_client(url, http_client=http_client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    r1 = await session.call_tool(
                        "remember",
                        {
                            "claim": "MCP alpha lifecycle.",
                            "tags": ["alpha"],
                            "source_agent": "pi",
                            "rationale": "mcp keeps rationale",
                            "project": "mcp-proj",
                        },
                    )
                    id1 = json.loads(r1.content[0].text)["id"]
                    r2 = await session.call_tool(
                        "remember",
                        {"claim": "MCP beta lifecycle.", "tags": ["beta"], "source_agent": "pi"},
                    )
                    id2 = json.loads(r2.content[0].text)["id"]

                    # In-place revise: tags update + status='rejected'.
                    rev = json.loads(
                        (
                            await session.call_tool(
                                "revise",
                                {"id": id1, "status": "rejected", "tags": ["alpha", "archived"]},
                            )
                        ).content[0].text
                    )
                    assert rev["created"] is False and rev["status"] == "rejected"
                    # MCP omitted rationale/project/source_agent must not clear them.
                    kept = json.loads(
                        (await session.call_tool("get", {"id": id1})).content[0].text
                    )
                    assert kept["rationale"] == "mcp keeps rationale"
                    assert kept["project"] == "mcp-proj"
                    assert kept["source_agent"] == "pi"

                    # Recall filters: default active only, include_superseded, tags, since.
                    active = json.loads(
                        (await session.call_tool("recall", {"query": "lifecycle"})).content[0].text
                    )["results"]
                    assert [h["id"] for h in active] == [id2]

                    with_old = json.loads(
                        (
                            await session.call_tool(
                                "recall",
                                {"query": "lifecycle", "include_superseded": True, "tags": ["archived"]},
                            )
                        ).content[0].text
                    )["results"]
                    assert [h["id"] for h in with_old] == [id1]

                    future = json.loads(
                        (
                            await session.call_tool(
                                "recall", {"query": "lifecycle", "since": "2099-01-01"}
                            )
                        ).content[0].text
                    )["results"]
                    assert future == []

                    # Forget removes the entry permanently.
                    fg = json.loads(
                        (await session.call_tool("forget", {"id": id2})).content[0].text
                    )
                    assert fg == {"forgotten": True}
                    miss = await session.call_tool("get", {"id": id2})
                    assert miss.is_error

    try:
        asyncio.run(run())
    finally:
        srv.should_exit = True
        thread.join(timeout=5)
