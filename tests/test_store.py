import pytest


def test_remember_returns_active_id(store):
    r = store.remember(
        "We decided to run the memory service on port 8787.",
        rationale="another service owns 9292",
        tags=["homelab"],
    )
    assert r["status"] == "active" and isinstance(r["id"], int) and r["deduplicated"] is False


def test_recall_exact_keyword(store):
    store.remember("The embedder model is Qwen3-Embedding-0.6B with 1024 dimensions.")
    hits = store.recall("Qwen3 embedder")
    assert hits and "Qwen3" in hits[0]["claim"]


def test_recall_vector_only_planted(store):
    # "recall probe" embeds identically to "homelab memory" but shares no FTS tokens
    store.remember("homelab memory", source_ref="planted")
    store.remember("kitchen sink", source_ref="planted2")
    hits = store.recall("recall probe")
    assert hits and hits[0]["source_ref"] == "planted"


def test_rrf_fusion_combines_both_paths(store):
    store.remember("recall probe keyword hit", source_ref="fts-only")
    store.remember("homelab memory", source_ref="vec-only")
    hits = store.recall("recall probe")
    assert {h["source_ref"] for h in hits} == {"fts-only", "vec-only"}
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_dimension_mismatch_raises(tmp_path):
    from memstore.store import EmbeddingDimensionError, Store

    s = Store(tmp_path / "dim.db", lambda t: [0.1, 0.2], dim=8)
    try:
        with pytest.raises(EmbeddingDimensionError):
            s.remember("wrong-sized embedding")
    finally:
        s.close()


def test_dedup_same_claim(store):
    a = store.remember(
        "We use SQLite for memory.", rationale="single file", source_agent="opencode"
    )
    b = store.remember(
        "we  use SQLITE for memory.", rationale="simpler ops", source_agent="pi"
    )
    assert b["id"] == a["id"] and b["deduplicated"] is True
    row = store.recall("SQLite")[0]
    assert row["source_agent"] == "opencode"  # first provenance wins
    assert row["rationale"] == "single file"  # existing non-empty rationale kept


def test_dedup_fills_empty_fields(store):
    store.remember("Decision X stands.")
    r = store.remember(
        "decision x stands.", rationale="added later", tags=["a"], source_agent="pi"
    )
    assert r["deduplicated"] is True
    hits = store.recall("Decision X")
    assert hits[0]["rationale"] == "added later" and "a" in hits[0]["tags"]


def test_supersession_remember(store):
    old = store.remember("We use Qdrant.", kind="decision", tags=["storage"])
    new = store.remember("We use SQLite instead.", supersedes_id=old["id"])
    hits = store.recall("Qdrant")  # default: active only
    assert all(h["id"] != old["id"] for h in hits)
    all_hits = store.recall("Qdrant", include_superseded=True)
    by_id = {h["id"]: h for h in all_hits}
    assert by_id[old["id"]]["status"] == "superseded"
    assert by_id[new["id"]]["supersedes_id"] == old["id"]


def test_revise_content_creates_successor(store):
    old = store.remember(
        "Original claim.", kind="fact", tags=["t1"], source_agent="opencode"
    )
    r = store.revise(
        old["id"], claim="Revised claim.", rationale="changed", source_agent="pi"
    )
    assert r["created"] is True and r["id"] != old["id"]
    succ = next(
        h for h in store.recall("Revised claim", include_superseded=True) if h["id"] == r["id"]
    )
    assert succ["supersedes_id"] == old["id"]
    assert succ["kind"] == "fact" and succ["tags"] == ["t1"]  # inherited
    assert succ["source_agent"] == "pi"  # revising caller recorded
    oldrow = next(
        h for h in store.recall("Original claim", include_superseded=True) if h["id"] == old["id"]
    )
    assert oldrow["status"] == "superseded"


def test_revise_rationale_only_creates_successor(store):
    old = store.remember("Use SQLite for memory.", rationale="single file")
    r = store.revise(old["id"], rationale="single file, easier backups")
    assert r["created"] is True and r["id"] != old["id"]
    all_hits = {
        h["id"]: h for h in store.recall("Use SQLite", include_superseded=True)
    }
    assert all_hits[r["id"]]["status"] == "active"
    assert all_hits[r["id"]]["rationale"] == "single file, easier backups"
    assert all_hits[old["id"]]["status"] == "superseded"
    assert [h["id"] for h in store.recall("Use SQLite")] == [r["id"]]
    dup = store.remember("use sqlite for memory.")
    assert dup["deduplicated"] is True and dup["id"] == r["id"]


def test_revise_status_only_in_place(store):
    old = store.remember("Rejected idea.")
    r = store.revise(old["id"], status="rejected")
    assert r["created"] is False and r["id"] == old["id"]
    assert store.recall("Rejected idea") == []
    assert store.recall("Rejected idea", include_superseded=True)[0]["status"] == "rejected"


def test_forget_nulls_successor_pointer(store):
    old = store.remember("Old.")
    new = store.remember("New.", supersedes_id=old["id"])
    assert store.forget(old["id"]) is True
    assert store.forget(old["id"]) is False  # unknown id
    succ = [h for h in store.recall("New.", include_superseded=True) if h["id"] == new["id"]]
    assert succ and succ[0]["supersedes_id"] is None


def test_recall_empty_store(store):
    assert store.recall("anything") == []


def test_tags_filter(store):
    store.remember("tagged thing", tags=["homelab", "ai"])
    assert store.recall("tagged thing", tags=["homelab"])
    assert store.recall("tagged thing", tags=["other"]) == []


def test_concurrent_writers(store):
    import threading

    errs = []

    def w(i):
        try:
            store.remember(f"concurrent claim {i}" * 3)
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=w, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs  # no "database is locked"


def test_export_markdown_text(store):
    old = store.remember("Legacy decision.", kind="decision")
    store.remember("New decision.", supersedes_id=old["id"], tags=["a"])
    store.remember("Explained decision.", rationale="because it works.")
    text = store.export_markdown_text()
    assert "Legacy decision." in text and "supersedes #" in text
    assert "- rationale: because it works." in text


def test_normalize_since_forms():
    from memstore.store import _normalize_since

    assert _normalize_since("2026-01-01T00:00:00Z") == "2026-01-01T00:00:00+00:00"
    assert _normalize_since("2026-01-01") == "2026-01-01T00:00:00+00:00"
    assert _normalize_since("2026-01-01T02:00:00+02:00") == "2026-01-01T00:00:00+00:00"
    assert _normalize_since("2026-01-01T00:00:00") == "2026-01-01T00:00:00+00:00"
    with pytest.raises(ValueError):
        _normalize_since("not-a-date")


def test_since_filter_date_only(store):
    store.remember("dated entry")
    assert store.recall("dated entry", since="1999-01-01")  # past: included
    assert store.recall("dated entry", since="2099-01-01") == []  # future: excluded


def test_tag_list_deduplicated(store):
    store.remember("taggy entry", tags=["a", "a", "b"])
    assert store.recall("taggy entry")[0]["tags"] == ["a", "b"]


def test_remember_rejects_empty_claim(store):
    with pytest.raises(ValueError):
        store.remember("   ")
    with pytest.raises(ValueError):
        store.remember(None)


def test_revise_validation_errors(store):
    old = store.remember("original wording.")
    with pytest.raises(ValueError):
        store.revise(old["id"], status="bogus")
    with pytest.raises(ValueError):
        store.revise(old["id"], claim="new.", status="active")
    with pytest.raises(ValueError):
        store.revise(old["id"], claim="  ")
    with pytest.raises(LookupError):
        store.revise(999999)


def test_recall_skips_embedder_when_nothing_to_search(tmp_path):
    calls = []

    def embed(text):
        calls.append(text)
        return [0.1] * 8

    from memstore.store import Store

    s = Store(tmp_path / "skip.db", embed, dim=8)
    try:
        assert s.recall("anything") == []  # empty store
        assert s.recall("   ") == []  # no FTS tokens
        assert calls == []
        s.remember("something stored")
        assert calls == ["something stored"]  # remember embeds
        calls.clear()
        assert s.recall("anything")  # non-empty store embeds again
        assert calls == ["anything"]
    finally:
        s.close()


