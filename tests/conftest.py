import hashlib

import pytest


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
