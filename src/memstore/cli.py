#!/usr/bin/env python3
"""mem — thin CLI for the shared agent memory service. Stdlib only (no deps).

Env MEMORY_URL (default http://127.0.0.1:8787) and MEMORY_API_KEY (bearer
token, when the service requires one). Exit 0 on success,
1 with a one-line stderr message on HTTP/connection error.
"""

import argparse
import json
import os
import platform
import socket
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("MEMORY_URL", "http://127.0.0.1:8787").rstrip("/")
API_KEY = os.environ.get("MEMORY_API_KEY", "")


def _detect_host():
    try:
        return socket.gethostname() or None
    except OSError:
        return None


def _detect_os():
    name = platform.system().lower()
    if name == "darwin":
        return "macos"
    return name or None


def _detect_os_version():
    name = platform.system().lower()
    if name == "darwin":
        ver = platform.mac_ver()[0]
        return "macOS {}".format(ver) if ver else None
    if name == "linux":
        try:
            fields = {}
            with open("/etc/os-release", "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        fields[k] = v.strip().strip('"').strip("'")
            if fields.get("PRETTY_NAME"):
                return fields["PRETTY_NAME"]
            if fields.get("NAME"):
                ver = fields.get("VERSION_ID", "")
                return "{} {}".format(fields["NAME"], ver).strip()
        except OSError:
            pass
        rel = platform.release()
        return "Linux {}".format(rel) if rel else None
    if name == "windows":
        rel = platform.release()
        ver = platform.version()
        if rel and ver:
            return "Windows {} ({})".format(rel, ver)
        if rel:
            return "Windows {}".format(rel)
        return None
    return platform.release() or None


def _default_provenance_headers():
    headers = {}
    host = _detect_host()
    if host:
        headers["X-Memory-Host"] = host
    os_name = _detect_os()
    if os_name:
        headers["X-Memory-OS"] = os_name
    os_ver = _detect_os_version()
    if os_ver:
        headers["X-Memory-OS-Version"] = os_ver
    return headers


def _format_os(source_os, source_os_version):
    if source_os and source_os_version:
        return "{} ({})".format(source_os, source_os_version)
    return source_os or source_os_version


def fail(msg):
    print("mem: " + " ".join(str(msg).split()), file=sys.stderr)
    sys.exit(1)


def request_bytes(method, path, payload=None, extra_headers=None):
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if API_KEY:
        req.add_header("Authorization", "Bearer " + API_KEY)
    for k, v in (extra_headers or {}).items():
        if v:
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error", e.reason)
        except Exception:
            detail = e.reason
        fail("HTTP {}: {}".format(e.code, detail))
    except (urllib.error.URLError, OSError) as e:
        fail("cannot reach {}: {}".format(BASE, getattr(e, "reason", e)))


def request(method, path, payload=None, extra_headers=None):
    return request_bytes(method, path, payload, extra_headers=extra_headers).decode()


def post(path, payload, extra_headers=None):
    try:
        return json.loads(request("POST", path, payload, extra_headers=extra_headers))
    except json.JSONDecodeError:
        fail("unexpected non-JSON response from " + path)


def tags(value):
    if value is None:
        return None
    return [t.strip() for t in value.split(",") if t.strip()]


def main():
    p = argparse.ArgumentParser(prog="mem", description="Shared agent memory CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("remember", help="record a decision/conclusion")
    sp.add_argument("--claim", required=True)
    sp.add_argument("--rationale")
    sp.add_argument("--kind", default="decision")
    sp.add_argument("--tags")
    sp.add_argument("--agent")
    sp.add_argument("--session")
    sp.add_argument("--host")
    sp.add_argument("--os", dest="source_os")
    sp.add_argument("--os-version")
    sp.add_argument("--project")
    sp.add_argument("--supersedes", type=int)

    sp = sub.add_parser("recall", help="search memory")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--tags")
    sp.add_argument("--project")
    sp.add_argument("--all", action="store_true", help="include superseded/rejected")
    sp.add_argument("--since")

    sp = sub.add_parser("revise", help="update an entry")
    sp.add_argument("id", type=int)
    sp.add_argument("--claim")
    sp.add_argument("--rationale")
    sp.add_argument("--status")
    sp.add_argument("--tags")
    sp.add_argument("--agent")
    sp.add_argument("--session")
    sp.add_argument("--host")
    sp.add_argument("--os", dest="source_os")
    sp.add_argument("--os-version")
    sp.add_argument("--project")

    sp = sub.add_parser("forget", help="permanently delete an entry")
    sp.add_argument("id", type=int)

    sp = sub.add_parser("export", help="write all memories as markdown")
    sp.add_argument("path")

    sp = sub.add_parser("show", help="show one entry by id")
    sp.add_argument("id", type=int)
    sp.add_argument("--chain", action="store_true", help="include supersession chain")

    sp = sub.add_parser("list", help="browse entries without calling the embedder")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--cursor", help="opaque pagination cursor from a previous page: created_at|id")
    sp.add_argument("--kind")
    sp.add_argument("--tags")
    sp.add_argument("--since")
    sp.add_argument("--agent")
    sp.add_argument("--host")
    sp.add_argument("--os", dest="source_os")
    sp.add_argument("--project")
    sp.add_argument("--status", default="active")

    sub.add_parser("stats", help="show counts by status, kind, agent, and top tags")

    sp = sub.add_parser("backup", help="download a consistent SQLite backup")
    sp.add_argument("path")

    args = p.parse_args()

    if args.cmd == "remember":
        r = post(
            "/api/remember",
            {
                "claim": args.claim,
                "rationale": args.rationale,
                "kind": args.kind,
                "tags": tags(args.tags) or [],
                "supersedes_id": args.supersedes,
                "source_agent": args.agent,
                "source_session": args.session,
                "source_host": args.host,
                "source_os": args.source_os,
                "source_os_version": args.os_version,
                "project": args.project,
            },
            extra_headers=_default_provenance_headers(),
        )
        dup = " (deduplicated)" if r["deduplicated"] else ""
        print("remembered #{} ({}){}".format(r["id"], r["status"], dup))
        for sim in r.get("similar") or []:
            print("  similar: #{} ({}) {}".format(sim["id"], sim["distance"], sim["claim"]))
    elif args.cmd == "recall":
        r = post(
            "/api/recall",
            {
                "query": args.query,
                "limit": args.limit,
                "tags": tags(args.tags),
                "project": args.project,
                "include_superseded": args.all,
                "since": args.since,
            },
        )
        for h in r["results"]:
            print(
                "[#{}] ({}, {}, {}) {}".format(
                    h["id"], h["status"], h["created_at"][:10], h["source_agent"] or "unknown", h["claim"]
                )
            )
    elif args.cmd == "revise":
        payload = {
            "id": args.id,
            "claim": args.claim,
            "rationale": args.rationale,
            "status": args.status,
            "tags": tags(args.tags),
            "source_agent": args.agent,
            "source_session": args.session,
            "source_host": args.host,
            "source_os": args.source_os,
            "source_os_version": args.os_version,
            "project": args.project,
        }
        # Omitted CLI flags stay omitted so REST keeps inherited fields.
        r = post(
            "/api/revise",
            {k: v for k, v in payload.items() if v is not None},
            extra_headers=_default_provenance_headers(),
        )
        kind = "successor created" if r["created"] else "updated in place"
        print("revised #{} ({})".format(r["id"], kind))
    elif args.cmd == "forget":
        r = post("/api/forget", {"id": args.id})
        print("forgotten #{}.".format(args.id) if r["forgotten"] else "nothing to forget: #{}.".format(args.id))
    elif args.cmd == "export":
        text = request("GET", "/api/export")
        try:
            with open(args.path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            fail("cannot write {}: {}".format(args.path, e))
        print("exported to {}".format(args.path))
    elif args.cmd == "show":
        qs = "?chain=1" if args.chain else ""
        try:
            e = json.loads(request("GET", "/api/entry/{}{}".format(args.id, qs)))
        except json.JSONDecodeError:
            fail("unexpected non-JSON response from /api/entry")
        print(
            "[#{}] ({}, {}, {}, {}) {}".format(
                e["id"],
                e["kind"],
                e["status"],
                e["created_at"][:10],
                e["source_agent"] or "unknown",
                e["claim"],
            )
        )
        if e.get("rationale"):
            print("  rationale: {}".format(e["rationale"]))
        if e.get("project"):
            print("  project: {}".format(e["project"]))
        if e.get("tags"):
            print("  tags: {}".format(", ".join(e["tags"])))
        if e.get("supersedes_id") is not None:
            print("  supersedes: #{}".format(e["supersedes_id"]))
        if e.get("source_host"):
            print("  host: {}".format(e["source_host"]))
        os_label = _format_os(e.get("source_os"), e.get("source_os_version"))
        if os_label:
            print("  os: {}".format(os_label))
        if args.chain and e.get("chain"):
            print("  chain:")
            for c in e["chain"]:
                mark = "*" if c["id"] == e["id"] else " "
                print(
                    "  {} [#{}] ({}, {}) {}".format(
                        mark, c["id"], c["status"], c["created_at"][:10], c["claim"]
                    )
                )
    elif args.cmd == "list":
        cursor = None
        if args.cursor:
            created_at, sep, raw_id = args.cursor.rpartition("|")
            if not sep or not created_at:
                fail("--cursor must look like created_at|id (e.g. 2026-01-01T00:00:00+00:00|42)")
            try:
                cursor = {"created_at": created_at, "id": int(raw_id)}
            except ValueError:
                fail("--cursor id must be an integer")
        r = post(
            "/api/list",
            {
                "limit": args.limit,
                "cursor": cursor,
                "kind": args.kind,
                "tags": tags(args.tags),
                "since": args.since,
                "source_agent": args.agent,
                "source_host": args.host,
                "source_os": args.source_os,
                "project": args.project,
                "status": args.status,
            },
        )
        for h in r["results"]:
            print(
                "[#{}] ({}, {}, {}) {}".format(
                    h["id"], h["status"], h["created_at"][:10], h["source_agent"] or "unknown", h["claim"]
                )
            )
        if r.get("next_cursor"):
            nxt = r["next_cursor"]
            print("next cursor: {}|{}".format(nxt["created_at"], nxt["id"]))
    elif args.cmd == "stats":
        try:
            s = json.loads(request("GET", "/api/stats"))
        except json.JSONDecodeError:
            fail("unexpected non-JSON response from /api/stats")
        print("total: {}".format(s["total"]))
        if s["by_status"]:
            print("by status: " + ", ".join("{}={}".format(k, v) for k, v in s["by_status"].items()))
        if s["by_kind"]:
            print("by kind: " + ", ".join("{}={}".format(k, v) for k, v in s["by_kind"].items()))
        if s["by_agent"]:
            print("by agent: " + ", ".join("{}={}".format(k, v) for k, v in s["by_agent"].items()))
        if s.get("by_host"):
            print("by host: " + ", ".join("{}={}".format(k, v) for k, v in s["by_host"].items()))
        if s.get("by_os"):
            print("by os: " + ", ".join("{}={}".format(k, v) for k, v in s["by_os"].items()))
        if s.get("by_project"):
            print("by project: " + ", ".join("{}={}".format(k, v) for k, v in s["by_project"].items()))
        if s["top_tags"]:
            print("top tags: " + ", ".join("{} ({})".format(t["tag"], t["count"]) for t in s["top_tags"]))
    elif args.cmd == "backup":
        data = request_bytes("GET", "/api/backup")
        tmp = args.path + ".tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, args.path)
        except OSError as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            fail("cannot write {}: {}".format(args.path, e))
        print("backed up {} bytes to {}".format(len(data), args.path))


if __name__ == "__main__":
    main()
