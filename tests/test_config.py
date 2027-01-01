"""Config loading: optional TOML file, env overrides, loopback-only default."""

import pytest
from starlette.testclient import TestClient


def test_default_hosts_are_loopback_only(store):
    from memstore.service import create_app

    app = create_app(store)
    assert TestClient(app, base_url="http://localhost").get("/health").status_code == 200
    # A stranger's Host must not pass the loopback-only default.
    r = TestClient(app, base_url="http://192.168.1.50").get("/health")
    assert r.status_code == 421


def test_create_app_allowed_hosts_param(store):
    from memstore.service import create_app

    app = create_app(store, allowed_hosts=["example.com", "example.com:*"])
    c = TestClient(app, base_url="http://example.com")
    assert c.get("/health").status_code == 200
    # Loopback is no longer allowed when an explicit list is given.
    assert TestClient(app, base_url="http://localhost").get("/health").status_code == 421


def test_load_config_missing_file_is_empty(tmp_path, monkeypatch):
    from memstore import service

    monkeypatch.setenv("MEMORY_CONFIG", str(tmp_path / "nope.toml"))
    assert service._load_config() == {}


def test_config_file_and_env_override(tmp_path, monkeypatch):
    from memstore import service

    cfg = tmp_path / "config.toml"
    cfg.write_text('port = 9000\nembed_dim = 512\n')
    monkeypatch.setenv("MEMORY_CONFIG", str(cfg))
    loaded = service._load_config()
    assert loaded["port"] == 9000 and loaded["embed_dim"] == 512
    # File value wins over default ...
    assert service._setting(loaded, "MEMORY_PORT", "port", int, 8787) == 9000
    # ... env wins over file ...
    monkeypatch.setenv("MEMORY_PORT", "8000")
    assert service._setting(loaded, "MEMORY_PORT", "port", int, 8787) == 8000
    # ... and default applies when neither is set.
    monkeypatch.delenv("MEMORY_PORT")
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "x.db"))
    assert service._setting(loaded, "MEMORY_PORT", "port", int, 8787) == 9000
    assert service._setting(loaded, "MEMORY_DB", "db_path", str, "memory.db") == str(tmp_path / "x.db")


def test_invalid_config_value_exits(tmp_path, monkeypatch):
    from memstore import service

    cfg = tmp_path / "config.toml"
    cfg.write_text('port = "not-a-port"\n')
    monkeypatch.setenv("MEMORY_CONFIG", str(cfg))
    with pytest.raises(SystemExit):
        service._setting(service._load_config(), "MEMORY_PORT", "port", int, 8787)


def test_allowed_hosts_env_adds_to_loopback(monkeypatch):
    """MEMORY_ALLOWED_HOSTS adds hosts, it does not replace the loopback
    default: the container healthcheck, bin/sam and selfcheck all call
    127.0.0.1/localhost."""
    from memstore import service

    monkeypatch.setenv("MEMORY_ALLOWED_HOSTS", "192.168.1.50,192.168.1.50:*")
    hosts = service._allowed_hosts({})
    assert "192.168.1.50" in hosts and "192.168.1.50:*" in hosts
    assert "127.0.0.1" in hosts and "localhost" in hosts
    # The TOML path merges the same way.
    monkeypatch.delenv("MEMORY_ALLOWED_HOSTS")
    hosts = service._allowed_hosts({"allowed_hosts": ["192.168.1.50"]})
    assert "192.168.1.50" in hosts and "127.0.0.1" in hosts


def test_lan_allowlist_still_passes_local_healthcheck(store, monkeypatch):
    """With a compose-style LAN-only MEMORY_ALLOWED_HOSTS, the healthcheck's
    Host: localhost must not get a 421; a stranger host still does."""
    from memstore import service

    monkeypatch.setenv("MEMORY_ALLOWED_HOSTS", "192.168.1.50,192.168.1.50:*")
    app = service.create_app(store, allowed_hosts=service._allowed_hosts({}))
    assert TestClient(app, base_url="http://localhost:8787").get("/health").status_code == 200
    assert TestClient(app, base_url="http://evil.example.com").get("/health").status_code == 421
