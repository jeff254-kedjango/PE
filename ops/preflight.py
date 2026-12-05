"""Deployment preflight: run in the SERVING environment of a release before it takes traffic.

    python -m PE.ops.preflight --service weespas --expect-database weespas \\
        --backup-status /var/backups/pe/weespas/latest.json \\
        --restore-drill-status /var/backups/pe/weespas/drill.json \\
        --server-check-status /var/lib/pe/weespas-server-check.json
    python -m PE.ops.preflight --service commerce --expect-database commerce …

Every check prints one line with ONE of these statuses (docs/production-readiness/
DATABASE_REMEDIATION_REPORT.md §F):

  PASS            verified, compliant
  FAIL            verified, NOT compliant (a defect to fix before switching traffic)
  BLOCKED         could not run because a check it depends on failed (e.g. the settings do not load)
  NOT VERIFIED    could not be established from here (an input was not supplied, or the connected role
                  cannot see it) — never counted as passing
  NOT APPLICABLE  does not apply to this deployment (e.g. TLS on a unix-socket / loopback link)

The verdict is "PRODUCTION READY" (exit 0) ONLY when every check is PASS or NOT APPLICABLE; any FAIL,
BLOCKED or NOT VERIFIED makes it "NOT READY" (exit 1), with the checks named by class.

Checks:
  no-migration-credential   ALEMBIC_DATABASE_URL / COMMERCE_MIGRATION_DATABASE_URL / PE_DB_ADMIN_URL /
                    RESTORE_ADMIN_URL are NOT in the serving environment
  config            the service's settings load (production boot guards, incl. database TLS policy)
  environment       APP_ENV / COMMERCE_ENV is production and start-up is verify-only
  database-reachable  the runtime credential connects
  database-identity the connection reached the database the operator named (--expect-database,
                    optionally --expect-system-identifier); not given → NOT VERIFIED
  schema            100 % of model tables / columns present with compatible types; Alembic revision
                    is this release's head (weespas)
  extensions        commerce: postgis and pg_trgm installed
  integrity-guards  every guard trigger present, enabled, firing on the right events (weespas)
  runtime-privileges  the connected role is a restricted runtime role (owns nothing, cannot SET ROLE
                    an owner, no CREATE / TEMP / TRUNCATE / TRIGGER / REFERENCES, append-only kept)
  authority-privileges  weespas: the authority credential, likewise (NOT APPLICABLE if not separate)
  connection-tls    remote link: verify-full + CA, and this session IS encrypted; local link: N/A
  password-encryption  server stores new passwords as SCRAM-SHA-256
  server-hardening  from --server-check-status (python -m PE.ops.db server-check --status-file, run
                    with the provisioning credential: ssl, pg_hba, listen_addresses, connection
                    logging) — host-dependent; not given → NOT VERIFIED
  backup            --backup-status: last run "ok" (which implies the backup credential passed its
                    self-check) and the recovery point younger than --backup-max-age-s (RPO, 3600)
  backup-offsite    the last run's off-host copy succeeded; "not configured" → NOT VERIFIED
  restore-drill     --restore-drill-status: the last drill passed, younger than --drill-max-age-s
  redis / metrics   as before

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

PASS, FAIL, BLOCKED, NOT_VERIFIED, NOT_APPLICABLE = "PASS", "FAIL", "BLOCKED", "NOT VERIFIED", "NOT APPLICABLE"
STATUSES = (PASS, FAIL, BLOCKED, NOT_VERIFIED, NOT_APPLICABLE)
_DB_CHECKS = ("database-reachable", "database-identity", "schema", "row-security", "integrity-guards",
              "runtime-privileges", "connection-tls", "password-encryption")


def _row_security_findings(conn, service: str) -> list[str]:
    """Row-level security that the service's own start-up verification requires (2026-12-05): Weespas property
    documents (PRIV-ENF-02) and every Commerce table (OD-27). The same functions start-up calls — a preflight that
    passed a database whose row security is missing, disabled or not forced would pass a database that serves
    every private row to the runtime credential."""
    if service == "weespas":
        from PE.weespas.core.schema_check import document_row_security_findings
        return document_row_security_findings(conn)
    if service == "commerce":
        from PE.commerce.core import rls
        return rls.findings(conn)
    return []


class Results:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def add(self, name: str, status: str, detail: str) -> None:
        if status not in STATUSES:
            raise AssertionError(status)
        self.rows.append((name, status, detail))

    def status(self, name: str) -> str | None:
        return next((s for n, s, _ in self.rows if n == name), None)

    def failed(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for n, s, _ in self.rows:
            if s not in (PASS, NOT_APPLICABLE):
                out.setdefault(s, []).append(n)
        return out


def _db_checks(results: Results, a, *, engine, url: str, sslmode: str, sslrootcert: str, schema_fn,
               model, guards_required: bool, extensions_required: bool, label: str = "") -> None:
    """The database checks on ONE runtime connection (all read-only)."""
    from PE.ops.db import connection_security as CS
    from PE.ops.db import privileges as P
    sfx = f"-{label}" if label else ""
    try:
        conn = engine.connect()
    except Exception as exc:  # noqa: BLE001 — the reason class only; never the URL
        results.add(f"database-reachable{sfx}", FAIL, f"cannot connect ({type(exc).__name__})")
        blocked = ([f"{label}-privileges", f"connection-tls{sfx}"] if label else
                   [n for n in _DB_CHECKS[1:]] + (["extensions"] if extensions_required else [])
                   + ([] if guards_required else []))
        for n in blocked:
            if guards_required or n != "integrity-guards":
                results.add(n, BLOCKED, "database unreachable")
        return
    try:
        results.add(f"database-reachable{sfx}", PASS, "connected with the runtime credential")
        ident = P.target_identity(conn)
        if label:
            pass                                   # the same database as DATABASE_URL (database.py)
        elif not a.expect_database:
            results.add("database-identity", NOT_VERIFIED,
                        f"connected to {ident['database']!r}; pass --expect-database to confirm it is the intended one")
        elif ident["database"] != a.expect_database or (
                a.expect_system_identifier and ident["system_identifier"] != a.expect_system_identifier):
            results.add("database-identity", FAIL, f"connected to {ident['database']!r} (cluster "
                        f"{ident['system_identifier']}), expected {a.expect_database!r}"
                        + (f" on cluster {a.expect_system_identifier}" if a.expect_system_identifier else ""))
        else:
            results.add("database-identity", PASS, f"{ident['database']} on cluster {ident['system_identifier']}"
                        + ("" if a.expect_system_identifier else " (cluster not pinned)"))
        if schema_fn is not None:
            stats: dict = {}
            found = schema_fn(conn, stats=stats)
            ext = [f for f in found if "extension" in f]
            sch = [f for f in found if "extension" not in f]
            results.add("schema", FAIL if sch else PASS, "; ".join(sch) if sch else
                        f"{stats.get('tables_checked')} tables / {stats.get('columns_checked')} columns match the "
                        "models" + (", Alembic at this release's head" if model.service == "weespas" else ""))
            if extensions_required:
                results.add("extensions", FAIL if ext else PASS, "; ".join(ext) if ext else
                            ", ".join(model.extensions) + " installed")
        if not label:
            rls_f = _row_security_findings(conn, model.service)
            results.add("row-security", FAIL if rls_f else PASS, "; ".join(rls_f)[:600] if rls_f else
                        "row-level security enabled, forced and with its policies on every protected table")
        runtime = P.runtime_self_check(conn, append_only=model.append_only, guards=model.guards, schema=model.schema)
        guard_f = [f for f in runtime if f.startswith("guard ")]
        priv_f = [f for f in runtime if not f.startswith("guard ")]
        if guards_required:
            results.add(f"integrity-guards{sfx}", FAIL if guard_f else PASS, "; ".join(guard_f) if guard_f else
                        f"{len(model.guards)} guard trigger(s) present, enabled, firing on the right events")
        results.add(f"runtime-privileges{sfx}" if not label else f"{label}-privileges", FAIL if priv_f else PASS,
                    "; ".join(priv_f) if priv_f else "restricted runtime role (no ownership, SET ROLE path, "
                    "CREATE, TEMP, TRUNCATE, TRIGGER, REFERENCES; append-only kept)")
        pol = CS.link_policy(url, sslmode=sslmode, sslrootcert=sslrootcert, production=True,
                             label=("AUTHORITY_DATABASE_URL" if label else "DATABASE_URL"), check_files=True)
        sess, info = CS.session_findings(conn, expect_tls=not pol.local)
        tls_f = pol.findings + [f for f in sess if "encrypt" in f or "TLS" in f]
        if pol.local and not tls_f:
            results.add(f"connection-tls{sfx}", NOT_APPLICABLE, CS.describe(pol) + " (never on a network)")
        else:
            results.add(f"connection-tls{sfx}", FAIL if tls_f else PASS, "; ".join(tls_f) if tls_f else
                        f"{CS.describe(pol)}, session encrypted ({info.get('tls_version')})")
        if not label:
            pe = [f for f in sess if "password_encryption" in f]
            results.add("password-encryption", FAIL if pe else PASS, "; ".join(pe) if pe else "scram-sha-256")
    except Exception as exc:  # noqa: BLE001
        results.add(f"database-checks{sfx}", FAIL, f"could not complete ({type(exc).__name__}: {str(exc)[:200]})")
    finally:
        conn.rollback()
        conn.close()


def _weespas(results: Results, a) -> None:
    from PE.weespas.core.config import settings
    results.add("config", PASS, "settings loaded (production guards passed)")
    env_ok = (settings.app_env or "").strip().lower() == "production" and settings.schema_startup_mode == "verify"
    results.add("environment", PASS if env_ok else FAIL, f"APP_ENV={settings.app_env} schema={settings.schema_startup_mode}")
    from PE.ops.db.privileges import WEESPAS
    from PE.weespas.core.database import authority_engine, engine
    from PE.weespas.core.schema_check import schema_findings
    _db_checks(results, a, engine=engine, url=settings.database_url, sslmode=settings.database_sslmode,
               sslrootcert=settings.database_sslrootcert, schema_fn=schema_findings, model=WEESPAS,
               guards_required=True, extensions_required=False)
    if settings.authority_database_url:
        _db_checks(results, a, engine=authority_engine, url=settings.authority_database_url,
                   sslmode=settings.database_sslmode, sslrootcert=settings.database_sslrootcert, schema_fn=None,
                   model=WEESPAS, guards_required=False, extensions_required=False, label="authority")
    else:
        results.add("authority-privileges", NOT_APPLICABLE, "AUTHORITY_DATABASE_URL unset: the authority "
                    "shares DATABASE_URL (checked above)")
    try:
        from PE.weespas.services.otp_service import _redis
        _redis().ping()
        results.add("redis", PASS, "ping ok")
    except Exception as exc:  # noqa: BLE001
        results.add("redis", FAIL, f"unavailable ({type(exc).__name__})")
    results.add("metrics", PASS if settings.metrics_token else FAIL, "METRICS_TOKEN set" if settings.metrics_token
                else "METRICS_TOKEN unset: /metrics is off, the scrape will fail")


def _commerce(results: Results, a) -> None:
    from PE.commerce.core.config import settings
    results.add("config", PASS, "settings loaded")
    env_ok = settings.is_production() and settings.schema_startup_mode == "verify"
    results.add("environment", PASS if env_ok else FAIL,
                f"COMMERCE_ENV={settings.commerce_env} schema={settings.schema_startup_mode}")
    prod_auth = settings.auth_enabled and settings.session_authority_required and bool(settings.weespas_introspection_secret)
    results.add("auth", PASS if prod_auth else FAIL, "JWT public key + session authority configured" if prod_auth
                else "production boot would refuse: JWT key / session authority secret missing")
    from PE.commerce.core.database import engine
    from PE.commerce.core.schema_check import schema_findings
    from PE.ops.db.privileges import COMMERCE
    _db_checks(results, a, engine=engine, url=settings.database_url, sslmode=settings.database_sslmode,
               sslrootcert=settings.database_sslrootcert, schema_fn=schema_findings, model=COMMERCE,
               guards_required=False, extensions_required=True)
    try:
        from PE.commerce.services.denylist import _get_client
        _get_client().ping()
        results.add("redis", PASS, "ping ok")
    except Exception as exc:  # noqa: BLE001
        results.add("redis", FAIL, f"unavailable ({type(exc).__name__})")


def _status_file(path: Path | None):
    if path is None:
        return None, "not supplied"
    try:
        return json.loads(path.read_text()), None
    except (OSError, ValueError) as exc:
        return None, f"unreadable ({type(exc).__name__})"


def operational_checks(results: Results, a, now: float | None = None) -> None:
    """Backup, off-host copy, restore drill and server hardening, from the status files the backup
    job, the drill and the provisioning-credential server check write. Pure file reads."""
    now = time.time() if now is None else now
    st, err = _status_file(a.backup_status)
    if st is None:
        results.add("backup", NOT_VERIFIED if err == "not supplied" else FAIL,
                    f"backup status {err} (--backup-status)")
        results.add("backup-offsite", NOT_VERIFIED, "no backup status")
    else:
        age = now - float(st.get("recovery_point_epoch") or 0)
        if st.get("status") == "ok" and age <= a.backup_max_age_s:
            results.add("backup", PASS, f"last run ok (backup credential self-check passed), recovery point "
                        f"{age:.0f}s old (max {a.backup_max_age_s:.0f}s)")
        elif st.get("local") == "ok" and age <= a.backup_max_age_s and str(st.get("offsite", "")).startswith("failed"):
            results.add("backup", PASS, f"local set ok, recovery point {age:.0f}s old (off-host copy: see below)")
        else:
            results.add("backup", FAIL, f"last run {st.get('status')} ({str(st.get('error', ''))[:200]}), recovery "
                        f"point {age:.0f}s old (max {a.backup_max_age_s:.0f}s)")
        off = str(st.get("offsite", "not attempted"))
        if off == "ok":
            results.add("backup-offsite", PASS, "off-host copy succeeded")
        elif off == "not configured":
            results.add("backup-offsite", FAIL if a.require_offsite else NOT_VERIFIED,
                        "BACKUP_OFFSITE_CMD not configured: the backup exists only on the database host")
        else:
            results.add("backup-offsite", FAIL, f"off-host copy {off[:200]}")
    dr, err = _status_file(a.restore_drill_status)
    if dr is None:
        results.add("restore-drill", NOT_VERIFIED if err == "not supplied" else FAIL,
                    f"restore-drill status {err} (--restore-drill-status)")
    else:
        age = now - float(dr.get("finished_at") or 0)
        ok = bool(dr.get("ok")) and age <= a.drill_max_age_s
        results.add("restore-drill", PASS if ok else FAIL,
                    f"last drill {'passed' if dr.get('ok') else 'FAILED: ' + str(dr.get('failed'))[:200]}, "
                    f"{age / 86400:.1f} days ago (max {a.drill_max_age_s / 86400:.0f}), RTO {dr.get('rto_seconds')}s")
    sc, err = _status_file(a.server_check_status)
    if sc is None:
        results.add("server-hardening", NOT_VERIFIED if err == "not supplied" else FAIL,
                    f"server check {err}: run `python -m PE.ops.db server-check --status-file …` with the "
                    "provisioning credential (ssl, pg_hba, listen_addresses, connection logging)")
    else:
        age = now - float(sc.get("finished_at") or 0)
        if sc.get("findings"):
            results.add("server-hardening", FAIL, "; ".join(sc["findings"])[:600])
        elif sc.get("not_verified") or age > a.server_check_max_age_s:
            results.add("server-hardening", NOT_VERIFIED, "; ".join(sc.get("not_verified") or [])
                        or f"server check is {age / 86400:.1f} days old")
        else:
            results.add("server-hardening", PASS, "ssl on, SCRAM, pg_hba hostssl / no trust, connection logging")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", required=True, choices=("weespas", "commerce"))
    ap.add_argument("--expect-database")
    ap.add_argument("--expect-system-identifier")
    ap.add_argument("--backup-status", type=Path)
    ap.add_argument("--backup-max-age-s", type=float, default=3600)
    ap.add_argument("--require-offsite", action="store_true")
    ap.add_argument("--restore-drill-status", type=Path)
    ap.add_argument("--drill-max-age-s", type=float, default=35 * 86400)
    ap.add_argument("--server-check-status", type=Path)
    ap.add_argument("--server-check-max-age-s", type=float, default=7 * 86400)
    a = ap.parse_args(argv)
    results = Results()
    present = [k for k in _FORBIDDEN if os.environ.get(k)]
    results.add("no-migration-credential", PASS if not present else FAIL,
                "none present" if not present else f"present in the serving environment: {', '.join(present)}")
    try:
        (_weespas if a.service == "weespas" else _commerce)(results, a)
    except Exception as exc:     # a settings validation error is the config check failing
        results.add("config", FAIL, f"{type(exc).__name__}: {str(exc)[:600]}")
        for n in ("environment", *_DB_CHECKS):
            if results.status(n) is None:
                results.add(n, BLOCKED, "settings did not load")
    operational_checks(results, a)
    width = max(len(s) for s in STATUSES)
    for name, status, detail in results.rows:
        print(f"{status:<{width}}  {name:<24} {detail}")
    bad = results.failed()
    if not bad:
        print(f"preflight {a.service}: PRODUCTION READY")
        return 0
    print(f"preflight {a.service}: NOT READY — " + "; ".join(f"{k}: {', '.join(v)}" for k, v in bad.items()))
    return 1


if __name__ == "__main__":
    sys.exit(main())
