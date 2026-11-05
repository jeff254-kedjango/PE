"""Database-enforced invariants the session authority relies on (services/session_authority.py).

Every authorization decision reads `auth_sessions.revoked_at` and `users.auth_epoch` from the
primary. That is only a guarantee if a revocation, once committed, can never be undone — not by
a bug, a retry, a concurrent sign-in, or a hand-written UPDATE. So the database refuses:

  * clearing or moving `auth_sessions.revoked_at` once set (a revoked session stays revoked);
  * changing a session's `id` or `user_id` (a session never moves to another account);
  * lowering `users.auth_epoch` (or setting it NULL) — it only ever advances.

Installed by migration d7e8f9a0b1c2 on an existing database and by `create_all` (tests, a fresh
database, the local stacks) through the metadata hook below — the same SQL either way, and
idempotent, so running both is harmless.
"""
from sqlalchemy import event, inspect

PG_FUNCTIONS = """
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

# Created only when missing: no lock on the tables at every application start.
PG_TRIGGERS = """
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

SQLITE_TRIGGERS = (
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


def apply(connection) -> None:
    """Install the invariants on `connection`'s database (idempotent). A no-op until both
    tables exist (a partial create_all, e.g. a test building a legacy schema)."""
    insp = inspect(connection)
    if not (insp.has_table("users") and insp.has_table("auth_sessions")):
        return
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(PG_FUNCTIONS)
        connection.exec_driver_sql(PG_TRIGGERS)
    elif connection.dialect.name == "sqlite":
        for stmt in SQLITE_TRIGGERS:
            connection.exec_driver_sql(stmt)


def install(metadata) -> None:
    """Attach the invariants to every `create_all` of `metadata` (after its tables exist)."""
    event.listen(metadata, "after_create", lambda _target, connection, **_kw: apply(connection))
