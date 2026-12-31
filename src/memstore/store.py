"""SQLite-backed memory store.

Entries with provenance; hybrid recall (sqlite-vec KNN + FTS5 BM25 fused by
RRF); dedup on normalized claim; supersession chains; hard forget.
"""

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import threading
from pathlib import Path
from datetime import datetime, timezone

RRF_K = 60
SCHEMA_VERSION = 3
MAX_CLAIM_CHARS = 20000
MAX_RATIONALE_CHARS = 20000
MAX_QUERY_CHARS = 2000
MAX_TAGS = 32
MAX_TAG_CHARS = 64
MAX_KIND_CHARS = 64
MAX_META_CHARS = 256
SIMILAR_MAX_DISTANCE = 0.12
SIMILAR_LIMIT = 3

_ENTRY_COLS = (
    "id, kind, claim, rationale, status, supersedes_id, tags,"
    " source_agent, source_session, source_ref,"
    " source_host, source_os, source_os_version,"
    " created_at, updated_at"
)


def _embed_text(claim: str, rationale: str | None) -> str:
    return f"{claim}\n{rationale}" if rationale else claim


def _row_to_entry(row, *, score: float | None = None) -> dict:
    entry = {
        "id": row[0],
        "kind": row[1],
        "claim": row[2],
        "rationale": row[3],
        "status": row[4],
        "supersedes_id": row[5],
        "tags": json.loads(row[6]),
        "source_agent": row[7],
        "source_session": row[8],
        "source_ref": row[9],
        "source_host": row[10],
        "source_os": row[11],
        "source_os_version": row[12],
        "created_at": row[13],
        "updated_at": row[14],
    }
    if score is not None:
        entry["score"] = score
    return entry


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


