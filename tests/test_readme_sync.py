"""The README inlines docker-compose.example.yml so readers can copy it; fail loudly if the copy drifts."""

import json
import os
import re
import stat
import subprocess
import sys
import textwrap
from pathlib import Path


def test_readme_compose_block_matches_compose_file():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    m = re.search(
        r"<!-- keep in sync with docker-compose\.example\.yml -->\n```yaml\n(.*?)```",
        readme,
        re.S,
    )
    assert m, "README lost the inlined docker-compose.example.yml block (sync marker or yaml fence missing)"
    assert (
        m.group(1) == (root / "docker-compose.example.yml").read_text()
    ), "README compose block drifted from docker-compose.example.yml"


def _extract_embed_entrypoint_script(compose_text: str) -> str:
    m = re.search(
        r"entrypoint:\n\s+- /bin/sh\n\s+- -c\n\s+- \|\n(.*?)\n\s+- _",
        compose_text,
        re.S,
    )
    assert m, "memory-embed entrypoint wrapper not found"
    return textwrap.dedent(m.group(1))


def test_embed_auto_offload_entrypoint_wrapper(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script_main = _extract_embed_entrypoint_script((root / "compose.yaml").read_text())
    script_example = _extract_embed_entrypoint_script(
        (root / "docker-compose.example.yml").read_text()
    )
    assert script_main == script_example

    # Every `$` inside the compose entrypoint script must be escaped as `$$`.
    assert not re.search(r"(?<!\$)\$(?!\$)", script_main), (
        "found unescaped '$' in memory-embed entrypoint script"
    )

    # Simulate Docker Compose unescaping (`$$` -> `$`) and swap in a stub binary.
    stub = tmp_path / "llama-server"
    stub.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    runnable = script_main.replace("$$", "$").replace("/app/llama-server", str(stub))

    base_args = ["--embedding", "-m", "/models/test.gguf"]

    def run_wrapper(env_overrides: dict[str, str]):
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("EMBED_AUTO_OFFLOAD", "EMBED_SLEEP_IDLE_SECONDS")
        }
        env.update(env_overrides)
        return subprocess.run(
            ["/bin/sh", "-c", runnable, "_", *base_args],
            env=env,
            capture_output=True,
            text=True,
        )

    r = run_wrapper({})
    assert r.returncode == 0 and json.loads(r.stdout) == base_args + ["--sleep-idle-seconds", "300"]

    r = run_wrapper({"EMBED_AUTO_OFFLOAD": "true", "EMBED_SLEEP_IDLE_SECONDS": "60"})
    assert r.returncode == 0 and json.loads(r.stdout) == base_args + ["--sleep-idle-seconds", "60"]

    r = run_wrapper({"EMBED_AUTO_OFFLOAD": "YES"})
    assert r.returncode == 0 and json.loads(r.stdout) == base_args + ["--sleep-idle-seconds", "300"]

    for falsy in ("false", "0", "off", "NO"):
        r = run_wrapper({"EMBED_AUTO_OFFLOAD": falsy})
        assert r.returncode == 0 and json.loads(r.stdout) == base_args

    r = run_wrapper({"EMBED_AUTO_OFFLOAD": "flase"})
    assert r.returncode != 0 and "invalid EMBED_AUTO_OFFLOAD" in r.stderr
