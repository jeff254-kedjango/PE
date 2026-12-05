"""Application-level checks of a RESTORED database (run by pg_restore_drill.py in its own process,
with the restored database as DATABASE_URL and the service's RUNTIME role as the user).

  1. the service starts as it does in production — DATABASE_SCHEMA_STARTUP=verify: schema complete
     and at this release, guards in force, the connection a restricted runtime role — and its
     GET /health/ready answers 200;
  2. data integrity the database's own constraints cannot express:
       weespas   every payment_ledger row belongs to a PAID intent of the same user; every
                 notification_audit prev_hash names an existing row's row_hash (the chain is
                 unbroken); no auth session belongs to a missing user
       commerce  every order's event chain is intact — seq 0..n-1, each prev_hash the previous
                 row_hash, each row_hash recomputed from the event's content — and every receipt
                 binds to its order's settle_ok event (chain_tip_hash)
     The integrity queries must see EVERY row. Commerce tables carry row-level security (OD-27): the
     runtime role without a principal sees none of them, and a check run there would pass while
     examining nothing. So they run on PE_INTEGRITY_DATABASE_URL — a connection that sees every row
     (the drill passes its own administrative connection to the RESTORED database) — inside a READ
     ONLY transaction, and report how many rows they examined (`examined`): the drill compares that
     with the backup's own row counts, so an empty read cannot pass as a clean one.
     twin      (no HTTP service yet) the restored database is READY for its runtime role
                 (PE.twin.schema_check.ready: schema version, checksums, PostGIS, SRIDs, GiST indexes,
                 guards, runtime privileges) and its lineage is whole: every observation's provenance,
                 every provenance's generation, every satellite-derived run's hashed inputs
  3. with --media-root ROOT (weespas, a database + media recovery; UPLOAD_DIR must be ROOT):
       mount       the app's /uploads StaticFiles mount serves from ROOT (real path) — not the
                   process directory, not the original uploads — so it cannot fall back elsewhere
       references  every "/uploads/…" value of the restored database (ops/backup/media_refs.py)
                   resolves BENEATH ROOT to a regular file (component-wise, O_NOFOLLOW), with the
                   database's recorded size and — --media-inventory — the inventory's size and SHA-256;
                   none escapes ROOT; external URLs are counted, never treated as local paths
       served      representative referenced files (up to 3 per domain, ≤ 16 MiB) are fetched through
                   GET /uploads/<path> — the runtime storage path — and their bytes' SHA-256 compared;
                   a missing file answers 404, a traversal attempt is not served

Prints one JSON object; exit 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import textwrap
import uuid


def weespas_checks(conn) -> dict:
    from sqlalchemy import text
    q = lambda sql: conn.execute(text(textwrap.dedent(sql))).scalar()  # noqa: E731
    return {
        "ledger_rows_without_paid_intent": q("""
            SELECT count(*) FROM payment_ledger l LEFT JOIN payment_intent i ON i.id = l.intent_id
             WHERE i.id IS NULL OR i.status <> 'paid' OR i.user_id <> l.user_id"""),
        "audit_rows_with_dangling_prev_hash": q("""
            SELECT count(*) FROM notification_audit a WHERE a.prev_hash IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM notification_audit b WHERE b.row_hash = a.prev_hash)"""),
        "sessions_without_user": q("""
            SELECT count(*) FROM auth_sessions s LEFT JOIN users u ON u.id = s.user_id WHERE u.id IS NULL"""),
    }


def twin_checks(conn) -> dict:
    from sqlalchemy import text
    q = lambda sql: conn.execute(text(textwrap.dedent(sql))).scalar()  # noqa: E731
    return {
        "observations_without_provenance": q("""
            SELECT count(*) FROM observation o LEFT JOIN provenance p ON p.provenance_uid = o.provenance_uid
             WHERE p.provenance_uid IS NULL OR p.origin_class <> o.origin_class"""),
        "provenance_without_generation": q("""
            SELECT count(*) FROM provenance p LEFT JOIN dataset_generation g ON g.generation_uid = p.generation_uid
             WHERE g.generation_uid IS NULL"""),
        "satellite_runs_without_hashed_inputs": q("""
            SELECT count(*) FROM processing_run r WHERE r.run_kind = 'satellite_processing'
               AND NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = r.run_uid)"""),
        "simulated_provenance_without_simulation_run": q("""
            SELECT count(*) FROM provenance p WHERE p.origin_class = 'simulated'
               AND NOT EXISTS (SELECT 1 FROM simulation_run s WHERE s.run_uid = p.run_uid)"""),
    }


def _twin_main(out: dict) -> None:
    """The twin has no HTTP service in M2: readiness is its runtime gate (schema_check.ready) as the
    restored database's RUNTIME role, the same gate every twin process passes before its first statement."""
    from PE.twin import db, schema_check
    env = dict(os.environ)
    # ALWAYS the restored database the drill passes as DATABASE_URL — never an inherited
    # TWIN_DATABASE_URL, which could name the backup's source database.
    env["TWIN_DATABASE_URL"] = env.get("DATABASE_URL", "")
    eng = db.runtime_engine(env, verify=False, application_name="twin-restore-check")
    try:
        with eng.connect() as conn:
            found = schema_check.ready(conn)
            out["ready"] = {"findings": found}
            out["ready_status"] = 200 if not found else 503
            out["integrity"] = twin_checks(conn)
    finally:
        eng.dispose()


