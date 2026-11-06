"""append-only guards on EXISTING databases (notification_audit, payment_ledger)

The two append-only tables — notification_audit (the legal, hash-chained audit trail) and
payment_ledger (exactly one row per settled payment) — are guarded on PostgreSQL by a
statement-level trigger that refuses UPDATE, DELETE and TRUNCATE:

  * a database UPGRADED through e15260c80e9d / a1b2c3d4e5f6 got them from those migrations;
  * a FRESH install (create_all at app start, then `alembic stamp head`) gets them from the
    models' after_create guards (core.database.guard_on_create) — but only since af132e7.

A database installed by the fresh-install procedure BEFORE af132e7 has neither: create_all made
both tables bare, `alembic stamp head` recorded d7e8f9a0b1c2, and nothing ever revisited them —
after_create fires only when create_all creates a table, never for one that exists, and
`alembic upgrade head` had nothing left to apply. This revision closes that gap, and repairs any
other drift, on every database that reaches it. For each table it:

  1. refuses (with the reason) if the table is missing — this is a repair, not an install;
  2. CREATE OR REPLACE the trigger function — restores the canonical body if it was altered;
  3. leaves the trigger alone if it is exactly right (statement level, BEFORE UPDATE OR DELETE
     OR TRUNCATE, enabled, calling that function); otherwise drops and recreates it — in this
     migration's transaction (PostgreSQL DDL is transactional), so no moment without a guard is
     ever visible, and never a duplicate (one trigger, the canonical name);
  4. notification_audit only, as e15260c80e9d did: best-effort REVOKE of UPDATE/DELETE/TRUNCATE
     from the connecting role (the trigger remains the hard guarantee).

Rows are never read, rewritten or rebuilt: only the function and trigger objects change.

The SQL is inlined (a migration must not import application code) and is byte-for-byte the SQL
of the models' after_create guards (models/insar_link.py _AUDIT_APPEND_ONLY_SQL, models/billing.py
_LEDGER_APPEND_ONLY_SQL); tests/postgres/test_append_only_lifecycle.py asserts the equality and
that fresh, repaired and upgraded databases end with identical trigger definitions and bodies.

DOWNGRADE DELIBERATELY RETAINS THE PROTECTIONS. Downgrading below this revision changes nothing:
the triggers predate it on every correctly built database, the previous application version
never UPDATEs or DELETEs these tables, and removing them would make legal and financial records
mutable while the rows remain. (Downgrading below e15260c80e9d / a1b2c3d4e5f6 drops the tables
themselves, as those migrations always have.) To remove a guard, a DBA must do so explicitly.

Not a guard against the table OWNER or a superuser: either can disable or drop a trigger. The
guarantee holds for any role that does not own the tables (see ci/VERIFICATION.md, follow-up of
2026-11-06, "Privilege review").

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-11-06

"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e8f9a0b1c2d3'
down_revision: Union[str, Sequence[str], None] = 'd7e8f9a0b1c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

# pg_trigger.tgtype of "FOR EACH STATEMENT, BEFORE UPDATE OR DELETE OR TRUNCATE":
# BEFORE (2) | DELETE (8) | UPDATE (16) | TRUNCATE (32); ROW (1) and INSERT (4) unset.
_GUARD_TGTYPE = 2 | 8 | 16 | 32
# 'O' fires normally, 'A' always (even in replica mode). 'D' (disabled) and 'R' (replica only)
# do not protect ordinary sessions and are repaired.
_ENABLED = ("O", "A")

# ---- verbatim copies of the models' after_create SQL (see the module docstring) -----------------
_AUDIT_SQL = (
    """
        CREATE OR REPLACE FUNCTION notification_audit_append_only()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION
                'notification_audit is append-only: % is not permitted (legal audit chain)',
                TG_OP;
        END;
        $$ LANGUAGE plpgsql;
    """,
    """
        CREATE TRIGGER trg_notification_audit_no_update
        BEFORE UPDATE OR DELETE OR TRUNCATE ON notification_audit
        FOR EACH STATEMENT EXECUTE FUNCTION notification_audit_append_only();
    """,
    # Best-effort REVOKE, exactly as the migration: the trigger is the hard guarantee.
    """
        DO $$
        BEGIN
            EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON notification_audit FROM %I', current_user);
        EXCEPTION WHEN OTHERS THEN
            NULL;  -- privilege model varies by deployment; the trigger still enforces it
        END $$;
    """,
)

_LEDGER_SQL = (
    """
        CREATE OR REPLACE FUNCTION payment_ledger_append_only()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'payment_ledger is append-only (no % allowed)', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """,
    """
        CREATE TRIGGER trg_payment_ledger_no_update
        BEFORE UPDATE OR DELETE OR TRUNCATE ON payment_ledger
        FOR EACH STATEMENT EXECUTE FUNCTION payment_ledger_append_only();
        """,
)

# table → (trigger name, function name, function SQL, trigger SQL, extra statements)
GUARDS = {
    "notification_audit": ("trg_notification_audit_no_update", "notification_audit_append_only",
                           _AUDIT_SQL[0], _AUDIT_SQL[1], _AUDIT_SQL[2:]),
    "payment_ledger": ("trg_payment_ledger_no_update", "payment_ledger_append_only",
                       _LEDGER_SQL[0], _LEDGER_SQL[1], ()),
}


def _trigger_is_correct(bind, table: str, trigger: str, function: str) -> bool:
    row = bind.execute(sa.text(
        "SELECT t.tgtype, t.tgenabled, t.tgfoid = to_regprocedure(:fn) AS right_function "
        "FROM pg_trigger t WHERE t.tgrelid = to_regclass(:tbl) AND t.tgname = :trg AND NOT t.tgisinternal"
    ), {"fn": f"{function}()", "tbl": table, "trg": trigger}).first()
    return (row is not None and row.tgtype == _GUARD_TGTYPE and row.tgenabled in _ENABLED
            and bool(row.right_function))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return              # the guards are PostgreSQL triggers (as in e15260c80e9d / a1b2c3d4e5f6)
    missing = [t for t in GUARDS
               if bind.execute(sa.text("SELECT to_regclass(:t)"), {"t": t}).scalar() is None]
    if missing:
        raise RuntimeError(
            f"append-only guards: table(s) {', '.join(missing)} do not exist. This revision repairs "
            "the guards of an existing Weespas database; it does not create tables. A fresh install "
            "is `create_tables()` (application start) followed by `alembic stamp head`.")
    for table, (trigger, function, function_sql, trigger_sql, extra) in GUARDS.items():
        op.execute(function_sql)
        if _trigger_is_correct(bind, table, trigger, function):
            log.info("append-only guard on %s: present and correct", table)
        else:
            op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
            op.execute(trigger_sql)
            log.warning("append-only guard on %s: was missing or wrong — installed", table)
        for stmt in extra:
            op.execute(stmt)


def downgrade() -> None:
    # Deliberately retains the guards (see the module docstring): nothing is removed.
    log.warning("downgrade below e8f9a0b1c2d3: the append-only guards on notification_audit and "
                "payment_ledger are RETAINED (removing them would make existing audit and ledger "
                "rows mutable). Drop them explicitly as a DBA if that is really intended.")
