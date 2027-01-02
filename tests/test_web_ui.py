"""Tests for the web UI static routes, security headers, Origin checks, and extended API."""


def test_health_auth_required_flag(_client, monkeypatch):
    monkeypatch.delenv("MEMORY_API_KEY", raising=False)
    r_open = _client().get("/health")
    assert r_open.status_code == 200
    assert r_open.json()["auth_required"] is False

    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    r_locked = _client().get("/health")
    assert r_locked.status_code == 200
    assert r_locked.json()["auth_required"] is True


def test_api_list_sort_q_offset_total(store, monkeypatch, _client):
    calls = 0
    real_embed = store.embed

    def counting(text):
        nonlocal calls
        calls += 1
        return real_embed(text)

    monkeypatch.setattr(store, "embed", counting)

    id1 = store.remember("Alpha note.", kind="fact", project="zeta", tags=["t1"])["id"]
    id2 = store.remember("Beta note.", kind="decision", project="alpha", tags=["t2"])["id"]
    id3 = store.remember("Gamma alpha.", kind="note", rationale="extra alpha context")["id"]
    calls_before = calls

    c = _client()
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


def test_api_recall_extended_filters(_client, store):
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

    c = _client()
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


def test_api_facets(_client, store):
    store.remember(
        "Facet entry.",
        kind="decision",
        project="shared-agent-memory",
        source_agent="antigravity",
        source_host="mbp",
        source_os="macos",
        tags=["ui"],
    )
    r = _client().get("/api/facets")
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


def test_browser_same_origin_post_allowed_and_cross_origin_blocked(_client):
    c = _client(allowed_hosts=["192.168.1.50", "192.168.1.50:*", "localhost", "localhost:*"])
    r_ok = c.post("/api/list", json={}, headers={"Origin": "http://localhost:8787"})
    assert r_ok.status_code == 200

    c_lan = _client(
        base_url="http://192.168.1.50:8787",
        allowed_hosts=["192.168.1.50", "192.168.1.50:*"],
    )
    assert c_lan.post("/api/list", json={}, headers={"Origin": "http://192.168.1.50:8787"}).status_code == 200
    assert c_lan.post("/api/list", json={}, headers={"Origin": "https://192.168.1.50:8787"}).status_code == 200

    r_bad = c.post("/api/list", json={}, headers={"Origin": "https://evil.example"})
    assert r_bad.status_code == 403


def test_static_ui_routes_and_security_headers(_client, web_dir):
    assets_dir = web_dir / "assets"
    (assets_dir / "index-abc123.js").write_text("console.log('ok');")
    (assets_dir / "index-abc123.css").write_text("body{}")
    (assets_dir / "secret.py").write_text("nope")

    c = _client()
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "worker-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["cache-control"] == "no-cache"

    for path, expected_type in (
        ("/theme-bootstrap.js", "text/javascript"),
        ("/splash-wave-grid.js", "text/javascript"),
        ("/favicon.svg", "image/svg+xml"),
    ):
        pr = c.get(path)
        assert pr.status_code == 200, path
        assert pr.headers["content-type"].startswith(expected_type)
        assert pr.headers["cache-control"] == "no-cache"

    ar = c.get("/assets/index-abc123.js")
    assert ar.status_code == 200
    assert ar.headers["content-type"].startswith("text/javascript")
    assert "immutable" in ar.headers["cache-control"]

    ac = c.get("/assets/index-abc123.css")
    assert ac.status_code == 200
    assert ac.headers["content-type"].startswith("text/css")

    rh = c.head("/")
    assert rh.status_code == 200 and rh.content == b""
    assert rh.headers["content-length"] == str(len(c.get("/").content))

    assert c.get("/assets/secret.py").status_code == 404
    assert c.get("/assets/nonexistent.js").status_code == 404
    assert c.get("/assets/../index.html").status_code == 404
    assert c.get("/assets/..%2findex.html").status_code == 404


