import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from memstore import reembed
from memstore.embed import EmbedderClient, EmbedderError
from memstore.store import Store


def test_reembed_changes_dimension_and_creates_backup(tmp_path):
    db_path = tmp_path / "mem.db"
    s = Store(db_path, lambda t: [0.25] * 4, dim=4)
    a = s.remember("Alpha claim.", rationale="alpha keyword")
    b = s.remember("Beta claim.")
    s.revise(a["id"], status="superseded")
    s.remember("Gamma claim.")
    s.close()

    calls = []

    def batch_8dim(texts):
        calls.append(list(texts))
        return [[0.5 if i == 0 else 0.1] * 8 for i, _ in enumerate(texts)]

    res = reembed.reembed_db(db_path, batch_8dim, batch_size=2, backup=True)
    assert res["entries"] == 3
    assert res["dim"] == 8
    assert res["backup"] is not None
    # Probe + 2 batches (size 2 + size 1)
    assert len(calls) == 3

    from pathlib import Path

    assert Path(res["backup"]).exists()

    # Re-open at the new dimension and verify recall + status preservation.
    s2 = Store(db_path, lambda t: [0.5] * 8, dim=8)
    try:
        active_ids = {h["id"] for h in s2.recall("Gamma")}
        assert b["id"] in active_ids and a["id"] not in active_ids
        all_hits = s2.recall("alpha keyword", include_superseded=True)
        assert any(h["id"] == a["id"] and h["status"] == "superseded" for h in all_hits)
    finally:
        s2.close()


def test_reembed_failure_leaves_db_intact(tmp_path):
    db_path = tmp_path / "intact.db"
    s = Store(db_path, lambda t: [0.25] * 4, dim=4)
    s.remember("Keep me.")
    s.close()

    def failing_batch(texts):
        if texts == ["dimension probe"]:
            return [[0.1] * 8]
        raise RuntimeError("embedder exploded mid-batch")

    with pytest.raises(RuntimeError, match="exploded"):
        reembed.reembed_db(db_path, failing_batch, backup=False)

    s2 = Store(db_path, lambda t: [0.25] * 4, dim=4)
    try:
        assert [h["claim"] for h in s2.recall("Keep me.")] == ["Keep me."]
    finally:
        s2.close()


