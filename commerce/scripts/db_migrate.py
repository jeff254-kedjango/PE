"""The ONLY supported way to install or upgrade the commerce schema in production (ops/README.md).

    # the service's environment loaded, plus the MIGRATION credential:
    export COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator:…@db/commerce
    python -m PE.commerce.scripts.db_migrate apply     # fresh install AND every upgrade
    python -m PE.commerce.scripts.db_migrate status    # schema completeness + privilege audit

Commerce has no Alembic: `create_tables()` (PostGIS check, create_all, the idempotent additive DDL,
the search indexes, the neighbourhood seed) is its install-and-upgrade path. It used to run in every
worker at start-up as the application's role; it now runs here, connected as COMMERCE_MIGRATION_
DATABASE_URL with SET ROLE commerce_owner (COMMERCE_MIGRATION_SET_ROLE) on every connection, so every
object is owned by the owner role. Outside development there is NO fallback to DATABASE_URL (the
runtime credential): missing → refusal. Then the runtime grants are re-applied and audited.
Exit status: 0 done and compliant, 1 done with audit findings (listed), 2 refused / failed.

Before anything is changed the run is checked (ops/db/migration_preflight.py): a runtime credential, a missing
role of this release's model, a missing PostGIS / pg_trgm or assertion verifier are REFUSED with the exact command
that fixes them (exit 2, nothing changed). In development, on a database that IS provisioned with the role model,
the migrator (or the provisioning superuser) acts as commerce_owner even when COMMERCE_MIGRATION_SET_ROLE was left
out. The whole local environment in one command: PE/dev/env/upgrade.sh.
"""
from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.commerce.core.config import settings
from PE.ops.db import migration_preflight as MP
from PE.ops.db import privileges as P

_URL_ENV, _ROLE_ENV = "COMMERCE_MIGRATION_DATABASE_URL", "COMMERCE_MIGRATION_SET_ROLE"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.scripts.db_migrate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("apply", "status"))
    ap.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    ap.add_argument("--legacy-role", action="append", default=[],
                    help="previous application role kept on READWRITE grants during the cut-over")
    a = ap.parse_args(argv)

    model = P.COMMERCE.with_prefix(a.prefix) if a.prefix else P.COMMERCE
    url = os.environ.get("COMMERCE_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        if settings.is_production():
            print("error: COMMERCE_MIGRATION_DATABASE_URL is not set. Schema changes use the migration "
                  "credential, never DATABASE_URL (the runtime credential). Refusing.", file=sys.stderr)
            return 2
        url = settings.database_url
    if not url.startswith("postgresql"):
        print("error: the migration process needs PostgreSQL", file=sys.stderr)
        return 2
    role = os.environ.get("COMMERCE_MIGRATION_SET_ROLE", "").strip() or (
        model.owner if settings.is_production() else "")

    # Before any change: which role this run acts as, and what cannot work (refused with the fix; nothing changed).
    probe = create_engine(url, poolclass=NullPool)
    try:
        with probe.connect() as conn:
            plan = MP.precheck(conn, model, url_env=_URL_ENV, set_role_env=_ROLE_ENV, set_role=role,
                               local=not settings.is_production(), url=url,
                               needs_schema_change=(a.command == "apply"))
            conn.rollback()
    except MP.PreflightRefused as exc:
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(MP.format_refusal(a.command, exc, MP.explain(exc, model, url_env=_URL_ENV, url=url,
                                                           set_role_env=_ROLE_ENV)), file=sys.stderr)
        return 2
    finally:
        probe.dispose()
    for note in plan.notes:
        print(f"note: {note}")
    role = plan.set_role

    engine = create_engine(url, poolclass=NullPool)
    if role:
        quoted = engine.dialect.identifier_preparer.quote(role)

        @event.listens_for(engine, "connect")
        def _assume_owner(dbapi_conn, _rec):        # every connection: the owner, or nothing
            cur = dbapi_conn.cursor()
            cur.execute(f"SET ROLE {quoted}")
            cur.close()
            dbapi_conn.commit()

    from PE.commerce.core.database import create_tables
    from PE.commerce.core.schema_check import schema_findings
    try:
        if a.command == "apply":
            # role: the provisioned model (its purpose roles are named in the row-security policies);
            # no role: a development single-role stack (policies only for roles that exist there).
            create_tables(bind=engine, model=model if role else None)
            print("schema installed / upgraded (incl. row-level security)")
        from PE.commerce.core import rls
        with engine.begin() as conn:
            if a.command == "apply" and role:
                P.apply_grants(conn, model, legacy_roles=a.legacy_role)
            findings = schema_findings(conn)
            findings += P.audit(conn, model) if role else []
            findings += rls.findings(conn)
    except SQLAlchemyError as exc:
        print(MP.format_refusal(a.command, exc, MP.explain(exc, model, url_env=_URL_ENV, url=url,
                                                           set_role_env=_ROLE_ENV)), file=sys.stderr)
        return 2
    except (RuntimeError, P.UnsafeLegacyRole) as exc:
        # A precondition the schema code itself states (PostGIS not provisioned, the assertion verifier missing or
        # outdated, a role of the model missing, an unsafe --legacy-role): its message already says what to run.
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    if not role:
        print("privilege audit skipped: no owner role (development single-role stack)")
    for f in findings:
        print(f"FINDING {f}")
    print(f"{a.command}: {'OK' if not findings else f'{len(findings)} finding(s)'}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