# Rows each service's integrity checks read, by table: the drill holds them against the backup's row counts.
EXAMINED: dict[str, dict[str, int]] = {"weespas": {}, "commerce": {}}


def commerce_checks(conn) -> dict:
    from sqlalchemy import text

    from PE.commerce.services.settlement import _event_hash
    broken = 0
    last: dict[str, tuple[int, str]] = {}
    n_events = 0
    for oid, seq, etype, actor, amount, prev, row in conn.execute(text(
            "SELECT order_id, seq, event_type, actor_uuid, amount_cents, prev_hash, row_hash "
            "FROM order_events ORDER BY order_id, seq")):
        n_events += 1
        exp_seq, exp_prev = last.get(oid, (0, None))
        if seq != exp_seq or prev != exp_prev or row != _event_hash(oid, seq, etype, actor, amount, prev):
            broken += 1
        last[oid] = (seq + 1, row)
    unbound = conn.execute(text("""
        SELECT count(*) FROM receipts r WHERE NOT EXISTS (
            SELECT 1 FROM order_events e WHERE e.order_id = r.order_id AND e.event_type = 'settle_ok'
               AND e.row_hash = r.chain_tip_hash)""")).scalar()
    EXAMINED["commerce"] = {"order_events": n_events,
                            "receipts": conn.execute(text("SELECT count(*) FROM receipts")).scalar()}
    return {"order_event_chain_breaks": broken, "receipts_not_bound_to_settle_ok": unbound}


def uploads_mount_root(app) -> str | None:
    """Real path of the directory the app's /uploads StaticFiles mount serves, or None."""
    from starlette.routing import Mount
    from starlette.staticfiles import StaticFiles
    for r in app.routes:
        if isinstance(r, Mount) and r.path == "/uploads" and isinstance(r.app, StaticFiles):
            return os.path.realpath(str(r.app.directory)) if r.app.directory is not None else None
    return None


SERVED_PER_DOMAIN = 3
SERVED_MAX_BYTES = 16 << 20