def _format_os(source_os: str | None, source_os_version: str | None) -> str | None:
    if source_os and source_os_version:
        return f"{source_os} ({source_os_version})"
    return source_os or source_os_version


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
        source_host,
        source_os,
        source_os_version,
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
        "source_host": source_host,
        "source_os": source_os,
        "source_os_version": source_os_version,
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
        source_host,
        source_os,
        source_os_version,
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
    if source_host:
        lines.append(f"host: {source_host}")
    os_label = _format_os(source_os, source_os_version)
    if os_label:
        lines.append(f"os: {os_label}")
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
        Layout per format: memory-<fmt>/<kind>/<slug>.<fmt>, one file per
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
                " source_agent, source_session, source_host, source_os,"
                " source_os_version, created_at FROM entries ORDER BY id"
            ).fetchall()
            for fmt in ("md", "json"):
                if fmt in active:
                    self._sync_mirror_format(fmt, rows)
                else:
                    shutil.rmtree(self.mirror_dir / f"memory-{fmt}", ignore_errors=True)
            (self.mirror_dir / "memory.md").unlink(missing_ok=True)  # legacy single file

    def _sync_mirror_format(self, fmt: str, rows: list) -> None:
        """Write changed mirror files for one format and prune stale ones.
        Caller must hold self._lock."""
        root = self.mirror_dir / f"memory-{fmt}"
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
            except (OSError, UnicodeDecodeError):
                pass
            tmp = kind_dir / f"{slug}.{fmt}.tmp"
            tmp.write_text(body, encoding="utf-8")
            tmp.replace(path)
        for path in root.rglob(f"*.{fmt}"):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel not in wanted:
                path.unlink()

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
                    source_host TEXT,
                    source_os TEXT,
                    source_os_version TEXT,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_content_hash ON entries(content_hash)"
            )
            self._ensure_provenance_columns()
            self._ensure_fts_table()
            self._ensure_vec_table()
            if version < SCHEMA_VERSION:
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _ensure_provenance_columns(self):
        cols = {
            row[1]
            for row in self.db.execute("PRAGMA table_info(entries)").fetchall()
        }
        for col in ("source_host", "source_os", "source_os_version"):
            if col not in cols:
                self.db.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")

    def _ensure_fts_table(self):
        row = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'fts_entries'"
        ).fetchone()
        if row is None:
            self.db.execute(
                "CREATE VIRTUAL TABLE fts_entries USING fts5(claim, rationale)"
            )
            self.db.execute(
                "INSERT INTO fts_entries(rowid, claim, rationale) "
                "SELECT id, claim, COALESCE(rationale, '') FROM entries"
            )
            return
        if re.search(r"\brationale\b", row[0] or "", re.IGNORECASE):
            return
        self.db.execute("DROP TABLE fts_entries")
        self.db.execute(
            "CREATE VIRTUAL TABLE fts_entries USING fts5(claim, rationale)"
        )
        self.db.execute(
            "INSERT INTO fts_entries(rowid, claim, rationale) "
            "SELECT id, claim, COALESCE(rationale, '') FROM entries"
        )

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
        source_host=None,
        source_os=None,
        source_os_version=None,
    ) -> dict:
        _validate_text(claim, "claim", MAX_CLAIM_CHARS, required=True)
        _validate_text(rationale, "rationale", MAX_RATIONALE_CHARS)
        _validate_text(kind, "kind", MAX_KIND_CHARS, required=True)
        _validate_text(source_agent, "source_agent", MAX_META_CHARS)
        _validate_text(source_session, "source_session", MAX_META_CHARS)
        _validate_text(source_ref, "source_ref", MAX_META_CHARS)
        _validate_text(source_host, "source_host", MAX_META_CHARS)
        _validate_text(source_os, "source_os", MAX_META_CHARS)
        _validate_text(source_os_version, "source_os_version", MAX_META_CHARS)
        if supersedes_id is not None and (not isinstance(supersedes_id, int) or isinstance(supersedes_id, bool)):
            raise ValueError("supersedes_id must be an integer")
        content_hash = hashlib.sha256(normalize_claim(claim).encode()).hexdigest()
        tag_list = _normalize_tags(tags)
        with self._lock:
            hit, reembed_text, undo = self._dedup_hit(
                content_hash, claim, rationale, tag_list, supersedes_id=supersedes_id
            )
        if hit:
            if reembed_text is not None:
                self._finish_dedup_reembed(hit["id"], reembed_text, undo)
            self._mirror()
            return hit
        # Embed outside the lock: the embedder is a network call (seconds at
        # worst) and must not block other readers/writers or /health while it runs.
        vec = self._embed_checked(_embed_text(claim, rationale))
        reembed_text = None
        with self._lock:
            # Re-check: a concurrent writer may have inserted the same claim
            # while we were embedding.
            hit, reembed_text, undo = self._dedup_hit(
                content_hash, claim, rationale, tag_list, supersedes_id=supersedes_id
            )
            if hit:
                result = hit
            else:
                with self.db:
                    similar = self._find_similar(vec, exclude_id=supersedes_id)
                    result = self._insert_entry(
                        claim,
                        rationale,
                        kind,
                        tag_list,
                        supersedes_id,
                        source_agent,
                        source_session,
                        source_ref,
                        source_host,
                        source_os,
                        source_os_version,
                        content_hash,
                        vec,
                    )
                    if similar:
                        result["similar"] = similar
        if reembed_text is not None:
            self._finish_dedup_reembed(result["id"], reembed_text, undo)
        self._mirror()
        return result

    def _find_similar(self, vec: list[float], *, exclude_id: int | None = None) -> list[dict]:
        """Return active entries within SIMILAR_MAX_DISTANCE cosine distance.
        Caller holds self._lock."""
        rows = self.db.execute(
            "SELECT entry_id, distance FROM vec_entries "
            "WHERE embedding MATCH ? AND k = ? AND status = 'active'",
            (json.dumps(vec), SIMILAR_LIMIT + 1),
        ).fetchall()
        matched = [
            (eid, dist)
            for eid, dist in rows
            if eid != exclude_id
            and dist is not None
            and math.isfinite(dist)
            and dist < SIMILAR_MAX_DISTANCE
        ][:SIMILAR_LIMIT]
        if not matched:
            return []
        placeholders = ",".join("?" for _ in matched)
        claims = dict(
            self.db.execute(
                f"SELECT id, claim FROM entries WHERE id IN ({placeholders})",
                [eid for eid, _ in matched],
            ).fetchall()
        )
        return [
            {"id": eid, "claim": claims[eid], "distance": round(float(dist), 4)}
            for eid, dist in matched
            if eid in claims
        ]

    def _dedup_hit(self, content_hash, claim, rationale, tag_list, *, supersedes_id=None):
        """Merge into the active entry with this content hash, if any. Caller holds the lock.

        Returns (hit, reembed_text, undo): when the merge fills an empty rationale,
        reembed_text is the claim+rationale text to embed outside the lock; undo
        restores the old rationale if that embedding fails."""
        with self.db:
            existing = self.db.execute(
                "SELECT id, rationale, tags FROM entries"
                " WHERE content_hash = ? AND status = 'active'",
                (content_hash,),
            ).fetchone()
            if not existing:
                return None, None, None
            if supersedes_id is not None:
                raise ValueError(
                    "supersedes_id cannot be combined with a duplicate of an existing active entry"
                )
            old_rationale = existing[1]
            changed = self._merge_existing(
                existing[0], old_rationale, existing[2], rationale, tag_list
            )
            reembed_text = _embed_text(claim, rationale) if changed else None
            hit = {"id": existing[0], "status": "active", "deduplicated": True}
            undo = None
            if changed:
                entry_id = existing[0]

                def undo() -> None:
                    with self._lock:
                        with self.db:
                            self.db.execute(
                                "UPDATE entries SET rationale = ?, updated_at = ? WHERE id = ?",
                                (old_rationale, _now(), entry_id),
                            )
                            self.db.execute(
                                "UPDATE fts_entries SET rationale = ? WHERE rowid = ?",
                                (old_rationale or "", entry_id),
                            )

            return hit, reembed_text, undo

    def _finish_dedup_reembed(self, entry_id: int, text: str, undo) -> None:
        try:
            self._reembed_entry(entry_id, text)
        except Exception:
            undo()
            raise

    def _reembed_entry(self, entry_id: int, text: str) -> None:
        """Replace one entry's vector for a new embed text. Embeds outside the lock."""
        vec = self._embed_checked(text)
        with self._lock:
            with self.db:
                self.db.execute(
                    "UPDATE vec_entries SET embedding = ? WHERE entry_id = ?",
                    (json.dumps(vec), entry_id),
                )

    def _embed_checked(self, text: str) -> list[float]:
        vec = self.embed(text)
        if len(vec) != self.dim:
            raise EmbeddingDimensionError(
                f"embedding has {len(vec)} dims, store expects {self.dim}"
            )
        return vec

    def _merge_existing(self, entry_id, old_rationale, old_tags_json, rationale, tag_list) -> bool:
        merged_tags = json.loads(old_tags_json)
        merged_tags += [t for t in tag_list if t not in merged_tags]
        new_rationale = old_rationale
        if rationale and not old_rationale:
            new_rationale = rationale
        self.db.execute(
            "UPDATE entries SET rationale = ?, tags = ?, updated_at = ? WHERE id = ?",
            (new_rationale, json.dumps(merged_tags), _now(), entry_id),
        )
        if new_rationale != old_rationale:
            self.db.execute(
                "UPDATE fts_entries SET rationale = ? WHERE rowid = ?",
                (new_rationale or "", entry_id),
            )
            return True
        return False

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
        source_host,
        source_os,
        source_os_version,
        content_hash,
        vec,
    ) -> dict:
        now = _now()
        cur = self.db.execute(
            "INSERT INTO entries(kind, claim, rationale, status, supersedes_id,"
            " tags, source_agent, source_session, source_ref,"
            " source_host, source_os, source_os_version,"
            " content_hash, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                source_host,
                source_os,
                source_os_version,
                content_hash,
                now,
                now,
            ),
        )
        entry_id = cur.lastrowid
        self.db.execute(
            "INSERT INTO fts_entries(rowid, claim, rationale) VALUES (?,?,?)",
            (entry_id, claim, rationale or ""),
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
        source_host=None,
        source_os=None,
        source_os_version=None,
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
        _validate_text(source_agent, "source_agent", MAX_META_CHARS)
        _validate_text(source_session, "source_session", MAX_META_CHARS)
        _validate_text(source_host, "source_host", MAX_META_CHARS)
        _validate_text(source_os, "source_os", MAX_META_CHARS)
        _validate_text(source_os_version, "source_os_version", MAX_META_CHARS)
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
                    if claim is not None and new_claim != old_claim and old_status != "active":
                        raise ValueError(
                            "cannot revise a superseded or rejected entry"
                        )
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
                    if new_claim != old_claim:
                        self.db.execute(
                            "UPDATE fts_entries SET claim = ? WHERE rowid = ?",
                            (new_claim, entry_id),
                        )
                    self._sync_vec_status(entry_id, new_status)
                    result = {
                        "id": entry_id,
                        "status": new_status,
                        "deduplicated": False,
                        "created": False,
                    }
                else:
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
        vec = self._embed_checked(_embed_text(new_claim, new_rationale))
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
                    source_host,
                    source_os,
                    source_os_version,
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
        entry_clauses: list[str] = []
        entry_params: list = []
        if not include_superseded:
            entry_clauses.append("e.status = 'active'")
        if normalized_tags:
            tag_ph = ",".join("?" for _ in normalized_tags)
            entry_clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(e.tags) WHERE value IN ({tag_ph}))"
            )
            entry_params.extend(normalized_tags)
        if since is not None:
            entry_clauses.append("e.created_at >= ?")
            entry_params.append(since)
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
            knn_params: list = [json.dumps(qvec), pool]
            if normalized_tags or since is not None:
                knn_sql += (
                    " AND entry_id IN (SELECT e.id FROM entries e WHERE "
                    + " AND ".join(entry_clauses)
                    + ")"
                )
                knn_params.extend(entry_params)
            knn_rows = self.db.execute(knn_sql, knn_params).fetchall()
            for rank, (entry_id,) in enumerate(knn_rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            fts_query = " OR ".join(f'"{t}"' for t in tokens)
            fts_sql = (
                "SELECT f.rowid FROM fts_entries f "
                "JOIN entries e ON e.id = f.rowid WHERE fts_entries MATCH ?"
            )
            if entry_clauses:
                fts_sql += " AND " + " AND ".join(entry_clauses)
            fts_sql += " ORDER BY bm25(fts_entries, 2.0, 1.0) LIMIT ?"
            rows = self.db.execute(
                fts_sql, [fts_query, *entry_params, pool]
            ).fetchall()
            for rank, (entry_id,) in enumerate(rows, 1):
                scores[entry_id] = scores.get(entry_id, 0.0) + 1.0 / (RRF_K + rank)
            return self._hydrate(scores, limit, normalized_tags, include_superseded, since)

    def _hydrate(self, scores: dict, limit: int, tags, include_superseded: bool, since):
        if not scores:
            return []
        placeholders = ",".join("?" for _ in scores)
        status_clause = "" if include_superseded else "AND status = 'active'"
        rows = self.db.execute(
            f"SELECT {_ENTRY_COLS}"
            f" FROM entries WHERE id IN ({placeholders}) {status_clause}",
            list(scores),
        ).fetchall()
        wanted_tags = set(tags) if tags else None
        results = []
        for row in rows:
            entry = _row_to_entry(row, score=scores[row[0]])
            if wanted_tags and not (wanted_tags & set(entry["tags"])):
                continue
            if since and entry["created_at"] < since:
                continue
            results.append(entry)
        results.sort(key=lambda r: (-r["score"], r["id"]))
        return results[:limit]

    def get(self, entry_id: int, *, include_chain: bool = False) -> dict | None:
        if not isinstance(entry_id, int) or isinstance(entry_id, bool):
            raise ValueError("id must be an integer")
        with self._lock:
            row = self.db.execute(
                f"SELECT {_ENTRY_COLS} FROM entries WHERE id = ?",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            entry = _row_to_entry(row)
            if not include_chain:
                return entry
            seen: dict[int, dict] = {entry["id"]: dict(entry)}
            cur = entry
            while cur["supersedes_id"] is not None and cur["supersedes_id"] not in seen:
                prev_row = self.db.execute(
                    f"SELECT {_ENTRY_COLS} FROM entries WHERE id = ?",
                    (cur["supersedes_id"],),
                ).fetchone()
                if prev_row is None:
                    break
                prev_entry = _row_to_entry(prev_row)
                seen[prev_entry["id"]] = prev_entry
                cur = prev_entry
            queue = list(seen.keys())
            head = 0
            while head < len(queue):
                pid = queue[head]
                head += 1
                child_rows = self.db.execute(
                    f"SELECT {_ENTRY_COLS} FROM entries WHERE supersedes_id = ? ORDER BY id",
                    (pid,),
                ).fetchall()
                for child_row in child_rows:
                    if child_row[0] not in seen:
                        child = _row_to_entry(child_row)
                        seen[child["id"]] = child
                        queue.append(child["id"])
            entry["chain"] = sorted(seen.values(), key=lambda e: e["id"])
            return entry

    def list_entries(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        kind: str | None = None,
        tags=None,
        since=None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        status: str | None = "active",
    ) -> list[dict]:
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        limit = max(1, min(100, limit))
        _validate_text(kind, "kind", MAX_KIND_CHARS, required=kind is not None)
        _validate_text(
            source_agent, "source_agent", MAX_META_CHARS, required=source_agent is not None
        )
        _validate_text(
            source_host, "source_host", MAX_META_CHARS, required=source_host is not None
        )
        _validate_text(
            source_os, "source_os", MAX_META_CHARS, required=source_os is not None
        )
        normalized_tags = _normalize_tags(tags) if tags is not None else None
        if since is not None:
            since = _normalize_since(since)
        if status not in (None, "all", "active", "superseded", "rejected"):
            raise ValueError(
                f"status must be 'active', 'superseded', 'rejected', or 'all' (got {status!r})"
            )
        clauses: list[str] = []
        params: list = []
        if status not in (None, "all"):
            clauses.append("status = ?")
            params.append(status)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if source_agent is not None:
            clauses.append("source_agent = ?")
            params.append(source_agent)
        if source_host is not None:
            clauses.append("source_host = ?")
            params.append(source_host)
        if source_os is not None:
            clauses.append("source_os = ?")
            params.append(source_os)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since)
        if normalized_tags:
            tag_ph = ",".join("?" for _ in normalized_tags)
            clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(tags) WHERE value IN ({tag_ph}))"
            )
            params.extend(normalized_tags)
        sql = f"SELECT {_ENTRY_COLS} FROM entries"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._lock:
            rows = self.db.execute(sql, params).fetchall()
            return [_row_to_entry(r) for r in rows]

    def stats(self) -> dict:
        with self._lock:
            total = self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            by_status = dict(
                self.db.execute(
                    "SELECT status, COUNT(*) FROM entries GROUP BY status ORDER BY status"
                ).fetchall()
            )
            by_kind = dict(
                self.db.execute(
                    "SELECT kind, COUNT(*) FROM entries GROUP BY kind ORDER BY kind"
                ).fetchall()
            )
            by_agent = dict(
                self.db.execute(
                    "SELECT COALESCE(source_agent, 'unknown'), COUNT(*) "
                    "FROM entries GROUP BY 1 ORDER BY 2 DESC, 1 ASC"
                ).fetchall()
            )
            by_host = dict(
                self.db.execute(
                    "SELECT COALESCE(source_host, 'unknown'), COUNT(*) "
                    "FROM entries GROUP BY 1 ORDER BY 2 DESC, 1 ASC"
                ).fetchall()
            )
            by_os = dict(
                self.db.execute(
                    "SELECT COALESCE(source_os, 'unknown'), COUNT(*) "
                    "FROM entries GROUP BY 1 ORDER BY 2 DESC, 1 ASC"
                ).fetchall()
            )
            tag_rows = self.db.execute(
                "SELECT j.value, COUNT(*) AS cnt FROM entries e, json_each(e.tags) j "
                "WHERE e.status = 'active' GROUP BY j.value ORDER BY cnt DESC, j.value ASC LIMIT 20"
            ).fetchall()
            return {
                "total": total,
                "by_status": by_status,
                "by_kind": by_kind,
                "by_agent": by_agent,
                "by_host": by_host,
                "by_os": by_os,
                "top_tags": [{"tag": t, "count": c} for t, c in tag_rows],
            }

    def backup(self, dest_path: str | Path) -> int:
        dest = Path(dest_path)
        with self._lock:
            dst = sqlite3.connect(str(dest))
            try:
                self.db.backup(dst)
            finally:
                dst.close()
        return dest.stat().st_size

    def export_markdown_text(self) -> str:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, kind, claim, rationale, status, supersedes_id, tags,"
                " source_agent, source_host, source_os, source_os_version,"
                " created_at FROM entries ORDER BY id"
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
                    source_host,
                    source_os,
                    source_os_version,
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
                    if source_host:
                        lines.append(f"  - host: {source_host}")
                    os_label = _format_os(source_os, source_os_version)
                    if os_label:
                        lines.append(f"  - os: {os_label}")
                lines.append("")
            return "\n".join(lines)

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def close(self):
        with self._lock:
            self.db.close()
