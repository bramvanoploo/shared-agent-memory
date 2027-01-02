"""Optional bearer-token auth: MEMORY_API_KEY env var, read when the app is built."""


def test_open_by_default(_client, monkeypatch):
    """No MEMORY_API_KEY: everything works without auth (the existing LAN behavior)."""
    monkeypatch.delenv("MEMORY_API_KEY", raising=False)
    c = _client()
    assert c.post("/api/remember", json={"claim": "open access."}).status_code == 200


def test_empty_key_means_open(_client, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "")
    c = _client()
    assert c.post("/api/remember", json={"claim": "empty key."}).status_code == 200


def test_key_required_when_set(_client, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = _client()
    # /health stays open so container healthchecks don't need the key
    assert c.get("/health").status_code == 200
    body = {"claim": "locked away."}
    assert c.post("/api/remember", json=body).status_code == 401
    r = c.post(
        "/api/remember", json=body, headers={"Authorization": "Bearer wrong"}
    )
    assert r.status_code == 401
    r = c.post("/api/remember", json=body, headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.json()["status"] == "active"


def test_key_guards_every_other_route(_client, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = _client()
    assert c.get("/api/export").status_code == 401
    assert c.get("/api/entry/1").status_code == 401
    assert c.post("/api/list", json={}).status_code == 401
    assert c.get("/api/stats").status_code == 401
    assert c.get("/api/backup").status_code == 401
    assert c.post("/api/recall", json={"query": "x"}).status_code == 401
    assert c.get("/api/facets").status_code == 401
    assert c.get("/mcp").status_code == 401


def test_api_key_allows_ui_shell_but_guards_facets_and_api(_client, monkeypatch, web_dir):
    assets_dir = web_dir / "assets"
    (assets_dir / "app-hash.js").write_text("// app")
    (assets_dir / "app-hash.css").write_text("body{}")

    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = _client()
    # Empty static UI shell and allowlisted assets load unauthenticated.
    for path in (
        "/",
        "/theme-bootstrap.js",
        "/splash-wave-grid.js",
        "/favicon.svg",
        "/assets/app-hash.js",
        "/assets/app-hash.css",
    ):
        assert c.get(path).status_code == 200, path
        assert c.head(path).status_code == 200, path
    # Non-GET on / and all /api/* stay locked.
    assert c.post("/", json={}).status_code == 401
    assert c.get("/api/facets").status_code == 401
    r = c.get("/api/facets", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and "total" in r.json()
