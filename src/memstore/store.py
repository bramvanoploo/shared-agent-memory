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
import struct
import threading
from pathlib import Path
from datetime import datetime, timezone

RRF_K = 60
SCHEMA_VERSION = 4
MAX_CLAIM_CHARS = 20000
MAX_RATIONALE_CHARS = 20000
MAX_QUERY_CHARS = 2000
MAX_TAGS = 32
MAX_TAG_CHARS = 64
MAX_KIND_CHARS = 64
MAX_META_CHARS = 256
SIMILAR_MAX_DISTANCE = 0.12
SIMILAR_LIMIT = 3

_UNSET = object()  # distinguishes omitted from explicitly cleared in revise

_ENTRY_COLS = (
    "id, kind, claim, rationale, status, supersedes_id, tags,"
    " source_agent, source_session, source_ref,"
    " source_host, source_os, source_os_version, project,"
    " created_at, updated_at"
)

_ENTRY_COLS_E = (
    "e.id, e.kind, e.claim, e.rationale, e.status, e.supersedes_id, e.tags,"
    " e.source_agent, e.source_session, e.source_ref,"
    " e.source_host, e.source_os, e.source_os_version, e.project,"
    " e.created_at, e.updated_at"
)

_LIST_SORTS = {
    "created_desc": "e.created_at DESC, e.id DESC",
    "created_asc": "e.created_at ASC, e.id ASC",
    "updated_desc": "e.updated_at DESC, e.id DESC",
    "updated_asc": "e.updated_at ASC, e.id ASC",
    "id_desc": "e.id DESC",
    "id_asc": "e.id ASC",
    "kind_asc": "e.kind ASC, e.created_at DESC, e.id DESC",
    "project_asc": "(e.project IS NULL) ASC, LOWER(e.project) ASC, e.created_at DESC, e.id DESC",
}

_MIRROR_SELECT = (
    "SELECT id, kind, claim, rationale, status, supersedes_id, tags,"
    " source_agent, source_session, source_host, source_os,"
    " source_os_version, project, created_at FROM entries"
)


def _pack_vec(vec) -> bytes:
    """Pack a float vector as a compact little-endian float32 blob for sqlite-vec."""
    try:
        return struct.pack(f"<{len(vec)}f", *vec)
    except OverflowError as e:
        raise ValueError("embedding value out of float32 range") from e


def _project_from_tags(tags) -> str | None:
    """Return the first non-empty project name from `project:<name>` tags, if any."""
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("project:"):
            name = tag[len("project:") :].strip()
            if name:
                return name[:MAX_META_CHARS]
    return None


def _mirror_key(
    entry_id: int, kind: str, claim: str, project: str | None = None
) -> tuple[str, str]:
    subdir = _slug(kind) or "misc"
    claim_slug = _slug(claim) or str(entry_id)
    proj_slug = _slug(project) if project else ""
    stem = f"{proj_slug}_{claim_slug}" if proj_slug else claim_slug
    return (subdir, stem)


def _render_mirror_group(fmt: str, group: list) -> str:
    if fmt == "md":
        return "\n---\n\n".join(_entry_md(row) for row in group)
    return json.dumps([_entry_json(row) for row in group], indent=2) + "\n"


def _write_mirror_file(path: Path, body: str) -> None:
    # Skip unchanged files so writes avoid unnecessary disk churn.
    try:
        if path.read_text(encoding="utf-8") == body:
            return
    except (OSError, UnicodeDecodeError):
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def _ensure_provenance_columns(db: sqlite3.Connection) -> None:
    """Add missing provenance/project columns and backfill project from tags once."""
    cols = {
        row[1]
        for row in db.execute("PRAGMA table_info(entries)").fetchall()
    }
    for col in ("source_host", "source_os", "source_os_version"):
        if col not in cols:
            db.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
    if "project" not in cols:
        db.execute("ALTER TABLE entries ADD COLUMN project TEXT")
        rows = db.execute(
            "SELECT id, tags FROM entries WHERE project IS NULL AND tags LIKE '%project:%'"
        ).fetchall()
        for entry_id, tags_json in rows:
            proj = _project_from_tags(json.loads(tags_json))
            if proj:
                db.execute(
                    "UPDATE entries SET project = ? WHERE id = ?",
                    (proj, entry_id),
                )


