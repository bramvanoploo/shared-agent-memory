"""Full-stack hermetic E2E tests.

Spawns the real `python -m memstore.service` subprocess configured via a real
TOML file and `MEMORY_API_KEY`, wired to a local stub `/v1/embeddings` HTTP
server. Exercises authenticated streamable-HTTP MCP, REST, `bin/mem` CLI,
markdown/JSON mirrors, online backup, restart persistence, and `reembed`
dimension migration.
"""

import asyncio
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

CLI = os.path.join(os.path.dirname(__file__), "..", "bin", "mem")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_stub_embedder(dim_box: dict[str, int]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            texts = body["input"]
            if isinstance(texts, str):
                texts = [texts]
            dim = dim_box["dim"]
            data = []
            for idx, text in enumerate(texts):
                h = hashlib.sha256(text.encode()).digest()
                vec = [((h[i % len(h)] + 1) / 256.0) for i in range(dim)]
                data.append({"embedding": vec, "index": idx})
            payload = json.dumps({"data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _start_service(config_path, port: int, api_key: str):
    env = {
        **os.environ,
        "MEMORY_CONFIG": str(config_path),
        "MEMORY_API_KEY": api_key,
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "memstore.service"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=5)
            raise RuntimeError(
                f"memstore.service exited early ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}"
            )
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                return proc, base_url
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    proc.terminate()
    out, err = proc.communicate(timeout=5)
    raise RuntimeError(f"memstore.service did not become healthy:\nSTDOUT:\n{out}\nSTDERR:\n{err}")


def _stop_service(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _write_config(path, *, db_path, embed_url: str, dim: int, mirror_dir, port: int) -> None:
    path.write_text(
        f'db_path = "{db_path}"\n'
        f'embed_url = "{embed_url}"\n'
        f'embed_model = "stub-embed"\n'
        f"embed_dim = {dim}\n"
        f'mirror_dir = "{mirror_dir}"\n'
        f'mirror_format = "both"\n'
        f"port = {port}\n",
        encoding="utf-8",
    )


def test_e2e_full_lifecycle_mcp_rest_cli_restart_and_reembed(tmp_path):
    dim_box = {"dim": 8}
    embed_srv, embed_url = _start_stub_embedder(dim_box)
    db_path = tmp_path / "memory.db"
    mirror_dir = tmp_path / "mirrors"
    cfg_path = tmp_path / "config.toml"
    api_key = "e2e-secret-token"
    port = _free_port()
    _write_config(
        cfg_path,
        db_path=db_path,
        embed_url=embed_url,
        dim=8,
        mirror_dir=mirror_dir,
        port=port,
    )

    proc = None
    try:
        proc, base_url = _start_service(cfg_path, port, api_key)

        # 1. Authenticated streamable-HTTP MCP write with X-Memory-* provenance headers.
        async def mcp_step() -> int:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client

            headers = {
                "Authorization": f"Bearer {api_key}",
                "X-Memory-Agent": "antigravity",
                "X-Memory-Host": "e2e-mac",
                "X-Memory-OS": "macos",
                "X-Memory-OS-Version": "macOS 15.3",
            }
            async with httpx.AsyncClient(headers=headers) as http_client:
                async with streamable_http_client(
                    f"{base_url}/mcp", http_client=http_client
                ) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        res = await session.call_tool(
                            "remember",
                            {
                                "claim": "Deploy memory service on LAN port 8787.",
                                "rationale": "Shared across workstation and laptop.",
                                "tags": ["e2e", "ops"],
                            },
                        )
                        assert not res.is_error
                        created = json.loads(res.content[0].text)
                        entry = json.loads(
                            (
                                await session.call_tool("get", {"id": created["id"]})
                            ).content[0].text
                        )
                        assert entry["source_agent"] == "antigravity"
                        assert entry["source_host"] == "e2e-mac"
                        assert entry["source_os"] == "macos"
                        assert entry["source_os_version"] == "macOS 15.3"
                        return created["id"]

        id1 = asyncio.run(mcp_step())

        # 2. REST API: unauthenticated rejected, authenticated recall + revise succeeds.
        assert httpx.get(f"{base_url}/health", timeout=5).json() == {
            "ok": True,
            "entries": 1,
            "auth_required": True,
        }
        assert httpx.post(f"{base_url}/api/recall", json={"query": "8787"}, timeout=5).status_code == 401

        auth_hdrs = {
            "Authorization": f"Bearer {api_key}",
            "X-Memory-Agent": "opencode",
            "X-Memory-Host": "e2e-linux",
            "X-Memory-OS": "linux",
            "X-Memory-OS-Version": "Ubuntu 24.04",
        }
        rec = httpx.post(
            f"{base_url}/api/recall",
            json={"query": "LAN port 8787"},
            headers=auth_hdrs,
            timeout=5,
        )
        assert rec.status_code == 200
        assert [h["id"] for h in rec.json()["results"]] == [id1]

        rev = httpx.post(
            f"{base_url}/api/revise",
            json={
                "id": id1,
                "claim": "Deploy memory service on LAN port 8787 behind API key.",
                "rationale": "Protect write endpoints on shared LAN.",
            },
            headers=auth_hdrs,
            timeout=5,
        )
        assert rev.status_code == 200 and rev.json()["created"] is True
        id2 = rev.json()["id"]

        # 3. Real `bin/mem` CLI against the running service.
        cli_env = {**os.environ, "MEMORY_URL": base_url, "MEMORY_API_KEY": api_key}

        def run_cli(*args):
            return subprocess.run(
                [sys.executable, CLI, *args],
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=30,
            )

        r_cli = run_cli(
            "remember",
            "--claim",
            "CLI entry from FreeBSD box.",
            "--agent",
            "cli-test",
            "--host",
            "bsd-host",
            "--os",
            "freebsd",
            "--os-version",
            "FreeBSD 14.2",
            "--tags",
            "e2e",
        )
        assert r_cli.returncode == 0, r_cli.stderr
        id3 = int(re.search(r"#(\d+)", r_cli.stdout).group(1))

        sh = run_cli("show", str(id2), "--chain")
        assert sh.returncode == 0, sh.stderr
        assert "host: e2e-linux" in sh.stdout
        assert "os: linux (Ubuntu 24.04)" in sh.stdout
        assert "chain:" in sh.stdout and f"[#{id1}]" in sh.stdout

        st = run_cli("stats")
        assert st.returncode == 0, st.stderr
        assert "total: 3" in st.stdout
        assert "by host:" in st.stdout and "bsd-host=1" in st.stdout
        assert "by os:" in st.stdout and "freebsd=1" in st.stdout

        backup_path = tmp_path / "e2e-backup.db"
        bk = run_cli("backup", str(backup_path))
        assert bk.returncode == 0, bk.stderr
        con = sqlite3.connect(str(backup_path))
        try:
            assert con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 3
        finally:
            con.close()

        # 4. Markdown & JSON mirrors written on disk.
        md_files = list((mirror_dir / "memory-md").rglob("*.md"))
        js_files = list((mirror_dir / "memory-json").rglob("*.json"))
        assert md_files and js_files
        combined_md = "\n".join(f.read_text(encoding="utf-8") for f in md_files)
        assert "host: bsd-host" in combined_md
        assert "os: freebsd (FreeBSD 14.2)" in combined_md

        # 5. Stop and restart the service: verify persistence across process restarts.
        _stop_service(proc)
        proc, base_url = _start_service(cfg_path, port, api_key)
        assert httpx.get(f"{base_url}/health", timeout=5).json() == {
            "ok": True,
            "entries": 3,
            "auth_required": True,
        }
        rec2 = httpx.post(
            f"{base_url}/api/recall",
            json={"query": "FreeBSD"},
            headers=auth_hdrs,
            timeout=5,
        )
        assert rec2.status_code == 200
        assert any(h["id"] == id3 for h in rec2.json()["results"])

        # 6. Stop service, re-embed at a new dimension (8 -> 12), restart, verify recall.
        _stop_service(proc)
        proc = None
        dim_box["dim"] = 12
        reembed_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "memstore.reembed",
                "--db",
                str(db_path),
                "--embed-url",
                embed_url,
                "--embed-model",
                "stub-embed",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert reembed_proc.returncode == 0, reembed_proc.stderr
        assert "re-embedded 3 entries at 12 dims" in reembed_proc.stdout

        _write_config(
            cfg_path,
            db_path=db_path,
            embed_url=embed_url,
            dim=12,
            mirror_dir=mirror_dir,
            port=port,
        )
        proc, base_url = _start_service(cfg_path, port, api_key)
        rec3 = httpx.post(
            f"{base_url}/api/recall",
            json={"query": "behind API key"},
            headers=auth_hdrs,
            timeout=5,
        )
        assert rec3.status_code == 200
        assert any(h["id"] == id2 for h in rec3.json()["results"])
    finally:
        if proc is not None:
            _stop_service(proc)
        embed_srv.shutdown()
