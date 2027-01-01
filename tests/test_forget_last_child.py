"""Regression coverage for forget() restoring the predecessor of the last successor."""


def test_forget_restores_predecessor_of_deleted_successor(store):
    old = store.remember("Old claim.", tags=["tg"])
    new = store.revise(old["id"], claim="New claim.", rationale="updated")
    assert store.forget(new["id"]) is True

    old_row = store.db.execute(
        "SELECT status FROM entries WHERE id=?", (old["id"],)
    ).fetchone()
    assert old_row[0] == "active", "predecessor must go active again"

    vec_row = store.db.execute(
        "SELECT status FROM vec_entries WHERE entry_id=?", (old["id"],)
    ).fetchone()
    assert vec_row[0] == "active", "vector row must go active too"

    hits = [h for h in store.recall("Old claim.") if h["id"] == old["id"]]
    assert len(hits) >= 1, "default recall must find the restored predecessor"


def test_forget_keeps_predecessor_superseded_with_other_successor(store):
    base = store.remember("Base claim.")
    first = store.revise(base["id"], claim="First revision.", rationale="r1")

    second = store.remember("Second sibling text.", supersedes_id=base["id"])
    assert store.forget(first["id"]) is True
    base_status = store.db.execute(
        "SELECT status FROM entries WHERE id=?",
        (base["id"],),
    ).fetchone()[0]
    assert base_status == "superseded", "other successor still references it"

    assert store.forget(second["id"]) is True
    base_status = store.db.execute(
        "SELECT status FROM entries WHERE id=?",
        (base["id"],),
    ).fetchone()[0]
    assert base_status == "active", "every successor gone: predecessor goes active"


def test_forget_does_not_reactivate_duplicate_active_predecessor(store):
    old = store.remember("Duplicate claim.")
    new = store.revise(old["id"], claim="Replacement claim.", rationale="r")
    other = store.remember("Duplicate claim.")
    assert other["id"] not in (old["id"], new["id"])

    assert store.forget(new["id"]) is True

    assert store.db.execute(
        "SELECT 1 FROM entries WHERE id=?", (new["id"],)
    ).fetchone() is None
    assert store.db.execute(
        "SELECT 1 FROM fts_entries WHERE rowid=?", (new["id"],)
    ).fetchone() is None
    assert store.db.execute(
        "SELECT 1 FROM vec_entries WHERE entry_id=?", (new["id"],)
    ).fetchone() is None
    old_status = store.db.execute(
        "SELECT status FROM entries WHERE id=?", (old["id"],)
    ).fetchone()[0]
    assert old_status == "superseded"
    other_status = store.db.execute(
        "SELECT status FROM entries WHERE id=?", (other["id"],)
    ).fetchone()[0]
    assert other_status == "active"


def test_forget_refreshes_restored_predecessor_mirror(tmp_path):
    from memstore.store import Store

    mir = tmp_path / "mirror"
    s = Store(tmp_path / "m.db", lambda t: [0.1] * 8, dim=8, mirror_dir=mir)
    try:
        old = s.remember("Restored mirror claim.")
        new = s.revise(old["id"], claim="Successor mirror claim.", rationale="r")
        assert s.forget(new["id"]) is True

        path = mir / "memory-md" / "decision" / "restored-mirror-claim.md"
        text = path.read_text()
        assert "— active" in text.splitlines()[0]
        assert "— superseded" not in text
    finally:
        s.close()