def test_reembed_cli_main(tmp_path, capsys):
    db_path = tmp_path / "cli.db"
    s = Store(db_path, lambda t: [0.1] * 4, dim=4)
    s.remember("CLI reembed entry.")
    s.close()

    class StubEmbed(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            texts = body["input"]
            data = [{"embedding": [0.2] * 6, "index": i} for i in range(len(texts))]
            payload = json.dumps({"data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), StubEmbed)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        reembed.main(["--db", str(db_path), "--embed-url", url, "--no-backup"])
        out = capsys.readouterr().out
        assert "re-embedded 1 entries at 6 dims" in out
    finally:
        srv.shutdown()

    s2 = Store(db_path, lambda t: [0.2] * 6, dim=6)
    try:
        assert [h["claim"] for h in s2.recall("CLI reembed")] == ["CLI reembed entry."]
    finally:
        s2.close()


@pytest.mark.parametrize("bad_value", [float("nan"), True])
def test_reembed_rejects_non_finite_or_bool_vector_and_leaves_db_intact(
    tmp_path, bad_value
):
    db_path = tmp_path / "badvec.db"
    s = Store(db_path, lambda t: [0.25] * 4, dim=4)
    s.remember("Keep me.")
    s.close()

    def bad_batch(texts):
        if texts == ["dimension probe"]:
            return [[0.1] * 8]
        return [[bad_value] * 8 for _ in texts]

    with pytest.raises(ValueError):
        reembed.reembed_db(db_path, bad_batch, backup=False)

    s2 = Store(db_path, lambda t: [0.25] * 4, dim=4)
    try:
        assert [h["claim"] for h in s2.recall("Keep me.")] == ["Keep me."]
    finally:
        s2.close()


def test_reembed_migrates_legacy_v1_schema(tmp_path):
    import sqlite3

    import sqlite_vec

    db_path = tmp_path / "legacy_v1.db"
    db = sqlite3.connect(str(db_path))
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
        "entry_id INTEGER PRIMARY KEY, embedding float[4] distance_metric=cosine)"
    )
    db.execute(
        "INSERT INTO entries VALUES (1, 'decision', 'Legacy v1 claim.',"
        " 'unique_rationale_token', 'active', NULL, ?, 'pi', NULL, NULL, 'h',"
        " '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
        (json.dumps(["project:demo-app"]),),
    )
    db.execute("INSERT INTO fts_entries(rowid, claim) VALUES (1, 'Legacy v1 claim.')")
    db.execute(
        "INSERT INTO vec_entries(entry_id, embedding) VALUES (1, ?)",
        (json.dumps([0.1] * 4),),
    )
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()

    res = reembed.reembed_db(
        db_path,
        lambda texts: [[0.2] * 6 for _ in texts],
        backup=False,
    )
    assert res["entries"] == 1 and res["dim"] == 6

    s = Store(db_path, lambda t: [0.2] * 6, dim=6)
    try:
        assert s.db.execute("PRAGMA user_version").fetchone()[0] == 4
        hits = s.recall("unique_rationale_token")
        assert [h["id"] for h in hits] == [1]
        assert hits[0]["source_host"] is None
        assert hits[0]["source_os"] is None
        assert hits[0]["source_os_version"] is None
        assert hits[0]["project"] == "demo-app"
    finally:
        s.close()


def test_reembed_cli_error_paths(tmp_path, monkeypatch):
    # batch-size must be positive (checked before anything else)
    with pytest.raises(SystemExit) as ei:
        reembed.main(
            ["--db", str(tmp_path / "any.db"), "--embed-url", "http://127.0.0.1:1", "--batch-size", "0"]
        )
    assert "batch_size must be a positive integer" in str(ei.value)

    # missing database
    with pytest.raises(SystemExit) as ei:
        reembed.main(["--db", str(tmp_path / "nope.db"), "--embed-url", "http://127.0.0.1:1"])
    assert "database not found" in str(ei.value)

    # embedder failure surfaces as a one-line SystemExit message
    db_path = tmp_path / "err.db"
    s = Store(db_path, lambda t: [0.1] * 4, dim=4)
    s.remember("Keep me.")
    s.close()

    def boom(self, texts):
        raise EmbedderError("embedder request failed: boom")

    monkeypatch.setattr(EmbedderClient, "embed", boom)
    with pytest.raises(SystemExit) as ei:
        reembed.main(["--db", str(db_path), "--embed-url", "http://127.0.0.1:9"])
    assert "reembed failed: embedder request failed: boom" in str(ei.value)


def test_reembed_cli_dry_run_print(tmp_path, capsys, monkeypatch):
    db_path = tmp_path / "drycli.db"
    s = Store(db_path, lambda t: [0.1] * 4, dim=4)
    s.remember("Dry CLI entry.")
    s.close()

    monkeypatch.setattr(EmbedderClient, "embed", lambda self, texts: [[0.5] * 8 for _ in texts])
    reembed.main(["--db", str(db_path), "--embed-url", "http://127.0.0.1:9", "--dry-run"])
    out = capsys.readouterr().out
    assert "dry run: would re-embed 1 entries at 8 dims" in out


def test_reembed_dry_run_makes_no_changes(tmp_path):
    db_path = tmp_path / "dry.db"
    s = Store(db_path, lambda t: [0.25] * 4, dim=4)
    s.remember("Dry run entry.")
    s.close()

    res = reembed.reembed_db(
        db_path, lambda texts: [[0.5] * 8 for _ in texts], dry_run=True
    )
    assert res["dry_run"] is True
    assert res["entries"] == 1
    assert res["dim"] == 8
    assert res["backup"] is None

    from pathlib import Path

    assert list(Path(db_path).parent.glob("*.bak.*")) == []

    s2 = Store(db_path, lambda t: [0.25] * 4, dim=4)
    try:
        assert [h["claim"] for h in s2.recall("Dry run")] == ["Dry run entry."]
    finally:
        s2.close()
