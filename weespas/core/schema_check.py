"""Start-up verification of the database, for DATABASE_SCHEMA_STARTUP=verify (the production
default; config.py). READ-ONLY: it changes nothing, and it is what production start-up does instead
of `create_all` (which needs the right to create tables and replace the guard functions — rights
the runtime credential no longer has: ops/db/privileges.py).

The application refuses to start (fail closed, with the reason) when:
  * a table OR COLUMN of this release's models is missing, or a column is stored with a type of
    a different family than the model reads (ops/db/schema_compare.py: 100 % of the registered
    model tables and columns are compared, not just table existence);
  * a table of this release is missing, or the database is not migrated to this release's Alembic
    head (an OLDER known revision: run the migration first). A revision this release does not know
    is a NEWER one, migrated ahead during a rolling deployment (expand / contract): accepted with
    a warning;
  * a guard trigger (the append-only audit chain and payment ledger, the revocation invariants) is
    missing or disabled;
  * the row-level security of the property documents (ops/db/privileges.py WEESPAS_ROW_SECURITY) is
    missing, disabled or not forced, a policy is missing, altered in kind or one is added, a helper
    function is missing or SECURITY DEFINER — or the connected role is not one the document policies
    admit (the API or the worker role of the model: documents would be unreadable, so it is refused);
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

from PE.ops.db.privileges import WEESPAS, row_security_findings, runtime_self_check
from PE.ops.db.schema_compare import compare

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


def schema_findings(conn, *, stats: dict | None = None) -> list[str]:
    """Every deviation of the connected database's schema from this release: model tables and
    columns (all of them, with type families), then the Alembic revision. `stats` (optional) receives
    how many tables / columns were compared — evidence that the check covered the whole model."""
    cmp = compare(conn, _metadata(), WEESPAS.schema)
    if stats is not None:
        stats.update(tables_checked=cmp.tables_checked, columns_checked=cmp.columns_checked)
    out = cmp.findings()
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


def document_row_security_findings(conn) -> list[str]:
    """The database boundary of the property documents is in force, and THIS credential is one its
    policies admit (the API or the worker role of the model) — read from the catalog and the
    database's own role derivation (weespas_doc_runtime_role), never from configuration."""
    out = row_security_findings(conn, schema=WEESPAS.schema)
    if any(f.startswith("row-security function weespas_doc_runtime_role is MISSING") for f in out):
        return out
    usable = conn.execute(text(
        "SELECT has_schema_privilege(current_user, :s, 'USAGE') AND has_function_privilege(current_user, "
        "to_regprocedure(:f), 'EXECUTE')"), {"s": WEESPAS.schema, "f": f"{WEESPAS.schema}.weespas_doc_runtime_role(text)"}).scalar()
    me = conn.execute(text("SELECT current_user::text")).scalar()
    if not usable:
        out.append(f"{me} cannot use the document row-security functions (no USAGE on schema {WEESPAS.schema} or no "
                   "EXECUTE): it is not a runtime role of this database")
        return out
    app, worker = conn.execute(text(
        "SELECT weespas_doc_runtime_role('app'), weespas_doc_runtime_role('worker')")).one()
    if me not in {app, worker} - {None}:
        out.append(f"{me} is not a role the document row security admits ({app or '?'} for the API, "
                   f"{worker or '?'} for the workers): property documents would be unreadable")
        return out
    out += assertion_findings(conn, me, worker=(me == worker))
    return out


def assertion_findings(conn, me: str, *, worker: bool) -> list[str]:
    """M7: this process can establish its document principals — its key is configured, registered for its
    purposes and THIS credential, in force, and an assertion it signs now is accepted by the database (end to end, in
    a transaction that is rolled back)."""
    from PE.ops.db import assertions
    from PE.weespas.core import db_assertions
    purposes = ("retention", "listing_state") if worker else ("user", "listing_state")
    out = assertions.findings(conn, verifier=None, audience=assertions.AUD_WEESPAS,
                              require_keys=[(p, me) for p in purposes])
    signer = db_assertions.document_signer(conn)
    expected_issuer = assertions.ISSUER_WEESPAS_WORKER if worker else assertions.ISSUER_WEESPAS_API
    if signer is None:
        out.append("no database assertion key is configured (DB_ASSERTION_KEY_PATH / DB_ASSERTION_KID): signed-in "
                   "document access would fail closed")
    elif signer.issuer != expected_issuer:
        out.append(f"DB_ASSERTION_ISSUER is {signer.issuer}, but this credential ({me}) presents {expected_issuer}")
    elif not out:
        token = signer.mint(audience=assertions.AUD_WEESPAS, purpose=purposes[0],
                            subject=None if worker else "readiness-probe", cnf=assertions.process_presenter().jwk())
        try:
            with conn.begin_nested():
                assertions.establish(conn, token, assertions.AUD_WEESPAS)
                raise _ProbeDone()
        except _ProbeDone:
            pass
        except Exception as exc:                                     # noqa: BLE001 — reported, not raised
            out.append(f"the database refuses this process's assertions ({str(getattr(exc, 'orig', exc)).splitlines()[0]})")
    return out


class _ProbeDone(Exception):
    """Rolls the readiness probe's savepoint back."""


def verify_database(engine, *, schema: bool = True) -> None:
    """Raise DatabaseNotReady unless the database and the connected role are fit to serve.
    `schema=False`: role and guard checks only (the authority process, which needs no table
    beyond its own reads)."""
    with engine.connect() as conn:
        if conn.dialect.name != "postgresql":
            raise DatabaseNotReady([f"verify mode requires PostgreSQL (got {conn.dialect.name})"])
        findings = schema_findings(conn) if schema else []
        findings += runtime_self_check(conn, append_only=WEESPAS.append_only, guards=WEESPAS.guards)
        if schema:
            findings += document_row_security_findings(conn)
            # M12 / WP-C12: the shop floor's row-level security (weespas/shopfloor/security.py) — a database whose
            # sf_* tables are missing, unprotected or widened is refused like one whose document security is.
            from PE.weespas.shopfloor import security as shop_floor_security
            findings += shop_floor_security.findings(conn)
        conn.rollback()
    if findings:
        for f in findings:
            logger.error("schema_check.finding %s", f)
        raise DatabaseNotReady(findings)
    logger.info("schema_check.ok head=%s", expected_head() if schema else "-")
