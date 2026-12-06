"""Start-up verification of the commerce database, for DATABASE_SCHEMA_STARTUP=verify (the
production default; config.py). READ-ONLY — production start-up runs this instead of
create_tables(), whose DDL (create_all, ~60 additive ALTER / CREATE INDEX statements) needs the
OWNER of the tables; the runtime credential is not (ops/db/privileges.py, ops/README.md).

Refuses to start (fail closed, with the reason) when a model table or column is missing or stored
with a type of a different family than the model reads (ops/db/schema_compare.py; the migration
process has not run for this release: scripts/db_migrate.py), a required extension — PostGIS (the
geography columns) or pg_trgm (the search indexes) — is not installed,
or the connected role is not a restricted runtime role: elevated attributes, owns an object, can
SET ROLE an owner, may CREATE in the schema or the database, holds TRUNCATE / TRIGGER / REFERENCES,
or may UPDATE / DELETE the append-only order event log or receipts; or a commerce table lacks row-level
security ENABLED and FORCED, a tenant policy, a context function or an aggregate view (core/rls.py — OD-27).
M8 / WP-C8: the same checks cover the five shop-governance tables (their policies: core/rls_governance.py), their six
guards (ops/db/privileges.py COMMERCE.guards) and the append-only decision and purpose logs — a database that misses
one of them is refused (tests/test_governance_isolation_postgres.py).
Findings name roles, tables and columns only — never a credential.
"""
from __future__ import annotations

import logging

from sqlalchemy import text

from PE.ops.db.privileges import COMMERCE, runtime_self_check
from PE.ops.db.schema_compare import compare

logger = logging.getLogger(__name__)


class DatabaseNotReady(RuntimeError):
    def __init__(self, findings: list[str]):
        self.findings = list(findings)
        super().__init__(
            "the commerce database is not ready for this release (DATABASE_SCHEMA_STARTUP=verify): "
            + "; ".join(self.findings)
            + ". Install / upgrade it with the migration credential (python -m "
              "PE.commerce.scripts.db_migrate) and connect with the runtime role (ops/README.md).")


def schema_findings(conn, *, stats: dict | None = None) -> list[str]:
    import PE.commerce.models  # noqa: F401  (registers every table)
    from PE.commerce.core.database import Base
    cmp = compare(conn, Base.metadata, COMMERCE.schema)
    if stats is not None:
        stats.update(tables_checked=cmp.tables_checked, columns_checked=cmp.columns_checked)
    out = [f"missing table {t}" for t in sorted(cmp.missing_tables)]
    out += [f"table {t} lacks column(s) {', '.join(sorted(c))}" for t, c in sorted(cmp.missing_columns.items())]
    out += cmp.incompatible
    have = {r[0] for r in conn.execute(text("SELECT extname FROM pg_extension"))}
    if "postgis" not in have:
        out.append("the PostGIS extension is not installed")
    for ext in COMMERCE.extensions:
        if ext != "postgis" and ext not in have:
            out.append(f"the {ext} extension is not installed (provision creates it: python -m PE.ops.db "
                       "provision --service commerce)")
    return out


def verify_database(engine) -> None:
    from PE.commerce.core import rls, tenancy
    with engine.connect() as conn:
        if conn.dialect.name != "postgresql":
            raise DatabaseNotReady([f"verify mode requires PostgreSQL (got {conn.dialect.name})"])
        findings = schema_findings(conn)
        findings += runtime_self_check(conn, append_only=COMMERCE.append_only, guards=COMMERCE.guards,
                                       migration_only=COMMERCE.migration_only)
        # OD-27: tenant isolation is the database's too — no table without row security ENABLED and FORCED.
        findings += rls.findings(conn)
        # M7: the tenant principal is a database-verified assertion — the verifier must be intact and a key of the
        # session authority must be in force for THIS runtime role, or no request could open its own rows.
        from PE.ops.db import assertions
        me = conn.execute(text("SELECT session_user::text")).scalar()
        findings += [f for f in assertions.findings(conn, verifier=None, audience=assertions.AUD_COMMERCE,
                                                    require_keys=[(rls.ASSERTION_PURPOSE, me)])
                     if "not installed" not in f]          # (rls.findings reports a missing verifier already)
        conn.rollback()
    # OD-28: the purpose credentials this process uses (staff, ranking, WeesStock) are restricted roles as well.
    # Not configured → those routes answer 503 (never the runtime credential instead): reported, not fatal.
    for purpose in ("staff", "ranking", "weesstock"):
        eng = tenancy.purpose_engine(purpose)
        if eng is None:
            logger.warning("schema_check.purpose_not_configured purpose=%s (its routes answer 503)", purpose)
            continue
        with eng.connect() as conn:
            findings += [f"{purpose} credential: {f}" for f in runtime_self_check(
                conn, append_only=COMMERCE.append_only, guards=(), migration_only=COMMERCE.migration_only)]
            conn.rollback()
    if findings:
        for f in findings:
            logger.error("schema_check.finding %s", f)
        raise DatabaseNotReady(findings)
    logger.info("schema_check.ok")
