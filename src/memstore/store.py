"""SQLite-backed memory store.

Entries with provenance; hybrid recall (sqlite-vec KNN + FTS5 BM25 fused by
RRF); dedup on normalized claim; supersession chains; hard forget.
"""

import hashlib
import json
import re
import shutil
import sqlite3
import threading
from pathlib import Path
from datetime import datetime, timezone

RRF_K = 60
SCHEMA_VERSION = 1
MAX_CLAIM_CHARS = 20000
MAX_RATIONALE_CHARS = 20000
MAX_QUERY_CHARS = 2000
MAX_TAGS = 32
MAX_TAG_CHARS = 64


def _validate_text(value, name: str, max_len: int, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise ValueError(f"{name} must be a non-empty string")
        return
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if len(value) > max_len:
        raise ValueError(f"{name} exceeds {max_len} characters")
    if required and not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _normalize_tags(tags) -> list[str]:
    if isinstance(tags, (str, bytes)) or not isinstance(tags, (list, tuple)):
        raise ValueError("tags must be a list of strings")
    if len(tags) > MAX_TAGS:
        raise ValueError(f"tags exceeds {MAX_TAGS} entries")
    normalized: list[str] = []
    for tag in tags:
        if not isinstance(tag, str) or not tag or len(tag) > MAX_TAG_CHARS:
            raise ValueError(f"each tag must be a non-empty string of at most {MAX_TAG_CHARS} characters")
        if tag not in normalized:
            normalized.append(tag)
    return normalized


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_claim(claim: str) -> str:
    return " ".join(claim.split()).casefold()


def _normalize_since(since) -> str:
    """Parse an ISO-8601 `since` filter into the same UTC format as created_at,
    so the lexicographic comparison in _hydrate is correct for Z/offset/date-only forms."""
    try:
        dt = datetime.fromisoformat(since)
    except (TypeError, ValueError):
        raise ValueError(f"since must be an ISO-8601 datetime (got {since!r})")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _entry_json(row) -> dict:
    """One mirror entry as JSON for a single entries-table row."""
    (
        entry_id,
        kind,
        claim,
        rationale,
        status,
        supersedes_id,
        tags_json,
        source_agent,
        source_session,
        created_at,
    ) = row
    return {
        "id": entry_id,
        "kind": kind,
        "claim": claim,
        "rationale": rationale,
        "status": status,
        "supersedes_id": supersedes_id,
        "tags": json.loads(tags_json),
        "source_agent": source_agent,
        "source_session": source_session,
        "created_at": created_at,
    }


def _slug(text: str) -> str:
    """Filename-safe lowercase slug; empty string when nothing survives."""
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:40]


def _entry_md(row) -> str:
    """One mirror file's text for a single entries-table row."""
    (
        entry_id,
        kind,
        claim,
        rationale,
        status,
        supersedes_id,
        tags_json,
        source_agent,
        _source_session,
        created_at,
    ) = row
    lines = [f"#{entry_id} {kind} — {status}", "", claim, ""]
    if rationale:
        lines.append(f"rationale: {rationale}")
    tags = json.loads(tags_json)
    if tags:
        lines.append(f"tags: {', '.join(tags)}")
    if supersedes_id:
        lines.append(f"supersedes: #{supersedes_id}")
    lines.append(f"created: {created_at[:10]}")
    lines.append(f"source: {source_agent or 'unknown'}")
    return "\n".join(lines) + "\n"


class EmbeddingDimensionError(Exception):
    """Raised when an embedding's length does not match the configured dim."""