def media_checks(app, conn, client, media_root: str, inventory: dict | None, *, schema: str | None) -> dict:
    """Section 3 of the module docstring. Returns the result with "ok"."""
    from urllib.parse import quote

    from sqlalchemy import inspect, text

    from PE.ops.backup import media_refs as MR
    out: dict = {"media_root": os.path.realpath(media_root)}
    out["mount_root"] = uploads_mount_root(app)
    out["mount_is_restored_root"] = out["mount_root"] == out["media_root"]
    tables = set(inspect(conn).get_table_names(schema=schema))

    def rows(col):
        yield from conn.execute(text(MR.select_sql(col, schema)))

    tally = MR.collect(rows, tables)
    out.update(MR.check_against_root(tally, media_root, inventory))
    # Through the application: GET /uploads/<path> for representative referenced files.
    by_domain: dict[str, list[str]] = {}
    for rel in sorted(tally.paths):
        size = inventory[rel][0] if inventory and rel in inventory else None
        if size is None:
            try:
                size = os.stat(os.path.join(media_root, rel), follow_symlinks=False).st_size
            except OSError:
                continue
        lst = by_domain.setdefault(tally.path_domain[rel], [])
        if len(lst) < SERVED_PER_DOMAIN and size <= SERVED_MAX_BYTES:
            lst.append(rel)
    served, served_bytes, served_bad = 0, 0, []
    for dom, rels in sorted(by_domain.items()):
        for rel in rels:
            r = client.get("/uploads/" + quote(rel))
            got = hashlib.sha256(r.content).hexdigest() if r.status_code == 200 else None
            if inventory and rel in inventory:
                want = inventory[rel][1]
            else:
                h = hashlib.sha256()
                with open(os.path.join(media_root, rel), "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                want = h.hexdigest()
            if r.status_code != 200 or got != want:
                served_bad.append(f"{dom}:{rel}: HTTP {r.status_code}")
            else:
                served += 1
                served_bytes += len(r.content)
    out["served_files_checked"], out["served_bytes_checked"] = served, served_bytes
    out["served_failures"] = served_bad[:10]
    # Expected failure behaviour: a missing file is a 404 (no fallback), a traversal is not served.
    out["missing_file_status"] = client.get(f"/uploads/recovery-check-{uuid.uuid4().hex}.missing").status_code
    out["traversal_status"] = client.get("/uploads/..%2f..%2fetc%2fpasswd").status_code
    out["ok"] = bool(out["ok"] and out["mount_is_restored_root"] and not served_bad
                     and out["missing_file_status"] == 404 and out["traversal_status"] != 200
                     and (served > 0 or not tally.paths))
    return out


class _Done(Exception):
    """The service's checks completed without the HTTP start-up path (twin)."""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("service")
    ap.add_argument("--media-root", help="the restored media root (UPLOAD_DIR must be the same directory)")
    ap.add_argument("--media-inventory", help="JSON {relative path: [size, sha256]} of the verified inventory")
    a = ap.parse_args(argv)
    service = a.service
    out: dict = {"service": service}
    try:
        if a.media_root and service != "weespas":
            raise RuntimeError(f"{service} has no local media to check")
        if a.media_root and os.path.realpath(os.environ.get("UPLOAD_DIR", "")) != os.path.realpath(a.media_root):
            raise RuntimeError("UPLOAD_DIR is not the restored media root")
        if service == "twin":
            _twin_main(out)
            raise _Done()
        from fastapi.testclient import TestClient
        if service == "weespas":
            import PE.weespas.main as m
            from PE.weespas.core.database import engine
            checks = weespas_checks
        else:
            import PE.commerce.main as m
            from PE.commerce.core.database import engine
            checks = commerce_checks
        with TestClient(m.app) as c:                       # production start-up (verify)
            r = c.get("/health/ready")
            out["ready_status"] = r.status_code
            out["ready"] = r.json()
            integrity_url = os.environ.get("PE_INTEGRITY_DATABASE_URL")
            if service == "commerce" and not integrity_url:
                raise RuntimeError("commerce integrity checks need PE_INTEGRITY_DATABASE_URL (a reader that sees every "
                                   "row): under row-level security the runtime role would examine nothing")
            if integrity_url:
                from sqlalchemy import create_engine
                from sqlalchemy.pool import NullPool
                ieng = create_engine(integrity_url, poolclass=NullPool)
            else:
                ieng = engine
            try:
                with ieng.connect() as iconn:
                    if iconn.dialect.name == "postgresql":
                        iconn.exec_driver_sql("SET TRANSACTION READ ONLY")
                    out["integrity"] = checks(iconn)
                    out["examined"] = EXAMINED[service]
                    iconn.rollback()
            finally:
                if ieng is not engine:
                    ieng.dispose()
            with engine.connect() as conn:
                if a.media_root:
                    inv = None
                    if a.media_inventory:
                        with open(a.media_inventory) as f:
                            inv = json.load(f)
                    schema = "public" if engine.dialect.name == "postgresql" else None
                    out["media"] = media_checks(m.app, conn, c, a.media_root, inv, schema=schema)
    except _Done:
        pass
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:1500]}"
    out["ok"] = (out.get("ready_status") == 200 and "error" not in out
                 and all(v == 0 for v in out.get("integrity", {"x": 1}).values())
                 and (not a.media_root or bool(out.get("media", {}).get("ok"))))
    print(json.dumps(out, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
