"""The ONLY supported way to install or change the Weespas schema in production (ops/README.md).

    # the app's environment loaded, plus the MIGRATION credential:
    export ALEMBIC_DATABASE_URL=postgresql+psycopg2://weespas_migrator:…@db/weespas
    python -m PE.weespas.scripts.db_migrate install    # empty, provisioned database
    python -m PE.weespas.scripts.db_migrate upgrade    # every deployment onto an existing one
    python -m PE.weespas.scripts.db_migrate status     # revision vs. this release; privilege audit
    python -m PE.weespas.scripts.db_migrate adopt-legacy --database NAME [--dry-run]
                                                       # a PRE-ALEMBIC legacy database (once)

Every command connects with ALEMBIC_DATABASE_URL (outside development / test there is NO fallback
to DATABASE_URL, the runtime credential: missing → refusal, exit 2), switches to the owner role
(ALEMBIC_SET_ROLE, default weespas_owner) so every object it creates is owned by that role, then
re-applies the runtime grants and audits the result (ops/db/privileges.py). Exit status: 0 done
and compliant, 1 done but the audit found deviations (listed), 2 refused / failed.

`install` = what the fresh-install procedure always was (create_all, then `alembic stamp head`:
tests/postgres/test_fresh_install.py), now as the owner role instead of the application. It is for an
EMPTY database only.

`upgrade` = an existing database ALREADY under Alembic. It first checks the baseline contract every
revision relies on (scripts/legacy_adoption.py baseline_contract_findings) and refuses up front when it
is not met, then runs the whole chain in ONE transaction on one connection (lock waits bounded by
MIGRATION_LOCK_TIMEOUT, default 30s).

`adopt-legacy` = a legacy database that predates Alembic (no alembic_version; e.g. the 9-table
`commercial` shape). One transaction: plan (refuses unknown shapes), bring it to the baseline contract
(additive only), stamp 25fdd2cab350, upgrade to head, then VERIFY — every pre-existing row and non-
secret value unchanged (fingerprints), the legacy OTP secrets scrubbed exactly as counted, the schema
complete against the models — and only then COMMIT; on any failure everything rolls back. Requires
--database NAME (the database the operator means; checked before anything). --dry-run prints the plan.

Before anything is changed the run is checked (ops/db/migration_preflight.py): a runtime credential, a missing role
of this release's model or a missing assertion verifier are REFUSED with the exact command that fixes them (exit 2,
nothing changed); `install` refuses a database that already holds tables (it would stamp a schema it never
migrated). In development / test, on a database that IS provisioned with the role model, the migrator (or the
provisioning superuser) acts as weespas_owner even when ALEMBIC_SET_ROLE was left out. Do not run `alembic upgrade`
by hand: it cannot install an empty database. The whole local environment in one command: PE/dev/env/upgrade.sh.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.ops.db import migration_preflight as MP
from PE.ops.db import privileges as P
from PE.weespas.core.config import settings

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _refuse(msg: str):
    print(f"error: {msg}", file=sys.stderr)
    raise SystemExit(2)


def _local_stack() -> bool:
    return (settings.app_env or "").strip().lower() in {"development", "test"}


def _migration_url() -> str:
    url = os.environ.get("ALEMBIC_DATABASE_URL", "").strip()
    if url:
        return url
    if _local_stack():
        return settings.database_url
    _refuse("ALEMBIC_DATABASE_URL is not set. Schema changes use the migration credential, never "
            "DATABASE_URL (the runtime credential). Refusing.")


def _alembic_cfg():
    from alembic.config import Config
    return Config(str(_ALEMBIC_INI))


def _set_role(conn, role: str) -> None:
    if role:
        conn.exec_driver_sql(f"SET ROLE {conn.dialect.identifier_preparer.quote(role)}")


def _install(conn) -> None:
    from PE.weespas.core.database import Base, _SCHEMA_LOCK_KEY
    from PE.weespas.core.schema_check import _metadata
    if conn.execute(text("SELECT to_regclass('alembic_version')")).scalar():
        _refuse("the schema is already installed (alembic_version exists); use `upgrade`")
    # `install` = create_all + stamp head. On a database that already holds tables (a pre-Alembic legacy database, a
    # half-built one) create_all would add only the MISSING tables and the stamp would then claim every migration
    # ran — the columns, guards and row security those migrations add to the existing tables would never exist.
    existing = [r[0] for r in conn.execute(text("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                           AND d.classid = 'pg_class'::regclass)
         ORDER BY 1"""))]
    if existing:
        shown = ", ".join(existing[:6]) + (", …" if len(existing) > 6 else "")
        _refuse(f"`install` is for an EMPTY database, but this one already holds {len(existing)} table(s) ({shown}) "
                "and is not under Alembic. A pre-Alembic legacy Weespas database: `adopt-legacy --database NAME "
                "--dry-run`, then `adopt-legacy --database NAME`. Nothing was changed.")
    _metadata()
    conn.exec_driver_sql("SET lock_timeout = '120s'")
    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
    Base.metadata.create_all(bind=conn)