class Store:
    def __init__(self, db_path, embed, dim: int = 1024, mirror_dir=None, mirror_format="md"):
        self.embed = embed
        self.dim = dim
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA foreign_keys=ON")
        import sqlite_vec

        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)
        self._lock = threading.Lock()
        self._create_schema()
        if mirror_format not in ("md", "json", "both"):
            raise ValueError("mirror_format must be 'md', 'json', or 'both'")
        self.mirror_dir = Path(mirror_dir) if mirror_dir else None
        self.mirror_format = mirror_format
        if self.mirror_dir:
            self.mirror_dir.mkdir(parents=True, exist_ok=True)
            self._mirror()  # catch-up: a mode/format switch syncs on restart

    def _mirror(self) -> None:
        """Regenerate the per-entry mirrors; no-op when mirror_dir is unset.
        Layout per format: memory-<fmt>/<kind>/<slug>.<ext>, one file per
        (kind, slug) with same-slug entries merged; stale files in active
        trees and the unused format's tree are removed. The lock covers read
        AND file writes: a writer that mirrors an older snapshot must not
        delete a newer writer's files.
        shortcut: re-reads all rows and re-scans the tree per write; fine up
        to ~10k entries (embed latency dominates anyway), switch to per-slug
        incremental mirroring if bulk imports ever exceed that."""
        if self.mirror_dir is None:
            return
        active = {"md", "json"} if self.mirror_format == "both" else {self.mirror_format}
        with self._lock:
            rows = self.db.execute(
                "SELECT id, kind, claim, rationale, status, supersedes_id, tags,"
                " source_agent, source_session, created_at FROM entries ORDER BY id"
            ).fetchall()
            for fmt in ("md", "json"):
                root = self.mirror_dir / f"memory-{fmt}"
                if fmt not in active:
                    shutil.rmtree(root, ignore_errors=True)
                    continue
                # One file per (kind, slug); entries sharing a slug merge into it.
                grouped: dict[tuple[str, str], list] = {}
                for row in rows:
                    subdir = _slug(row[1]) or "misc"
                    slug = _slug(row[2]) or str(row[0])
                    grouped.setdefault((subdir, slug), []).append(row)
                wanted = set()
                for (subdir, slug), group in grouped.items():
                    wanted.add(f"{subdir}/{slug}.{fmt}")
                    kind_dir = root / subdir
                    kind_dir.mkdir(parents=True, exist_ok=True)
                    if fmt == "md":
                        body = "\n---\n\n".join(_entry_md(row) for row in group)
                    else:
                        body = json.dumps(
                            [_entry_json(row) for row in group], indent=2
                        ) + "\n"
                    path = kind_dir / f"{slug}.{fmt}"
                    # Skip unchanged files: a bulk import must not rewrite the
                    # whole mirror on every write (that is O(n^2) file churn).
                    try:
                        if path.read_text(encoding="utf-8") == body:
                            continue
                    except OSError:
                        pass
                    tmp = kind_dir / f"{slug}.{fmt}.tmp"
                    tmp.write_text(body, encoding="utf-8")
                    tmp.replace(path)
                root_str = str(root)
                for path in root.rglob(f"*.{fmt}"):
                    p = str(path)
                    if p[len(root_str) + 1:] not in wanted:
                        path.unlink()
            (self.mirror_dir / "memory.md").unlink(missing_ok=True)  # legacy single file

    def _create_schema(self):
        with self.db:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema version {version} is newer than supported {SCHEMA_VERSION}"
                )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    claim TEXT NOT NULL,
                    rationale TEXT,
                    status TEXT NOT NULL DEFAULT 'active'
                        CHECK(status IN ('active','superseded','rejected')),
                    supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    source_agent TEXT,
                    source_session TEXT,
                    source_ref TEXT,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_content_hash ON entries(content_hash)"
            )
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS fts_entries USING fts5(claim)"
            )
            self._ensure_vec_table()
            if version < SCHEMA_VERSION:
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _ensure_vec_table(self):
        row = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'vec_entries'"
        ).fetchone()
        if row is None:
            self.db.execute(
                f"CREATE VIRTUAL TABLE vec_entries USING vec0("
                f"entry_id INTEGER PRIMARY KEY, "
                f"embedding float[{self.dim}] distance_metric=cosine, "
                f"status TEXT)"
            )
            return
        sql = row[0] or ""
        match = re.search(r"embedding\s+float\[(\d+)\]", sql, re.IGNORECASE)
        existing_dim = int(match.group(1)) if match else None
        if existing_dim != self.dim:
            raise EmbeddingDimensionError(
                f"existing vec_entries table uses {existing_dim} dimensions, "
                f"store expects {self.dim}"
            )
        if re.search(r"\bstatus\b", sql, re.IGNORECASE):
            return
        # Legacy table without the status auxiliary column: rebuild it with
        # status copied from entries (vec0 tables cannot be altered in place).
        self.db.execute(
            f"CREATE VIRTUAL TABLE vec_entries_new USING vec0("
            f"entry_id INTEGER PRIMARY KEY, "
            f"embedding float[{self.dim}] distance_metric=cosine, "
            f"status TEXT)"
        )
        self.db.execute(
            "INSERT INTO vec_entries_new(entry_id, embedding, status) "
            "SELECT v.entry_id, v.embedding, COALESCE("
            "(SELECT e.status FROM entries e WHERE e.id = v.entry_id), 'active') "
            "FROM vec_entries v"
        )
        self.db.execute("DROP TABLE vec_entries")
        self.db.execute(
            f"CREATE VIRTUAL TABLE vec_entries USING vec0("
            f"entry_id INTEGER PRIMARY KEY, "
            f"embedding float[{self.dim}] distance_metric=cosine, "
            f"status TEXT)"
        )
        self.db.execute(
            "INSERT INTO vec_entries(entry_id, embedding, status) "
            "SELECT entry_id, embedding, status FROM vec_entries_new"
        )
        self.db.execute("DROP TABLE vec_entries_new")

    # -- writes ---------------------------------------------------------------

    def remember(
        self,
        claim: str,
        *,
        rationale=None,
        kind: str = "decision",
        tags=(),
        supersedes_id=None,
        source_agent=None,
        source_session=None,
        source_ref=None,
    ) -> dict:
        _validate_text(claim, "claim", MAX_CLAIM_CHARS, required=True)
        _validate_text(rationale, "rationale", MAX_RATIONALE_CHARS)
        if supersedes_id is not None and (not isinstance(supersedes_id, int) or isinstance(supersedes_id, bool)):
            raise ValueError("supersedes_id must be an integer")
        content_hash = hashlib.sha256(normalize_claim(claim).encode()).hexdigest()
        tag_list = _normalize_tags(tags)
        with self._lock:
            hit = self._dedup_hit(content_hash, rationale, tag_list, supersedes_id=supersedes_id)
        if hit:
            self._mirror()
            return hit
        # Embed outside the lock: the embedder is a network call (seconds at
        # worst) and must not block other readers/writers or /health while it runs.
        vec = self._embed_checked(claim)
        with self._lock:
            # Re-check: a concurrent writer may have inserted the same claim
            # while we were embedding.
            hit = self._dedup_hit(content_hash, rationale, tag_list, supersedes_id=supersedes_id)
            if hit:
                result = hit
            else:
                with self.db:
                    result = self._insert_entry(
                        claim,
                        rationale,
                        kind,
                        tag_list,
                        supersedes_id,
                        source_agent,
                        source_session,
                        source_ref,
                        content_hash,
                        vec,
                    )
        self._mirror()
        return result

    def _dedup_hit(self, content_hash, rationale, tag_list, *, supersedes_id=None) -> dict | None:
        """Merge into the active entry with this content hash, if any. Caller holds the lock."""
        with self.db:
            existing = self.db.execute(
                "SELECT id, rationale, tags FROM entries"
                " WHERE content_hash = ? AND status = 'active'",
                (content_hash,),
            ).fetchone()
            if not existing:
                return None
            if supersedes_id is not None:
                raise ValueError(
                    "supersedes_id cannot be combined with a duplicate of an existing active entry"
                )
            self._merge_existing(existing[0], existing[1], existing[2], rationale, tag_list)
            return {"id": existing[0], "status": "active", "deduplicated": True}

    def _embed_checked(self, text: str) -> list[float]:
        vec = self.embed(text)
        if len(vec) != self.dim:
            raise EmbeddingDimensionError(
                f"embedding has {len(vec)} dims, store expects {self.dim}"
            )
        return vec

    def _merge_existing(self, entry_id, old_rationale, old_tags_json, rationale, tag_list):
        merged_tags = json.loads(old_tags_json)
        merged_tags += [t for t in tag_list if t not in merged_tags]
        new_rationale = old_rationale
        if rationale and not old_rationale:
            new_rationale = rationale
        self.db.execute(
            "UPDATE entries SET rationale = ?, tags = ?, updated_at = ? WHERE id = ?",
            (new_rationale, json.dumps(merged_tags), _now(), entry_id),
        )

    def _insert_entry(
        self,
        claim,
        rationale,
        kind,
        tag_list,
        supersedes_id,
        source_agent,
        source_session,
        source_ref,
        content_hash,
        vec,
    ) -> dict:
        now = _now()
        cur = self.db.execute(
            "INSERT INTO entries(kind, claim, rationale, status, supersedes_id,"
            " tags, source_agent, source_session, source_ref, content_hash,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                kind,
                claim,
                rationale,
                "active",
                supersedes_id,
                json.dumps(tag_list),
                source_agent,
                source_session,
                source_ref,
                content_hash,
                now,
                now,
            ),
        )
        entry_id = cur.lastrowid
        self.db.execute(
            "INSERT INTO fts_entries(rowid, claim) VALUES (?,?)", (entry_id, claim)
        )
        self.db.execute(
            "INSERT INTO vec_entries(entry_id, embedding, status) VALUES (?,?,?)",
            (entry_id, json.dumps(vec), "active"),
        )
        if supersedes_id is not None:
            self.db.execute(
                "UPDATE entries SET status = 'superseded', updated_at = ? WHERE id = ?",
                (now, supersedes_id),
            )
            self._sync_vec_status(supersedes_id, "superseded")
        return {"id": entry_id, "status": "active", "deduplicated": False}

    def _sync_vec_status(self, entry_id: int, status: str) -> None:
        self.db.execute(
            "UPDATE vec_entries SET status = ? WHERE entry_id = ?",
            (status, entry_id),
        )

    def revise(
        self,
        entry_id: int,
        *,
        claim=None,
        rationale=None,
        tags=None,
        status=None,
        source_agent=None,
        source_session=None,
    ) -> dict:
        if status is not None:
            if status not in ("active", "superseded", "rejected"):
                raise ValueError(
                    f"status must be 'active', 'superseded', or 'rejected' (got {status!r})"
                )
            if claim is not None or rationale is not None:
                raise ValueError(
                    "status is an in-place edit; it cannot be combined with claim/rationale changes"
                )
        _validate_text(claim, "claim", MAX_CLAIM_CHARS, required=claim is not None)
        _validate_text(rationale, "rationale", MAX_RATIONALE_CHARS)
        new_tags = _normalize_tags(tags) if tags is not None else None
        result = None
        with self._lock:
            with self.db:
                row = self.db.execute(
                    "SELECT kind, claim, rationale, status, tags FROM entries WHERE id = ?",
                    (entry_id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"no entry {entry_id}")
                kind, old_claim, old_rationale, old_status, old_tags_json = row
                new_claim = claim if claim is not None else old_claim
                new_rationale = rationale if rationale is not None else old_rationale
                effective_tags = new_tags if new_tags is not None else json.loads(old_tags_json)
                content_changed = (
                    normalize_claim(new_claim) != normalize_claim(old_claim)
                    or new_rationale != old_rationale
                )
                if not content_changed:
                    new_status = status if status is not None else old_status
                    if new_status == "active" and old_status != "active":
                        raise ValueError(
                            "cannot reactivate a superseded or rejected entry"
                        )
                    self.db.execute(
                        "UPDATE entries SET claim = ?, rationale = ?, status = ?, "
                        "tags = ?, updated_at = ? WHERE id = ?",
                        (
                            new_claim,
                            new_rationale,
                            new_status,
                            json.dumps(effective_tags),
                            _now(),
                            entry_id,
                        ),
                    )
                    self._sync_vec_status(entry_id, new_status)
                    result = {
                        "id": entry_id,
                        "status": new_status,
                        "deduplicated": False,
                        "created": False,
                    }
                if old_status != "active":
                    raise ValueError(
                        "cannot revise a superseded or rejected entry"
                    )
                content_hash = hashlib.sha256(
                    normalize_claim(new_claim).encode()
                ).hexdigest()
        if result is not None:
            self._mirror()
            return result
        # Embed outside the lock (see remember).
        vec = self._embed_checked(new_claim)
        with self._lock:
            with self.db:
                row = self.db.execute(
                    "SELECT status FROM entries WHERE id = ?", (entry_id,)
                ).fetchone()
                if row is None:
                    raise LookupError(f"no entry {entry_id}")
                if row[0] != "active":
                    raise ValueError(
                        "entry is no longer active; revise aborted"
                    )
                duplicate = self.db.execute(
                    "SELECT id FROM entries WHERE content_hash = ? "
                    "AND status = 'active' AND id != ?",
                    (content_hash, entry_id),
                ).fetchone()
                if duplicate:
                    raise ValueError(
                        "revised claim already exists as an active entry"
                    )
                result = self._insert_entry(
                    new_claim,
                    new_rationale,
                    kind,  # inherited
                    effective_tags,
                    entry_id,  # supersedes_id -> old entry
                    source_agent,
                    source_session,
                    None,
                    content_hash,
                    vec,
                )
                result["created"] = True
        self._mirror()
        return result

    def forget(self, entry_id: int) -> bool:
        with self._lock:
            with self.db:
                cur = self.db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
                if cur.rowcount == 0:
                    return False
                self.db.execute("DELETE FROM fts_entries WHERE rowid = ?", (entry_id,))
                self.db.execute(
                    "DELETE FROM vec_entries WHERE entry_id = ?", (entry_id,)
                )
                # FK ON DELETE SET NULL nulls successors' supersedes_id
        self._mirror()
        return True

    # -- reads ----------------------------------------------------------------

    def recall(
        self,
        query: str,
        *,
        limit: int = 8,
        tags=None,
        include_superseded: bool = False,
        since=None,
    ) -> list[dict]:
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if len(query) > MAX_QUERY_CHARS:
            raise ValueError(f"query exceeds {MAX_QUERY_CHARS} characters")
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        limit = max(1, min(100, limit))
        normalized_tags = _normalize_tags(tags) if tags is not None else None
        tokens = re.findall(r"\w+", query, re.UNICODE)
        if not tokens:
            return []
        if since is not None:
            since = _normalize_since(since)
        with self._lock:
            if not self.db.execute("SELECT 1 FROM entries LIMIT 1").fetchone():
                return []  # empty store: don't wake the embedder for nothing
        # Embed outside the lock (see remember).
        qvec = self._embed_checked(query)
        pool = max(50, limit * 4)
        with self._lock:
            scores: dict[int, float] = {}
            if include_superseded:
                knn_sql = (
                    "SELECT entry_id FROM vec_entries "
                    "WHERE embedding MATCH ? AND k = ?"
                )
            else:
                knn_sql = (
                    "SELECT entry_id FROM vec_entries "
                    "WHERE embedding MATCH ? AND k = ? AND status = 'active'"
                )
            knn_rows = self.db.execute(knn_sql, (json.dumps(qvec), pool)).fetchall()
            for rank, (entry_id,) in enumerate(knn_rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            fts_query = " OR ".join(f'"{t}"' for t in tokens)
            fts_sql = (
                "SELECT f.rowid FROM fts_entries f "
                "JOIN entries e ON e.id = f.rowid WHERE fts_entries MATCH ?"
            )
            if not include_superseded:
                fts_sql += " AND e.status = 'active'"
            fts_sql += " ORDER BY bm25(fts_entries) LIMIT ?"
            rows = self.db.execute(fts_sql, (fts_query, pool)).fetchall()
            for rank, (entry_id,) in enumerate(rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            return self._hydrate(scores, limit, normalized_tags, include_superseded, since)

    def _hydrate(self, scores: dict, limit: int, tags, include_superseded: bool, since):
        if not scores:
            return []
        placeholders = ",".join("?" for _ in scores)
        status_clause = "" if include_superseded else "AND status = 'active'"
        rows = self.db.execute(
            f"SELECT id, kind, claim, rationale, status, supersedes_id, tags,"
            f" source_agent, source_session, source_ref, created_at, updated_at"
            f" FROM entries WHERE id IN ({placeholders}) {status_clause}",
            list(scores),
        ).fetchall()
        wanted_tags = set(tags) if tags else None
        results = []
        for row in rows:
            entry_tags = json.loads(row[6])
            if wanted_tags and not (wanted_tags & set(entry_tags)):
                continue
            if since and row[10] < since:
                continue
            results.append(
                {
                    "id": row[0],
                    "kind": row[1],
                    "claim": row[2],
                    "rationale": row[3],
                    "status": row[4],
                    "supersedes_id": row[5],
                    "tags": entry_tags,
                    "source_agent": row[7],
                    "source_session": row[8],
                    "source_ref": row[9],
                    "created_at": row[10],
                    "updated_at": row[11],
                    "score": scores[row[0]],
                }
            )
        results.sort(key=lambda r: (-r["score"], r["id"]))
        return results[:limit]

    def _export_locked(self) -> tuple[str, int]:
        """Snapshot text + count in one locked read. Caller holds the lock."""
        rows = self.db.execute(
            "SELECT id, kind, claim, rationale, status, supersedes_id, tags,"
            " source_agent, created_at FROM entries ORDER BY id"
        ).fetchall()
        lines = ["# Memory export", ""]
        by_kind: dict[str, list] = {}
        for row in rows:
            by_kind.setdefault(row[1], []).append(row)
        for kind in sorted(by_kind):
            lines.append(f"## {kind}")
            lines.append("")
            for (
                entry_id,
                _kind,
                claim,
                rationale,
                status,
                supersedes_id,
                tags_json,
                source_agent,
                created_at,
            ) in by_kind[kind]:
                chain = f" — supersedes #{supersedes_id}" if supersedes_id else ""
                lines.append(
                    f"- [#{entry_id}] ({status}, {created_at[:10]}, {source_agent or 'unknown'})"
                    f" {claim}{chain}"
                )
                if rationale:
                    lines.append(f"  - rationale: {rationale}")
                tags = json.loads(tags_json)
                if tags:
                    lines.append(f"  - tags: {', '.join(tags)}")
            lines.append("")
        return "\n".join(lines), len(rows)

    def export_markdown_text(self) -> str:
        with self._lock:
            return self._export_locked()[0]

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def close(self):
        with self._lock:
            self.db.close()
