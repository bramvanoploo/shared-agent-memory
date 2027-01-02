"""Tests for the read-only web UI routes, security headers, Origin checks, and extended API."""

from starlette.testclient import TestClient


def _client(store, **kwargs):
    from memstore.service import create_app

    return TestClient(create_app(store, **kwargs), base_url="http://localhost")


def test_api_list_sort_q_offset_total(tmp_path):
    from memstore.service import create_app
    from memstore.store import Store

    calls = 0

    def embed(text):
        nonlocal calls
        calls += 1
        return [0.1] * 8

    s = Store(tmp_path / "api_list.db", embed, dim=8)
    try:
        id1 = s.remember("Alpha note.", kind="fact", project="zeta", tags=["t1"])["id"]
        id2 = s.remember("Beta note.", kind="decision", project="alpha", tags=["t2"])["id"]
        id3 = s.remember("Gamma alpha.", kind="note", rationale="extra alpha context")["id"]
        calls_before = calls

        c = TestClient(create_app(s), base_url="http://localhost")
        r = c.post("/api/list", json={"limit": 2, "offset": 0, "sort": "id_asc"})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 3
        assert body["next_cursor"] is None
        assert [e["id"] for e in body["results"]] == [id1, id2]

        r2 = c.post("/api/list", json={"limit": 2, "offset": 2, "sort": "id_asc"})
        assert r2.status_code == 200
        assert r2.json()["total"] == 3
        assert [e["id"] for e in r2.json()["results"]] == [id3]

        # Keyword search via FTS5 never calls the embedder.
        rq = c.post("/api/list", json={"q": "alpha", "sort": "relevance"})
        assert rq.status_code == 200
        assert calls == calls_before
        assert rq.json()["total"] == 2
        assert rq.json()["next_cursor"] is None
        assert {e["id"] for e in rq.json()["results"]} == {id1, id3}

        # Default cursor pagination still works and includes total.
        rc = c.post("/api/list", json={"limit": 2})
        assert rc.status_code == 200
        assert rc.json()["total"] == 3
        assert rc.json()["next_cursor"] is not None

        # Invalid arguments return 400.
        for bad in (
            {"sort": "nope"},
            {"sort": 123},
            {"sort": "relevance"},
            {"offset": -1},
            {"offset": True},
            {"q": 123},
            {"cursor": {"created_at": "2026-01-01T00:00:00+00:00", "id": 1}, "offset": 1},
            {"cursor": {"created_at": "2026-01-01T00:00:00+00:00", "id": 1}, "sort": "id_asc"},
            {"cursor": {"created_at": "2026-01-01T00:00:00+00:00", "id": 1}, "q": "alpha"},
        ):
            assert c.post("/api/list", json=bad).status_code == 400, f"expected 400 for {bad}"
    finally:
        s.close()


def test_api_recall_extended_filters(store):
    r1 = store.remember(
        "Browser filter alpha.",
        kind="decision",
        source_agent="opencode",
        source_host="nas",
        source_os="linux",
        project="proj-a",
    )["id"]
    r2 = store.remember(
        "Browser filter beta.",
        kind="fact",
        source_agent="antigravity",
        source_host="mbp",
        source_os="macos",
        project="proj-b",
    )["id"]
    store.revise(r2, status="rejected")

    c = _client(store)
    res = c.post(
        "/api/recall",
        json={
            "query": "Browser filter",
            "kind": "fact",
            "source_agent": "antigravity",
            "source_host": "mbp",
            "source_os": "macos",
            "status": "rejected",
        },
    )
    assert res.status_code == 200
    assert [e["id"] for e in res.json()["results"]] == [r2]

    res_active = c.post("/api/recall", json={"query": "Browser filter", "status": "active"})
    assert res_active.status_code == 200
    assert [e["id"] for e in res_active.json()["results"]] == [r1]

    assert c.post("/api/recall", json={"query": "x", "status": "invalid"}).status_code == 400
    assert c.post("/api/recall", json={"query": "x", "status": 123}).status_code == 400


def test_api_facets(store):
    store.remember(
        "Facet entry.",
        kind="decision",
        project="shared-agent-memory",
        source_agent="antigravity",
        source_host="mbp",
        source_os="macos",
        tags=["ui"],
    )
    r = _client(store).get("/api/facets")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["by_status"] == {"active": 1}
    assert body["kinds"] == [{"value": "decision", "count": 1}]
    assert body["projects"] == [{"value": "shared-agent-memory", "count": 1}]
    assert body["agents"] == [{"value": "antigravity", "count": 1}]
    assert body["hosts"] == [{"value": "mbp", "count": 1}]
    assert body["os"] == [{"value": "macos", "count": 1}]
    assert body["tags"] == [{"value": "ui", "count": 1}]


def test_browser_same_origin_post_allowed_and_cross_origin_blocked(store):
    c = _client(store, allowed_hosts=["192.168.1.50", "192.168.1.50:*", "localhost", "localhost:*"])
    # Same-origin loopback POST succeeds.
    r_ok = c.post("/api/list", json={}, headers={"Origin": "http://localhost:8787"})
    assert r_ok.status_code == 200

    # Same-origin LAN host POST succeeds.
    c_lan = TestClient(
        __import__("memstore.service", fromlist=["create_app"]).create_app(
            store, allowed_hosts=["192.168.1.50", "192.168.1.50:*"]
        ),
        base_url="http://192.168.1.50:8787",
    )
    assert c_lan.post("/api/list", json={}, headers={"Origin": "http://192.168.1.50:8787"}).status_code == 200
    assert c_lan.post("/api/list", json={}, headers={"Origin": "https://192.168.1.50:8787"}).status_code == 200

    # Cross-origin POST is rejected with 403.
    r_bad = c.post("/api/list", json={}, headers={"Origin": "https://evil.example"})
    assert r_bad.status_code == 403


def test_static_ui_routes_and_security_headers(store):
    c = _client(store)
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "require-trusted-types-for 'script'" in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["cache-control"] == "no-cache"

    for name, expected_type in (
        ("app.css", "text/css"),
        ("app.js", "text/javascript"),
        ("theme-init.js", "text/javascript"),
        ("favicon.svg", "image/svg+xml"),
    ):
        ar = c.get(f"/assets/{name}")
        assert ar.status_code == 200, name
        assert ar.headers["content-type"].startswith(expected_type)
        assert ar.headers["x-content-type-options"] == "nosniff"

    # HEAD returns 200 with empty body.
    rh = c.head("/")
    assert rh.status_code == 200 and rh.content == b""

    # Non-whitelisted assets and traversal attempts return 404.
    assert c.get("/assets/nonexistent.js").status_code == 404
    assert c.get("/assets/../service.py").status_code == 404
    assert c.get("/assets/..%2fservice.py").status_code == 404
