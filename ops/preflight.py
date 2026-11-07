"""Deployment preflight: run in the SERVING environment of a release before it takes traffic.

    python -m PE.ops.preflight --service weespas [--backup-status /var/backups/pe/weespas/latest.json]
    python -m PE.ops.preflight --service commerce

Every check, one line each, then exit 0 (all passed) or 1 (do not switch traffic):

  config         the service's settings load (its production boot guards: keys, secrets, providers)
  environment    APP_ENV / COMMERCE_ENV is production; DATABASE_SCHEMA_STARTUP resolves to verify
  no-migration-credential   ALEMBIC_DATABASE_URL / COMMERCE_MIGRATION_DATABASE_URL / PE_DB_ADMIN_URL
                 are NOT in this environment: a serving process holding the migration or
                 provisioning credential defeats the separation (ops/README.md)
  database       the schema is complete and at this release, the guards are in force, and
                 DATABASE_URL (and AUTHORITY_DATABASE_URL) connect as restricted runtime roles —
                 exactly the start-up verification (core/schema_check.py)
  redis          (weespas, commerce) Redis answers: sign-in codes / money actions fail closed without it
  metrics        (weespas) METRICS_TOKEN is set, so the monitoring scrape works
  backup         (with --backup-status) the last backup succeeded and its recovery point is younger
                 than --backup-max-age-s (default 3600: the proposed RPO)

Nothing is changed anywhere. Output names roles, tables and settings, never a credential.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_FORBIDDEN = ("ALEMBIC_DATABASE_URL", "COMMERCE_MIGRATION_DATABASE_URL", "PE_DB_ADMIN_URL",
              "RESTORE_ADMIN_URL")


def _weespas(results):
    from PE.weespas.core.config import settings
    results.append(("config", True, "settings loaded (production guards passed)"))
    env_ok = (settings.app_env or "").strip().lower() == "production" and settings.schema_startup_mode == "verify"
    results.append(("environment", env_ok, f"APP_ENV={settings.app_env} schema={settings.schema_startup_mode}"))
    from PE.weespas.core.database import authority_engine, engine
    from PE.weespas.core.schema_check import DatabaseNotReady, verify_database
    for label, eng, schema in (("database", engine, True), ("database-authority", authority_engine, False)):
        if label == "database-authority" and not settings.authority_database_url:
            continue
        try:
            verify_database(eng, schema=schema)
            results.append((label, True, "schema at release head, guards in force, runtime role restricted"))
        except DatabaseNotReady as exc:
            results.append((label, False, "; ".join(exc.findings)))
        except Exception as exc:
            results.append((label, False, f"unreachable ({type(exc).__name__})"))
    try:
        from PE.weespas.services.otp_service import _redis
        _redis().ping()
        results.append(("redis", True, "ping ok"))
    except Exception as exc:
        results.append(("redis", False, f"unavailable ({type(exc).__name__})"))
    results.append(("metrics", bool(settings.metrics_token), "METRICS_TOKEN set" if settings.metrics_token
                    else "METRICS_TOKEN unset: /metrics is off, the scrape will fail"))


def _commerce(results):
    from PE.commerce.core.config import settings
    results.append(("config", True, "settings loaded"))
    env_ok = settings.is_production() and settings.schema_startup_mode == "verify"
    results.append(("environment", env_ok, f"COMMERCE_ENV={settings.commerce_env} schema={settings.schema_startup_mode}"))
    prod_auth = settings.auth_enabled and settings.session_authority_required and bool(settings.weespas_introspection_secret)
    results.append(("auth", prod_auth, "JWT public key + session authority configured" if prod_auth
                    else "production boot would refuse: JWT key / session authority secret missing"))
    from PE.commerce.core.database import engine
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    try:
        verify_database(engine)
        results.append(("database", True, "schema complete, runtime role restricted"))
    except DatabaseNotReady as exc:
        results.append(("database", False, "; ".join(exc.findings)))
    except Exception as exc:
        results.append(("database", False, f"unreachable ({type(exc).__name__})"))
    try:
        from PE.commerce.services.denylist import _get_client
        _get_client().ping()
        results.append(("redis", True, "ping ok"))
    except Exception as exc:
        results.append(("redis", False, f"unavailable ({type(exc).__name__})"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", required=True, choices=("weespas", "commerce"))
    ap.add_argument("--backup-status", type=Path)
    ap.add_argument("--backup-max-age-s", type=float, default=3600)
    a = ap.parse_args(argv)
    results: list[tuple[str, bool, str]] = []
    present = [k for k in _FORBIDDEN if os.environ.get(k)]
    results.append(("no-migration-credential", not present,
                    "none present" if not present else f"present in the serving environment: {', '.join(present)}"))
    try:
        (_weespas if a.service == "weespas" else _commerce)(results)
    except Exception as exc:     # a settings validation error is the config check failing
        results.append(("config", False, f"{type(exc).__name__}: {str(exc)[:600]}"))
    if a.backup_status:
        try:
            st = json.loads(a.backup_status.read_text())
            age = time.time() - float(st.get("recovery_point_epoch", 0))
            ok = st.get("status") == "ok" and age <= a.backup_max_age_s
            results.append(("backup", ok, f"status {st.get('status')}, recovery point {age:.0f}s old "
                                          f"(max {a.backup_max_age_s:.0f}s)"))
        except (OSError, ValueError) as exc:
            results.append(("backup", False, f"no readable status ({type(exc).__name__})"))
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<24} {detail}")
    failed = [n for n, ok, _ in results if not ok]
    print(f"preflight {a.service}: {'OK' if not failed else 'FAILED: ' + ', '.join(failed)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
