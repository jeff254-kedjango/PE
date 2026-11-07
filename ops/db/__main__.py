"""Operator CLI for the database privilege model (ops/db/privileges.py; runbook: ops/README.md).

    python -m PE.ops.db provision     --service weespas [--legacy-role OLD] [--passwords-from-env]
    python -m PE.ops.db grant         --service weespas      # as the migrator (SET ROLE owner)
    python -m PE.ops.db audit         --service weespas      # exit 1 on any deviation
    python -m PE.ops.db self-check    --service weespas      # as a RUNTIME credential
    python -m PE.ops.db backup-check  --service weespas      # as the BACKUP credential (BACKUP_DATABASE_URL)
    python -m PE.ops.db retire-legacy --service weespas --legacy-role OLD

The connection URL is read from the environment variable named by --url-env (never from the
command line, where it would be visible in the process list) and is never printed.
--passwords-from-env reads PE_DB_PASSWORD_<ROLE> (e.g. PE_DB_PASSWORD_WEESPAS_APP) and stores only
a SCRAM verifier. Exit status: 0 ok, 1 findings, 2 usage / connection error.
"""
from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from PE.ops.db import privileges as P

_DEFAULT_URL_ENV = {"provision": "PE_DB_ADMIN_URL", "retire-legacy": "PE_DB_ADMIN_URL",
                    "grant": "PE_DB_MIGRATION_URL", "audit": "PE_DB_ADMIN_URL",
                    "self-check": "DATABASE_URL", "backup-check": "BACKUP_DATABASE_URL"}


def _engine(url_env: str):
    url = os.environ.get(url_env, "").strip()
    if not url or not url.startswith("postgresql"):
        print(f"error: environment variable {url_env} must hold the PostgreSQL connection URL for "
              "this step", file=sys.stderr)
        raise SystemExit(2)
    return create_engine(url, poolclass=NullPool)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.ops.db", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=sorted(_DEFAULT_URL_ENV))
    ap.add_argument("--service", required=True, choices=sorted(P.MODELS))
    ap.add_argument("--prefix", default="", help="role-name prefix (several role sets on one cluster)")
    ap.add_argument("--url-env", help="environment variable holding the connection URL")
    ap.add_argument("--legacy-role", action="append", default=[],
                    help="the role the application connected as before (repeatable)")
    ap.add_argument("--set-role", default=None,
                    help="SET ROLE before running (grant: defaults to the owner role)")
    ap.add_argument("--passwords-from-env", action="store_true")
    a = ap.parse_args(argv)

    model = P.MODELS[a.service].with_prefix(a.prefix) if a.prefix else P.MODELS[a.service]
    engine = _engine(a.url_env or _DEFAULT_URL_ENV[a.command])
    findings: list[str] = []
    try:
        with engine.begin() as conn:
            role = a.set_role or (model.owner if a.command == "grant" else None)
            if role:
                conn.execute(text(f"SET ROLE {conn.dialect.identifier_preparer.quote(role)}"))
            if a.command == "provision":
                pw = None
                if a.passwords_from_env:
                    pw = {r: os.environ[f"PE_DB_PASSWORD_{r.upper()}"] for r in model.login_roles
                          if os.environ.get(f"PE_DB_PASSWORD_{r.upper()}")}
                P.provision(conn, model, legacy_roles=a.legacy_role, passwords=pw)
                findings = P.audit(conn, model)
                if not P.schema_has_tables(conn, model.schema):
                    print("schema not installed yet: table, grant and guard checks follow the "
                          "schema install (db_migrate install)")
            elif a.command == "grant":
                P.apply_grants(conn, model, legacy_roles=a.legacy_role)
                findings = P.audit(conn, model)
            elif a.command == "retire-legacy":
                if not a.legacy_role:
                    print("error: --legacy-role is required", file=sys.stderr)
                    return 2
                P.retire_legacy(conn, model, a.legacy_role)
                findings = P.audit(conn, model)
            elif a.command == "audit":
                findings = P.audit(conn, model)
            elif a.command == "backup-check":
                findings = P.backup_self_check(conn, schema=model.schema)
            else:
                findings = P.runtime_self_check(conn, append_only=model.append_only, guards=model.guards,
                                                schema=model.schema)
    except (SQLAlchemyError, PermissionError, ValueError, RuntimeError) as exc:
        # The driver's message names host / role / database at most; never the password.
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {a.command} failed: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    for f in findings:
        print(f"FINDING {f}")
    print(f"{a.command} {a.service}: {'OK' if not findings else f'{len(findings)} finding(s)'}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
