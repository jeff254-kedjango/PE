"""Start-up verification of the commerce database, for DATABASE_SCHEMA_STARTUP=verify (the
production default; config.py). READ-ONLY — production start-up runs this instead of
create_tables(), whose DDL (create_all, ~60 additive ALTER / CREATE INDEX statements) needs the
OWNER of the tables; the runtime credential is not (ops/db/privileges.py, ops/README.md).

Refuses to start (fail closed, with the reason) when a model table or column is missing (the
migration process has not run for this release: scripts/db_migrate.py), PostGIS is not installed,
or the connected role is not a restricted runtime role: elevated attributes, owns an object, can
SET ROLE an owner, may CREATE in the schema or the database, holds TRUNCATE / TRIGGER / REFERENCES,
or may UPDATE / DELETE the append-only order event log or receipts. Findings name roles, tables and
columns only — never a credential.
"""
from __future__ import annotations

import logging

from sqlalchemy import text

from PE.ops.db.privileges import COMMERCE, runtime_self_check

logger = logging.getLogger(__name__)


class DatabaseNotReady(RuntimeError):
    def __init__(self, findings: list[str]):
        self.findings = list(findings)
        super().__init__(
            "the commerce database is not ready for this release (DATABASE_SCHEMA_STARTUP=verify): "
            + "; ".join(self.findings)
            + ". Install / upgrade it with the migration credential (python -m "
              "PE.commerce.scripts.db_migrate) and connect with the runtime role (ops/README.md).")


def schema_findings(conn) -> list[str]:
    import PE.commerce.models  # noqa: F401  (registers every table)
    from PE.commerce.core.database import Base
    have: dict[str, set[str]] = {}
    for table, column in conn.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'")):
        have.setdefault(table, set()).add(column)
    out = []
    for t in Base.metadata.sorted_tables:
        if t.name not in have:
            out.append(f"missing table {t.name}")
            continue
        missing = sorted(c.name for c in t.columns if c.name not in have[t.name])
        if missing:
            out.append(f"table {t.name} lacks column(s) {', '.join(missing)}")
    if not conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'postgis'")).scalar():
        out.append("the PostGIS extension is not installed")
    return out


def verify_database(engine) -> None:
    with engine.connect() as conn:
        if conn.dialect.name != "postgresql":
            raise DatabaseNotReady([f"verify mode requires PostgreSQL (got {conn.dialect.name})"])
        findings = schema_findings(conn)
        findings += runtime_self_check(conn, append_only=COMMERCE.append_only, guards=COMMERCE.guards)
        conn.rollback()
    if findings:
        for f in findings:
            logger.error("schema_check.finding %s", f)
        raise DatabaseNotReady(findings)
    logger.info("schema_check.ok")
