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
    text = store.export_markdown_text()
    assert "Legacy decision." in text and "supersedes #" in text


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


def test_mirror_concurrent_writes_keep_all_entries(tmp_path):
    import threading

    from memstore.store import Store

    mir = tmp_path / "conc"
    s = Store(tmp_path / "c.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        threads = [
            threading.Thread(target=s.remember, args=(f"Claim number {i}.",))
            for i in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        base = mir / "memory-md" / "decision"
        for i in range(8):
            assert f"Claim number {i}." in (
                base / f"claim-number-{i}.md"
            ).read_text()
    finally:
        s.close()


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
