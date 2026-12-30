#!/usr/bin/env python3
"""End-to-end selfcheck against a live shared-agent-memory deployment. Stdlib only.

Usage: python3 scripts/selfcheck.py [BASE_URL]   (default http://127.0.0.1:8787)
Exercises: health, remember, recall (Dutch + English paraphrase), dedup,
revise + supersession chain, forget, 4-thread concurrent writes, export.
Prints one PASS/FAIL line per check; exit 0 only if all pass.
"""

import json
import os
import sys
import threading
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MEMORY_URL", "http://127.0.0.1:8787")).rstrip("/")
API_KEY = os.environ.get("MEMORY_API_KEY", "")
NONCE = uuid.uuid4().hex[:8]
created_ids = []  # everything we create, cleaned up at the end
failures = 0


def call(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if API_KEY:
        req.add_header("Authorization", "Bearer " + API_KEY)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def check(name, fn):
    global failures
    try:
        fn()
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001 — report, keep going
        failures += 1
        print(f"FAIL  {name}: {e}")


def remember(claim, **kw):
    body = {"claim": claim, "source_agent": "selfcheck", "tags": ["selfcheck"], **kw}
    r = call("POST", "/api/remember", body)
    created_ids.append(r["id"])
    return r


def recall(query, **kw):
    return call("POST", "/api/recall", {"query": query, "limit": 10, **kw})["results"]


def t_health():
    r = call("GET", "/health")
    assert r["ok"] is True, r


port_entry_id = None


def t_remember_recall_en():
    global port_entry_id
    r = remember(f"{NONCE} The memory service listens on port 8787.")
    port_entry_id = r["id"]
    assert r["status"] == "active" and r["deduplicated"] is False, r
    hits = recall("on which port does the memory service listen?")
    assert any(h["id"] == r["id"] for h in hits), "English paraphrase recall missed"


def t_recall_nl():
    assert port_entry_id is not None, "run the English check first"
    hits = recall("op welke poort draait de memory service?")
    assert any(h["id"] == port_entry_id for h in hits), "Dutch paraphrase recall missed the entry"


def t_dedup():
    claim = f"{NONCE} Deduplication collapses identical claims."
    r1 = remember(claim)
    r2 = remember(claim)
    assert r1["id"] == r2["id"] and r2["deduplicated"] is True, (r1, r2)


def t_revise_supersession():
    old = remember(f"{NONCE} Original wording before revision.")
    r = call("POST", "/api/revise", {"id": old["id"], "claim": f"{NONCE} Revised wording after revision.", "source_agent": "selfcheck"})
    created_ids.append(r["id"])
    assert r["created"] is True, r
    active = {h["id"]: h for h in recall(f"{NONCE} Revised wording after revision.")}
    assert r["id"] in active and active[r["id"]]["status"] == "active"
    all_hits = {h["id"]: h for h in recall(f"{NONCE} Original wording before revision.", include_superseded=True)}
    assert old["id"] in all_hits and all_hits[old["id"]]["status"] == "superseded", "supersession chain lost"


def t_forget():
    r = remember(f"{NONCE} Entry that will be forgotten.")
    f = call("POST", "/api/forget", {"id": r["id"]})
    assert f["forgotten"] is True, f
    created_ids.remove(r["id"])
    assert not any(h["id"] == r["id"] for h in recall(f"{NONCE} Entry that will be forgotten.", include_superseded=True))


def t_concurrent_writes():
    errors = []

    def worker(n):
        try:
            for i in range(5):
                remember(f"{NONCE} concurrent thread {n} entry {i}")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors


def t_export():
    req = urllib.request.Request(BASE + "/api/export")
    if API_KEY:
        req.add_header("Authorization", "Bearer " + API_KEY)
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode()
    assert NONCE in text, "export missing selfcheck entries"


def cleanup():
    for eid in sorted(set(created_ids)):
        try:
            call("POST", "/api/forget", {"id": eid})
        except Exception:  # noqa: BLE001 — best effort
            pass


def main():
    check("health", t_health)
    check("remember + recall (English paraphrase)", t_remember_recall_en)
    check("recall (Dutch paraphrase)", t_recall_nl)
    check("dedup", t_dedup)
    check("revise + supersession chain", t_revise_supersession)
    check("forget", t_forget)
    check("4-thread concurrent writes", t_concurrent_writes)
    check("export contains entries", t_export)
    cleanup()
    print(f"\n{'ALL CHECKS PASSED' if failures == 0 else f'{failures} CHECK(S) FAILED'}  (base={BASE})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