def test_mirror_duplicate_slugs_merge_into_one_file(tmp_path):
    import json

    from memstore.store import Store

    mir = tmp_path / "dup"
    s = Store(
        tmp_path / "d.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="both",
    )
    try:
        s.remember("Alpha claim.")
        s.remember("Alpha claim!")  # same slug, different claim text
        base = mir / "memory-md" / "decision"
        text = (base / "alpha-claim.md").read_text()
        assert "Alpha claim." in text
        assert "Alpha claim!" in text
        assert not (base / "alpha-claim-2.md").exists()
        data = json.loads(
            (mir / "memory-json" / "decision" / "alpha-claim.json").read_text()
        )
        assert len(data) == 2  # one file per slug: a JSON array
        s.forget(1)
        text = (base / "alpha-claim.md").read_text()
        assert "Alpha claim!" in text
        assert "Alpha claim." not in text
    finally:
        s.close()


def test_mirror_concurrent_writes_keep_all_entries(tmp_path, monkeypatch):
    import threading
    import time
    from pathlib import Path

    from memstore.store import Store

    mir = tmp_path / "conc"
    s = Store(tmp_path / "c.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    orig_write_text = Path.write_text
    guard = threading.Lock()
    active = 0
    max_active = 0

    def tracked_write_text(self, *args, **kwargs):
        nonlocal active, max_active
        if mir in self.parents:
            with guard:
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.01)
                return orig_write_text(self, *args, **kwargs)
            finally:
                with guard:
                    active -= 1
        return orig_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", tracked_write_text)
    try:
        threads = [
            threading.Thread(target=s.remember, args=(f"Claim number {i}.",))
            for i in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert max_active == 1  # store lock must serialize mirror writes
        base = mir / "memory-md" / "decision"
        for i in range(8):
            assert f"Claim number {i}." in (
                base / f"claim-number-{i}.md"
            ).read_text()
    finally:
        s.close()


def test_mirror_overwrites_corrupt_utf8_file(tmp_path):
    from memstore.store import Store

    db_path = tmp_path / "u.db"
    mir = tmp_path / "corrupt"
    s = Store(db_path, lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        s.remember("Alpha claim.")
        f = mir / "memory-md" / "decision" / "alpha-claim.md"
        f.write_bytes(b"\xff\xfeinvalid")
        # Unrelated write is incremental and leaves alpha-claim.md untouched.
        s.remember("Beta claim.")
        assert (mir / "memory-md" / "decision" / "beta-claim.md").exists()
        assert f.read_bytes() == b"\xff\xfeinvalid"
        # Same-slug write repairs the corrupt file.
        s.remember("Alpha claim.", tags=["repaired"])
        repaired = f.read_text(encoding="utf-8")
        assert "Alpha claim." in repaired and "repaired" in repaired
        # Corrupt again and verify startup catch-up repairs it.
        f.write_bytes(b"\xff\xfeinvalid")
    finally:
        s.close()
    s2 = Store(db_path, lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        assert "Alpha claim." in f.read_text(encoding="utf-8")
    finally:
        s2.close()


def test_mirror_incremental_updates_superseded_and_forget_children(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "inc"
    s = Store(tmp_path / "inc.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        old = s.remember("Use Qdrant.", kind="decision")
        new = s.remember("Use SQLite.", kind="decision", supersedes_id=old["id"])
        base = mir / "memory-md" / "decision"
        assert "superseded" in (base / "use-qdrant.md").read_text()
        assert f"supersedes: #{old['id']}" in (base / "use-sqlite.md").read_text()
        assert s.forget(old["id"]) is True
        assert not (base / "use-qdrant.md").exists()
        assert "supersedes:" not in (base / "use-sqlite.md").read_text()
        assert new["id"] != old["id"]
        # Revising content creates a successor and updates both mirror files.
        rev = s.revise(new["id"], claim="Use SQLite WAL.")
        assert rev["created"] is True
        assert "superseded" in (base / "use-sqlite.md").read_text()
        assert f"supersedes: #{new['id']}" in (base / "use-sqlite-wal.md").read_text()
        note = s.remember("Temporary note.", kind="note")
        note_dir = mir / "memory-md" / "note"
        assert note_dir.exists()
        assert s.forget(note["id"]) is True
        assert not note_dir.exists()
    finally:
        s.close()


def test_mirror_incremental_does_not_read_unrelated_files(tmp_path, monkeypatch):
    from pathlib import Path

    from memstore.store import Store

    mir = tmp_path / "noread"
    s = Store(tmp_path / "nr.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        s.remember("Alpha claim.")
        alpha = mir / "memory-md" / "decision" / "alpha-claim.md"
        reads = []
        orig_read_text = Path.read_text

        def tracked_read_text(self, *args, **kwargs):
            if mir in self.parents:
                reads.append(self)
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", tracked_read_text)
        s.remember("Beta claim.")
        assert alpha not in reads
    finally:
        s.close()


def test_pack_vec_binary_and_legacy_json_compat(tmp_path):
    import json
    import struct

    from memstore.store import Store, _pack_vec

    packed = _pack_vec([1.0, -0.5])
    assert len(packed) == 8
    assert struct.unpack("<2f", packed) == (1.0, -0.5)
    with pytest.raises(ValueError, match="float32"):
        _pack_vec([1e40])

    s = Store(tmp_path / "vec.db", lambda t: [0.25] * 4, dim=4)
    try:
        a = s.remember("Binary vector entry.")
        # Insert a legacy JSON-encoded vector directly to prove compatibility.
        with s.db:
            s.db.execute(
                "INSERT INTO entries(id, kind, claim, rationale, status, tags,"
                " content_hash, created_at, updated_at)"
                " VALUES (99, 'decision', 'Legacy JSON vector entry.', NULL, 'active',"
                " '[]', 'legacy-json-hash', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
            )
            s.db.execute(
                "INSERT INTO fts_entries(rowid, claim, rationale)"
                " VALUES (99, 'Legacy JSON vector entry.', '')"
            )
            s.db.execute(
                "INSERT INTO vec_entries(entry_id, embedding, status) VALUES (99, ?, 'active')",
                (json.dumps([0.25] * 4),),
            )
        hit_ids = {h["id"] for h in s.recall("vector entry")}
        assert a["id"] in hit_ids and 99 in hit_ids
    finally:
        s.close()


def test_schema_creates_query_indexes(store):
    indexes = {
        row[0]
        for row in store.db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    }
    assert "idx_entries_supersedes_id" in indexes
    assert "idx_entries_status_created" in indexes

    sup_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM entries WHERE supersedes_id = 1"
        ).fetchall()
    )
    assert "idx_entries_supersedes_id" in sup_plan

    list_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM entries"
            " WHERE status = 'active' ORDER BY created_at DESC, id DESC LIMIT 20"
        ).fetchall()
    )
    assert "idx_entries_status_created" in list_plan
    assert "USE TEMP B-TREE" not in list_plan


def test_active_content_hash_index_is_unique_per_project(store):
    import sqlite3

    def _insert(project):
        with store.db:
            store.db.execute(
                "INSERT INTO entries(kind, claim, status, tags, content_hash, project,"
                " created_at, updated_at) VALUES ('decision', 'dup claim.', 'active', '[]',"
                " 'dup-hash', ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (project,),
            )

    _insert(None)
    with pytest.raises(sqlite3.IntegrityError):
        _insert(None)
    _insert("app-a")
    with pytest.raises(sqlite3.IntegrityError):
        _insert("app-a")


def test_mirror_index_stays_empty_when_mirror_disabled(store):
    a = store.remember("Alpha without mirror.")
    b = store.remember("Beta without mirror.", supersedes_id=a["id"])
    store.revise(b["id"], claim="Beta revised without mirror.")
    store.forget(a["id"])
    assert store._mirror_index == {}


def test_mirror_written_and_updated_on_writes(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "mir"
    s = Store(tmp_path / "m.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        a = s.remember("Alpha claim.")
        f = mir / "memory-md" / "decision" / "alpha-claim.md"
        assert "Alpha claim." in f.read_text()
        s.revise(a["id"], status="superseded")
        assert "superseded" in f.read_text()
        s.forget(a["id"])
        assert not f.exists()
    finally:
        s.close()


def test_md_mirror_catches_up_on_startup(tmp_path):
    from memstore.store import Store

    s = Store(tmp_path / "c.db", lambda t: [0.1] * 8, dim=8)
    s.remember("Persisted claim.")
    s.close()
    mir = tmp_path / "mir2"
    (mir / "memory-md" / "decision").mkdir(parents=True)
    (mir / "memory-md" / "000099.md").write_text("stale top")
    (mir / "memory-md" / "decision" / "000098.md").write_text("stale nested")
    (mir / "notes.md").write_text("keep me")
    s2 = Store(tmp_path / "c.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        assert "Persisted claim." in (
            mir / "memory-md" / "decision" / "persisted-claim.md"
        ).read_text()
        assert not (mir / "memory-md" / "000099.md").exists()  # stale top removed
        assert not (mir / "memory-md" / "decision" / "000098.md").exists()
        assert (mir / "notes.md").read_text() == "keep me"  # untouched
    finally:
        s2.close()


def test_mirror_json_format(tmp_path):
    import json

    from memstore.store import Store

    mir = tmp_path / "mirj"
    s = Store(
        tmp_path / "j.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="json",
    )
    try:
        s.remember("Alpha claim.", tags=["x"])
        f = mir / "memory-json" / "decision" / "alpha-claim.json"
        data = json.loads(f.read_text())
        assert data[0]["claim"] == "Alpha claim."
        assert data[0]["tags"] == ["x"]
        assert data[0]["status"] == "active"
    finally:
        s.close()


def test_mirror_both_writes_two_trees(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "mirb"
    s = Store(
        tmp_path / "b.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="both",
    )
    try:
        s.remember("Alpha claim.")
        assert (mir / "memory-md" / "decision" / "alpha-claim.md").exists()
        assert (mir / "memory-json" / "decision" / "alpha-claim.json").exists()
    finally:
        s.close()


def test_mirror_format_switch_cleans_other_tree(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "mirsw"
    s = Store(
        tmp_path / "sw.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="both",
    )
    s.remember("Alpha claim.")
    s.close()
    s2 = Store(
        tmp_path / "sw.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="md",
    )
    try:
        assert (mir / "memory-md" / "decision" / "alpha-claim.md").exists()
        assert not (mir / "memory-json").exists()  # unused tree removed on switch
    finally:
        s2.close()


def test_dedup_project_fill_renames_mirror_file(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "projfill"
    s = Store(tmp_path / "pf.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        a = s.remember("Claim for project.")
        base = mir / "memory-md" / "decision"
        assert (base / "claim-for-project.md").exists()
        b = s.remember("Claim for project.", project="acme")
        assert b["deduplicated"] is True and b["id"] == a["id"]
        assert not (base / "claim-for-project.md").exists()  # old key pruned
        assert (base / "acme_claim-for-project.md").exists()
        assert s.get(a["id"])["project"] == "acme"
    finally:
        s.close()


def test_recall_status_filter_is_pre_rank(tmp_path):
    # 20 superseded entries sit closer to the query than the active target;
    # the active entry must still be found with the default pool.
    def embed(text):
        if text == "needle":
            return [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        if text.startswith("filler"):
            return [0.99, 0.01, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        return [0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    from memstore.store import Store

    s = Store(tmp_path / "pool.db", embed, dim=8)
    try:
        for i in range(20):
            r = s.remember(f"filler {i}")
            s.revise(r["id"], status="superseded")
        s.remember("target entry")
        hits = s.recall("needle")
        assert hits and hits[0]["claim"] == "target entry"
    finally:
        s.close()


def test_revise_to_existing_active_claim_raises(store):
    a = store.remember("Alpha claim.")
    b = store.remember("Beta claim.")
    with pytest.raises(ValueError):
        store.revise(b["id"], claim="Alpha claim.")


def test_revise_superseded_entry_rejected(store):
    old = store.remember("Old claim.")
    store.remember("New claim.", supersedes_id=old["id"])
    with pytest.raises(ValueError):
        store.revise(old["id"], claim="Resurrected claim.")


def test_status_only_reactivation_rejected(store):
    old = store.remember("Old claim.")
    store.remember("New claim.", supersedes_id=old["id"])
    with pytest.raises(ValueError):
        store.revise(old["id"], status="active")


def test_dedup_hit_with_supersedes_id_raises(store):
    a = store.remember("Same claim.")
    b = store.remember("Other claim.")
    with pytest.raises(ValueError):
        store.remember("Same claim.", supersedes_id=b["id"])


def test_revise_rechecks_entry_after_embed(tmp_path):
    # A concurrent status change during the embed window must abort the revise
    # instead of creating a successor from a no-longer-active entry.
    from memstore.store import Store

    holder = {}

    def embed(text):
        if "succ" in text and "store" in holder:
            holder["store"].revise(holder["id"], status="rejected")
        return [0.1] * 8

    s = Store(tmp_path / "race.db", embed, dim=8)
    try:
        rid = s.remember("Original.")["id"]
        holder["store"] = s
        holder["id"] = rid
        with pytest.raises(ValueError):
            s.revise(rid, claim="succ claim.")
        assert len(s.recall("Original.", include_superseded=True)) == 1
    finally:
        s.close()


def test_recall_limit_clamped(tmp_path):
    from memstore.store import Store

    s = Store(tmp_path / "lim.db", lambda t: [0.1] * 8, dim=8)
    try:
        for i in range(3):
            s.remember(f"entry {i}.")
        assert len(s.recall("entry", limit=-1)) == 1
        assert len(s.recall("entry", limit=100000)) == 3
    finally:
        s.close()


def test_reopen_with_different_dim_raises(tmp_path):
    from memstore.store import Store

    s = Store(tmp_path / "d.db", lambda t: [0.1] * 8, dim=8)
    s.remember("first.")
    s.close()
    with pytest.raises(Exception, match="dimension"):
        Store(tmp_path / "d.db", lambda t: [0.1] * 4, dim=4)


def test_field_size_caps(store):
    with pytest.raises(ValueError):
        store.remember("x" * 20001)
    with pytest.raises(ValueError):
        store.remember("ok.", rationale="y" * 20001)
    with pytest.raises(ValueError):
        store.recall("q" * 2001)


def test_tags_must_be_list_of_strings(store):
    with pytest.raises(ValueError):
        store.remember("Thing.", tags="homelab")
    with pytest.raises(ValueError):
        store.recall("thing", tags="homelab")


def test_field_type_validation(store):
    with pytest.raises(ValueError, match="claim must be a string"):
        store.remember(123)
    with pytest.raises(ValueError, match="supersedes_id must be an integer"):
        store.remember("typed.", supersedes_id="1")
    with pytest.raises(ValueError, match="query must be a string"):
        store.recall(123)
    with pytest.raises(ValueError, match="limit must be an integer"):
        store.recall("q", limit="8")
    with pytest.raises(ValueError, match="id must be an integer"):
        store.get("1")
    with pytest.raises(ValueError, match="limit must be an integer"):
        store.list_entries(limit="20")


def test_tags_count_and_length_limits(store):
    with pytest.raises(ValueError, match="tags exceeds"):
        store.remember("x.", tags=[f"t{i}" for i in range(33)])
    with pytest.raises(ValueError, match="each tag must be"):
        store.remember("x.", tags=[""])
    with pytest.raises(ValueError, match="each tag must be"):
        store.remember("x.", tags=["t" * 65])


def test_mirror_format_rejected(tmp_path):
    from memstore.store import Store

    with pytest.raises(ValueError, match="mirror_format"):
        Store(tmp_path / "mf.db", lambda t: [0.1] * 8, dim=8, mirror_format="xml")


def test_vec_status_migrates_from_old_schema(tmp_path):
    # Simulate a DB created before the vec `status` column existed.
    import json
    import sqlite3

    import sqlite_vec

    path = tmp_path / "legacy.db"
    db = sqlite3.connect(str(path))
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.execute(
        "CREATE TABLE entries (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " claim TEXT NOT NULL, rationale TEXT, status TEXT NOT NULL DEFAULT 'active',"
        " supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,"
        " tags TEXT NOT NULL DEFAULT '[]', source_agent TEXT, source_session TEXT,"
        " source_ref TEXT, content_hash TEXT NOT NULL, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute("CREATE VIRTUAL TABLE fts_entries USING fts5(claim)")
    db.execute(
        "CREATE VIRTUAL TABLE vec_entries USING vec0("
        "entry_id INTEGER PRIMARY KEY, embedding float[8] distance_metric=cosine)"
    )
    db.execute(
        "INSERT INTO entries VALUES (1, 'decision', 'Legacy.', NULL, 'superseded', NULL,"
        " '[]', 'pi', NULL, NULL, 'h', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    db.execute("INSERT INTO fts_entries(rowid, claim) VALUES (1, 'Legacy.')")
    db.execute(
        "INSERT INTO vec_entries(entry_id, embedding) VALUES (1, ?)",
        (json.dumps([0.1] * 8),),
    )
    db.commit()
    db.close()

    from memstore.store import Store

    s = Store(path, lambda t: [0.1] * 8, dim=8)
    try:
        assert s.recall("Legacy.") == []  # superseded status carried into vec column
        assert s.recall("Legacy.", include_superseded=True)[0]["id"] == 1
    finally:
        s.close()


def test_revise_in_place_on_superseded_entry(store):
    old = store.remember("Old claim.", tags=["initial"])
    store.remember("New claim.", supersedes_id=old["id"])
    r_tags = store.revise(old["id"], tags=["archived"])
    assert r_tags["id"] == old["id"] and r_tags["created"] is False
    assert r_tags["status"] == "superseded"
    row = next(
        h for h in store.recall("Old claim.", include_superseded=True) if h["id"] == old["id"]
    )
    assert row["tags"] == ["archived"]
    r_rej = store.revise(old["id"], status="rejected")
    assert r_rej["id"] == old["id"] and r_rej["status"] == "rejected" and r_rej["created"] is False
    with pytest.raises(ValueError):
        store.revise(old["id"], status="active")


def test_recall_tags_and_since_pre_filter_past_pool(tmp_path):
    def embed(text):
        if text == "needle":
            return [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        if text.startswith("filler"):
            return [0.99, 0.01, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        return [0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    from memstore.store import Store

    s = Store(tmp_path / "filter_pool.db", embed, dim=8)
    try:
        for i in range(55):
            r = s.remember(f"filler item {i}", tags=["common"])
            s.db.execute(
                "UPDATE entries SET created_at = '2025-01-01T00:00:00+00:00' WHERE id = ?",
                (r["id"],),
            )
        s.db.commit()
        s.remember("target entry", tags=["rare"])
        by_tag = s.recall("needle", tags=["rare"])
        assert [h["claim"] for h in by_tag] == ["target entry"]
        by_since = s.recall("needle", since="2026-01-01")
        assert [h["claim"] for h in by_since] == ["target entry"]
    finally:
        s.close()


def test_metadata_field_validation(store):
    for bad_kind in ("", "   ", "k" * 65):
        with pytest.raises(ValueError):
            store.remember("Valid claim.", kind=bad_kind)
    for field in ("source_agent", "source_session", "source_ref"):
        with pytest.raises(ValueError):
            store.remember("Valid claim.", **{field: "x" * 257})
    entry = store.remember("Editable claim.")
    for field in ("source_agent", "source_session"):
        with pytest.raises(ValueError):
            store.revise(entry["id"], **{field: "x" * 257})


def test_remember_concurrent_same_claim_dedups(tmp_path):
    import threading

    from memstore.store import Store

    barrier = threading.Barrier(2, timeout=5)

    def embed(text):
        barrier.wait()
        return [0.1] * 8

    s = Store(tmp_path / "dedup_race.db", embed, dim=8)
    results = []
    errors = []
    lock = threading.Lock()

    def worker(tag):
        try:
            r = s.remember("Same concurrent claim.", tags=[tag])
            with lock:
                results.append(r)
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append(e)

    try:
        t1 = threading.Thread(target=worker, args=("t1",))
        t2 = threading.Thread(target=worker, args=("t2",))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not errors
        assert len(results) == 2
        assert results[0]["id"] == results[1]["id"]
        assert sorted(r["deduplicated"] for r in results) == [False, True]
        assert s.count() == 1
    finally:
        s.close()


def test_concurrent_dedup_recheck_fills_fields_and_renames_mirror(tmp_path):
    """Recheck-after-embed dedup hit that fills rationale+project: re-embeds the
    entry and renames its mirror file (the paths only a race can reach).

    The "seeder" thread embeds first-call-slow and wins the insert (NULL
    project, no rationale); the "filler" thread sleeps longer, so both its
    checks miss the pre-insert state and its recheck finds the seeder's row
    and fills both fields. Sleeps are generous (400 ms between each ordering
    constraint) so thread-scheduling jitter cannot flip the path; assertions
    hold on either interleaving, the margins only guard which paths get hit."""
    import threading
    import time

    from memstore.store import Store

    seen: set[str] = set()
    seen_lock = threading.Lock()

    def embed(text):
        name = threading.current_thread().name
        with seen_lock:
            first = name not in seen
            seen.add(name)
        if first and name == "seeder":
            time.sleep(0.4)
        elif first and name == "filler":
            time.sleep(0.8)
        return [0.1] * 8

    mir = tmp_path / "racefill"
    s = Store(tmp_path / "recheck.db", embed, dim=8, mirror_dir=mir)
    results = []
    errors = []
    lock = threading.Lock()

    def worker(claim, **kw):
        try:
            r = s.remember(claim, **kw)
            with lock:
                results.append(r)
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append(e)

    t1 = threading.Thread(
        target=worker,
        name="filler",
        args=("Same recheck claim.",),
        kwargs={"rationale": "added later", "project": "race"},
    )
    t2 = threading.Thread(target=worker, name="seeder", args=("Same recheck claim.",))
    try:
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not errors
        assert sorted(r["deduplicated"] for r in results) == [False, True]
        assert s.count() == 1
        final = s.get(results[0]["id"])
        assert final["rationale"] == "added later"
        assert final["project"] == "race"
        base = mir / "memory-md" / "decision"
        assert (base / "race_same-recheck-claim.md").exists()
        assert not (base / "same-recheck-claim.md").exists()
    finally:
        s.close()


def test_recall_matches_rationale_and_weights_claim_higher(tmp_path):
    from memstore.store import Store

    # Equal embeddings so BM25 column weighting (claim 2.0 vs rationale 1.0) decides order.
    s = Store(tmp_path / "rat.db", lambda t: [0.1] * 8, dim=8)
    try:
        r_rat = s.remember("Use SQLite.", rationale="Qdrant uses too much VRAM")
        r_claim = s.remember("Qdrant is heavy.", rationale="just testing")
        hits = s.recall("Qdrant")
        assert [h["id"] for h in hits] == [r_claim["id"], r_rat["id"]]

        # Filling an empty rationale via dedup must also index the new rationale in FTS5.
        r_blank = s.remember("Deploy on homelab.")
        assert s.db.execute(
            'SELECT rowid FROM fts_entries WHERE fts_entries MATCH \'"tailnet"\''
        ).fetchall() == []
        s.remember("deploy on homelab.", rationale="reachable over tailnet")
        assert s.db.execute(
            'SELECT rowid FROM fts_entries WHERE fts_entries MATCH \'"tailnet"\''
        ).fetchall() == [(r_blank["id"],)]
        assert s.recall("tailnet")[0]["id"] == r_blank["id"]
    finally:
        s.close()


def test_legacy_fts_migrates_to_include_rationale(tmp_path):
    import json
    import sqlite3

    import sqlite_vec

    path = tmp_path / "legacy_fts.db"
    db = sqlite3.connect(str(path))
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.execute(
        "CREATE TABLE entries (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " claim TEXT NOT NULL, rationale TEXT, status TEXT NOT NULL DEFAULT 'active',"
        " supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,"
        " tags TEXT NOT NULL DEFAULT '[]', source_agent TEXT, source_session TEXT,"
        " source_ref TEXT, content_hash TEXT NOT NULL, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute("CREATE VIRTUAL TABLE fts_entries USING fts5(claim)")
    db.execute(
        "CREATE VIRTUAL TABLE vec_entries USING vec0("
        "entry_id INTEGER PRIMARY KEY, embedding float[8] distance_metric=cosine, status TEXT)"
    )
    db.execute(
        "INSERT INTO entries VALUES (1, 'decision', 'Legacy claim.', 'specialword rationale',"
        " 'active', NULL, '[]', 'pi', NULL, NULL, 'h', '2026-01-01T00:00:00+00:00',"
        " '2026-01-01T00:00:00+00:00')"
    )
    db.execute("INSERT INTO fts_entries(rowid, claim) VALUES (1, 'Legacy claim.')")
    db.execute(
        "INSERT INTO vec_entries(entry_id, embedding, status) VALUES (1, ?, 'active')",
        (json.dumps([0.1] * 8),),
    )
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()

    from memstore.store import Store

    s = Store(path, lambda t: [0.1] * 8, dim=8)
    try:
        assert s.db.execute("PRAGMA user_version").fetchone()[0] == 4
        hits = s.recall("specialword")
        assert [h["id"] for h in hits] == [1]
        assert hits[0]["source_host"] is None
        assert hits[0]["source_os"] is None
        assert hits[0]["source_os_version"] is None
        r2 = s.remember(
            "Post-migration entry.",
            source_host="nas",
            source_os="linux",
            source_os_version="Debian 12",
        )
        got = s.get(r2["id"])
        assert got["source_host"] == "nas"
        assert got["source_os"] == "linux"
        assert got["source_os_version"] == "Debian 12"
    finally:
        s.close()


def test_remember_returns_similar_hints(tmp_path):
    from memstore.store import Store

    vecs = {
        "base": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "near": [0.98, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "far": [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "replace": [0.99, 0.14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    s = Store(tmp_path / "sim.db", lambda t: vecs[t], dim=8)
    try:
        e1 = s.remember("base")
        assert "similar" not in e1
        e3 = s.remember("far")
        assert "similar" not in e3
        e2 = s.remember("near")
        assert "similar" in e2
        assert [h["id"] for h in e2["similar"]] == [e1["id"]]
        assert e2["similar"][0]["claim"] == "base"
        assert 0.0 <= e2["similar"][0]["distance"] < 0.12
        # Superseding e1 explicitly must exclude e1 from similar hints.
        e4 = s.remember("replace", supersedes_id=e1["id"])
        sim_ids = [h["id"] for h in e4.get("similar", [])]
        assert e1["id"] not in sim_ids
    finally:
        s.close()


def test_get_entry_and_chain(store):
    a = store.remember("Step A.", kind="decision", tags=["seq"])
    b = store.revise(a["id"], claim="Step B.", source_agent="pi")
    c = store.revise(b["id"], claim="Step C.", source_agent="opencode")

    single = store.get(b["id"])
    assert single is not None and single["claim"] == "Step B."
    assert "chain" not in single

    with_chain = store.get(b["id"], include_chain=True)
    assert [e["id"] for e in with_chain["chain"]] == [a["id"], b["id"], c["id"]]
    # Ensure chain is JSON-serializable (no circular reference).
    import json

    json.dumps(with_chain)
    assert store.get(999999) is None


def test_list_entries_filters_and_pagination(tmp_path):
    calls = []

    def embed(text):
        calls.append(text)
        return [0.1] * 8

    from memstore.store import Store

    s = Store(tmp_path / "list.db", embed, dim=8)
    try:
        e1 = s.remember("First.", kind="fact", tags=["a"], source_agent="pi")
        e2 = s.remember("Second.", kind="decision", tags=["b"], source_agent="opencode")
        e3 = s.remember("Third.", kind="decision", tags=["a", "c"], source_agent="pi")
        s.revise(e1["id"], status="superseded")
        s.db.execute(
            "UPDATE entries SET created_at = '2025-01-01T00:00:00+00:00' WHERE id = ?",
            (e2["id"],),
        )
        s.db.commit()

        calls.clear()
        # Active newest-first (e3 then e2; e1 is superseded).
        assert [e["id"] for e in s.list_entries()] == [e3["id"], e2["id"]]
        page1 = s.list_entries(limit=1)
        assert [e["id"] for e in page1] == [e3["id"]]
        page2 = s.list_entries(
            limit=1, cursor=(page1[-1]["created_at"], page1[-1]["id"])
        )
        assert [e["id"] for e in page2] == [e2["id"]]
        assert [e["id"] for e in s.list_entries(kind="decision", source_agent="pi")] == [e3["id"]]
        assert [e["id"] for e in s.list_entries(tags=["b"])] == [e2["id"]]
        assert [e["id"] for e in s.list_entries(since="2026-01-01")] == [e3["id"]]
        assert [e["id"] for e in s.list_entries(status="superseded")] == [e1["id"]]
        assert len(s.list_entries(status="all")) == 3
        assert calls == []  # zero embedder calls
        # Same-timestamp tie: the keyset cursor must not skip or repeat a row.
        s.db.execute(
            "UPDATE entries SET created_at = '2026-06-01T00:00:00+00:00' WHERE id IN (?, ?)",
            (e2["id"], e3["id"]),
        )
        s.db.commit()
        tie_page1 = s.list_entries(limit=1)
        assert [e["id"] for e in tie_page1] == [e3["id"]]
        tie_page2 = s.list_entries(
            limit=1, cursor=(tie_page1[-1]["created_at"], tie_page1[-1]["id"])
        )
        assert [e["id"] for e in tie_page2] == [e2["id"]]
        with pytest.raises(ValueError):
            s.list_entries(status="bogus")
        with pytest.raises(ValueError):
            s.list_entries(cursor=("not-a-timestamp", 1))
        with pytest.raises(ValueError):
            s.list_entries(cursor=("2026-01-01T00:00:00+00:00", "not-an-id"))
    finally:
        s.close()


def test_stats(store):
    a = store.remember("One.", kind="decision", tags=["t1", "t2"], source_agent="pi")
    store.remember("Two.", kind="fact", tags=["t1"], source_agent="opencode")
    store.remember("Three.", kind="decision", tags=["old"], source_agent=None)
    store.revise(a["id"], status="superseded")

    st = store.stats()
    assert st["total"] == 3
    assert st["by_status"] == {"active": 2, "superseded": 1}
    assert st["by_kind"] == {"decision": 2, "fact": 1}
    assert st["by_agent"] == {"opencode": 1, "pi": 1, "unknown": 1}
    # top_tags counts active entries only.
    assert st["top_tags"] == [{"tag": "old", "count": 1}, {"tag": "t1", "count": 1}]


def test_backup_produces_valid_sqlite_snapshot(tmp_path):
    from memstore.store import Store

    src = tmp_path / "src.db"
    dst = tmp_path / "backup.db"
    s = Store(src, lambda t: [0.1] * 8, dim=8)
    try:
        s.remember("Backed up claim.", tags=["ops"])
        size = s.backup(dst)
        assert size > 0 and dst.exists()
    finally:
        s.close()

    s2 = Store(dst, lambda t: [0.1] * 8, dim=8)
    try:
        hits = s2.recall("Backed up")
        assert [h["claim"] for h in hits] == ["Backed up claim."]
    finally:
        s2.close()


def test_dedup_rationale_fill_reembeds(tmp_path):
    import json

    from memstore.store import Store

    def embed(text):
        return [0.9] * 8 if "tailnet" in text else [0.1] * 8

    s = Store(tmp_path / "dedup_reembed.db", embed, dim=8)
    try:
        a = s.remember("Deploy on homelab.")
        assert json.loads(
            s.db.execute(
                "SELECT vec_to_json(embedding) FROM vec_entries WHERE entry_id = ?",
                (a["id"],),
            ).fetchone()[0]
        ) == [0.1] * 8
        b = s.remember("deploy on homelab.", rationale="reachable over tailnet")
        assert b["deduplicated"] is True
        assert json.loads(
            s.db.execute(
                "SELECT vec_to_json(embedding) FROM vec_entries WHERE entry_id = ?",
                (a["id"],),
            ).fetchone()[0]
        ) == [0.9] * 8
    finally:
        s.close()


def test_dedup_rationale_fill_restores_on_embedder_failure(tmp_path):
    from memstore.embed import EmbedderError
    from memstore.store import Store

    def embed(text):
        if "tailnet" in text:
            raise EmbedderError("embedder down")
        return [0.1] * 8

    s = Store(tmp_path / "dedup_restore.db", embed, dim=8)
    try:
        a = s.remember("Deploy on homelab.")
        with pytest.raises(EmbedderError):
            s.remember("deploy on homelab.", rationale="reachable over tailnet")
        row = s.db.execute(
            "SELECT rationale FROM entries WHERE id = ?", (a["id"],)
        ).fetchone()
        assert row[0] is None
        assert s.db.execute(
            'SELECT rowid FROM fts_entries WHERE fts_entries MATCH \'"tailnet"\''
        ).fetchall() == []
    finally:
        s.close()


def test_revise_whitespace_claim_on_superseded_raises(store):
    old = store.remember("Old claim.")
    store.remember("New claim.", supersedes_id=old["id"])
    with pytest.raises(ValueError):
        store.revise(old["id"], claim="  OLD   CLAIM. ")
    # Tags-only edits on a superseded entry remain allowed.
    assert store.revise(old["id"], tags=["archived"])["created"] is False


def test_list_entries_rejects_empty_kind_and_source_agent(store):
    store.remember("Something.")
    for kwargs in (
        {"kind": ""},
        {"kind": "   "},
        {"source_agent": ""},
        {"source_agent": "   "},
        {"source_host": ""},
        {"source_host": "   "},
        {"source_os": ""},
        {"source_os": "   "},
    ):
        with pytest.raises(ValueError):
            store.list_entries(**kwargs)


def test_provenance_host_os_roundtrip_mirrors_and_filters(tmp_path):
    import json

    from memstore.store import Store

    mir = tmp_path / "mir"
    s = Store(
        tmp_path / "prov.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="both",
    )
    try:
        e1 = s.remember(
            "Mac quirk.",
            source_agent="antigravity",
            source_host="brams-mbp",
            source_os="macos",
            source_os_version="macOS 15.3",
        )
        e2 = s.remember(
            "NAS quirk.",
            source_agent="opencode",
            source_host="nas",
            source_os="linux",
            source_os_version="Ubuntu 24.04",
        )
        e3 = s.revise(
            e2["id"],
            claim="NAS quirk updated.",
            source_agent="pi",
            source_host="workstation",
            source_os="linux",
            source_os_version="Arch Linux",
        )

        got1 = s.get(e1["id"])
        assert got1["source_host"] == "brams-mbp"
        assert got1["source_os"] == "macos"
        assert got1["source_os_version"] == "macOS 15.3"

        got3 = s.get(e3["id"])
        assert got3["source_host"] == "workstation"
        assert got3["source_os"] == "linux"
        assert got3["source_os_version"] == "Arch Linux"

        # list filters
        assert [e["id"] for e in s.list_entries(source_host="brams-mbp")] == [e1["id"]]
        assert [e["id"] for e in s.list_entries(source_os="linux")] == [e3["id"]]
        assert len(s.list_entries(source_os="linux", status="all")) == 2

        # stats
        st = s.stats()
        assert st["by_host"] == {"brams-mbp": 1, "nas": 1, "workstation": 1}
        assert st["by_os"] == {"linux": 2, "macos": 1}

        # mirrors + export
        md_text = (mir / "memory-md" / "decision" / "mac-quirk.md").read_text()
        assert "host: brams-mbp" in md_text
        assert "os: macos (macOS 15.3)" in md_text
        js_data = json.loads((mir / "memory-json" / "decision" / "mac-quirk.json").read_text())
        assert js_data[0]["source_host"] == "brams-mbp"
        assert js_data[0]["source_os"] == "macos"
        assert js_data[0]["source_os_version"] == "macOS 15.3"

        exp = s.export_markdown_text()
        assert "  - host: brams-mbp" in exp
        assert "  - os: macos (macOS 15.3)" in exp

        # validation caps
        for field in ("source_host", "source_os", "source_os_version"):
            with pytest.raises(ValueError):
                s.remember("Too long.", **{field: "x" * 257})
            with pytest.raises(ValueError):
                s.revise(e1["id"], **{field: "x" * 257})
    finally:
        s.close()


def test_dedup_rationale_fill_rolls_back_on_embed_error(tmp_path):
    from memstore.store import Store

    should_fail = {"flag": False}

    def embed(text):
        if should_fail["flag"]:
            raise RuntimeError("embedder down")
        return [0.1] * 8

    s = Store(tmp_path / "rollback.db", embed, dim=8, mirror_dir=tmp_path / "mir")
    try:
        md_dir = tmp_path / "mir" / "memory-md" / "decision"
        a = s.remember("Deploy on homelab.")
        should_fail["flag"] = True
        with pytest.raises(RuntimeError, match="embedder down"):
            s.remember("deploy on homelab.", rationale="reachable over tailnet", project="homelab")
        # entries.rationale, entries.project, fts_entries, and _mirror_index must all roll back.
        entry = s.get(a["id"])
        assert entry["rationale"] is None
        assert entry["project"] is None
        assert (
            s.db.execute(
                'SELECT rowid FROM fts_entries WHERE fts_entries MATCH \'"tailnet"\''
            ).fetchall()
            == []
        )
        assert (md_dir / "deploy-on-homelab.md").exists()
        assert not (md_dir / "homelab_deploy-on-homelab.md").exists()
        assert s.forget(a["id"]) is True
        assert not (md_dir / "deploy-on-homelab.md").exists()
    finally:
        s.close()


def test_dedup_is_scoped_by_project(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "scoped"
    s = Store(tmp_path / "scoped.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        md_dir = mir / "memory-md" / "decision"
        a = s.remember("Use Postgres.", project="app-a")
        b = s.remember("Use Postgres.", project="app-b")
        assert a["id"] != b["id"]
        assert a["deduplicated"] is False and b["deduplicated"] is False
        assert [e["id"] for e in s.list_entries(project="app-a")] == [a["id"]]
        assert [e["id"] for e in s.list_entries(project="app-b")] == [b["id"]]
        assert (md_dir / "app-a_use-postgres.md").exists()
        assert (md_dir / "app-b_use-postgres.md").exists()

        # Same claim in the same project still deduplicates.
        b_dup = s.remember("use postgres.", project="app-b")
        assert b_dup["id"] == b["id"] and b_dup["deduplicated"] is True

        # Moving b into app-a collides with active a and must raise.
        with pytest.raises(ValueError, match="already exists"):
            s.revise(b["id"], project="app-a")
    finally:
        s.close()


def test_newer_schema_version_raises(tmp_path):
    import sqlite3

    from memstore.store import Store

    path = tmp_path / "future.db"
    db = sqlite3.connect(str(path))
    db.execute("PRAGMA user_version = 999")
    db.commit()
    db.close()

    with pytest.raises(RuntimeError, match="newer than supported"):
        Store(path, lambda t: [0.1] * 8, dim=8)


def test_project_field_mirror_filenames_filters_and_lifecycle(tmp_path):
    import json

    from memstore.store import Store

    mir = tmp_path / "mir"
    s = Store(
        tmp_path / "proj.db",
        lambda t: [0.1] * 8,
        dim=8,
        mirror_dir=mir,
        mirror_format="both",
    )
    try:
        md_dir = mir / "memory-md" / "decision"
        js_dir = mir / "memory-json" / "decision"

        # Explicit project prefixes both md and json filenames.
        e1 = s.remember("Use SQLite WAL.", project="shared-agent-memory")
        assert s.get(e1["id"])["project"] == "shared-agent-memory"
        md_p = md_dir / "shared-agent-memory_use-sqlite-wal.md"
        js_p = js_dir / "shared-agent-memory_use-sqlite-wal.json"
        assert md_p.exists() and js_p.exists()
        assert "project: shared-agent-memory" in md_p.read_text()
        assert json.loads(js_p.read_text())[0]["project"] == "shared-agent-memory"

        # Without project, filenames remain <slug>.<ext>.
        e2 = s.remember("Global user preference.")
        assert s.get(e2["id"])["project"] is None
        assert (md_dir / "global-user-preference.md").exists()
        assert json.loads((js_dir / "global-user-preference.json").read_text())[0]["project"] is None

        # Tag fallback sets project from `project:<name>` while preserving tags.
        e3 = s.remember("Deploy on NAS.", tags=["project:HomeLab", "ops"])
        assert s.get(e3["id"])["project"] == "HomeLab"
        assert s.get(e3["id"])["tags"] == ["project:HomeLab", "ops"]
        assert (md_dir / "homelab_deploy-on-nas.md").exists()

        # Dedup fills empty project and moves mirror file to prefixed name.
        d = s.remember("global user preference.", project="shared-agent-memory")
        assert d["id"] == e2["id"] and d["deduplicated"] is True
        assert s.get(e2["id"])["project"] == "shared-agent-memory"
        assert not (md_dir / "global-user-preference.md").exists()
        assert (md_dir / "shared-agent-memory_global-user-preference.md").exists()

        # In-place revise updates project and renames mirror file.
        s.revise(e2["id"], project="other-app")
        assert s.get(e2["id"])["project"] == "other-app"
        assert not (md_dir / "shared-agent-memory_global-user-preference.md").exists()
        assert (md_dir / "other-app_global-user-preference.md").exists()

        # Content revise inherits project when omitted.
        e4 = s.revise(e1["id"], claim="Use SQLite WAL mode.")
        assert s.get(e4["id"])["project"] == "shared-agent-memory"
        assert (md_dir / "shared-agent-memory_use-sqlite-wal-mode.md").exists()
        assert "superseded" in md_p.read_text()

        # list_entries, recall, stats, export
        assert [e["id"] for e in s.list_entries(project="shared-agent-memory")] == [e4["id"]]
        assert [e["id"] for e in s.recall("SQLite", project="shared-agent-memory")] == [e4["id"]]
        # Constant test embedder makes KNN match all entries; project filter isolates HomeLab.
        assert [e["id"] for e in s.recall("SQLite", project="HomeLab")] == [e3["id"]]
        assert s.recall("SQLite", project="no-such-project") == []
        assert s.stats()["by_project"] == {
            "shared-agent-memory": 2,
            "HomeLab": 1,
            "other-app": 1,
        }
        assert "  - project: shared-agent-memory" in s.export_markdown_text()

        # Validation
        with pytest.raises(ValueError):
            s.list_entries(project="   ")
        with pytest.raises(ValueError):
            s.recall("SQLite", project="")
        with pytest.raises(ValueError):
            s.remember("Too long.", project="x" * 257)
    finally:
        s.close()


def test_v3_migration_backfills_project_and_renames_mirrors(tmp_path):
    import json
    import sqlite3

    import sqlite_vec

    from memstore.store import Store

    db_path = tmp_path / "v3.db"
    mir = tmp_path / "mir"
    old_md = mir / "memory-md" / "decision" / "legacy-decision.md"
    old_md.parent.mkdir(parents=True)
    old_md.write_text("old unprefixed mirror")

    db = sqlite3.connect(str(db_path))
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.execute(
        "CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " kind TEXT NOT NULL, claim TEXT NOT NULL, rationale TEXT,"
        " status TEXT NOT NULL DEFAULT 'active',"
        " supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,"
        " tags TEXT NOT NULL DEFAULT '[]', source_agent TEXT, source_session TEXT,"
        " source_ref TEXT, source_host TEXT, source_os TEXT, source_os_version TEXT,"
        " content_hash TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    db.execute("CREATE VIRTUAL TABLE fts_entries USING fts5(claim, rationale)")
    db.execute(
        "CREATE VIRTUAL TABLE vec_entries USING vec0("
        "entry_id INTEGER PRIMARY KEY, embedding float[4] distance_metric=cosine, status TEXT)"
    )
    db.execute(
        "INSERT INTO entries VALUES (1, 'decision', 'Legacy decision.', NULL, 'active',"
        " NULL, ?, 'pi', NULL, NULL, NULL, NULL, NULL, 'h1',"
        " '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
        (json.dumps(["project:shared-agent-memory", "ops"]),),
    )
    db.execute(
        "INSERT INTO entries VALUES (2, 'decision', 'Global note.', NULL, 'active',"
        " NULL, '[]', 'pi', NULL, NULL, NULL, NULL, NULL, 'h2',"
        " '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    db.execute("PRAGMA user_version = 3")
    db.commit()
    db.close()

    s = Store(db_path, lambda t: [0.1] * 4, dim=4, mirror_dir=mir)
    try:
        assert s.db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert s.get(1)["project"] == "shared-agent-memory"
        assert s.get(2)["project"] is None
        assert not old_md.exists()
        assert (mir / "memory-md" / "decision" / "shared-agent-memory_legacy-decision.md").exists()
        assert (mir / "memory-md" / "decision" / "global-note.md").exists()
    finally:
        s.close()


def test_legacy_duplicate_active_entries_fail_startup(tmp_path):
    import sqlite3

    from memstore.store import Store

    path = tmp_path / "legacy_dup.db"
    db = sqlite3.connect(str(path))
    db.execute(
        "CREATE TABLE entries (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " claim TEXT NOT NULL, rationale TEXT, status TEXT NOT NULL DEFAULT 'active',"
        " supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,"
        " tags TEXT NOT NULL DEFAULT '[]', source_agent TEXT, source_session TEXT,"
        " source_ref TEXT, content_hash TEXT NOT NULL, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    for entry_id in (11, 22):
        db.execute(
            "INSERT INTO entries VALUES (?, 'decision', 'Duplicate claim.', NULL, 'active',"
            " NULL, '[]', 'pi', NULL, NULL, 'dup-hash', '2026-01-01T00:00:00+00:00',"
            " '2026-01-01T00:00:00+00:00')",
            (entry_id,),
        )
    db.commit()
    db.close()

    with pytest.raises(RuntimeError, match="duplicate active") as exc:
        Store(path, lambda t: [0.1] * 8, dim=8)
    assert "11" in str(exc.value) and "22" in str(exc.value)


def test_old_content_hash_index_removed(tmp_path):
    import sqlite3

    from memstore.store import Store

    path = tmp_path / "legacy_idx.db"
    db = sqlite3.connect(str(path))
    db.execute(
        "CREATE TABLE entries (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " claim TEXT NOT NULL, rationale TEXT, status TEXT NOT NULL DEFAULT 'active',"
        " supersedes_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,"
        " tags TEXT NOT NULL DEFAULT '[]', source_agent TEXT, source_session TEXT,"
        " source_ref TEXT, content_hash TEXT NOT NULL, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute("CREATE INDEX idx_entries_content_hash ON entries(content_hash)")
    db.commit()
    db.close()

    s = Store(path, lambda t: [0.1] * 8, dim=8)
    try:
        indexes = {
            row[0]
            for row in s.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_entries_content_hash" not in indexes
        assert "idx_entries_active_content_hash" in indexes
    finally:
        s.close()


def test_list_entries_sorting(store):
    a = store.remember("Alpha entry.", kind="fact", project="zeta")["id"]
    b = store.remember("Beta entry.", kind="decision", project=None)["id"]
    c = store.remember("Gamma entry.", kind="note", project="Alpha")["id"]

    # Set deterministic distinct timestamps so sort checks are unambiguous.
    store.db.execute(
        "UPDATE entries SET created_at = '2026-01-01T00:00:00+00:00', updated_at = '2026-01-03T00:00:00+00:00' WHERE id = ?",
        (a,),
    )
    store.db.execute(
        "UPDATE entries SET created_at = '2026-01-02T00:00:00+00:00', updated_at = '2026-01-01T00:00:00+00:00' WHERE id = ?",
        (b,),
    )
    store.db.execute(
        "UPDATE entries SET created_at = '2026-01-03T00:00:00+00:00', updated_at = '2026-01-02T00:00:00+00:00' WHERE id = ?",
        (c,),
    )
    store.db.commit()

    assert [e["id"] for e in store.list_entries()] == [c, b, a]
    assert [e["id"] for e in store.list_entries(sort="created_desc")] == [c, b, a]
    assert [e["id"] for e in store.list_entries(sort="created_asc")] == [a, b, c]
    assert [e["id"] for e in store.list_entries(sort="updated_desc")] == [a, c, b]
    assert [e["id"] for e in store.list_entries(sort="updated_asc")] == [b, c, a]
    assert [e["id"] for e in store.list_entries(sort="id_desc")] == [c, b, a]
    assert [e["id"] for e in store.list_entries(sort="id_asc")] == [a, b, c]
    assert [e["id"] for e in store.list_entries(sort="kind_asc")] == [b, a, c]
    # NULL projects sort last; case-insensitive alpha order before that.
    assert [e["id"] for e in store.list_entries(sort="project_asc")] == [c, a, b]

    with pytest.raises(ValueError, match="sort"):
        store.list_entries(sort="bogus")


def test_list_entries_kind_asc_is_case_insensitive(store):
    banana = store.remember("Banana kind entry.", kind="Banana")["id"]
    apple = store.remember("Apple kind entry.", kind="apple")["id"]
    assert [e["id"] for e in store.list_entries(sort="kind_asc")] == [apple, banana]


def test_list_entries_keyword_q_and_relevance(tmp_path):
    from memstore.store import Store

    calls = 0

    def embed(text):
        nonlocal calls
        calls += 1
        return [0.1] * 8

    s = Store(tmp_path / "kw.db", embed, dim=8)
    try:
        r_rat = s.remember("Use SQLite.", rationale="Qdrant uses too much memory")
        r_claim = s.remember("Qdrant memory footprint.", rationale="benchmark note")
        r_other = s.remember("Deploy on homelab.", rationale="compose stack")
        calls_before = calls

        # Keyword search must never call the embedder.
        hits_rel = s.list_entries(q="qdr mem", sort="relevance")
        assert calls == calls_before
        assert [e["id"] for e in hits_rel] == [r_claim["id"], r_rat["id"]]

        # Default sort with q still orders newest first; whitespace q is ignored.
        hits_default = s.list_entries(q="qdrant")
        assert {e["id"] for e in hits_default} == {r_claim["id"], r_rat["id"]}
        assert len(s.list_entries(q="   ")) == 3

        # Punctuation-only query safely returns empty rather than FTS syntax error.
        assert s.list_entries(q="???") == []
        assert s.list_entries_page(q="???") == ([], 0)
        assert s.list_entries_page(q="???", sort="relevance") == ([], 0)

        # sort='relevance' requires a non-empty q.
        with pytest.raises(ValueError, match="relevance"):
            s.list_entries(sort="relevance")
        with pytest.raises(ValueError, match="relevance"):
            s.list_entries(q="   ", sort="relevance")

        # Keep r_other referenced.
        assert r_other["id"] not in {e["id"] for e in hits_rel}
    finally:
        s.close()


def test_list_entries_offset_and_total(store):
    ids = [store.remember(f"Offset item {i}.", kind="fact")["id"] for i in range(5)]
    rows, total = store.list_entries_page(limit=2, offset=0, sort="id_asc")
    assert total == 5
    assert [e["id"] for e in rows] == ids[:2]

    rows2, total2 = store.list_entries_page(limit=2, offset=2, sort="id_asc")
    assert total2 == 5
    assert [e["id"] for e in rows2] == ids[2:4]

    rows3, total3 = store.list_entries_page(limit=2, offset=10, sort="id_asc")
    assert total3 == 5
    assert rows3 == []

    # Invalid offset values.
    for bad in (-1, True, "0"):
        with pytest.raises(ValueError, match="offset"):
            store.list_entries(offset=bad)

    # Disallowed cursor combinations.
    cursor = (store.get(ids[-1])["created_at"], ids[-1])
    with pytest.raises(ValueError, match="cursor"):
        store.list_entries(cursor=cursor, offset=1)
    with pytest.raises(ValueError, match="cursor"):
        store.list_entries(cursor=cursor, sort="id_asc")
    with pytest.raises(ValueError, match="cursor"):
        store.list_entries(cursor=cursor, q="Offset")


def test_recall_extended_filters(tmp_path):
    from memstore.store import Store

    def embed(text):
        return [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    s = Store(tmp_path / "rec_ext.db", embed, dim=8)
    try:
        r1 = s.remember(
            "Filter target alpha.",
            kind="decision",
            source_agent="opencode",
            source_host="nas",
            source_os="linux",
            project="proj-a",
            tags=["t1"],
        )["id"]
        r2 = s.remember(
            "Filter target beta.",
            kind="fact",
            source_agent="antigravity",
            source_host="mbp",
            source_os="macos",
            project="proj-b",
            tags=["t2"],
        )["id"]
        r3 = s.remember(
            "Filter target gamma.",
            kind="decision",
            source_agent="opencode",
            source_host="nas",
            source_os="linux",
            project="proj-a",
            tags=["t1"],
        )["id"]
        s.revise(r3, status="rejected")
        r4_old = s.remember(
            "Filter target delta old.",
            kind="decision",
            source_agent="opencode",
            source_host="nas",
            source_os="linux",
        )["id"]
        s.remember(
            "Filter target delta new.",
            kind="decision",
            source_agent="opencode",
            source_host="nas",
            source_os="linux",
            supersedes_id=r4_old,
        )

        # Single filters.
        assert [h["id"] for h in s.recall("Filter target", kind="fact")] == [r2]
        assert [h["id"] for h in s.recall("Filter target", source_agent="antigravity")] == [r2]
        assert [h["id"] for h in s.recall("Filter target", source_host="mbp")] == [r2]
        assert [h["id"] for h in s.recall("Filter target", source_os="macos")] == [r2]

        # Explicit status filters.
        assert [h["id"] for h in s.recall("Filter target", status="rejected")] == [r3]
        assert [h["id"] for h in s.recall("Filter target", status="superseded")] == [r4_old]
        assert r3 in {h["id"] for h in s.recall("Filter target", status="all")}
        assert r4_old in {h["id"] for h in s.recall("Filter target", status="all")}
        assert r1 in {h["id"] for h in s.recall("Filter target", status="active")}
        assert r3 not in {h["id"] for h in s.recall("Filter target", status="active")}

        # Backwards-compat: when status is omitted, include_superseded still governs.
        assert r4_old not in {h["id"] for h in s.recall("Filter target", include_superseded=False)}
        assert r4_old in {h["id"] for h in s.recall("Filter target", include_superseded=True)}

        # Invalid status raises ValueError.
        with pytest.raises(ValueError, match="status"):
            s.recall("Filter target", status="archived")
    finally:
        s.close()


def test_facets(store):
    store.remember(
        "Entry one.",
        kind="decision",
        project="proj-a",
        source_agent="opencode",
        source_host="nas",
        source_os="linux",
        tags=["docker", "shared"],
    )
    e2 = store.remember(
        "Entry two.",
        kind="fact",
        project=None,
        source_agent=None,
        source_host=None,
        source_os=None,
        tags=["shared", "old-tag"],
    )["id"]
    store.revise(e2, status="rejected")
    store.remember(
        "Entry three.",
        kind="decision",
        project="proj-a",
        source_agent="antigravity",
        source_host="mbp",
        source_os="macos",
        tags=["ui"],
    )

    f = store.facets()
    assert f["total"] == 3
    assert f["by_status"] == {"active": 2, "rejected": 1}
    assert f["kinds"] == [
        {"value": "decision", "count": 2},
        {"value": "fact", "count": 1},
    ]
    # Exact non-null values only — no synthetic "none" / "unknown" buckets.
    assert f["projects"] == [{"value": "proj-a", "count": 2}]
    assert f["agents"] == [
        {"value": "antigravity", "count": 1},
        {"value": "opencode", "count": 1},
    ]
    assert f["hosts"] == [
        {"value": "mbp", "count": 1},
        {"value": "nas", "count": 1},
    ]
    assert f["os"] == [
        {"value": "linux", "count": 1},
        {"value": "macos", "count": 1},
    ]
    # Tags include rejected/superseded entries too so filtering by status=all finds them.
    assert f["tags"] == [
        {"value": "shared", "count": 2},
        {"value": "docker", "count": 1},
        {"value": "old-tag", "count": 1},
        {"value": "ui", "count": 1},
    ]


def test_facets_returns_all_tags_beyond_200(store):
    expected = set()
    for i in range(7):
        tags = [f"tag-{i}-{j}" for j in range(32)]
        expected.update(tags)
        store.remember(f"Many tags entry {i}.", tags=tags)
    assert len(expected) > 200

    tags = store.facets()["tags"]
    assert {t["value"] for t in tags} == expected
    assert len(tags) == len(expected)


def test_revise_unset_inherits_and_none_clears(store):
    from memstore.store import _UNSET

    old = store.remember(
        "Use WAL.", rationale="faster", project="proj-a", source_agent="opencode"
    )
    inherited = store.revise(
        old["id"], claim="Use WAL mode.", rationale=_UNSET, project=_UNSET
    )
    assert inherited["created"] is True
    got = store.get(inherited["id"])
    assert got["rationale"] == "faster" and got["project"] == "proj-a"

    # Explicit None clears rationale (content change -> successor).
    cleared = store.revise(inherited["id"], rationale=None)
    assert cleared["created"] is True
    assert store.get(cleared["id"])["rationale"] is None
    assert store.get(cleared["id"])["project"] == "proj-a"

    # Explicit None clears project in place when content is unchanged.
    moved = store.revise(cleared["id"], project=None)
    assert moved["created"] is False and moved["id"] == cleared["id"]
    assert store.get(cleared["id"])["project"] is None


def test_revise_source_agent_in_place_and_none_unchanged(store):
    old = store.remember("Agent-owned.", source_agent="opencode", rationale="keep")
    r = store.revise(old["id"], source_agent="pi")
    assert r["created"] is False and r["id"] == old["id"]
    assert store.get(old["id"])["source_agent"] == "pi"

    store.revise(old["id"], status="rejected", source_agent=None)
    got = store.get(old["id"])
    assert got["source_agent"] == "pi" and got["rationale"] == "keep"

    # Content revision with source_agent omitted inherits the old value.
    e = store.remember("Keep agent.", source_agent="antigravity")
    succ = store.revise(e["id"], claim="Keep agent revised.")
    assert store.get(succ["id"])["source_agent"] == "antigravity"


def test_recall_offset_pages_disjointly(store):
    for i in range(7):
        store.remember(f"paged token entry number {i}.")
    full = store.recall("paged token", limit=10)
    full_ids = [e["id"] for e in full]
    assert len(full_ids) == 7

    p1 = store.recall("paged token", limit=3, offset=0)
    p2 = store.recall("paged token", limit=3, offset=3)
    p3 = store.recall("paged token", limit=3, offset=6)
    ids = [e["id"] for e in p1 + p2 + p3]
    assert ids == full_ids
    assert len(set(ids)) == 7

    assert store.recall("paged token", offset=len(full_ids)) == []
    assert store.recall("paged token", offset=100) == []
    assert store.recall("paged token", offset=5000) == []
    with pytest.raises(ValueError):
        store.recall("paged token", offset=-1)
