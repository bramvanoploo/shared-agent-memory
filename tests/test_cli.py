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


def test_cli_revise_preserves_omitted_rationale_and_project(server_url):
    r = mem(
        [
            "remember",
            "--claim",
            "keep fields.",
            "--rationale",
            "original why",
            "--project",
            "proj-cli",
        ],
        server_url,
    )
    assert r.returncode == 0, r.stderr
    eid = re.search(r"#(\d+)", r.stdout).group(1)
    r2 = mem(["revise", eid, "--claim", "keep fields revised.", "--agent", "test"], server_url)
    assert r2.returncode == 0, r2.stderr
    new_id = re.search(r"#(\d+)", r2.stdout).group(1)
    show = mem(["show", new_id], server_url)
    assert show.returncode == 0, show.stderr
    assert "rationale: original why" in show.stdout
    assert "project: proj-cli" in show.stdout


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


def test_cli_show_list_stats_backup(server_url, tmp_path):
    import sqlite3

    r1 = mem(
        ["remember", "--claim", "First CLI claim.", "--kind", "fact", "--tags", "cli", "--agent", "pi"],
        server_url,
    )
    assert r1.returncode == 0, r1.stderr
    id1 = re.search(r"#(\d+)", r1.stdout).group(1)
    r2 = mem(["revise", id1, "--claim", "Second CLI claim.", "--agent", "opencode"], server_url)
    assert r2.returncode == 0, r2.stderr
    id2 = re.search(r"#(\d+)", r2.stdout).group(1)

    rs = mem(["show", id2, "--chain"], server_url)
    assert rs.returncode == 0, rs.stderr
    assert "Second CLI claim." in rs.stdout and "chain:" in rs.stdout and "First CLI claim." in rs.stdout

    rl = mem(["list", "--status", "all", "--tags", "cli"], server_url)
    assert rl.returncode == 0, rl.stderr
    assert "Second CLI claim." in rl.stdout and "First CLI claim." in rl.stdout

    rst = mem(["stats"], server_url)
    assert rst.returncode == 0, rst.stderr
    assert "total: 2" in rst.stdout and "active=1" in rst.stdout

    bk = tmp_path / "cli-backup.db"
    rb = mem(["backup", str(bk)], server_url)
    assert rb.returncode == 0, rb.stderr
    assert bk.exists()
    con = sqlite3.connect(str(bk))
    try:
        assert con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 2
    finally:
        con.close()


def test_cli_provenance_autodetect_and_overrides(server_url):
    import socket

    # Auto-detected host & OS via X-Memory-* headers.
    r1 = mem(["remember", "--claim", "Auto-detected system."], server_url)
    assert r1.returncode == 0, r1.stderr
    id1 = re.search(r"#(\d+)", r1.stdout).group(1)
    sh1 = mem(["show", id1], server_url)
    assert sh1.returncode == 0, sh1.stderr
    assert f"host: {socket.gethostname()}" in sh1.stdout
    assert "os: " in sh1.stdout

    # Explicit CLI flags override auto-detection (use an OS distinct from macOS/Linux/Windows CI runners).
    r2 = mem(
        [
            "remember",
            "--claim",
            "Explicit system.",
            "--host",
            "custom-box",
            "--os",
            "freebsd",
            "--os-version",
            "FreeBSD 14.2",
            "--project",
            "shared-agent-memory",
        ],
        server_url,
    )
    assert r2.returncode == 0, r2.stderr
    id2 = re.search(r"#(\d+)", r2.stdout).group(1)
    sh2 = mem(["show", id2], server_url)
    assert "host: custom-box" in sh2.stdout
    assert "os: freebsd (FreeBSD 14.2)" in sh2.stdout
    assert "project: shared-agent-memory" in sh2.stdout

    # list and recall filter by --project
    rl = mem(["list", "--host", "custom-box", "--os", "freebsd", "--project", "shared-agent-memory"], server_url)
    assert rl.returncode == 0, rl.stderr
    assert "Explicit system." in rl.stdout and "Auto-detected system." not in rl.stdout
    rr = mem(["recall", "system", "--project", "shared-agent-memory"], server_url)
    assert rr.returncode == 0, rr.stderr
    assert "Explicit system." in rr.stdout and "Auto-detected system." not in rr.stdout

    # stats prints by host / by os / by project
    rst = mem(["stats"], server_url)
    assert rst.returncode == 0, rst.stderr
    assert "by host:" in rst.stdout and "custom-box=1" in rst.stdout
    assert "by os:" in rst.stdout and "freebsd=1" in rst.stdout
    assert "by project:" in rst.stdout and "shared-agent-memory=1" in rst.stdout


def test_cli_os_detection_cross_platform(monkeypatch, tmp_path):
    """Unit-test memstore.cli's OS and OS-version detection across macOS, Linux, and Windows."""
    from memstore import cli as mod

    # macOS
    monkeypatch.setattr(mod.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(mod.platform, "mac_ver", lambda: ("15.3.1", ("", "", ""), "arm64"))
    assert mod._detect_os() == "macos"
    assert mod._detect_os_version() == "macOS 15.3.1"

    # Linux with PRETTY_NAME in /etc/os-release
    monkeypatch.setattr(mod.platform, "system", lambda: "Linux")
    os_rel = tmp_path / "os-release"
    os_rel.write_text('NAME="Ubuntu"\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\n')
    real_open = open
    monkeypatch.setattr(
        "builtins.open",
        lambda path, *a, **kw: real_open(os_rel if path == "/etc/os-release" else path, *a, **kw),
    )
    assert mod._detect_os() == "linux"
    assert mod._detect_os_version() == "Ubuntu 24.04.1 LTS"

    # Linux with NAME + VERSION_ID (no PRETTY_NAME)
    os_rel.write_text('NAME="Alpine Linux"\nVERSION_ID="3.21"\n')
    assert mod._detect_os_version() == "Alpine Linux 3.21"

    # Linux fallback when /etc/os-release is unreadable
    def fail_open(path, *a, **kw):
        if path == "/etc/os-release":
            raise OSError("not found")
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", fail_open)
    monkeypatch.setattr(mod.platform, "release", lambda: "6.8.0-generic")
    assert mod._detect_os_version() == "Linux 6.8.0-generic"

    # Windows
    monkeypatch.setattr(mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(mod.platform, "release", lambda: "11")
    monkeypatch.setattr(mod.platform, "version", lambda: "10.0.26100")
    assert mod._detect_os() == "windows"
    assert mod._detect_os_version() == "Windows 11 (10.0.26100)"