def test_api_revise_clear_semantics_and_source_agent(_client):
    c = _client()
    rid = c.post(
        "/api/remember",
        json={
            "claim": "REST clear me.",
            "rationale": "old why",
            "project": "proj-a",
            "source_agent": "opencode",
        },
    ).json()["id"]

    # Omitted fields are inherited.
    r0 = c.post("/api/revise", json={"id": rid, "tags": ["kept"]})
    assert r0.status_code == 200 and r0.json()["created"] is False
    e0 = c.get(f"/api/entry/{rid}").json()
    assert e0["rationale"] == "old why" and e0["project"] == "proj-a"

    # Explicit null rationale clears -> successor with rationale None.
    r1 = c.post("/api/revise", json={"id": rid, "rationale": None})
    assert r1.status_code == 200 and r1.json()["created"] is True
    sid = r1.json()["id"]
    e1 = c.get(f"/api/entry/{sid}").json()
    assert e1["rationale"] is None and e1["project"] == "proj-a"

    # Explicit null project clears in place when the claim is unchanged.
    r2 = c.post("/api/revise", json={"id": sid, "project": None})
    assert r2.status_code == 200 and r2.json()["created"] is False
    assert c.get(f"/api/entry/{sid}").json()["project"] is None

    # Empty/whitespace strings also clear.
    r3 = c.post("/api/revise", json={"id": sid, "rationale": "new why"})
    assert r3.status_code == 200 and r3.json()["created"] is True
    r4 = c.post("/api/revise", json={"id": r3.json()["id"], "rationale": "   "})
    assert r4.status_code == 200 and r4.json()["created"] is True
    assert c.get(f"/api/entry/{r4.json()['id']}").json()["rationale"] is None

    pid = c.post(
        "/api/remember", json={"claim": "REST clear project.", "project": "proj-b"}
    ).json()["id"]
    rp = c.post("/api/revise", json={"id": pid, "project": "  "})
    assert rp.status_code == 200 and rp.json()["created"] is False
    assert c.get(f"/api/entry/{pid}").json()["project"] is None

    # source_agent updates in place; omitted/null leaves it unchanged.
    rid2 = r4.json()["id"]
    r5 = c.post("/api/revise", json={"id": rid2, "source_agent": "pi"})
    assert r5.status_code == 200 and r5.json()["created"] is False
    assert c.get(f"/api/entry/{rid2}").json()["source_agent"] == "pi"
    r6 = c.post("/api/revise", json={"id": rid2, "source_agent": None, "tags": ["x"]})
    assert r6.status_code == 200
    assert c.get(f"/api/entry/{rid2}").json()["source_agent"] == "pi"


def test_api_revise_reject_preserves_source_agent(_client):
    c = _client()
    rid = c.post(
        "/api/remember",
        json={"claim": "Reject me.", "rationale": "original", "source_agent": "opencode"},
    ).json()["id"]
    r = c.post("/api/revise", json={"id": rid, "status": "rejected"})
    assert r.status_code == 200
    e = c.get(f"/api/entry/{rid}").json()
    assert e["status"] == "rejected"
    assert e["source_agent"] == "opencode"
    assert e["rationale"] == "original"


def test_api_revise_status_with_cleared_rationale_is_400(_client):
    c = _client()
    rid = c.post("/api/remember", json={"claim": "Locked rationale.", "rationale": "why"}).json()[
        "id"
    ]
    for body in (
        {"id": rid, "status": "rejected", "rationale": None},
        {"id": rid, "status": "rejected", "rationale": "   "},
    ):
        r = c.post("/api/revise", json=body)
        assert r.status_code == 400, body
    # Status-only revise is still allowed.
    ok = c.post("/api/revise", json={"id": rid, "status": "rejected"})
    assert ok.status_code == 200


def test_api_recall_offset(_client, store):
    c = _client()
    for i in range(5):
        store.remember(f"offset probe entry {i}.")
    full = c.post("/api/recall", json={"query": "offset probe", "limit": 10}).json()
    assert "total" not in full
    full_ids = [e["id"] for e in full["results"]]
    assert len(full_ids) == 5

    page = c.post("/api/recall", json={"query": "offset probe", "limit": 2, "offset": 2}).json()
    assert "total" not in page
    assert [e["id"] for e in page["results"]] == full_ids[2:4]

    beyond = c.post("/api/recall", json={"query": "offset probe", "limit": 2, "offset": 99}).json()
    assert beyond == {"results": []}

    for bad in (-1, True, "1", 1.5):
        assert (
            c.post("/api/recall", json={"query": "offset probe", "offset": bad}).status_code
            == 400
        )


def test_unbuilt_ui_returns_503(_client, tmp_path, monkeypatch):
    import memstore.service as svc

    monkeypatch.setattr(svc, "_WEB_DIR", tmp_path / "missing")
    r = _client().get("/")
    assert r.status_code == 503
    assert "pnpm --dir web build" in r.json()["error"]
