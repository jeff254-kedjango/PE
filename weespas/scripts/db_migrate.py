"""The ONLY supported way to install or change the Weespas schema in production (ops/README.md).

    # the app's environment loaded, plus the MIGRATION credential:
    export ALEMBIC_DATABASE_URL=postgresql+psycopg2://weespas_migrator:…@db/weespas
    python -m PE.weespas.scripts.db_migrate install    # empty, provisioned database
    python -m PE.weespas.scripts.db_migrate upgrade    # every deployment onto an existing one
    python -m PE.weespas.scripts.db_migrate status     # revision vs. this release; privilege audit

Every command connects with ALEMBIC_DATABASE_URL (outside development / test there is NO fallback
to DATABASE_URL, the runtime credential: missing → refusal, exit 2), switches to the owner role
(ALEMBIC_SET_ROLE, default weespas_owner) so every object it creates is owned by that role, then
re-applies the runtime grants and audits the result (ops/db/privileges.py). Exit status: 0 done
and compliant, 1 done but the audit found deviations (listed), 2 refused / failed.

`install` = what the fresh-install procedure always was (create_all, then `alembic stamp head`:
tests/postgres/test_fresh_install.py), now as the owner role instead of the application.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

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
    _metadata()
    conn.exec_driver_sql("SET lock_timeout = '120s'")
    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
    Base.metadata.create_all(bind=conn)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.weespas.scripts.db_migrate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("install", "upgrade", "status"))
    ap.add_argument("--prefix", default="", help="role-name prefix (ops/db/privileges.py with_prefix)")
    ap.add_argument("--legacy-role", action="append", default=[],
                    help="previous application role kept on READWRITE grants during the cut-over")
    a = ap.parse_args(argv)

    model = P.WEESPAS.with_prefix(a.prefix) if a.prefix else P.WEESPAS
    url = _migration_url()
    role = os.environ.get("ALEMBIC_SET_ROLE", "").strip() or ("" if _local_stack() else model.owner)
    os.environ["ALEMBIC_DATABASE_URL"] = url          # env.py: the same credential, the same role
    if role:
        os.environ["ALEMBIC_SET_ROLE"] = role
    if not url.startswith("postgresql"):
        print("error: the migration process needs PostgreSQL", file=sys.stderr)
        return 2
    from alembic import command
    from PE.weespas.core.schema_check import expected_head

    engine = create_engine(url, poolclass=NullPool)
    try:
        if a.command == "install":
            with engine.begin() as conn:
                _set_role(conn, role)
                _install(conn)
            command.stamp(_alembic_cfg(), "head")
            print(f"installed the schema and stamped {expected_head()}")
        elif a.command == "upgrade":
            command.upgrade(_alembic_cfg(), "head")
            print(f"upgraded to {expected_head()}")
        with engine.begin() as conn:
            _set_role(conn, role)
            if a.command != "status" and role:
                P.apply_grants(conn, model, legacy_roles=a.legacy_role)
            rev = (conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                   if conn.execute(text("SELECT to_regclass('alembic_version')")).scalar() else None)
            findings = P.audit(conn, model) if role else []
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {a.command} failed: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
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
