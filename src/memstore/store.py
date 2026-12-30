"""SQLite-backed memory store.

Entries with provenance; hybrid recall (sqlite-vec KNN + FTS5 BM25 fused by
RRF); dedup on normalized claim; supersession chains; hard forget.
"""

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

RRF_K = 60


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


class EmbeddingDimensionError(Exception):
    """Raised when an embedding's length does not match the configured dim."""


class Store:
    def __init__(self, db_path, embed, dim: int = 1024):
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

    def _create_schema(self):
        with self.db:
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
            self.db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_entries USING vec0("
                f"entry_id INTEGER PRIMARY KEY, "
                f"embedding float[{self.dim}] distance_metric=cosine)"
            )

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
        if not isinstance(claim, str) or not claim.strip():
            raise ValueError("claim must be a non-empty string")
        content_hash = hashlib.sha256(normalize_claim(claim).encode()).hexdigest()
        tag_list = list(dict.fromkeys(tags))
        with self._lock:
            hit = self._dedup_hit(content_hash, rationale, tag_list)
        if hit:
            return hit
        # Embed outside the lock: the embedder is a network call (seconds at
        # worst) and must not block other readers/writers or /health while it runs.
        vec = self._embed_checked(claim)
        with self._lock:
            # Re-check: a concurrent writer may have inserted the same claim
            # while we were embedding.
            hit = self._dedup_hit(content_hash, rationale, tag_list)
            if hit:
                return hit
            with self.db:
                return self._insert_entry(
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

    def _dedup_hit(self, content_hash, rationale, tag_list) -> dict | None:
        """Merge into the active entry with this content hash, if any. Caller holds the lock."""
        with self.db:
            existing = self.db.execute(
                "SELECT id, rationale, tags FROM entries"
                " WHERE content_hash = ? AND status = 'active'",
                (content_hash,),
            ).fetchone()
            if not existing:
                return None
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
            "INSERT INTO vec_entries(entry_id, embedding) VALUES (?,?)",
            (entry_id, json.dumps(vec)),
        )
        if supersedes_id is not None:
            self.db.execute(
                "UPDATE entries SET status = 'superseded', updated_at = ? WHERE id = ?",
                (now, supersedes_id),
            )
        return {"id": entry_id, "status": "active", "deduplicated": False}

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
        if claim is not None and (not isinstance(claim, str) or not claim.strip()):
            raise ValueError("claim must be a non-empty string")
        with self._lock:
            with self.db:
                row = self.db.execute(
                    "SELECT kind, claim, rationale, status, tags FROM entries WHERE id = ?",
                    (entry_id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"no entry {entry_id}")
                kind, old_claim, old_rationale, old_status, old_tags_json = row
                content_changed = (claim is not None and claim != old_claim) or (
                    rationale is not None and rationale != old_rationale
                )
                if not content_changed:
                    new_status = status if status is not None else old_status
                    new_tags_json = (
                        json.dumps(list(dict.fromkeys(tags)))
                        if tags is not None
                        else old_tags_json
                    )
                    self.db.execute(
                        "UPDATE entries SET status = ?, tags = ?, updated_at = ? WHERE id = ?",
                        (new_status, new_tags_json, _now(), entry_id),
                    )
                    return {
                        "id": entry_id,
                        "status": new_status,
                        "deduplicated": False,
                        "created": False,
                    }
                # content edit -> successor entry; old flips to superseded
                new_claim = claim if claim is not None else old_claim
                new_rationale = rationale if rationale is not None else old_rationale
                new_tags = (
                    list(dict.fromkeys(tags))
                    if tags is not None
                    else json.loads(old_tags_json)
                )
        # Embed outside the lock (see remember).
        vec = self._embed_checked(new_claim)
        content_hash = hashlib.sha256(normalize_claim(new_claim).encode()).hexdigest()
        with self._lock:
            with self.db:
                result = self._insert_entry(
                    new_claim,
                    new_rationale,
                    kind,  # inherited
                    new_tags,
                    entry_id,  # supersedes_id -> old entry
                    source_agent,
                    source_session,
                    None,
                    content_hash,
                    vec,
                )
                result["created"] = True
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
                return True
                # FK ON DELETE SET NULL nulls successors' supersedes_id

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
        pool = max(20, limit)
        with self._lock:
            scores: dict[int, float] = {}
            knn_rows = self.db.execute(
                "SELECT entry_id FROM vec_entries WHERE embedding MATCH ? AND k = ?",
                (json.dumps(qvec), pool),
            ).fetchall()
            for rank, (entry_id,) in enumerate(knn_rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            fts_query = " OR ".join(f'"{t}"' for t in tokens)
            rows = self.db.execute(
                "SELECT rowid FROM fts_entries WHERE fts_entries MATCH ?"
                " ORDER BY bm25(fts_entries) LIMIT ?",
                (fts_query, pool),
            ).fetchall()
            for rank, (entry_id,) in enumerate(rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            return self._hydrate(scores, limit, tags, include_superseded, since)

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

    def export_markdown(self, path) -> int:
        with self._lock:
            text, count = self._export_locked()
        Path(path).write_text(text, encoding="utf-8")  # file I/O outside the lock
        return count

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def close(self):
        with self._lock:
            self.db.close()