def _lock_timeout() -> str:
    """MIGRATION_LOCK_TIMEOUT (default 30s; the same rule as migrations/env.py): a schema change that
    cannot get its lock fails and rolls back instead of queueing the application behind it."""
    import re
    value = os.environ.get("MIGRATION_LOCK_TIMEOUT", "").strip() or "30s"
    if not re.fullmatch(r"[1-9][0-9]{0,6}(ms|s|min)", value):
        _refuse(f"MIGRATION_LOCK_TIMEOUT must look like 500ms / 30s / 2min, got {value!r}")
    return value


def _require_owner(conn) -> None:
    """Outside development / test, schema changes run as the role that owns the schema (the same rule
    migrations/env.py applies to its own connection): objects created by anyone else escape the model."""
    if _local_stack():
        return
    me, owner = conn.execute(text("SELECT current_user, pg_get_userbyid(nspowner) FROM pg_namespace "
                                  "WHERE nspname = 'public'")).one()
    if me != owner:
        _refuse(f"running as {me}, but schema public is owned by {owner}: provision the database first "
                "(python -m PE.ops.db provision --database NAME), then migrate as the migrator "
                "(ALEMBIC_SET_ROLE = the owner role). Refusing.")


def _alembic_on(conn, *cmd_args) -> None:
    """Run an Alembic command on OUR connection and transaction (migrations/env.py joins it)."""
    from alembic import command
    cfg = _alembic_cfg()
    cfg.attributes["connection"] = conn
    getattr(command, cmd_args[0])(cfg, *cmd_args[1:])


def _upgrade(conn) -> None:
    from PE.weespas.scripts import legacy_adoption as LA
    if not conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar():
        _refuse("the database is not under Alembic (no alembic_version). An EMPTY database: `install`. "
                "A pre-Alembic legacy database: `adopt-legacy --database NAME`.")
    gaps = LA.baseline_contract_findings(conn)
    if gaps:
        _refuse("the database does not satisfy the baseline schema the migration history assumes; nothing "
                "was changed: " + "; ".join(gaps))
    _alembic_on(conn, "upgrade", "head")


