"""authoritative session authorization — revocations enforced at commit, everywhere (M3)

Commerce and InSAR stop authorizing from the Redis copy of session state and ask the Weespas
session authority on every request (PE/SECURITY.md §11.12). This migration makes the database
able to carry that guarantee and retires the old path:

  1. Invariants (PostgreSQL triggers, models/auth_invariants.py): a revoked session stays
     revoked, a session never changes id or owner, users.auth_epoch never decreases. The
     authority's "revoked" answer is therefore permanent — no bug, retry or hand-written
     UPDATE can resurrect a session.
  2. Fence for the pre-M3 propagation: auth_store_state is cleared and every INSERT / UPDATE on
     it is refused. A pre-M3 Weespas worker still running during the rollout can then never
     re-create the Redis checkpoint, so a pre-M3 commerce / InSAR instance refuses every token
     (503) instead of trusting markers that may be stale. Run
     `python -m PE.weespas.scripts.revocation_status --fence-legacy-store` right after this
     migration to delete the checkpoint that is currently live (new Weespas processes also do it
     at startup).
  3. Revocation log: pending outbox events are marked published — there is nothing to deliver
     any more (enforcement is the authority's read of auth_sessions / users, which already
     reflects every one of them).

Additive and non-destructive: no table or column is dropped (the previous application version
still runs against this schema — fenced as above). Downgrade removes the triggers and the fence;
it does not "unpublish" events (the previous version would only republish tombstones).

Revision ID: d7e8f9a0b1c2
Revises: c5d6e7f8a9b0
Create Date: 2026-11-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7e8f9a0b1c2'
down_revision: Union[str, Sequence[str], None] = 'c5d6e7f8a9b0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Kept textually identical to models/auth_invariants.py (a test compares them): migrations must
# not import application code that may change after they are written.
_PG_FUNCTIONS = """
CREATE OR REPLACE FUNCTION pe_auth_sessions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id THEN
    RAISE EXCEPTION 'auth_sessions: a session never changes id or owner'
      USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
    RAISE EXCEPTION 'auth_sessions: a revoked session stays revoked'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION pe_users_auth_epoch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.auth_epoch IS NULL OR NEW.auth_epoch < OLD.auth_epoch THEN
    RAISE EXCEPTION 'users.auth_epoch only ever advances'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
"""

_PG_TRIGGERS = """
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'pe_auth_sessions_guard') THEN
    CREATE TRIGGER pe_auth_sessions_guard BEFORE UPDATE ON auth_sessions
      FOR EACH ROW EXECUTE FUNCTION pe_auth_sessions_guard();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'pe_users_auth_epoch_guard') THEN
    CREATE TRIGGER pe_users_auth_epoch_guard BEFORE UPDATE OF auth_epoch ON users
      FOR EACH ROW EXECUTE FUNCTION pe_users_auth_epoch_guard();
  END IF;
END $$;
"""

_PG_FENCE = """
CREATE OR REPLACE FUNCTION pe_legacy_auth_store_retired() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'auth_store_state is retired (M3): commerce / InSAR authorize from the session '
                  'authority; the pre-M3 Redis checkpoint must not be re-created'
    USING ERRCODE = 'object_not_in_prerequisite_state';
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'pe_legacy_auth_store_retired') THEN
    CREATE TRIGGER pe_legacy_auth_store_retired BEFORE INSERT OR UPDATE ON auth_store_state
      FOR EACH ROW EXECUTE FUNCTION pe_legacy_auth_store_retired();
  END IF;
END $$;
"""

_SQLITE_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS pe_auth_sessions_identity BEFORE UPDATE ON auth_sessions
       WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id
       BEGIN SELECT RAISE(ABORT, 'auth_sessions: a session never changes id or owner'); END""",
    """CREATE TRIGGER IF NOT EXISTS pe_auth_sessions_guard BEFORE UPDATE OF revoked_at ON auth_sessions
       WHEN OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at
       BEGIN SELECT RAISE(ABORT, 'auth_sessions: a revoked session stays revoked'); END""",
    """CREATE TRIGGER IF NOT EXISTS pe_users_auth_epoch_guard BEFORE UPDATE OF auth_epoch ON users
       WHEN NEW.auth_epoch IS NULL OR NEW.auth_epoch < OLD.auth_epoch
       BEGIN SELECT RAISE(ABORT, 'users.auth_epoch only ever advances'); END""",
)


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if bind.dialect.name == "postgresql":
        op.execute(sa.text(_PG_FUNCTIONS))
        op.execute(sa.text(_PG_TRIGGERS))
    elif bind.dialect.name == "sqlite":
        for stmt in _SQLITE_TRIGGERS:
            op.execute(sa.text(stmt))

    if insp.has_table("auth_store_state"):
        # Forget the trusted incarnation, THEN refuse every write: a pre-M3 worker sees no
        # trusted store, tries to recover, and its recovery's write is refused — it never
        # vouches for the store again.
        op.execute(sa.text("UPDATE auth_store_state SET incarnation = NULL"))
        if bind.dialect.name == "postgresql":
            op.execute(sa.text(_PG_FENCE))

    if insp.has_table("auth_revocation_events"):
        op.execute(sa.text(
            "UPDATE auth_revocation_events SET published_at = CURRENT_TIMESTAMP, "
            "locked_by = NULL, locked_until = NULL "
            "WHERE published_at IS NULL"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP TRIGGER IF EXISTS pe_legacy_auth_store_retired ON auth_store_state"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS pe_legacy_auth_store_retired()"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS pe_auth_sessions_guard ON auth_sessions"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS pe_users_auth_epoch_guard ON users"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS pe_auth_sessions_guard()"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS pe_users_auth_epoch_guard()"))
    elif bind.dialect.name == "sqlite":
        for name in ("pe_auth_sessions_identity", "pe_auth_sessions_guard", "pe_users_auth_epoch_guard"):
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name}"))
