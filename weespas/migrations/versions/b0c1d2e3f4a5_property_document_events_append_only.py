"""append-only guard on property_document_events (the document availability history)

`property_document_events` is the authoritative history from which a document's availability to
users is computed (services/property_document_service.availability) and on which the six-month
floor-plan rule decides a deletion (services/property_document_tasks). Revision a0b1c2d3e4f5 created
the table with the INSERT-only rule enforced by the application alone: any credential holding
UPDATE / DELETE on it could rewrite the history. From this revision PostgreSQL enforces it, with the
mechanism of the other append-only tables (notification_audit, payment_ledger):

  * trg_property_document_events_no_update    BEFORE UPDATE OR DELETE, FOR EACH ROW
  * trg_property_document_events_no_truncate  BEFORE TRUNCATE, FOR EACH STATEMENT
  * both call property_document_events_append_only(), which raises.

Why a ROW trigger here, where the two older guards are statement-level: this table has two foreign
keys with a referential action, and PostgreSQL runs a referential action as an ordinary statement on
the referencing table — once per deleted parent row, even when no row references it:

  * actor_user_id → users.id ON DELETE SET NULL. Erasing a user account issues
    `UPDATE property_document_events SET actor_user_id = NULL WHERE actor_user_id = …`. A
    statement-level guard would refuse EVERY account deletion (measured on PostgreSQL 14: the guard
    fires for a statement that matches no row). The row trigger does not fire when nothing matches,
    and it lets exactly this one change through: `actor_user_id` going from a value to NULL with
    every other column unchanged — the existing account-erasure behaviour of the schema. Nothing the
    availability is computed from (document, event type, visibility, listing state, time) can change.
  * document_id → property_documents.id ON DELETE CASCADE. No application path deletes a
    `property_documents` row (an owner's delete and the retention job remove the FILE and keep the
    row: docs/privacy/retention-schedule.md R-13, "the row and its history kept as the record").
    A hard delete of a document row — or of its listing, which cascades to it — is now REFUSED by
    this guard while the document has history, instead of silently erasing that history. The foreign
    key itself is unchanged.

The runtime roles additionally lose UPDATE / DELETE / TRUNCATE on the table (RoleModel.append_only in
ops/db/privileges.py; db_migrate re-applies the grants after every migration), and the two triggers
are guards of that model: production start-up, `db_migrate status` and the preflight refuse a
database where one is missing, disabled or altered.

For each trigger this revision (the procedure of e8f9a0b1c2d3):
  1. refuses, with the reason, if the table is missing — a repair, not an install;
  2. CREATE OR REPLACE the function — restores the canonical body if it was altered;
  3. leaves the trigger alone if it is exactly right; otherwise drops and recreates it in this
     migration's transaction (no moment without a guard is visible, never a duplicate).
Rows are never read, rewritten or rebuilt.

The SQL is inlined (a migration must not import application code) and is byte-for-byte the SQL of
the model's after_create guard (models/property_document.py _EVENTS_APPEND_ONLY_SQL), which a fresh
install (create_all + `alembic stamp head`) runs; tests/postgres/test_property_document_events_guard.py
asserts the equality and that a fresh and an upgraded database end with identical definitions.

DOWNGRADE DELIBERATELY RETAINS THE PROTECTION, as e8f9a0b1c2d3 does: the previous application
version never updates or deletes these rows, and removing the guard would make the availability
history mutable while the rows remain. Downgrading below a0b1c2d3e4f5 drops the table itself (and
with it the triggers); the function is dropped there.

Not a guard against the table OWNER or a superuser: either can disable or drop a trigger. Under the
separated role model no serving process is either (ops/db/privileges.py).

Revision ID: b0c1d2e3f4a5
Revises: a0b1c2d3e4f5
Create Date: 2026-12-02
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b0c1d2e3f4a5'
down_revision: Union[str, Sequence[str], None] = 'a0b1c2d3e4f5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

TABLE = "property_document_events"
FUNCTION = "property_document_events_append_only"
# pg_trigger.tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
_ROW_BEFORE_UPDATE_DELETE = 1 | 2 | 8 | 16
_STATEMENT_BEFORE_TRUNCATE = 2 | 32
# 'O' fires normally, 'A' always. 'D' (disabled) and 'R' (replica only) do not protect ordinary sessions.
_ENABLED = ("O", "A")

# ---- verbatim copy of the model's after_create SQL (see the module docstring) -------------------
_EVENTS_SQL = (
    """
        CREATE OR REPLACE FUNCTION property_document_events_append_only()
        RETURNS trigger AS $$
        BEGIN
            IF TG_LEVEL = 'ROW' AND TG_OP = 'UPDATE' THEN
                -- The one permitted change: the actor reference is cleared when that user account
                -- is erased (the foreign key's ON DELETE SET NULL). Every other column is unchanged.
                IF OLD.actor_user_id IS NOT NULL AND NEW.actor_user_id IS NULL
                   AND (to_jsonb(NEW) - 'actor_user_id') = (to_jsonb(OLD) - 'actor_user_id') THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION
                'property_document_events is append-only: % is not permitted (document availability history)',
                TG_OP;
        END;
        $$ LANGUAGE plpgsql;
    """,
    """
        CREATE TRIGGER trg_property_document_events_no_update
        BEFORE UPDATE OR DELETE ON property_document_events
        FOR EACH ROW EXECUTE FUNCTION property_document_events_append_only();
    """,
    """
        CREATE TRIGGER trg_property_document_events_no_truncate
        BEFORE TRUNCATE ON property_document_events
        FOR EACH STATEMENT EXECUTE FUNCTION property_document_events_append_only();
    """,
)

# trigger name → (pg_trigger.tgtype it must have, the SQL that creates it)
TRIGGERS = {
    "trg_property_document_events_no_update": (_ROW_BEFORE_UPDATE_DELETE, _EVENTS_SQL[1]),
    "trg_property_document_events_no_truncate": (_STATEMENT_BEFORE_TRUNCATE, _EVENTS_SQL[2]),
}


def _trigger_is_correct(bind, trigger: str, tgtype: int) -> bool:
    row = bind.execute(sa.text(
        "SELECT t.tgtype, t.tgenabled, t.tgfoid = to_regprocedure(:fn) AS right_function "
        "FROM pg_trigger t WHERE t.tgrelid = to_regclass(:tbl) AND t.tgname = :trg AND NOT t.tgisinternal"
    ), {"fn": f"{FUNCTION}()", "tbl": TABLE, "trg": trigger}).first()
    return (row is not None and row.tgtype == tgtype and row.tgenabled in _ENABLED
            and bool(row.right_function))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return              # the guard is a PostgreSQL trigger (as in e8f9a0b1c2d3)
    if bind.execute(sa.text("SELECT to_regclass(:t)"), {"t": TABLE}).scalar() is None:
        raise RuntimeError(
            f"append-only guard: table {TABLE} does not exist. This revision guards the table that "
            "a0b1c2d3e4f5 creates; it does not create it. A fresh install is `create_tables()` "
            "(application start) followed by `alembic stamp head`.")
    op.execute(_EVENTS_SQL[0])
    for trigger, (tgtype, trigger_sql) in TRIGGERS.items():
        if _trigger_is_correct(bind, trigger, tgtype):
            log.info("document-history guard %s on %s: already canonical", trigger, TABLE)
        else:
            op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {TABLE}")
            op.execute(trigger_sql)
            log.warning("document-history guard %s on %s: absent or not canonical — (re)created", trigger, TABLE)


def downgrade() -> None:
    # Deliberately retains the guard (see the module docstring): nothing is removed.
    log.warning("downgrade below b0c1d2e3f4a5: the append-only guard on property_document_events is "
                "RETAINED (removing it would make the existing availability history mutable). "
                "Drop it explicitly as a DBA if that is really intended.")