def _prune_empty_dir(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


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
        "project": row[13],
        "created_at": row[14],
        "updated_at": row[15],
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
        project,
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
        "project": project,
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
        project,
        created_at,
    ) = row
    lines = [f"#{entry_id} {kind} — {status}", "", claim, ""]
    if rationale:
        lines.append(f"rationale: {rationale}")
    if project:
        lines.append(f"project: {project}")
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
        self._mirror_index: dict[tuple[str, str], set[int]] = {}
        if self.mirror_dir:
            self.mirror_dir.mkdir(parents=True, exist_ok=True)
            self._mirror()  # catch-up: a mode/format switch syncs on restart

    def _mirror_index_add(self, key: tuple[str, str], entry_id: int) -> None:
        if self.mirror_dir is not None:
            self._mirror_index.setdefault(key, set()).add(entry_id)

    def _mirror_index_remove(self, key: tuple[str, str], entry_id: int) -> None:
        if self.mirror_dir is None:
            return
        ids = self._mirror_index.get(key)
        if ids is None:
            return
        ids.discard(entry_id)
        if not ids:
            self._mirror_index.pop(key, None)

    def _mirror(self) -> None:
        """Full startup sync for per-entry mirrors; no-op when mirror_dir is unset.
        Layout per format: memory-<fmt>/<kind>/<slug>.<fmt>, one file per
        (kind, slug) with same-slug entries merged; rebuilds _mirror_index,
        prunes stale files/empty dirs, removes the unused format's tree, and
        repairs any corrupt files. Subsequent writes use _mirror_targets()."""
        if self.mirror_dir is None:
            return
        active = {"md", "json"} if self.mirror_format == "both" else {self.mirror_format}
        with self._lock:
            rows = self.db.execute(f"{_MIRROR_SELECT} ORDER BY id").fetchall()
            self._mirror_index = {}
            for row in rows:
                self._mirror_index_add(_mirror_key(row[0], row[1], row[2], row[12]), row[0])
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
            grouped.setdefault(_mirror_key(row[0], row[1], row[2], row[12]), []).append(row)
        wanted = set()
        for (subdir, slug), group in grouped.items():
            wanted.add(f"{subdir}/{slug}.{fmt}")
            kind_dir = root / subdir
            kind_dir.mkdir(parents=True, exist_ok=True)
            _write_mirror_file(
                kind_dir / f"{slug}.{fmt}", _render_mirror_group(fmt, group)
            )
        for path in root.rglob(f"*.{fmt}"):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel not in wanted:
                path.unlink()
                _prune_empty_dir(path.parent)

    def _mirror_targets(self, targets: set[tuple[str, str]]) -> None:
        """Incrementally update mirror files for the given (kind, slug) keys.
        The lock covers DB reads AND file writes so a writer cannot overwrite
        or delete a newer writer's mirror state."""
        if self.mirror_dir is None or not targets:
            return
        active = {"md", "json"} if self.mirror_format == "both" else {self.mirror_format}
        with self._lock:
            for key in targets:
                subdir, slug = key
                ids = sorted(self._mirror_index.get(key, ()))
                group = []
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    group = self.db.execute(
                        f"{_MIRROR_SELECT} WHERE id IN ({placeholders}) ORDER BY id",
                        ids,
                    ).fetchall()
                if not group:
                    for fmt in active:
                        path = self.mirror_dir / f"memory-{fmt}" / subdir / f"{slug}.{fmt}"
                        path.unlink(missing_ok=True)
                        _prune_empty_dir(path.parent)
                else:
                    for fmt in active:
                        kind_dir = self.mirror_dir / f"memory-{fmt}" / subdir
                        kind_dir.mkdir(parents=True, exist_ok=True)
                        _write_mirror_file(
                            kind_dir / f"{slug}.{fmt}",
                            _render_mirror_group(fmt, group),
                        )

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
                    project TEXT,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            _ensure_provenance_columns(self.db)
            duplicates = self.db.execute(
                "SELECT GROUP_CONCAT(id) FROM entries WHERE status = 'active'"
                " GROUP BY content_hash, COALESCE(project, '') HAVING COUNT(*) > 1 LIMIT 5"
            ).fetchall()
            if duplicates:
                ids = sorted({int(i) for (joined,) in duplicates for i in joined.split(",")})
                raise RuntimeError(
                    "duplicate active entries share content_hash and project"
                    f" (example ids: {', '.join(map(str, ids[:5]))})"
                )
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_active_content_hash ON entries(content_hash, COALESCE(project, '')) WHERE status='active'"
            )
            self.db.execute("DROP INDEX IF EXISTS idx_entries_content_hash")
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_supersedes_id ON entries(supersedes_id)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_status_created "
                "ON entries(status, created_at DESC, id DESC)"
            )
            self._ensure_fts_table()
            self._ensure_vec_table()
            if version < SCHEMA_VERSION:
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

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
        project=None,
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
        _validate_text(project, "project", MAX_META_CHARS)
        if supersedes_id is not None and (not isinstance(supersedes_id, int) or isinstance(supersedes_id, bool)):
            raise ValueError("supersedes_id must be an integer")
        content_hash = hashlib.sha256(normalize_claim(claim).encode()).hexdigest()
        tag_list = _normalize_tags(tags)
        effective_project = project.strip() if isinstance(project, str) and project.strip() else _project_from_tags(tag_list)
        with self._lock:
            hit, reembed_text, undo, dedup_keys = self._dedup_hit(
                content_hash,
                claim,
                rationale,
                tag_list,
                effective_project,
                supersedes_id=supersedes_id,
            )
            if hit and len(dedup_keys) == 2:
                self._mirror_index_remove(dedup_keys[0], hit["id"])
                self._mirror_index_add(dedup_keys[1], hit["id"])
        if hit:
            if reembed_text is not None:
                self._finish_dedup_reembed(hit["id"], reembed_text, undo)
            self._mirror_targets(set(dedup_keys))
            return hit
        # Embed outside the lock: the embedder is a network call (seconds at
        # worst) and must not block other readers/writers or /health while it runs.
        vec = self._embed_checked(_embed_text(claim, rationale))
        reembed_text = None
        targets: set[tuple[str, str]] = set()
        with self._lock:
            # Re-check: a concurrent writer may have inserted the same claim
            # while we were embedding.
            hit, reembed_text, undo, dedup_keys = self._dedup_hit(
                content_hash,
                claim,
                rationale,
                tag_list,
                effective_project,
                supersedes_id=supersedes_id,
            )
            if hit:
                result = hit
                if len(dedup_keys) == 2:
                    self._mirror_index_remove(dedup_keys[0], hit["id"])
                    self._mirror_index_add(dedup_keys[1], hit["id"])
                targets.update(dedup_keys)
            else:
                sup_row = None
                with self.db:
                    if self.mirror_dir is not None and supersedes_id is not None:
                        sup_row = self.db.execute(
                            "SELECT id, kind, claim, project FROM entries WHERE id = ?",
                            (supersedes_id,),
                        ).fetchone()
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
                        effective_project,
                        content_hash,
                        vec,
                    )
                    if similar:
                        result["similar"] = similar
                if self.mirror_dir is not None:
                    new_key = _mirror_key(result["id"], kind, claim, effective_project)
                    self._mirror_index_add(new_key, result["id"])
                    targets.add(new_key)
                    if sup_row is not None:
                        targets.add(_mirror_key(sup_row[0], sup_row[1], sup_row[2], sup_row[3]))
        if reembed_text is not None:
            self._finish_dedup_reembed(result["id"], reembed_text, undo)
        self._mirror_targets(targets)
        return result

    def _find_similar(self, vec: list[float], *, exclude_id: int | None = None) -> list[dict]:
        """Return active entries within SIMILAR_MAX_DISTANCE cosine distance.
        Caller holds self._lock."""
        rows = self.db.execute(
            "SELECT entry_id, distance FROM vec_entries "
            "WHERE embedding MATCH ? AND k = ? AND status = 'active'",
            (_pack_vec(vec), SIMILAR_LIMIT + 1),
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

    def _dedup_hit(
        self, content_hash, claim, rationale, tag_list, project=None, *, supersedes_id=None
    ):
        """Merge into the active entry with this content hash, if any. Caller holds the lock.

        Returns (hit, reembed_text, undo, mirror_keys): when the merge fills an empty
        rationale, reembed_text is the claim+rationale text to embed outside the lock;
        undo restores the old rationale if that embedding fails. mirror_keys is
        (old_key,) or (old_key, new_key) if filling project changed the mirror key."""
        with self.db:
            if project is None:
                existing = self.db.execute(
                    "SELECT id, kind, claim, rationale, tags, project FROM entries"
                    " WHERE content_hash = ? AND status = 'active' AND project IS NULL"
                    " ORDER BY id ASC LIMIT 1",
                    (content_hash,),
                ).fetchone()
            else:
                existing = self.db.execute(
                    "SELECT id, kind, claim, rationale, tags, project FROM entries"
                    " WHERE content_hash = ? AND status = 'active'"
                    " AND (project = ? OR project IS NULL)"
                    " ORDER BY (project IS NULL) ASC, id ASC LIMIT 1",
                    (content_hash, project),
                ).fetchone()
            if not existing:
                return None, None, None, ()
            if supersedes_id is not None:
                raise ValueError(
                    "supersedes_id cannot be combined with a duplicate of an existing active entry"
                )
            old_rationale = existing[3]
            old_project = existing[5]
            changed, new_project = self._merge_existing(
                existing[0], old_rationale, existing[4], old_project, rationale, tag_list, project
            )
            reembed_text = _embed_text(claim, rationale) if changed else None
            hit = {"id": existing[0], "status": "active", "deduplicated": True}
            old_key = _mirror_key(existing[0], existing[1], existing[2], old_project)
            new_key = _mirror_key(existing[0], existing[1], existing[2], new_project)
            mirror_keys = (old_key, new_key) if old_key != new_key else (old_key,)
            undo = None
            if changed:
                entry_id = existing[0]

                def undo() -> None:
                    with self._lock:
                        with self.db:
                            self.db.execute(
                                "UPDATE entries SET rationale = ?, project = ?, updated_at = ?"
                                " WHERE id = ?",
                                (old_rationale, old_project, _now(), entry_id),
                            )
                            self.db.execute(
                                "UPDATE fts_entries SET rationale = ? WHERE rowid = ?",
                                (old_rationale or "", entry_id),
                            )
                        if old_key != new_key:
                            self._mirror_index_remove(new_key, entry_id)
                            self._mirror_index_add(old_key, entry_id)

            return hit, reembed_text, undo, mirror_keys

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
                    (_pack_vec(vec), entry_id),
                )

    def _embed_checked(self, text: str) -> list[float]:
        vec = self.embed(text)
        if len(vec) != self.dim:
            raise EmbeddingDimensionError(
                f"embedding has {len(vec)} dims, store expects {self.dim}"
            )
        return vec

    def _merge_existing(
        self, entry_id, old_rationale, old_tags_json, old_project, rationale, tag_list, project
    ) -> tuple[bool, str | None]:
        merged_tags = json.loads(old_tags_json)
        merged_tags += [t for t in tag_list if t not in merged_tags]
        new_rationale = old_rationale
        if rationale and not old_rationale:
            new_rationale = rationale
        new_project = old_project
        if project and not old_project:
            new_project = project
        self.db.execute(
            "UPDATE entries SET rationale = ?, tags = ?, project = ?, updated_at = ? WHERE id = ?",
            (new_rationale, json.dumps(merged_tags), new_project, _now(), entry_id),
        )
        if new_rationale != old_rationale:
            self.db.execute(
                "UPDATE fts_entries SET rationale = ? WHERE rowid = ?",
                (new_rationale or "", entry_id),
            )
            return True, new_project
        return False, new_project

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
        project,
        content_hash,
        vec,
    ) -> dict:
        now = _now()
        if supersedes_id is not None:
            self.db.execute(
                "UPDATE entries SET status = 'superseded', updated_at = ? WHERE id = ?",
                (now, supersedes_id),
            )
            self._sync_vec_status(supersedes_id, "superseded")
        cur = self.db.execute(
            "INSERT INTO entries(kind, claim, rationale, status, supersedes_id,"
            " tags, source_agent, source_session, source_ref,"
            " source_host, source_os, source_os_version, project,"
            " content_hash, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                project,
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
            (entry_id, _pack_vec(vec), "active"),
        )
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
        rationale=_UNSET,
        tags=None,
        status=None,
        source_agent=None,
        source_session=None,
        source_host=None,
        source_os=None,
        source_os_version=None,
        project=_UNSET,
    ) -> dict:
        if status is not None:
            if status not in ("active", "superseded", "rejected"):
                raise ValueError(
                    f"status must be 'active', 'superseded', or 'rejected' (got {status!r})"
                )
            if claim is not None or rationale is not _UNSET:
                raise ValueError(
                    "status is an in-place edit; it cannot be combined with claim/rationale changes"
                )
        _validate_text(claim, "claim", MAX_CLAIM_CHARS, required=claim is not None)
        if rationale is not _UNSET:
            _validate_text(rationale, "rationale", MAX_RATIONALE_CHARS)
        _validate_text(source_agent, "source_agent", MAX_META_CHARS)
        _validate_text(source_session, "source_session", MAX_META_CHARS)
        _validate_text(source_host, "source_host", MAX_META_CHARS)
        _validate_text(source_os, "source_os", MAX_META_CHARS)
        _validate_text(source_os_version, "source_os_version", MAX_META_CHARS)
        if project is not _UNSET:
            _validate_text(project, "project", MAX_META_CHARS)
        new_tags = _normalize_tags(tags) if tags is not None else None
        result = None
        old_key = None
        in_place_new_key = None
        with self._lock:
            with self.db:
                row = self.db.execute(
                    "SELECT kind, claim, rationale, status, tags, project, source_agent"
                    " FROM entries WHERE id = ?",
                    (entry_id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"no entry {entry_id}")
                (
                    kind,
                    old_claim,
                    old_rationale,
                    old_status,
                    old_tags_json,
                    old_project,
                    old_source_agent,
                ) = row
                if self.mirror_dir is not None:
                    old_key = _mirror_key(entry_id, kind, old_claim, old_project)
                new_claim = claim if claim is not None else old_claim
                if rationale is _UNSET:
                    new_rationale = old_rationale
                elif rationale is None:
                    new_rationale = None
                else:
                    new_rationale = rationale
                effective_tags = new_tags if new_tags is not None else json.loads(old_tags_json)
                if project is _UNSET:
                    effective_project = old_project
                elif project is None:
                    effective_project = None
                else:
                    effective_project = project.strip() or None
                effective_source_agent = (
                    source_agent if source_agent is not None else old_source_agent
                )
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
                    if effective_project != old_project and new_status == "active":
                        dup_hash = hashlib.sha256(
                            normalize_claim(new_claim).encode()
                        ).hexdigest()
                        if effective_project is None:
                            duplicate = self.db.execute(
                                "SELECT id FROM entries WHERE content_hash = ? "
                                "AND status = 'active' AND project IS NULL AND id != ?",
                                (dup_hash, entry_id),
                            ).fetchone()
                        else:
                            duplicate = self.db.execute(
                                "SELECT id FROM entries WHERE content_hash = ? "
                                "AND status = 'active' AND project = ? AND id != ?",
                                (dup_hash, effective_project, entry_id),
                            ).fetchone()
                        if duplicate:
                            raise ValueError(
                                "revised claim already exists as an active entry"
                            )
                    self.db.execute(
                        "UPDATE entries SET claim = ?, rationale = ?, status = ?, "
                        "tags = ?, project = ?, source_agent = ?, updated_at = ? WHERE id = ?",
                        (
                            new_claim,
                            new_rationale,
                            new_status,
                            json.dumps(effective_tags),
                            effective_project,
                            effective_source_agent,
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
                    if self.mirror_dir is not None:
                        in_place_new_key = _mirror_key(entry_id, kind, new_claim, effective_project)
                else:
                    if old_status != "active":
                        raise ValueError(
                            "cannot revise a superseded or rejected entry"
                        )
                    content_hash = hashlib.sha256(
                        normalize_claim(new_claim).encode()
                    ).hexdigest()
            if result is not None and old_key is not None and old_key != in_place_new_key:
                self._mirror_index_remove(old_key, entry_id)
                self._mirror_index_add(in_place_new_key, entry_id)
        if result is not None:
            if old_key is not None:
                self._mirror_targets({old_key, in_place_new_key})
            return result
        # Embed outside the lock (see remember).
        vec = self._embed_checked(_embed_text(new_claim, new_rationale))
        new_key = None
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
                if effective_project is None:
                    duplicate = self.db.execute(
                        "SELECT id FROM entries WHERE content_hash = ? "
                        "AND status = 'active' AND project IS NULL AND id != ?",
                        (content_hash, entry_id),
                    ).fetchone()
                else:
                    duplicate = self.db.execute(
                        "SELECT id FROM entries WHERE content_hash = ? "
                        "AND status = 'active' AND project = ? AND id != ?",
                        (content_hash, effective_project, entry_id),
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
                    effective_source_agent,
                    source_session,
                    None,
                    source_host,
                    source_os,
                    source_os_version,
                    effective_project,
                    content_hash,
                    vec,
                )
                result["created"] = True
            if self.mirror_dir is not None:
                new_key = _mirror_key(result["id"], kind, new_claim, effective_project)
                self._mirror_index_add(new_key, result["id"])
        if old_key is not None and new_key is not None:
            self._mirror_targets({old_key, new_key})
        return result

    def forget(self, entry_id: int) -> bool:
        targets: set[tuple[str, str]] = set()
        with self._lock:
            target_row = None
            child_rows = ()
            if self.mirror_dir is not None:
                target_row = self.db.execute(
                    "SELECT id, kind, claim, project FROM entries WHERE id = ?", (entry_id,)
                ).fetchone()
                if target_row is None:
                    return False
                child_rows = self.db.execute(
                    "SELECT id, kind, claim, project FROM entries WHERE supersedes_id = ?", (entry_id,)
                ).fetchall()
            with self.db:
                pre = self.db.execute(
                    "SELECT e.supersedes_id, p.status, p.content_hash, p.project,"
                    " p.kind, p.claim"
                    " FROM entries e LEFT JOIN entries p ON p.id = e.supersedes_id"
                    " WHERE e.id = ?",
                    (entry_id,),
                ).fetchone()
                if pre is None:
                    return False
                pred_id, pred_status, pred_hash, pred_project, pred_kind, pred_claim = pre
                cur = self.db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
                if cur.rowcount == 0:
                    return False
                self.db.execute("DELETE FROM fts_entries WHERE rowid = ?", (entry_id,))
                self.db.execute(
                    "DELETE FROM vec_entries WHERE entry_id = ?", (entry_id,)
                )
                # FK ON DELETE SET NULL nulls successors' supersedes_id
                restored = None
                if pred_id is not None:
                    remaining = self.db.execute(
                        "SELECT 1 FROM entries WHERE supersedes_id = ?", (pred_id,)
                    ).fetchone()
                    if remaining is None and pred_status == "superseded":
                        duplicate = self.db.execute(
                            "SELECT 1 FROM entries WHERE status = 'active'"
                            " AND content_hash = ? AND COALESCE(project, '') = COALESCE(?, '')",
                            (pred_hash, pred_project),
                        ).fetchone()
                        if duplicate is None:
                            self.db.execute(
                                "UPDATE entries SET status = 'active', updated_at = ? WHERE id = ?",
                                (_now(), pred_id),
                            )
                            self._sync_vec_status(pred_id, "active")
                            restored = (pred_id, pred_kind, pred_claim, pred_project)
            if target_row is not None:
                old_key = _mirror_key(target_row[0], target_row[1], target_row[2], target_row[3])
                self._mirror_index_remove(old_key, entry_id)
                targets = {old_key} | {
                    _mirror_key(r[0], r[1], r[2], r[3]) for r in child_rows
                }
                if restored is not None:
                    targets.add(_mirror_key(*restored))
        self._mirror_targets(targets)
        return True

    # -- reads ----------------------------------------------------------------

    def recall(
        self,
        query: str,
        *,
        limit: int = 8,
        offset: int = 0,
        tags=None,
        include_superseded: bool = False,
        since=None,
        project: str | None = None,
        kind: str | None = None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if len(query) > MAX_QUERY_CHARS:
            raise ValueError(f"query exceeds {MAX_QUERY_CHARS} characters")
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        limit = max(1, min(100, limit))
        _validate_text(project, "project", MAX_META_CHARS, required=project is not None)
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
        if status not in (None, "all", "active", "superseded", "rejected"):
            raise ValueError(
                f"status must be 'active', 'superseded', 'rejected', or 'all' (got {status!r})"
            )
        effective_status = (
            status if status is not None else ("all" if include_superseded else "active")
        )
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
        # sqlite-vec rejects k > 4096; larger offsets just slice past the pool to [].
        pool = min(4096, max(50, (offset + limit) * 4))
        entry_clauses: list[str] = []
        entry_params: list = []
        if effective_status != "all":
            entry_clauses.append("e.status = ?")
            entry_params.append(effective_status)
        if project is not None:
            entry_clauses.append("e.project = ?")
            entry_params.append(project)
        if kind is not None:
            entry_clauses.append("e.kind = ?")
            entry_params.append(kind)
        if source_agent is not None:
            entry_clauses.append("e.source_agent = ?")
            entry_params.append(source_agent)
        if source_host is not None:
            entry_clauses.append("e.source_host = ?")
            entry_params.append(source_host)
        if source_os is not None:
            entry_clauses.append("e.source_os = ?")
            entry_params.append(source_os)
        if normalized_tags:
            tag_ph = ",".join("?" for _ in normalized_tags)
            entry_clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(e.tags) WHERE value IN ({tag_ph}))"
            )
            entry_params.extend(normalized_tags)
        if since is not None:
            entry_clauses.append("e.created_at >= ?")
            entry_params.append(since)
        has_extra_filter = any(
            v is not None for v in (project, kind, source_agent, source_host, source_os, since)
        ) or bool(normalized_tags)
        with self._lock:
            scores: dict[int, float] = {}
            knn_sql = "SELECT entry_id FROM vec_entries WHERE embedding MATCH ? AND k = ?"
            knn_params: list = [_pack_vec(qvec), pool]
            if effective_status != "all":
                knn_sql += " AND status = ?"
                knn_params.append(effective_status)
            if has_extra_filter:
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
            return self._hydrate(
                scores,
                limit,
                normalized_tags,
                effective_status,
                since,
                project,
                kind=kind,
                source_agent=source_agent,
                source_host=source_host,
                source_os=source_os,
                offset=offset,
            )

    def _hydrate(
        self,
        scores: dict,
        limit: int,
        tags,
        status: str,
        since,
        project: str | None = None,
        *,
        kind: str | None = None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        offset: int = 0,
    ):
        if not scores:
            return []
        placeholders = ",".join("?" for _ in scores)
        params: list = list(scores)
        status_clause = ""
        if status != "all":
            status_clause = "AND status = ?"
            params.append(status)
        rows = self.db.execute(
            f"SELECT {_ENTRY_COLS}"
            f" FROM entries WHERE id IN ({placeholders}) {status_clause}",
            params,
        ).fetchall()
        wanted_tags = set(tags) if tags else None
        results = []
        for row in rows:
            entry = _row_to_entry(row, score=scores[row[0]])
            if project is not None and entry["project"] != project:
                continue
            if kind is not None and entry["kind"] != kind:
                continue
            if source_agent is not None and entry["source_agent"] != source_agent:
                continue
            if source_host is not None and entry["source_host"] != source_host:
                continue
            if source_os is not None and entry["source_os"] != source_os:
                continue
            if wanted_tags and not (wanted_tags & set(entry["tags"])):
                continue
            if since and entry["created_at"] < since:
                continue
            results.append(entry)
        results.sort(key=lambda r: (-r["score"], r["id"]))
        return results[offset : offset + limit]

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
            rows = self.db.execute(
                f"""
                WITH RECURSIVE ancestors(id) AS (
                    SELECT id FROM entries WHERE id = ?
                    UNION
                    SELECT e.supersedes_id FROM entries e JOIN ancestors a ON e.id = a.id
                    WHERE e.supersedes_id IS NOT NULL
                ),
                descendants(id) AS (
                    SELECT id FROM ancestors
                    UNION
                    SELECT e.id FROM entries e JOIN descendants d ON e.supersedes_id = d.id
                )
                SELECT {_ENTRY_COLS} FROM entries WHERE id IN (SELECT id FROM descendants)
                ORDER BY id
                """,
                (entry["id"],),
            ).fetchall()
            entry["chain"] = [_row_to_entry(r) for r in rows]
            return entry

    def _prepare_list_query(
        self,
        *,
        limit: int = 20,
        cursor: tuple[str, int] | None = None,
        offset: int = 0,
        sort: str = "created_desc",
        q: str | None = None,
        kind: str | None = None,
        tags=None,
        since=None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        project: str | None = None,
        status: str | None = "active",
    ):
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if not isinstance(sort, str) or (sort not in _LIST_SORTS and sort != "relevance"):
            allowed = ", ".join([*_LIST_SORTS.keys(), "relevance"])
            raise ValueError(f"sort must be one of: {allowed} (got {sort!r})")
        if q is not None:
            _validate_text(q, "q", MAX_QUERY_CHARS)
        q_trimmed = q.strip() if q is not None else ""
        if sort == "relevance" and not q_trimmed:
            raise ValueError("sort='relevance' requires a non-empty query 'q'")
        if cursor is not None:
            if offset != 0:
                raise ValueError("cursor cannot be combined with offset")
            if sort != "created_desc":
                raise ValueError("cursor cannot be combined with non-default sort")
            if q_trimmed:
                raise ValueError("cursor cannot be combined with query 'q'")
            if (
                not isinstance(cursor, tuple)
                or len(cursor) != 2
                or not isinstance(cursor[0], str)
                or not isinstance(cursor[1], int)
                or isinstance(cursor[1], bool)
            ):
                raise ValueError("cursor must be a (created_at, id) tuple")
            try:
                datetime.fromisoformat(cursor[0])
            except (TypeError, ValueError):
                raise ValueError(
                    f"cursor created_at must be an ISO-8601 datetime (got {cursor[0]!r})"
                )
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
        _validate_text(
            project, "project", MAX_META_CHARS, required=project is not None
        )
        normalized_tags = _normalize_tags(tags) if tags is not None else None
        if since is not None:
            since = _normalize_since(since)
        if status not in (None, "all", "active", "superseded", "rejected"):
            raise ValueError(
                f"status must be 'active', 'superseded', 'rejected', or 'all' (got {status!r})"
            )
        from_sql = "entries e"
        base_clauses: list[str] = []
        base_params: list = []
        if q_trimmed:
            tokens = re.findall(r"\w+", q_trimmed, re.UNICODE)
            if not tokens:
                return None  # punctuation-only query safely matches nothing
            from_sql = "entries e JOIN fts_entries ON fts_entries.rowid = e.id"
            base_clauses.append("fts_entries MATCH ?")
            base_params.append(" AND ".join(f'"{t}"*' for t in tokens))
        if status not in (None, "all"):
            base_clauses.append("e.status = ?")
            base_params.append(status)
        if kind is not None:
            base_clauses.append("e.kind = ?")
            base_params.append(kind)
        if source_agent is not None:
            base_clauses.append("e.source_agent = ?")
            base_params.append(source_agent)
        if source_host is not None:
            base_clauses.append("e.source_host = ?")
            base_params.append(source_host)
        if source_os is not None:
            base_clauses.append("e.source_os = ?")
            base_params.append(source_os)
        if project is not None:
            base_clauses.append("e.project = ?")
            base_params.append(project)
        if since is not None:
            base_clauses.append("e.created_at >= ?")
            base_params.append(since)
        if normalized_tags:
            tag_ph = ",".join("?" for _ in normalized_tags)
            base_clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(e.tags) WHERE value IN ({tag_ph}))"
            )
            base_params.extend(normalized_tags)
        order_sql = (
            "bm25(fts_entries, 2.0, 1.0) ASC, e.id DESC"
            if sort == "relevance"
            else _LIST_SORTS[sort]
        )
        return (from_sql, base_clauses, base_params, order_sql, limit, cursor, offset)

    def list_entries(
        self,
        *,
        limit: int = 20,
        cursor: tuple[str, int] | None = None,
        offset: int = 0,
        sort: str = "created_desc",
        q: str | None = None,
        kind: str | None = None,
        tags=None,
        since=None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        project: str | None = None,
        status: str | None = "active",
    ) -> list[dict]:
        prepared = self._prepare_list_query(
            limit=limit,
            cursor=cursor,
            offset=offset,
            sort=sort,
            q=q,
            kind=kind,
            tags=tags,
            since=since,
            source_agent=source_agent,
            source_host=source_host,
            source_os=source_os,
            project=project,
            status=status,
        )
        if prepared is None:
            return []
        from_sql, base_clauses, base_params, order_sql, eff_limit, cur, off = prepared
        clauses = list(base_clauses)
        params = list(base_params)
        if cur is not None:
            # Keyset cursor: rows strictly older than the last row of the previous page.
            clauses.append("(e.created_at < ? OR (e.created_at = ? AND e.id < ?))")
            params.extend([cur[0], cur[0], cur[1]])
        sql = f"SELECT {_ENTRY_COLS_E} FROM {from_sql}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {order_sql} LIMIT ?"
        params.append(eff_limit)
        if off:
            sql += " OFFSET ?"
            params.append(off)
        with self._lock:
            rows = self.db.execute(sql, params).fetchall()
            return [_row_to_entry(r) for r in rows]

    def list_entries_page(
        self,
        *,
        limit: int = 20,
        cursor: tuple[str, int] | None = None,
        offset: int = 0,
        sort: str = "created_desc",
        q: str | None = None,
        kind: str | None = None,
        tags=None,
        since=None,
        source_agent: str | None = None,
        source_host: str | None = None,
        source_os: str | None = None,
        project: str | None = None,
        status: str | None = "active",
    ) -> tuple[list[dict], int]:
        prepared = self._prepare_list_query(
            limit=limit,
            cursor=cursor,
            offset=offset,
            sort=sort,
            q=q,
            kind=kind,
            tags=tags,
            since=since,
            source_agent=source_agent,
            source_host=source_host,
            source_os=source_os,
            project=project,
            status=status,
        )
        if prepared is None:
            return ([], 0)
        from_sql, base_clauses, base_params, order_sql, eff_limit, cur, off = prepared
        count_sql = f"SELECT COUNT(*) FROM {from_sql}"
        if base_clauses:
            count_sql += " WHERE " + " AND ".join(base_clauses)
        clauses = list(base_clauses)
        params = list(base_params)
        if cur is not None:
            clauses.append("(e.created_at < ? OR (e.created_at = ? AND e.id < ?))")
            params.extend([cur[0], cur[0], cur[1]])
        sql = f"SELECT {_ENTRY_COLS_E} FROM {from_sql}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {order_sql} LIMIT ?"
        params.append(eff_limit)
        if off:
            sql += " OFFSET ?"
            params.append(off)
        with self._lock:
            total = self.db.execute(count_sql, base_params).fetchone()[0]
            rows = self.db.execute(sql, params).fetchall()
            return ([_row_to_entry(r) for r in rows], total)

    def facets(self) -> dict:
        """Return exact non-null filter values and counts for UI dropdowns."""
        def _bucket(col: str) -> list[dict]:
            rows = self.db.execute(
                f"SELECT {col}, COUNT(*) FROM entries"
                f" WHERE {col} IS NOT NULL AND {col} != ''"
                f" GROUP BY {col} ORDER BY 2 DESC, 1 ASC"
            ).fetchall()
            return [{"value": v, "count": c} for v, c in rows]

        with self._lock:
            total = self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            by_status = dict(
                self.db.execute(
                    "SELECT status, COUNT(*) FROM entries GROUP BY status ORDER BY status"
                ).fetchall()
            )
            tag_rows = self.db.execute(
                "SELECT j.value, COUNT(*) AS cnt FROM entries e, json_each(e.tags) j"
                " GROUP BY j.value ORDER BY cnt DESC, j.value ASC LIMIT 200"
            ).fetchall()
            return {
                "total": total,
                "by_status": by_status,
                "kinds": _bucket("kind"),
                "projects": _bucket("project"),
                "agents": _bucket("source_agent"),
                "hosts": _bucket("source_host"),
                "os": _bucket("source_os"),
                "tags": [{"value": t, "count": c} for t, c in tag_rows],
            }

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
            by_project = dict(
                self.db.execute(
                    "SELECT COALESCE(project, 'none'), COUNT(*) "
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
                "by_project": by_project,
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
                " source_agent, source_host, source_os, source_os_version, project,"
                " created_at FROM entries ORDER BY id"
            ).fetchall()
            by_kind: dict[str, list] = {}
            for row in rows:
                by_kind.setdefault(row[1], []).append(row)
        # Render outside the lock: the snapshot is already in memory.
        lines = ["# Memory export", ""]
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
                project,
                created_at,
            ) in by_kind[kind]:
                chain = f" — supersedes #{supersedes_id}" if supersedes_id else ""
                lines.append(
                    f"- [#{entry_id}] ({status}, {created_at[:10]}, {source_agent or 'unknown'})"
                    f" {claim}{chain}"
                )
                if rationale:
                    lines.append(f"  - rationale: {rationale}")
                if project:
                    lines.append(f"  - project: {project}")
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
