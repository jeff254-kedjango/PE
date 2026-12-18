"""Versioned schema migrations of the digital-twin spatial core — the ONLY supported way to install or
upgrade the `twin` database schema (docs/insar-city-digital-twin/08-m2-spatial-foundation.md §5).

    export TWIN_MIGRATION_DATABASE_URL=postgresql+psycopg2://twin_migrator@db:5432/twin   # password: PGPASSFILE
    python -m PE.twin.migrate apply  --database twin            # fresh install AND every upgrade
    python -m PE.twin.migrate apply  --database twin --target 1 # stop at a version (upgrade tests)
    python -m PE.twin.migrate status --database twin            # versions, checksums, privilege audit

Order of operations, every one of them BEFORE any change is made:

  1. the connection reached exactly the database the operator named (`--database`, optionally
     `--system-identifier`): ops/db/privileges.confirm_target — a mis-set URL is refused;
  2. the session is the migrator acting as the owner role (SET ROLE twin_owner): every object is
     owned by the owner and picks up the model's default privileges; a runtime credential is refused;
  3. the database IS a twin database: it carries the twin identity marker, or it is EMPTY (no table
     of its own) with PostGIS installed — a Weespas, commerce or any other populated database is
     refused, whatever its name; `--expect-instance UUID` additionally pins the marker;
  4. every migration already applied still matches its file byte for byte (SHA-256): an edited or
     missing migration file stops the run.

Each pending migration then runs in its own transaction under a transaction-scoped advisory lock
(concurrent runners serialize), with lock_timeout so a busy database fails fast instead of hanging.
Afterwards the runtime and backup grants are re-applied and the privilege model is audited.

Exit status: 0 done and compliant, 1 done with audit / readiness findings (listed), 2 refused / failed.
The connection URL is read from the environment, never from the command line, and never printed.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.ops.db import migration_preflight as MP
from PE.ops.db import privileges as P

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
PURPOSE = "weespas-twin-spatial-core"
_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
_LOCK_KEY = 0x7477696E  # "twin": one advisory lock for every migration runner of a cluster

# Version 0: the runner's own bookkeeping, created on an EMPTY database before migration 0001.
BOOTSTRAP_SQL = """
CREATE TABLE twin_database_identity (
    singleton    boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    instance_uid uuid NOT NULL DEFAULT gen_random_uuid(),
    purpose      text NOT NULL CHECK (purpose = 'weespas-twin-spatial-core'),
    created_at   timestamptz NOT NULL DEFAULT now(),
    created_by   text NOT NULL DEFAULT session_user
);
CREATE TABLE twin_schema_migrations (
    version     integer PRIMARY KEY CHECK (version >= 0),
    name        text NOT NULL,
    sha256      text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    applied_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    applied_by  text NOT NULL DEFAULT session_user,
    duration_ms integer NOT NULL CHECK (duration_ms >= 0)
);
CREATE FUNCTION twin_meta_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'twin: % is append-only (% refused)', TG_TABLE_NAME, TG_OP USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER trg_twin_schema_migrations_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON twin_schema_migrations
    FOR EACH STATEMENT EXECUTE FUNCTION twin_meta_append_only();
CREATE TRIGGER trg_twin_database_identity_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON twin_database_identity
    FOR EACH STATEMENT EXECUTE FUNCTION twin_meta_append_only();
INSERT INTO twin_database_identity (purpose) VALUES ('weespas-twin-spatial-core');
"""


class Refused(RuntimeError):
    """A safety gate failed: nothing was changed."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Optional[Path]
    sql: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def migrations(directory: Optional[Path] = None) -> list[Migration]:
    """Version 0 (bootstrap) plus every NNNN_name.sql, contiguous from 1."""
    directory = MIGRATIONS_DIR if directory is None else directory
    out = [Migration(0, "bootstrap", None, BOOTSTRAP_SQL)]
    files = sorted(p for p in directory.glob("*.sql"))
    for i, p in enumerate(files, start=1):
        m = _FILE.match(p.name)
        if not m or int(m.group(1)) != i:
            raise Refused(f"migration files must be named 0001_x.sql, 0002_y.sql, … without gaps; found {p.name}")
        out.append(Migration(i, m.group(2), p, p.read_text(encoding="utf-8")))
    return out


def latest_version(directory: Optional[Path] = None) -> int:
    return migrations(directory)[-1].version


def _scalar(conn: Connection, sql: str, **kw):
    return conn.execute(text(sql), kw).scalar()


