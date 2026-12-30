"""HTTP client for the OpenAI-compatible embedding endpoint (llama-server).

Stdlib only (urllib) — no third-party HTTP dependency in production code.
"""

import json
import math
import urllib.error
import urllib.request
from pathlib import Path


class EmbedderError(Exception):
    """The embedding endpoint failed, timed out, or returned garbage."""


class EmbedderClient:
    def __init__(
        self,
        base_url: str,
        model: str = "qwen3-embedding-0.6b",
        timeout: float = 10.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self.model, "input": texts}).encode()
        req = urllib.request.Request(
            f"{self.base_url}/v1/embeddings",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except (urllib.error.URLError, OSError) as e:
            # HTTPError (non-200) is a URLError subclass; covers refused, timeout, 5xx
            raise EmbedderError(f"embedder request failed: {e}") from e
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise EmbedderError(f"embedder returned invalid JSON: {e}") from e
        try:
            data = sorted(body["data"], key=lambda d: d["index"])
        except (KeyError, TypeError) as e:
            raise EmbedderError(f"embedder response malformed: {e}") from e
        if len(data) != len(texts):
            raise EmbedderError(
                f"embedder returned {len(data)} vectors for {len(texts)} texts"
            )
        try:
            indices = [d["index"] for d in data]
        except (KeyError, TypeError) as e:
            raise EmbedderError(f"embedder response malformed: {e}") from e
        if any(not isinstance(i, int) or isinstance(i, bool) for i in indices) or sorted(
            indices
        ) != list(range(len(texts))):
            raise EmbedderError("embedder returned duplicate or out-of-range indices")
        vectors = []
        for d in data:
            try:
                vec = d["embedding"]
            except (KeyError, TypeError) as e:
                raise EmbedderError(f"embedder response malformed: {e}") from e
            if not isinstance(vec, list) or not vec or not all(
                isinstance(x, (int, float)) and math.isfinite(x) for x in vec
            ):
                raise EmbedderError("embedder returned a malformed or non-finite vector")
            vectors.append(vec)
        return vectors

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]


def build_store(
    db_path: str | Path,
    dim: int = 1024,
    base_url: str = "http://127.0.0.1:8921",
    model: str = "qwen3-embedding-0.6b",
    timeout: float = 10.0,
    mirror_dir=None,
    mirror_format: str = "md",
):
    """Wire an EmbedderClient into a Store; service.main() passes env/config values."""
    from memstore.store import Store

    embed_fn = EmbedderClient(base_url, model=model, timeout=timeout).embed_one
    return Store(db_path, embed_fn, dim=dim, mirror_dir=mirror_dir, mirror_format=mirror_format)
