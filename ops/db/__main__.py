"""Operator CLI for the database privilege model (ops/db/privileges.py; runbook: ops/README.md).

    python -m PE.ops.db provision     --service weespas [--legacy-role OLD] [--passwords-from-env]
    python -m PE.ops.db grant         --service weespas      # as the migrator (SET ROLE owner)
    python -m PE.ops.db audit         --service weespas      # exit 1 on any deviation
    python -m PE.ops.db self-check    --service weespas      # as a RUNTIME credential
    python -m PE.ops.db backup-check  --service weespas      # as the BACKUP credential (BACKUP_DATABASE_URL)
    python -m PE.ops.db retire-legacy --service weespas --legacy-role OLD
    python -m PE.ops.db server-check  --service weespas      # superuser: TLS / SCRAM / pg_hba / logging

Database identity assertions (ops/db/assertions.py) — the PUBLIC keys whose signatures the database accepts as
who a transaction acts for. Superuser (the provisioning credential), --database required:

    python -m PE.ops.db assertion-key-register --service commerce --database commerce \
        --profile commerce-tenant --kid authority-2026-12 --public-key /path/authority-db-assertion.pub.pem
    python -m PE.ops.db assertion-key-revoke   --service commerce --database commerce --kid authority-2026-12 \
        --reason "rotated"
    python -m PE.ops.db assertion-key-list     --service commerce

Superuser commands (provision, retire-legacy) change ownership and grants: they REQUIRE
`--database NAME`, the name of the database the operator intends to change, and refuse before any
change when the connection reached a different one (a mis-set URL). `--system-identifier ID`
additionally pins the cluster (SELECT system_identifier FROM pg_control_system()). The identity of
the target (database, server address, version, cluster id; never a credential) is printed first.
(`grant` — the migrator, limited to what the owner role owns — and the read-only commands accept
--database too, and then check it the same way.) A --legacy-role that is a superuser (e.g. `postgres`) or otherwise privileged is refused before any
change (ops/db/privileges.py legacy_role_findings).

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

from PE.ops.db import assertions as A
from PE.ops.db import connection_security as CS
from PE.ops.db import privileges as P

_DEFAULT_URL_ENV = {"provision": "PE_DB_ADMIN_URL", "retire-legacy": "PE_DB_ADMIN_URL",
                    "grant": "PE_DB_MIGRATION_URL", "audit": "PE_DB_ADMIN_URL",
                    "self-check": "DATABASE_URL", "backup-check": "BACKUP_DATABASE_URL",
                    "server-check": "PE_DB_ADMIN_URL", "assertion-key-register": "PE_DB_ADMIN_URL",
                    "assertion-key-revoke": "PE_DB_ADMIN_URL", "assertion-key-list": "PE_DB_ADMIN_URL"}
# Commands that change ownership / grants / trusted keys: the target database must be confirmed by name.
_PRIVILEGED = ("provision", "retire-legacy", "assertion-key-register", "assertion-key-revoke")


def _engine(url_env: str):
    url = os.environ.get(url_env, "").strip()
    if not url or not url.startswith("postgresql"):
        print(f"error: environment variable {url_env} must hold the PostgreSQL connection URL for "
              "this step", file=sys.stderr)
        who = {"PE_DB_ADMIN_URL": "a SUPERUSER of the cluster (the provisioning credential; never stored with a "
                                  "service), e.g. postgresql://postgres@HOST:PORT/DATABASE",
               "PE_DB_MIGRATION_URL": "the service's MIGRATION credential (<service>_migrator)",
               "DATABASE_URL": "the service's RUNTIME credential",
               "BACKUP_DATABASE_URL": "the service's BACKUP credential (<service>_backup)"}.get(url_env)
        if who:
            print(f"  {url_env} = {who}; its password belongs in ~/.pgpass, not in the URL.", file=sys.stderr)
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
    ap.add_argument("--database", default=None,
                    help="the database this operation is meant for (required by provision and "
                         "retire-legacy; checked against current_database() before any change)")
    ap.add_argument("--status-file", default=None,
                    help="server-check: write {ok, findings, not_verified, finished_at} for ops/preflight.py")
    ap.add_argument("--system-identifier", default=None,
                    help="optionally pin the cluster (pg_control_system().system_identifier)")
    ap.add_argument("--profile", choices=sorted(A.PROFILES), help="assertion-key-register: the key's issuer, "
                    "audience, purposes and presenting roles")
    ap.add_argument("--kid", help="assertion-key-*: the key id the issuer puts in its assertions' header")
    ap.add_argument("--public-key", help="assertion-key-register: PEM file of the issuer's PUBLIC key")
    ap.add_argument("--max-lifetime", type=int, default=300, help="assertion-key-register: longest assertion (s)")
    ap.add_argument("--not-after", default=None, help="assertion-key-register: end of the key's validity (ISO 8601)")
    ap.add_argument("--reason", default=None, help="assertion-key-revoke: why (recorded)")
    a = ap.parse_args(argv)
    if a.command in _PRIVILEGED and not a.database:
        print(f"error: {a.command} changes ownership and grants: confirm the target with --database NAME",
              file=sys.stderr)
        return 2

    model = P.MODELS[a.service].with_prefix(a.prefix) if a.prefix else P.MODELS[a.service]
    engine = _engine(a.url_env or _DEFAULT_URL_ENV[a.command])
    findings: list[str] = []
    not_verified: list[str] = []
    try:
        with engine.begin() as conn:
            if a.command in _PRIVILEGED or a.database:
                ident = P.confirm_target(conn, a.database, expected_system_identifier=a.system_identifier)
                print("target: database={database} server={server_addr}:{server_port} "
                      "version={server_version} cluster={system_identifier} as={user}".format(**ident))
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
            elif a.command == "assertion-key-register":
                prof = A.PROFILES.get(a.profile or "")
                if not prof or prof["service"] != a.service or not a.kid or not a.public_key:
                    print("error: assertion-key-register needs --profile (of this --service), --kid and "
                          "--public-key", file=sys.stderr)
                    return 2
                with open(a.public_key, "r", encoding="ascii") as fh:
                    pem = fh.read()
                if "PRIVATE KEY" in pem:
                    print("error: --public-key holds a PRIVATE key: register the public half only (the private "
                          "key never leaves the issuer)", file=sys.stderr)
                    return 2
                A.register_key(conn, kid=a.kid, issuer=prof["issuer"], audience=prof["audience"], public_pem=pem,
                               purposes=prof["purposes"], presenters=[a.prefix.lower() + r for r in prof["presenters"]],
                               max_lifetime_s=a.max_lifetime, not_after=a.not_after)
                print(f"registered {a.kid}: {prof['issuer']} → {prof['audience']} {list(prof['purposes'])}")
                findings = P.audit(conn, model)
            elif a.command == "assertion-key-revoke":
                if not a.kid or not a.reason:
                    print("error: assertion-key-revoke needs --kid and --reason", file=sys.stderr)
                    return 2
                if not A.revoke_key(conn, a.kid, a.reason):
                    findings = [f"no key {a.kid} in force to revoke"]
            elif a.command == "assertion-key-list":
                for r in conn.execute(text(
                        "SELECT kid, issuer, audience, purposes, presenters, max_lifetime_s, not_before, not_after, "
                        "revoked_at, spki_sha256 FROM pe_auth.issuer_key ORDER BY registered_at")):
                    print(" ".join(f"{k}={v}" for k, v in r._mapping.items()))
            elif a.command == "server-check":
                findings, not_verified, _settings = CS.server_findings(conn)
            else:
                findings = P.runtime_self_check(conn, append_only=model.append_only, guards=model.guards,
                                                schema=model.schema, migration_only=model.migration_only)
    except (P.UnsafeLegacyRole, P.TargetMismatch) as exc:
        print(f"error: {a.command} refused: {exc}", file=sys.stderr)
        return 2
    except (SQLAlchemyError, PermissionError, ValueError, RuntimeError) as exc:
        # The driver's message names host / role / database at most; never the password.
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {a.command} failed: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        if isinstance(exc, SQLAlchemyError):
            from PE.ops.db import migration_preflight as MP
            env_name = a.url_env or _DEFAULT_URL_ENV[a.command]
            for line in MP.explain(exc, model, url_env=env_name, url=os.environ.get(env_name)):
                print(line, file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    for f in findings:
        print(f"FINDING {f}")
    for f in not_verified:
        print(f"NOT VERIFIED {f}")
    if a.command == "server-check" and a.status_file:
        import json
        import time
        from pathlib import Path
        tmp = Path(a.status_file + ".tmp")
        tmp.write_text(json.dumps({"ok": not findings and not not_verified, "findings": findings,
                                   "not_verified": not_verified, "finished_at": time.time()}, indent=2))
        tmp.replace(a.status_file)
    verdict = (f"{len(findings)} finding(s)" if findings else
               f"NOT VERIFIED ({len(not_verified)} check(s) could not run)" if not_verified else "OK")
    print(f"{a.command} {a.service}: {verdict}")
    return 1 if (findings or not_verified) else 0


if __name__ == "__main__":
    sys.exit(main())
