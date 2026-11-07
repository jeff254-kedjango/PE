"""Start-up verification of the database, for DATABASE_SCHEMA_STARTUP=verify (the production
default; config.py). READ-ONLY: it changes nothing, and it is what production start-up does instead
of `create_all` (which needs the right to create tables and replace the guard functions — rights
the runtime credential no longer has: ops/db/privileges.py).

The application refuses to start (fail closed, with the reason) when:
  * a table of this release is missing, or the database is not migrated to this release's Alembic
    head (an OLDER known revision: run the migration first). A revision this release does not know
    is a NEWER one, migrated ahead during a rolling deployment (expand / contract): accepted with
    a warning;
  * a guard trigger (the append-only audit chain and payment ledger, the revocation invariants) is
    missing or disabled;
  * the connected role is not a restricted runtime role (ops/db/privileges.py runtime_self_check):
    superuser or other elevated attributes, owns an object, can SET ROLE an owner, may CREATE in
    the schema or the database, holds TRUNCATE / TRIGGER / REFERENCES, or may UPDATE / DELETE an
    append-only table.

The findings name roles, tables and revisions only — never a credential.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text

from PE.ops.db.privileges import WEESPAS, runtime_self_check

logger = logging.getLogger(__name__)

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


class DatabaseNotReady(RuntimeError):
    def __init__(self, findings: list[str]):
        self.findings = list(findings)
        super().__init__(
            "the database is not ready for this release (DATABASE_SCHEMA_STARTUP=verify): "
            + "; ".join(self.findings)
            + ". Install / upgrade it with the migration credential (python -m "
              "PE.weespas.scripts.db_migrate) and connect with a runtime role (ops/README.md).")


@lru_cache(maxsize=1)
def _script():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(Config(str(_ALEMBIC_INI)))


def expected_head() -> str:
    return _script().get_current_head()


def _metadata():
    """Base.metadata with EVERY model registered (the same walk as migrations/env.py)."""
    import PE.weespas.models as pkg
    from PE.weespas.core.database import Base
    for mod in pkgutil.iter_modules(pkg.__path__):
        importlib.import_module(f"{pkg.__name__}.{mod.name}")
    return Base.metadata


def schema_findings(conn) -> list[str]:
    out = []
    missing = [t.name for t in _metadata().sorted_tables
               if not conn.execute(text("SELECT to_regclass(:t)"), {"t": t.name}).scalar()]
    if missing:
        out.append(f"missing table(s): {', '.join(sorted(missing))}")
    if not conn.execute(text("SELECT to_regclass('alembic_version')")).scalar():
        return out + ["the schema is not stamped by Alembic (no alembic_version table)"]
    revs = [r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))]
    head = expected_head()
    if revs == [head]:
        return out
    if len(revs) != 1:
        return out + [f"alembic_version holds {len(revs)} revisions, expected exactly {head}"]
    try:
        known = _script().get_revision(revs[0]) is not None
    except Exception:   # alembic raises its own ResolutionError / CommandError family
        known = False
    if known:
        out.append(f"the database is at revision {revs[0]}; this release requires {head} "
                   "(run the migration before starting this release)")
    else:
        logger.warning("schema_check.newer_revision db=%s release_head=%s — the database was "
                       "migrated ahead of this release (rolling deployment); continuing",
                       revs[0], head)
    return out


def verify_database(engine, *, schema: bool = True) -> None:
    """Raise DatabaseNotReady unless the database and the connected role are fit to serve.
    `schema=False`: role and guard checks only (the authority process, which needs no table
    beyond its own reads)."""
    with engine.connect() as conn:
        if conn.dialect.name != "postgresql":
            raise DatabaseNotReady([f"verify mode requires PostgreSQL (got {conn.dialect.name})"])
        findings = schema_findings(conn) if schema else []
        findings += runtime_self_check(conn, append_only=WEESPAS.append_only, guards=WEESPAS.guards)
        conn.rollback()
    if findings:
        for f in findings:
            logger.error("schema_check.finding %s", f)
        raise DatabaseNotReady(findings)
    logger.info("schema_check.ok head=%s", expected_head() if schema else "-")