def own_tables(conn: Connection, schema: str = "public") -> list[str]:
    """Tables / views of `schema` that are not extension members (PostGIS' spatial_ref_sys is one)."""
    return [r[0] for r in conn.execute(text("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','f')
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                           AND d.classid = 'pg_class'::regclass)
         ORDER BY 1"""), {"s": schema})]


def database_identity(conn: Connection) -> Optional[dict]:
    if not _scalar(conn, "SELECT to_regclass('public.twin_database_identity')"):
        return None
    row = conn.execute(text("SELECT instance_uid::text, purpose, created_at FROM twin_database_identity")).first()
    return None if row is None else {"instance_uid": row[0], "purpose": row[1], "created_at": row[2]}


def applied(conn: Connection) -> dict[int, tuple[str, str]]:
    if not _scalar(conn, "SELECT to_regclass('public.twin_schema_migrations')"):
        return {}
    return {int(v): (n, h) for v, n, h in conn.execute(text(
        "SELECT version, name, sha256 FROM twin_schema_migrations ORDER BY version"))}


def drift(conn: Connection, known: list[Migration]) -> list[str]:
    """Applied migrations that no longer match their files (edited, renamed, missing)."""
    files = {m.version: m for m in known}
    out = []
    for v, (name, sha) in sorted(applied(conn).items()):
        m = files.get(v)
        if m is None:
            out.append(f"applied migration {v:04d}_{name} has no file in this release (database is newer?)")
        elif m.name != name or m.sha256 != sha:
            out.append(f"applied migration {v:04d}_{name} differs from {m.path.name if m.path else 'bootstrap'} "
                       f"(recorded sha256 {sha[:12]}…, file {m.sha256[:12]}…): migrations are never edited")
    return out


def check_target(conn: Connection, model: P.RoleModel, *, database: Optional[str],
                 system_identifier: Optional[str] = None, expect_instance: Optional[str] = None) -> dict:
    """Every gate of the module docstring, steps 1–3. Raises Refused / TargetMismatch; changes nothing."""
    ident = P.confirm_target(conn, database, expected_system_identifier=system_identifier)
    who = conn.execute(text("SELECT current_user, session_user")).one()
    if who[0] != model.owner:
        raise Refused(f"migrations run as the owner role {model.owner} (SET ROLE from {model.migrator}); "
                      f"this session acts as {who[0]}")
    if who[1] in model.runtime or who[1] == model.backup:
        raise Refused(f"{who[1]} is a runtime / backup credential; migrations use {model.migrator}")
    marker = database_identity(conn)
    tables = own_tables(conn, model.schema)
    if marker is None:
        if tables:
            raise Refused(f"database {ident['database']!r} is not a twin database: it has no twin identity "
                          f"marker but already holds {len(tables)} table(s) (e.g. {', '.join(tables[:5])}). "
                          "The twin schema is only ever installed into an EMPTY, dedicated database.")
        if not _scalar(conn, "SELECT 1 FROM pg_extension WHERE extname = 'postgis'"):
            raise Refused("PostGIS is not installed in this database: provision it first "
                          "(python -m PE.ops.db provision --service twin --database NAME)")
    else:
        if marker["purpose"] != PURPOSE:
            raise Refused(f"identity marker names purpose {marker['purpose']!r}")
        if expect_instance and marker["instance_uid"] != expect_instance:
            raise Refused(f"database instance is {marker['instance_uid']}, expected {expect_instance}")
    if expect_instance and marker is None:
        raise Refused("--expect-instance given, but the database has no twin identity marker yet")
    return {**ident, "instance_uid": (marker or {}).get("instance_uid")}


def apply(conn_factory, model: P.RoleModel, *, database: Optional[str], target: Optional[int] = None,
          system_identifier: Optional[str] = None, expect_instance: Optional[str] = None,
          lock_timeout_ms: int = 10_000, log=print) -> list[int]:
    """Apply pending migrations up to `target` (default: latest). `conn_factory()` yields a
    transaction-scoped connection already acting as the owner role. Returns the versions applied."""
    known = migrations()
    target = known[-1].version if target is None else target
    if not 0 <= target <= known[-1].version:
        raise Refused(f"--target {target} is outside 0..{known[-1].version}")
    done: list[int] = []
    for m in known:
        if m.version > target:
            break
        with conn_factory() as conn:
            conn.execute(text("SELECT set_config('lock_timeout', :v, true)"), {"v": f"{int(lock_timeout_ms)}ms"})
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
            check_target(conn, model, database=database, system_identifier=system_identifier,
                         expect_instance=expect_instance)
            problems = drift(conn, known)
            if problems:
                raise Refused("; ".join(problems))
            have = applied(conn)
            if m.version in have:
                continue
            if m.version and (m.version - 1) not in have:
                raise Refused(f"migration {m.version} cannot run before {m.version - 1}")
            t0 = time.monotonic()
            # A raw DBAPI cursor with NO parameters: psycopg2 then never interprets the `%` of the
            # PL/pgSQL RAISE formats; it runs in this connection's transaction.
            cur = conn.connection.cursor()
            try:
                cur.execute(m.sql)
            finally:
                cur.close()
            ms = int((time.monotonic() - t0) * 1000)
            conn.execute(text("INSERT INTO twin_schema_migrations (version, name, sha256, duration_ms) "
                              "VALUES (:v, :n, :h, :d)"), {"v": m.version, "n": m.name, "h": m.sha256, "d": ms})
            log(f"applied {m.version:04d}_{m.name} ({ms} ms, sha256 {m.sha256[:12]}…)")
            done.append(m.version)
    return done


def _engine(url: str, role: str):
    eng = create_engine(url, poolclass=NullPool)
    quoted = eng.dialect.identifier_preparer.quote(role)
    from sqlalchemy import event

    @event.listens_for(eng, "connect")
    def _as_owner(dbapi_conn, _rec):                 # every connection: the owner role, or nothing
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {quoted}")
        cur.close()
        dbapi_conn.commit()
    return eng


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.migrate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("apply", "status"))
    ap.add_argument("--database", required=True, help="the database this run is meant for (checked first)")
    ap.add_argument("--system-identifier", default=None, help="optionally pin the cluster")
    ap.add_argument("--expect-instance", default=None, help="optionally pin the twin identity marker (uuid)")
    ap.add_argument("--target", type=int, default=None, help="apply up to this version (default: latest)")
    ap.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    ap.add_argument("--url-env", default="TWIN_MIGRATION_DATABASE_URL")
    a = ap.parse_args(argv)
    model = P.TWIN.with_prefix(a.prefix) if a.prefix else P.TWIN
    url = os.environ.get(a.url_env, "").strip()
    if not url.startswith("postgresql"):
        print(f"error: {a.url_env} must hold the twin MIGRATION credential's PostgreSQL URL "
              "(never the runtime credential), e.g.\n"
              f"       {a.url_env}=postgresql+psycopg2://{model.migrator}@HOST:PORT/{a.database}   (password: ~/.pgpass)\n"
              "  the whole local development environment in one command:  PE/dev/env/upgrade.sh", file=sys.stderr)
        return 2
    # Before any change: the credential can act as the owner role, and this release's roles exist — else the run is
    # refused with the exact command that fixes it (ops/db/migration_preflight.py). Catalog reads only.
    probe = create_engine(url, poolclass=NullPool)
    try:
        with probe.connect() as conn:
            MP.precheck(conn, model, url_env=a.url_env, set_role_env=None, set_role=model.owner, local=False,
                        url=url, needs_schema_change=(a.command == "apply"))
            conn.rollback()
    except MP.PreflightRefused as exc:
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(MP.format_refusal(a.command, exc, MP.explain(exc, model, url_env=a.url_env, url=url)), file=sys.stderr)
        return 2
    finally:
        probe.dispose()
    eng = _engine(url, model.owner)
    from PE.twin import schema_check
    try:
        if a.command == "apply":
            apply(eng.begin, model, database=a.database, target=a.target,
                  system_identifier=a.system_identifier, expect_instance=a.expect_instance)
        with eng.begin() as conn:
            ident = check_target(conn, model, database=a.database, system_identifier=a.system_identifier,
                                 expect_instance=a.expect_instance)
            if a.command == "apply":
                P.apply_grants(conn, model)
            known = migrations()
            findings = drift(conn, known)
            want = a.target if (a.command == "apply" and a.target is not None) else known[-1].version
            findings += schema_check.findings(conn, model, expected_version=want)
            findings += P.audit(conn, model)
            have = applied(conn)
    except (Refused, P.TargetMismatch) as exc:
        print(f"error: {a.command} refused, nothing was changed by the refused step: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(MP.format_refusal(a.command, exc, MP.explain(exc, model, url_env=a.url_env, url=url)), file=sys.stderr)
        return 2
    finally:
        eng.dispose()
    print(f"target: database={ident['database']} server={ident['server_addr']}:{ident['server_port']} "
          f"version={ident['server_version']} cluster={ident['system_identifier']} "
          f"instance={ident['instance_uid']}")
    print("applied versions: " + ", ".join(f"{v:04d}_{n}" for v, (n, _h) in sorted(have.items())))
    for f in findings:
        print(f"FINDING {f}")
    print(f"{a.command} twin: " + (f"{len(findings)} finding(s)" if findings else "OK"))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