def _adopt_legacy(conn, *, dry_run: bool) -> dict:
    """Plan → adopt → stamp baseline → upgrade head → verify, all inside the caller's transaction."""
    import time as _time

    from PE.weespas.core.schema_check import expected_head, schema_findings
    from PE.weespas.scripts import legacy_adoption as LA
    report: dict = {}
    t0 = _time.monotonic()
    p = LA.plan(conn)
    report["plan"] = p.summary()
    if p.blockers:
        raise LA.AdoptionRefused(p.blockers)
    if dry_run:
        return report
    from PE.weespas.core.database import _SCHEMA_LOCK_KEY
    conn.exec_driver_sql(f"SET LOCAL lock_timeout = '{_lock_timeout()}'")
    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
    before = LA.fingerprint(conn)
    scrub_before = LA.otp_scrub_counts(conn)
    report["applied"] = LA.apply(conn, p, log=lambda m: print(f"  {m}"))
    _alembic_on(conn, "stamp", LA.BASELINE_REVISION)
    _alembic_on(conn, "upgrade", "head")
    after = LA.refingerprint(conn, before)
    diffs = LA.fingerprint_differences(before, after)
    scrub_after = LA.otp_scrub_counts(conn)
    rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    stats: dict = {}
    remaining = [f for f in schema_findings(conn, stats=stats)]
    report.update({
        "rows_preserved": {t: v["rows"] for t, v in after.items()},
        "rows_total": sum(v["rows"] for v in after.values()),
        "otp_scrub": {"before": scrub_before, "after": scrub_after},
        "revision": rev, "schema_checked": stats, "seconds": round(_time.monotonic() - t0, 3)})
    problems = list(diffs)
    if any(scrub_after.values()):
        problems.append(f"legacy OTP values remain after the scrub: {scrub_after}")
    if rev != expected_head():
        problems.append(f"reached {rev}, expected {expected_head()}")
    problems += remaining
    if problems:
        raise RuntimeError("legacy adoption verification failed; rolled back: " + "; ".join(problems))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.weespas.scripts.db_migrate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("install", "upgrade", "status", "adopt-legacy"))
    ap.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    ap.add_argument("--legacy-role", action="append", default=[],
                    help="previous application role kept on READWRITE grants during the cut-over")
    ap.add_argument("--database", default=None,
                    help="the database this run is meant for (required by adopt-legacy; checked against "
                         "current_database() before anything else)")
    ap.add_argument("--dry-run", action="store_true", help="adopt-legacy: print the plan, change nothing")
    a = ap.parse_args(argv)
    if a.command == "adopt-legacy" and not a.database:
        _refuse("adopt-legacy changes a legacy database's schema: confirm the target with --database NAME")

    model = P.WEESPAS.with_prefix(a.prefix) if a.prefix else P.WEESPAS
    url = _migration_url()
    role = os.environ.get("ALEMBIC_SET_ROLE", "").strip() or ("" if _local_stack() else model.owner)
    if not url.startswith("postgresql"):
        print("error: the migration process needs PostgreSQL", file=sys.stderr)
        return 2
    # Before any change: which role this run acts as, and what cannot work (refused with the fix; nothing changed).
    probe = create_engine(url, poolclass=NullPool)
    try:
        with probe.connect() as conn:
            plan = MP.precheck(conn, model, url_env="ALEMBIC_DATABASE_URL", set_role_env="ALEMBIC_SET_ROLE",
                               set_role=role, local=_local_stack(), url=url,
                               needs_schema_change=(a.command != "status"))
            conn.rollback()
    except MP.PreflightRefused as exc:
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(MP.format_refusal(a.command, exc, MP.explain(exc, model, url_env="ALEMBIC_DATABASE_URL", url=url,
                                                           set_role_env="ALEMBIC_SET_ROLE")), file=sys.stderr)
        return 2
    finally:
        probe.dispose()
    for note in plan.notes:
        print(f"note: {note}")
    role = plan.set_role
    os.environ["ALEMBIC_DATABASE_URL"] = url          # env.py: the same credential, the same role
    if role:
        os.environ["ALEMBIC_SET_ROLE"] = role
    from PE.weespas.core.schema_check import expected_head

    engine = create_engine(url, poolclass=NullPool)
    try:
        if a.database:
            with engine.connect() as conn:
                ident = P.confirm_target(conn, a.database)
                print("target: database={database} server={server_addr}:{server_port} "
                      "version={server_version} cluster={system_identifier} as={user}".format(**ident))
        if a.command == "install":
            with engine.begin() as conn:
                _set_role(conn, role)
                _install(conn)
                # The stamp joins THIS transaction (as adopt-legacy's does): a failure between create_all and the
                # stamp used to leave every table in place without an alembic_version — neither installed nor empty.
                _alembic_on(conn, "stamp", "head")
            print(f"installed the schema and stamped {expected_head()}")
        elif a.command == "upgrade":
            with engine.begin() as conn:
                _set_role(conn, role)
                _require_owner(conn)
                _upgrade(conn)
            print(f"upgraded to {expected_head()}")
        elif a.command == "adopt-legacy":
            import json as _json
            with engine.begin() as conn:
                _set_role(conn, role)
                _require_owner(conn)
                report = _adopt_legacy(conn, dry_run=a.dry_run)
                if a.dry_run:
                    conn.rollback()
            print(_json.dumps(report, indent=2, default=str))
            if a.dry_run:
                print("dry run: nothing was changed")
                return 0
            print(f"adopted the legacy database and upgraded it to {expected_head()}")
        with engine.begin() as conn:
            _set_role(conn, role)
            if a.command != "status" and role:
                P.apply_grants(conn, model, legacy_roles=a.legacy_role)
            rev = (conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                   if conn.execute(text("SELECT to_regclass('alembic_version')")).scalar() else None)
            findings = P.audit(conn, model) if role else []
            if role and rev is not None:            # the document row security (c1d2e3f4a5b6)
                findings += P.row_security_findings(conn, P.WEESPAS_ROW_SECURITY, schema=model.schema,
                                                    owner=model.owner)
    except P.TargetMismatch as exc:
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    except (SQLAlchemyError, RuntimeError) as exc:
        # RuntimeError: a refused adoption / failed verification, or a migration precondition
        # (c9d0e1f2a3b4). Everything ran in one transaction: it has been rolled back.
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {a.command} failed (rolled back, nothing changed): {type(detail).__name__}: "
              f"{str(detail).strip()}", file=sys.stderr)
        for line in MP.explain(exc, model, url_env="ALEMBIC_DATABASE_URL", url=url, set_role_env="ALEMBIC_SET_ROLE"):
            print(line, file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    print(f"database revision {rev}; this release {expected_head()}")
    if not role:
        print("privilege audit skipped: no owner role (development / test single-role stack)")
    for f in findings:
        print(f"FINDING {f}")
    print(f"{a.command}: {'OK' if not findings else f'{len(findings)} finding(s)'}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
