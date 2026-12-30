import os
import re
import subprocess
import sys
import threading
import time

import pytest

CLI = os.path.join(os.path.dirname(__file__), "..", "bin", "mem")


def _serve(store):
    """Real uvicorn server on an ephemeral port; returns (server, thread, url)."""
    import uvicorn

    from memstore.service import create_app

    srv = uvicorn.Server(
        uvicorn.Config(create_app(store), host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert srv.started
    port = srv.servers[0].sockets[0].getsockname()[1]
    return srv, thread, f"http://127.0.0.1:{port}"


@pytest.fixture
def server_url(store):
    srv, thread, url = _serve(store)
    yield url
    srv.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def keyed_url(store, monkeypatch):
    """server_url, but the service is built with MEMORY_API_KEY set."""
    monkeypatch.setenv("MEMORY_API_KEY", "s3cret")
    srv, thread, url = _serve(store)
    yield url
    srv.should_exit = True
    thread.join(timeout=5)


def mem(args, url):
    env = {**os.environ, "MEMORY_URL": url}
    return subprocess.run(
        [sys.executable, CLI, *args], env=env, capture_output=True, text=True, timeout=30
    )


def test_cli_remember_recall(server_url):
    r = mem(
        ["remember", "--claim", "CLI roundtrip works.", "--agent", "test", "--tags", "cli"],
        server_url,
    )
    assert r.returncode == 0, r.stderr
    assert "remembered #" in r.stdout
    r2 = mem(["recall", "CLI roundtrip"], server_url)
    assert r2.returncode == 0
    assert "[#" in r2.stdout and "CLI roundtrip works." in r2.stdout


def test_cli_forget(server_url):
    r = mem(["remember", "--claim", "to be forgotten."], server_url)
    eid = re.search(r"#(\d+)", r.stdout).group(1)
    assert mem(["forget", eid], server_url).returncode == 0
    r3 = mem(["recall", "to be forgotten"], server_url)
    assert "to be forgotten." not in r3.stdout


def test_cli_revise(server_url):
    r = mem(["remember", "--claim", "original wording."], server_url)
    eid = re.search(r"#(\d+)", r.stdout).group(1)
    r2 = mem(["revise", eid, "--claim", "revised wording.", "--agent", "test"], server_url)
    assert r2.returncode == 0, r2.stderr
    r3 = mem(["recall", "revised wording", "--all"], server_url)
    assert "revised wording." in r3.stdout


def test_cli_export(server_url, tmp_path):
    mem(["remember", "--claim", "exported claim."], server_url)
    out = tmp_path / "m.md"
    r = mem(["export", str(out)], server_url)
    assert r.returncode == 0, r.stderr
    assert "exported claim." in out.read_text()


def test_cli_connection_refused():
    r = mem(["recall", "anything"], "http://127.0.0.1:1")
    assert r.returncode == 1
    assert len(r.stderr.strip().splitlines()) == 1  # one-line message
    assert r.stderr.startswith("mem:")


def test_cli_export_unwritable_path(server_url, tmp_path):
    r = mem(["export", str(tmp_path / "no-such-dir" / "m.md")], server_url)
    assert r.returncode == 1
    assert len(r.stderr.strip().splitlines()) == 1
    assert r.stderr.startswith("mem:") and "cannot write" in r.stderr


def test_cli_non_json_response_fails_one_line():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class HtmlHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>gateway error page</html>")

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), HtmlHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        r = mem(["recall", "anything"], url)
        assert r.returncode == 1
        assert len(r.stderr.strip().splitlines()) == 1
        assert r.stderr.startswith("mem:")
    finally:
        srv.shutdown()


def test_cli_api_key(keyed_url):
    """Service built with MEMORY_API_KEY: the CLI must send it as a Bearer token."""

    def run_cli(extra_env=None):
        # keyed_url's monkeypatch put MEMORY_API_KEY in os.environ; strip it for
        # the no-key case so the subprocess really sends no Authorization header.
        env = {k: v for k, v in os.environ.items() if k != "MEMORY_API_KEY"}
        env["MEMORY_URL"] = keyed_url
        env.update(extra_env or {})
        return subprocess.run(
            [sys.executable, CLI, "remember", "--claim", "keyed write."],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    r = run_cli()
    assert r.returncode == 1 and "401" in r.stderr
    r = run_cli({"MEMORY_API_KEY": "s3cret"})
    assert r.returncode == 0 and "remembered #" in r.stdout
