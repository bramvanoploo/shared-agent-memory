import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from memstore.embed import EmbedderClient, EmbedderError


class _StubHandler(BaseHTTPRequestHandler):
    mode = "ok"

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.mode == "500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"boom")
            return
        if self.mode == "slow":
            time.sleep(30)
            return
        if self.mode == "garbage":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"<html>not json</html>")
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"]
        if isinstance(texts, str):
            texts = [texts]
        if self.mode == "short":
            data = [{"embedding": [0.5, 0.5], "index": 0}]
        elif self.mode == "no-embedding":
            data = [{"index": i} for i in range(len(texts))]
        elif self.mode == "missing":
            payload = json.dumps({"foo": texts}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        elif self.mode == "nan":
            data = [{"embedding": [0.5, float("nan")], "index": i} for i in range(len(texts))]
        else:
            data = [{"embedding": [0.5, 0.5], "index": i} for i in range(len(texts))]
        payload = json.dumps({"data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _make_server(mode: str) -> ThreadingHTTPServer:
    handler = type(f"Handler_{mode}", (_StubHandler,), {"mode": mode})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def stub_url():
    srv = _make_server("ok")
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def client(stub_url):
    return EmbedderClient(stub_url, timeout=5.0)


def test_default_timeout_allows_idle_wake():
    assert EmbedderClient("http://127.0.0.1:8080").timeout == 30.0


def test_embed_returns_vectors(client):
    vecs = client.embed(["alpha", "beta"])
    assert vecs == [[0.5, 0.5], [0.5, 0.5]]
    assert client.embed_one("alpha") == [0.5, 0.5]


def test_embed_server_error_raises():
    srv = _make_server("500")
    client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=5.0)
    try:
        with pytest.raises(EmbedderError):
            client.embed(["alpha"])
    finally:
        srv.shutdown()


def test_embed_timeout_raises():
    srv = _make_server("slow")
    client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=0.5)
    start = time.monotonic()
    try:
        with pytest.raises(EmbedderError):
            client.embed(["alpha"])
        assert time.monotonic() - start < 3.0
    finally:
        srv.shutdown()


def test_embed_connection_refused_raises():
    client = EmbedderClient("http://127.0.0.1:1", timeout=1.0)
    with pytest.raises(EmbedderError):
        client.embed(["alpha"])


def test_embed_shape_mismatch_raises():
    srv = _make_server("short")
    client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=5.0)
    try:
        with pytest.raises(EmbedderError):
            client.embed(["alpha", "beta"])
    finally:
        srv.shutdown()


@pytest.mark.parametrize("mode", ["garbage", "nan", "missing", "no-embedding"])
def test_embed_malformed_responses_raise(mode):
    srv = _make_server(mode)
    client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=5.0)
    try:
        with pytest.raises(EmbedderError):
            client.embed(["alpha"])
    finally:
        srv.shutdown()


def test_build_store_wires_embedder(tmp_path, stub_url):
    from memstore.embed import build_store

    s = build_store(tmp_path / "x.db", dim=2, base_url=stub_url)
    try:
        s.remember("hi")
        assert s.recall("hi")
    finally:
        s.close()


def test_build_store_md_dir_passthrough(tmp_path, stub_url):
    from memstore.embed import build_store

    mir = tmp_path / "mir"
    s = build_store(tmp_path / "x.db", dim=2, base_url=stub_url, mirror_dir=mir)
    try:
        s.remember("hi")
        assert "hi" in (mir / "memory-md" / "decision" / "hi.md").read_text()
    finally:
        s.close()


def test_duplicate_indices_raise():
    # Stub returns duplicate index 0 for both texts; must not be silently accepted.
    class DupHandler(_StubHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            texts = body["input"]
            data = [{"embedding": [0.5, 0.5], "index": 0} for _ in texts]
            payload = json.dumps({"data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), DupHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=5.0)
        with pytest.raises(EmbedderError):
            client.embed(["alpha", "beta"])
    finally:
        srv.shutdown()


def test_embed_boolean_vector_raises():
    class BoolHandler(_StubHandler):
        def do_POST(self):
            payload = json.dumps({"data": [{"embedding": [0.5, True], "index": 0}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), BoolHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        client = EmbedderClient(f"http://127.0.0.1:{srv.server_address[1]}", timeout=5.0)
        with pytest.raises(EmbedderError):
            client.embed(["alpha"])
    finally:
        srv.shutdown()
