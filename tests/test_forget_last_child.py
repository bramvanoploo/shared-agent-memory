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
