import hashlib

import pytest
from starlette.testclient import TestClient


class FakeEmbed:
    """Deterministic 8-dim: planted strings get orthogonal vectors; others hash-based."""

    PLANTED = {
        "homelab memory": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "kitchen sink": [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "recall probe": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }

    def __call__(self, text: str) -> list[float]:
        if text in self.PLANTED:
            return self.PLANTED[text]
        h = hashlib.sha256(text.encode()).digest()
        return [(b / 255.0) for b in h[:8]]


@pytest.fixture
def store(tmp_path):
    from memstore.store import Store

    s = Store(tmp_path / "test.db", FakeEmbed(), dim=8)
    yield s
    s.close()


@pytest.fixture
def _client(store):
    from memstore.service import create_app

    def make(*, base_url="http://localhost", **kwargs):
        return TestClient(create_app(store, **kwargs), base_url=base_url)

    return make


@pytest.fixture
def web_dir(tmp_path, monkeypatch):
    import memstore.service as svc

    web = tmp_path / "web"
    assets = web / "assets"
    assets.mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><html><body>ok</body></html>")
    (web / "theme-bootstrap.js").write_text("// theme")
    (web / "splash-wave-grid.js").write_text("// wave")
    (web / "favicon.svg").write_text("<svg></svg>")
    monkeypatch.setattr(svc, "_WEB_DIR", web)
    return web
