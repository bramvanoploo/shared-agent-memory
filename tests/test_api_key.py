"""Optional bearer-token auth: MEMORY_API_KEY env var, read when the app is built."""

from starlette.testclient import TestClient


def client(store, **kwargs):
    from memstore.service import create_app

    return TestClient(create_app(store, **kwargs), base_url="http://localhost")


def test_open_by_default(store, monkeypatch):
    """No MEMORY_API_KEY: everything works without auth (the existing LAN behavior)."""
    monkeypatch.delenv("MEMORY_API_KEY", raising=False)
    c = client(store)
    assert c.post("/api/remember", json={"claim": "open access."}).status_code == 200


def test_empty_key_means_open(store, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "")
    c = client(store)
    assert c.post("/api/remember", json={"claim": "empty key."}).status_code == 200


def test_key_required_when_set(store, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = client(store)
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


def test_key_guards_every_other_route(store, monkeypatch):
    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = client(store)
    assert c.get("/api/export").status_code == 401
    assert c.get("/api/entry/1").status_code == 401
    assert c.post("/api/list", json={}).status_code == 401
    assert c.get("/api/stats").status_code == 401
    assert c.get("/api/backup").status_code == 401
    assert c.post("/api/recall", json={"query": "x"}).status_code == 401
    assert c.get("/api/facets").status_code == 401
    assert c.get("/mcp").status_code == 401


def test_api_key_allows_ui_shell_but_guards_facets_and_api(store, monkeypatch, tmp_path):
    import memstore.service as svc

    web_dir = tmp_path / "web"
    assets_dir = web_dir / "assets"
    assets_dir.mkdir(parents=True)
    (web_dir / "index.html").write_text("<html></html>")
    (web_dir / "theme-bootstrap.js").write_text("// theme")
    (web_dir / "splash-wave-grid.js").write_text("// wave")
    (web_dir / "favicon.svg").write_text("<svg></svg>")
    (assets_dir / "app-hash.js").write_text("// app")
    (assets_dir / "app-hash.css").write_text("body{}")
    monkeypatch.setattr(svc, "_WEB_DIR", web_dir)

    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    c = client(store)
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