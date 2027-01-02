"""Self-contained seeded server for Playwright E2E tests."""

import hashlib
import math
import os
import sys
import tempfile
from pathlib import Path

import uvicorn

from memstore.service import create_app
from memstore.store import Store


def hash_embed(text: str, dim: int = 16) -> list[float]:
    vec = [0.0] * dim
    for tok in text.lower().split():
        h = hashlib.sha256(tok.encode()).digest()
        for i in range(dim):
            vec[i] += (h[i] - 128) / 128.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def seed(store: Store) -> None:
    c1 = store.remember(
        "Use Qwen3-Embedding-0.6B-GGUF Q4_K_M community quant.",
        rationale="Initial memory footprint experiment.",
        kind="decision",
        project="shared-agent-memory",
        tags=["embedder", "performance"],
        source_agent="opencode",
        source_host="nas",
        source_os="linux",
        source_os_version="Ubuntu 24.04",
    )["id"]
    c2 = store.remember(
        "Switch back to official Qwen3-Embedding-0.6B-GGUF Q8_0 without offload.",
        rationale="Official repo has SHA-256 verification.",
        kind="decision",
        project="shared-agent-memory",
        tags=["embedder", "reliability"],
        supersedes_id=c1,
        source_agent="opencode",
        source_host="nas",
        source_os="linux",
        source_os_version="Ubuntu 24.04",
    )["id"]
    store.remember(
        "Keep official Qwen3-Embedding-0.6B-GGUF (Q8_0) with --sleep-idle-seconds 300.",
        rationale="Drops idle RAM from ~750-900 MB to ~20-40 MB and wakes in ~0.3s.",
        kind="decision",
        project="shared-agent-memory",
        tags=["embedder", "performance", "ram"],
        supersedes_id=c2,
        source_agent="antigravity",
        source_host="brams-mbp",
        source_os="macos",
        source_os_version="macOS 15.3",
        source_session="sess-demo-1",
    )
    rej = store.remember(
        "Require an 80% coverage gate in GitHub Actions.",
        rationale="CLI subprocess coverage reads artificially low.",
        kind="decision",
        project="shared-agent-memory",
        tags=["ci", "tests"],
        source_agent="pi",
        source_host="archbox",
        source_os="linux",
        source_os_version="Arch Linux",
    )["id"]
    store.revise(rej, status="rejected")
    store.remember(
        "Enable SQLite WAL online backup endpoint before nightly Borg runs.",
        rationale="Copying memory.db directly in WAL mode risks inconsistency.",
        kind="root_cause",
        project="homelab",
        tags=["backup", "sqlite"],
        source_agent="antigravity",
        source_host="nas",
        source_os="linux",
        source_os_version="Ubuntu 24.04",
    )
    store.remember(
        "Run Caddy reverse proxy over WireGuard instead of exposing 8787 publicly.",
        rationale="LAN-first service with no multi-user auth.",
        kind="decision",
        project="homelab",
        tags=["security", "networking"],
        source_agent="pi",
        source_host="nas",
        source_os="linux",
        source_os_version="Ubuntu 24.04",
    )
    store.remember(
        "Bind Super+Space to launcher with 6px gaps in Hyprland.",
        rationale="Consistent muscle memory across monitors.",
        kind="preference",
        project="dotfiles",
        tags=["hyprland", "keybindings"],
        source_agent="pi",
        source_host="archbox",
        source_os="linux",
        source_os_version="Arch Linux",
    )


def main() -> None:
    port = int(sys.argv[1])
    tmp = Path(tempfile.mkdtemp(prefix="sam_e2e_"))
    store = Store(tmp / "e2e.db", hash_embed, dim=16)
    seed(store)
    app = create_app(store)
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        store.close()


if __name__ == "__main__":
    main()
