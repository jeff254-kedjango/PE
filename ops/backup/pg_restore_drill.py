"""Restore a backup into an ISOLATED PostgreSQL and prove the result can serve (ops/README.md).

    export RESTORE_ADMIN_URL=postgresql://postgres@restore-host:5432/postgres   # superuser, NOT prod
    export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase
    python -m PE.ops.backup.pg_restore_drill --manifest /backups/weespas-<ts>.manifest.json \\
        --service weespas --target-db weespas_drill_<date> [--report drill.json]

Refusals (nothing is touched): the target database name is not a plain identifier, the target
database already exists (a drill never overwrites), the target cluster IS the backup's source cluster
(same system_identifier) unless --allow-same-cluster (for single-host development only), or the
PostgreSQL versions are an unsupported combination — a target older than the source, a pg_restore
that cannot read the archive or is newer than the target server (pg_backup.check_restore_tools).
Then, timed phase by phase:

  artifacts   pg_backup.verify_set, complete: manifest structure, safe artifact paths (no traversal,
              no symlinks), sizes, encrypted + decrypted SHA-256, media archive structure, and
              `pg_restore --list` with the drill's own target-checked pg_restore. Anything short of
              "verified" stops the drill BEFORE the target database is created.
  provision   CREATE DATABASE, then the service's privilege model (ops/db/privileges.py provision):
              the dump's owners and grants name these roles
  restore     pg_restore --single-transaction --exit-on-error (all or nothing)
  model       provision again (database-level ACLs are not in a dump) and audit(): must be clean
  data        every table's row count equals the count taken IN the backup's snapshot; the Alembic
              revision equals the manifest's; every large object has its recorded length and SHA-256
              (and there are no others); no sequence is behind its recorded state
  app         the service started as in production against the restored database, as its RUNTIME
              role, with /health/ready 200 and the service's integrity checks clean (app_check.py)

--status-file PATH writes {ok, finished_at, rto_seconds, recovery_point, backup, failed} for the
deployment preflight (ops/preflight.py --restore-drill-status), which requires a recent passing drill.

RTO of the drill = artifacts start → app check passed. RPO of the backup = the manifest's recovery
point (the snapshot's own timestamp — not the time the job started). Exit 0 only if every phase passed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404: runs pg_restore / gpg / the app check with fixed argument vectors
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from PE.ops.backup.pg_backup import (IncompatibleTools, check_restore_tools, libpq_env, manifest_errors, pg_tool,
                                    run, tool_major, verify_set)
from PE.ops.db import privileges as P


class DrillFailed(RuntimeError):
    pass


_DB_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _url_for(admin_url: str, db: str, user: str | None = None, password: str | None = None) -> str:
    u = urllib.parse.urlparse(admin_url.replace("postgresql+psycopg2://", "postgresql://", 1))
    user = user if user is not None else urllib.parse.unquote(u.username or "")
    cred = urllib.parse.quote(user) + (":" + urllib.parse.quote(password) if password else
                                       (":" + u.password if (u.password and user == u.username) else ""))
    return f"postgresql+psycopg2://{cred}@{u.hostname}:{u.port or 5432}/{db}"


def _verify_large_objects(url: str, expected: dict) -> int:
    """Every large object of the backup restored with exactly its bytes (SHA-256), and none extra."""
    import hashlib

    import psycopg2
    env = libpq_env(url)
    conn = psycopg2.connect(host=env["PGHOST"], port=env["PGPORT"], dbname=env["PGDATABASE"],
                            user=env["PGUSER"], password=env.get("PGPASSWORD"))
    try:
        cur = conn.cursor()
        cur.execute("SELECT oid::text FROM pg_largeobject_metadata ORDER BY 1")
        have = [r[0] for r in cur.fetchall()]
        if sorted(have) != sorted(expected):
            raise DrillFailed(f"large objects differ: restored {len(have)}, backup {len(expected)}")
        for oid, want in expected.items():
            h, n = hashlib.sha256(), 0
            lo = conn.lobject(int(oid), "rb")
            while chunk := lo.read(1 << 20):
                h.update(chunk)
                n += len(chunk)
            lo.close()
            if n != want["bytes"] or h.hexdigest() != want["sha256"]:
                raise DrillFailed(f"large object {oid} differs: {n} bytes vs {want['bytes']}")
    finally:
        conn.rollback()
        conn.close()
    return len(expected)


def _verify_sequences(url: str, expected: dict) -> int:
    """Every sequence of the backup exists and is not BEHIND the state recorded in the snapshot (the
    dump reads sequences after the manifest does, so equal or ahead; behind = rows could collide)."""
    eng = create_engine(url, poolclass=NullPool)
    try:
        with eng.connect() as c:
            q = c.dialect.identifier_preparer.quote
            for name, want in expected.items():
                if not c.execute(text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}).scalar():
                    raise DrillFailed(f"sequence {name} missing after restore")
                last, called = c.execute(text("SELECT last_value, is_called FROM public." + q(name))).one()  # nosec B608
                if (int(last), bool(called)) < (want["last_value"], want["is_called"]):
                    raise DrillFailed(f"sequence {name} restored behind the backup: {last}/{called} < "
                                      f"{want['last_value']}/{want['is_called']}")
    finally:
        eng.dispose()
    return len(expected)


def drill(manifest_path: Path, service: str, target_db: str, admin_url: str, passphrase_file: str, *,
          prefix: str = "", allow_same_cluster: bool = False, runtime_password: str | None = None,
          app_env: dict | None = None, keep: bool = True) -> dict:
    model = P.MODELS[service].with_prefix(prefix) if prefix else P.MODELS[service]
    if not _DB_NAME.match(target_db or ""):
        return {"service": service, "target_db": target_db, "ok": False, "phases": {},
                "failed": "the target database name must be a plain lower-case identifier"}
    # The manifest is validated BEFORE any of its values is used (as a path, a checksum or a version).
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        return {"service": service, "target_db": target_db, "ok": False, "phases": {},
                "failed": f"manifest unreadable ({type(exc).__name__})"}
    bad = manifest_errors(manifest)
    if bad:
        return {"service": service, "target_db": target_db, "ok": False, "phases": {},
                "failed": "malformed manifest: " + "; ".join(bad)}
    report: dict = {"service": service, "target_db": target_db, "backup": manifest["file"],
                    "recovery_point": manifest.get("recovery_point"), "phases": {}}
    t_start = time.monotonic()

    def phase(name, fn):
        t = time.monotonic()
        try:
            out = fn()
        except Exception as exc:
            report["phases"][name] = {"ok": False, "seconds": round(time.monotonic() - t, 3),
                                      "error": f"{type(exc).__name__}: {str(exc)[:800]}"}
            raise DrillFailed(name) from exc
        report["phases"][name] = {"ok": True, "seconds": round(time.monotonic() - t, 3), **(out or {})}

    admin = create_engine(_url_for(admin_url, "postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    work = Path(tempfile.mkdtemp(prefix="pe-drill-"))
    os.chmod(work, 0o700)
    clear = work / "restore.dump"
    created = False
    try:
        with admin.connect() as c:
            if c.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": target_db}).scalar():
                raise DrillFailed(f"target database {target_db} already exists: a drill never overwrites")
            sysid = c.execute(text("SELECT system_identifier::text FROM pg_control_system()")).scalar()
            target_major = int(c.execute(text("SELECT current_setting('server_version_num')::int")).scalar()) // 10000
        if sysid == manifest.get("source_system_identifier") and not allow_same_cluster:
            raise DrillFailed("the target cluster is the backup's SOURCE cluster; restore drills run on an "
                              "isolated cluster (--allow-same-cluster for single-host development only)")
        restore_tool = pg_tool("pg_restore", target_major)
        try:
            restore_major = tool_major(restore_tool)
            check_restore_tools(restore_major, target_major, dump_major=manifest.get("pg_dump_major"),
                                source_major=manifest.get("server_major"))
        except IncompatibleTools as exc:
            raise DrillFailed(str(exc)) from exc
        report["versions"] = {"target_server_major": target_major, "pg_restore_major": restore_major,
                              "source_server_major": manifest.get("server_major"),
                              "pg_dump_major": manifest.get("pg_dump_major")}

        def artifacts():
            # The SAME complete verification as `pg_backup --verify-manifest` (one implementation):
            # safe artifact paths, sizes, both checksums, decryption, the media archive's structure,
            # and `pg_restore --list` — with THIS drill's pg_restore, already checked against the target
            # server above. Only a "verified" set proceeds; the verified clear-text dump is kept (in the
            # drill's private work directory) so exactly those bytes are restored. Runs before the
            # target database is created: an invalid archive never gets that far.
            v = verify_set(manifest_path, passphrase_file, pg_restore=restore_tool, work_root=work,
                           keep_dump_as=clear)
            if not v["complete"]:
                raise DrillFailed(f"backup set {v['state']}: " + "; ".join(v["errors"] + v["not_verified"]))
            return {"toc_entries": v["toc_entries"], "checks": len(v["checks"])}

        def provision():
            nonlocal created
            with admin.connect() as c:
                c.execute(text(f'CREATE DATABASE "{target_db}"'))
            created = True
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            with eng.begin() as c:
                P.provision(c, model, log=lambda *_: None)
            eng.dispose()

        def restore():
            env = libpq_env(_url_for(admin_url, target_db))
            run([restore_tool, "--single-transaction", "--exit-on-error", "--no-password",
                 "--dbname", env["PGDATABASE"], str(clear)], env=env)

        def model_check():
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            with eng.begin() as c:
                P.provision(c, model, log=lambda *_: None)
                found = P.audit(c, model)
            eng.dispose()
            if found:
                raise DrillFailed("privilege audit: " + "; ".join(found))
            return {"audit_findings": 0}

        def data():
            eng = create_engine(_url_for(admin_url, target_db), poolclass=NullPool)
            diffs = {}
            with eng.connect() as c:
                q = c.dialect.identifier_preparer.quote
                for t, n in manifest["row_counts"].items():
                    # names come from the manifest FILE: quoted as identifiers, never trusted as SQL
                    got = c.execute(text("SELECT count(*) FROM public." + q(t))).scalar()  # nosec B608
                    if got != n:
                        diffs[t] = {"backup": n, "restored": got}
                rev = (c.execute(text("SELECT version_num FROM alembic_version")).scalar()
                       if c.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() else None)
            eng.dispose()
            if diffs or rev != manifest.get("alembic_revision"):
                raise DrillFailed(f"row counts differ: {diffs}; revision {rev} vs {manifest.get('alembic_revision')}")
            los = _verify_large_objects(_url_for(admin_url, target_db), manifest.get("large_objects", {}))
            seqs = _verify_sequences(_url_for(admin_url, target_db), manifest.get("sequences", {}))
            return {"tables": len(manifest["row_counts"]), "rows": sum(manifest["row_counts"].values()),
                    "alembic_revision": rev, "large_objects": los, "sequences": seqs}

        def app():
            env = {**os.environ, **(app_env or {}),
                   "DATABASE_URL": _url_for(admin_url, target_db, model.readwrite[0], runtime_password),
                   "DATABASE_SCHEMA_STARTUP": "verify", "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("AUTHORITY_DATABASE_URL", None)
            r = subprocess.run([sys.executable, "-m", "PE.ops.backup.app_check", service], env=env,  # nosec B603
                               capture_output=True, text=True, timeout=600, cwd=str(work))
            lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
            out = json.loads(lines[-1]) if lines else {"error": r.stderr[-1500:]}
            if r.returncode != 0 or not out.get("ok"):
                raise DrillFailed(f"application check failed: {json.dumps(out)[:1500]}")
            return {"ready_status": out["ready_status"], "integrity": out["integrity"]}

        for name, fn in (("artifacts", artifacts), ("provision", provision), ("restore", restore),
                         ("model", model_check), ("data", data), ("app", app)):
            phase(name, fn)
        report["ok"] = True
    except DrillFailed as exc:
        report["ok"] = False
        report["failed"] = str(exc)
    finally:
        clear.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)          # nothing decrypted outlives the drill
        report["rto_seconds"] = round(time.monotonic() - t_start, 3)
        if created and not keep:
            with admin.connect() as c:
                c.execute(text(f'DROP DATABASE IF EXISTS "{target_db}" WITH (FORCE)'))
        admin.dispose()
    return report


def write_drill_status(path: Path, report: dict) -> None:
    import time as _time
    st = {"ok": bool(report.get("ok")), "finished_at": _time.time(), "service": report.get("service"),
          "backup": report.get("backup"), "recovery_point": report.get("recovery_point"),
          "rto_seconds": report.get("rto_seconds"), "failed": report.get("failed"),
          "phases": {k: {"ok": v.get("ok"), "seconds": v.get("seconds")} for k, v in report.get("phases", {}).items()}}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(st, indent=2, default=str))
    tmp.replace(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--service", required=True, choices=sorted(P.MODELS))
    ap.add_argument("--target-db", required=True)
    ap.add_argument("--admin-url-env", default="RESTORE_ADMIN_URL")
    ap.add_argument("--passphrase-file-env", default="BACKUP_PASSPHRASE_FILE")
    ap.add_argument("--runtime-password-env", default="RESTORE_RUNTIME_PASSWORD")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--allow-same-cluster", action="store_true")
    ap.add_argument("--drop-after", action="store_true")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--status-file", type=Path, help="write the drill outcome for ops/preflight.py")
    a = ap.parse_args(argv)
    admin_url = os.environ.get(a.admin_url_env, "")
    pf = os.environ.get(a.passphrase_file_env, "")
    if not admin_url or not pf:
        print(f"error: {a.admin_url_env} and {a.passphrase_file_env} must be set", file=sys.stderr)
        return 2
    report = drill(a.manifest, a.service, a.target_db, admin_url, pf, prefix=a.prefix,
                   allow_same_cluster=a.allow_same_cluster,
                   runtime_password=os.environ.get(a.runtime_password_env) or None, keep=not a.drop_after)
    text_out = json.dumps(report, indent=2, default=str)
    if a.report:
        a.report.write_text(text_out)
    if a.status_file:
        write_drill_status(a.status_file, report)
    print(text_out)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
