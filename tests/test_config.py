"""Config loading: optional TOML file, env overrides, loopback-only default."""

import pytest
from starlette.testclient import TestClient


def test_default_hosts_are_loopback_only(store):
    from memstore.service import create_app

    app = create_app(store)
    assert TestClient(app, base_url="http://localhost").get("/health").status_code == 200
    # The old NAS-specific default must not be allowed for strangers.
    r = TestClient(app, base_url="http://10.0.0.200").get("/health")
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
