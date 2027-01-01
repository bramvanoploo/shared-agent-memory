"""Rebuild vec_entries (and migrate FTS) after switching embedding models.

Usage (stop the running service first):
    python -m memstore.reembed [--db PATH] [--embed-url URL] [--embed-model MODEL]
                               [--batch-size 32] [--no-backup]
"""

import argparse
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from memstore.embed import EmbedderClient, EmbedderError
from memstore.store import (
    EmbeddingDimensionError,
    SCHEMA_VERSION,
    _embed_text,
    _ensure_provenance_columns,
    _pack_vec,
)


def _check_vec(vec, dim: int) -> None:
    if (
        not isinstance(vec, (list, tuple))
        or len(vec) != dim
        or not all(
            isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
            for x in vec
        )
    ):
        raise ValueError("embedder returned a malformed or non-finite vector")


def reembed_db(
    db_path: str | Path,
    embed_batch,
    *,
    batch_size: int = 32,
    backup: bool = True,
    dry_run: bool = False,
) -> dict:
    """Re-embed every row in `entries` and replace `vec_entries` transactionally.

    With dry_run=True, only the dimension probe runs (one embed request): no backup,
    no embedding of entry texts, no database writes."""
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"database not found: {path}")

    probe = embed_batch(["dimension probe"])
    if not probe or not isinstance(probe[0], (list, tuple)) or not probe[0]:
        raise ValueError("embedder returned an empty probe vector")
    new_dim = len(probe[0])
    _check_vec(probe[0], new_dim)

    import sqlite_vec

    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA foreign_keys=ON")
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)

    if dry_run:
        count = db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        db.close()
        return {"entries": count, "dim": new_dim, "backup": None, "dry_run": True}

    backup_path: Path | None = None
    try:
        if backup:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = path.with_name(f"{path.name}.bak.{ts}")
            dst = sqlite3.connect(str(backup_path))
            try:
                db.backup(dst)
            finally:
                dst.close()

        rows = db.execute(
            "SELECT id, claim, rationale, status FROM entries ORDER BY id"
        ).fetchall()

        vectors: list[tuple[int, bytes, str]] = []
        for start in range(0, len(rows), batch_size):
            chunk = rows[start : start + batch_size]
            texts = [_embed_text(row[1], row[2]) for row in chunk]
            vecs = embed_batch(texts)
            if len(vecs) != len(chunk):
                raise ValueError(
                    f"embedder returned {len(vecs)} vectors for {len(chunk)} texts"
                )
            for (entry_id, _claim, _rationale, status), vec in zip(chunk, vecs):
                if isinstance(vec, (list, tuple)) and len(vec) != new_dim:
                    raise EmbeddingDimensionError(
                        f"embedding has {len(vec)} dims, expected {new_dim}"
                    )
                _check_vec(vec, new_dim)
                vectors.append((entry_id, _pack_vec(vec), status))

        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("DROP TABLE IF EXISTS vec_entries")
            db.execute(
                f"CREATE VIRTUAL TABLE vec_entries USING vec0("
                f"entry_id INTEGER PRIMARY KEY, "
                f"embedding float[{new_dim}] distance_metric=cosine, "
                f"status TEXT)"
            )
            db.executemany(
                "INSERT INTO vec_entries(entry_id, embedding, status) VALUES (?, ?, ?)",
                vectors,
            )
            fts_row = db.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'fts_entries'"
            ).fetchone()
            if fts_row is None or not re.search(
                r"\brationale\b", fts_row[0] or "", re.IGNORECASE
            ):
                db.execute("DROP TABLE IF EXISTS fts_entries")
                db.execute(
                    "CREATE VIRTUAL TABLE fts_entries USING fts5(claim, rationale)"
                )
                db.execute(
                    "INSERT INTO fts_entries(rowid, claim, rationale) "
                    "SELECT id, claim, COALESCE(rationale, '') FROM entries"
                )
            _ensure_provenance_columns(db)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            count = db.execute("SELECT COUNT(*) FROM vec_entries").fetchone()[0]
            if count != len(rows):
                raise RuntimeError(
                    f"re-embed count mismatch: {count} vectors for {len(rows)} entries"
                )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    finally:
        db.close()

    return {
        "entries": len(rows),
        "dim": new_dim,
        "backup": str(backup_path) if backup_path is not None else None,
    }


def main(argv=None) -> None:
    from memstore import service

    cfg = service._load_config()
    default_db = service._setting(cfg, "MEMORY_DB", "db_path", str, "/data/memory.db")
    default_url = service._setting(
        cfg, "EMBED_URL", "embed_url", str, "http://127.0.0.1:8921"
    )
    default_model = service._setting(
        cfg, "EMBED_MODEL", "embed_model", str, "qwen3-embedding-0.6b"
    )

    p = argparse.ArgumentParser(
        prog="python -m memstore.reembed",
        description="Re-embed all entries into vec_entries (stop the service first).",
    )
    p.add_argument("--db", default=default_db, help="SQLite database path")
    p.add_argument("--embed-url", default=default_url, help="Embedding server base URL")
    p.add_argument("--embed-model", default=default_model, help="Embedding model name")
    p.add_argument("--batch-size", type=int, default=32, help="Texts per embed request")
    p.add_argument(
        "--no-backup", action="store_true", help="Skip creating a .bak snapshot first"
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would happen without embedding, backing up, or modifying the database",
    )
    args = p.parse_args(argv)

    client = EmbedderClient(args.embed_url, model=args.embed_model, timeout=60.0)
    try:
        result = reembed_db(
            args.db,
            client.embed,
            batch_size=args.batch_size,
            backup=not args.no_backup,
            dry_run=args.dry_run,
        )
    except (EmbedderError, FileNotFoundError, EmbeddingDimensionError, ValueError) as e:
        raise SystemExit(f"reembed failed: {e}")

    bak = f", backup={result['backup']}" if result["backup"] else ""
    if result.get("dry_run"):
        print(f"dry run: would re-embed {result['entries']} entries at {result['dim']} dims")
    else:
        print(f"re-embedded {result['entries']} entries at {result['dim']} dims{bak}")


if __name__ == "__main__":
    main()
