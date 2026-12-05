"""row-level security on the property documents, their history and a new access log

Before this revision a document's visibility (public / private / interested users only) was enforced by
the application alone: every Weespas runtime credential could read every row of `property_documents`
— private and interested-only documents included, with their storage key and original file name — and
the whole availability history, by plain SQL. From this revision PostgreSQL enforces it
(models/property_document_security.py holds the one definition and explains the rules):

  * property_document_access_log (NEW table): one row per access decision or document action — list,
    download, owner route, upload, change of sharing, delete, retention reminder / deletion — allowed
    or refused, with the principal kind, the signed-in account id, the ids requested, a short code and
    the DATABASE time. Append-only (row guard + TRUNCATE guard, the property_document_events pattern;
    account erasure clears the actor reference). No file name, title, storage key or IP address.
  * ENABLE + FORCE ROW LEVEL SECURITY on property_documents, property_document_events and the access
    log, with policies driven by a transaction-local principal (weespas.doc_* settings) that the
    application sets at every transaction begin (core/db_context.py). Missing / malformed / unknown
    principal: no row. Each principal is bound to the credential allowed to use it.
  * trg_property_documents_guard (BEFORE UPDATE, per row): what was uploaded never changes, a deleted
    document is final, the retention job never changes a sharing choice, and a six-month deletion
    happens only when the DATABASE clock and the stored history say it is due (R-13).
  * the helper functions are plain SQL / plpgsql, NOT SECURITY DEFINER (no path around a policy).

The runtime grants are unchanged in kind (db_migrate re-applies the role model after every migration:
the access log is append-only, and the three relations are `restricted_read` — the session-authority
credential no longer holds SELECT on them). The objects are guards / readiness checks of the role
model (ops/db/privileges.py WEESPAS, WEESPAS_ROW_SECURITY): production start-up, `db_migrate status`
and the audit refuse a database where one is missing, disabled or not forced.

Idempotent and a repair: the table is created only when absent (a create_all may have made it), every
function is CREATE OR REPLACE (a helper made SECURITY DEFINER is put back), every trigger / policy is
dropped and recreated in this transaction (never a visible moment without it), row security is enabled and
forced again, and ANY other policy on the three relations is dropped (permissive policies are OR-ed: an
extra one could only widen access). Rows are never read or rewritten. The SQL is inlined (a migration must not import
application code) and is byte-for-byte the SQL of the model module, which a fresh install runs;
tests/postgres/test_property_document_row_security.py asserts the equality and that a fresh and an
upgraded database end with identical definitions.

DOWNGRADE DELIBERATELY RETAINS THE PROTECTION, as b0c1d2e3f4a5 and e8f9a0b1c2d3 do: the policies, the
guards, the functions and the access log (its rows are records) stay, and a warning is logged.
Consequence: the previous release, which sets no principal, can neither read nor write documents on a
downgraded database (fail closed — documents unavailable, never exposed) until the database is
upgraded again (this revision is idempotent). A DBA who really intends to restore the previous
release's document function must remove the policies explicitly (`ALTER TABLE … NO FORCE / DISABLE ROW
LEVEL SECURITY`), which reopens the direct-read gap this revision closes. Downgrading below
a0b1c2d3e4f5 drops the document tables themselves (their policies and triggers go with them).

Revision ID: c1d2e3f4a5b6
Revises: b0c1d2e3f4a5
Create Date: 2026-12-05
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c1d2e3f4a5b6'
down_revision: Union[str, Sequence[str], None] = 'b0c1d2e3f4a5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

ACCESS_LOG = "property_document_access_log"
ACCESS_LOG_FUNCTION = "property_document_access_log_append_only"
_ROW_BEFORE_UPDATE_DELETE = 1 | 2 | 8 | 16
_STATEMENT_BEFORE_TRUNCATE = 2 | 32
_ENABLED = ("O", "A")

# ---- verbatim copies of models/property_document_security.py (see the module docstring) ----------
ACCESS_LOG_APPEND_ONLY_SQL = (
    """
        CREATE OR REPLACE FUNCTION property_document_access_log_append_only()
        RETURNS trigger AS $$
        BEGIN
            IF TG_LEVEL = 'ROW' AND TG_OP = 'UPDATE' THEN
                IF OLD.actor_user_id IS NOT NULL AND NEW.actor_user_id IS NULL
                   AND (to_jsonb(NEW) - 'actor_user_id') = (to_jsonb(OLD) - 'actor_user_id') THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION
                'property_document_access_log is append-only: % is not permitted (document access record)',
                TG_OP;
        END;
        $$ LANGUAGE plpgsql;
    """,
    """
        CREATE TRIGGER trg_property_document_access_log_no_update
        BEFORE UPDATE OR DELETE ON property_document_access_log
        FOR EACH ROW EXECUTE FUNCTION property_document_access_log_append_only();
    """,
    """
        CREATE TRIGGER trg_property_document_access_log_no_truncate
        BEFORE TRUNCATE ON property_document_access_log
        FOR EACH STATEMENT EXECUTE FUNCTION property_document_access_log_append_only();
    """,
)

ROW_SECURITY_SQL = (
    # -- who is asking ------------------------------------------------------------------------------
    # PL/pgSQL, not SQL: a non-inlined SQL function is planned again in every query that calls it
    # (measured: 1.5 - 6.5 ms per call); PL/pgSQL keeps its plans for the life of the connection.
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_runtime_role(p_kind text) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    owner_name text;
BEGIN
    SELECT pg_get_userbyid(c.relowner)::text INTO owner_name
      FROM pg_class c WHERE c.oid = to_regclass('public.property_documents');
    IF owner_name LIKE '%weespas\_owner' AND p_kind IN ('app', 'worker') THEN
        RETURN left(owner_name, length(owner_name) - length('weespas_owner')) || 'weespas_' || p_kind;
    END IF;
    RETURN NULL;
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_is_table_owner() RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    RETURN coalesce((SELECT pg_get_userbyid(c.relowner) = current_user
                       FROM pg_class c WHERE c.oid = to_regclass('public.property_documents')), false);
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_principal() RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    k text := coalesce(current_setting('weespas.doc_principal', true), '');
    u text := coalesce(current_setting('weespas.doc_user', true), '');
    l text := coalesce(current_setting('weespas.doc_unlocked', true), '');
    p text := coalesce(current_setting('weespas.doc_listing', true), '');
    me text := current_user::text;
BEGIN
    IF k = 'public' AND u = '' AND l = '' AND p = '' AND me = weespas_doc_runtime_role('app') THEN
        RETURN 'public';
    ELSIF k = 'user' AND p = '' AND u ~ '^[A-Za-z0-9_-]{1,64}$'
          AND (l = '' OR l ~ '^[A-Za-z0-9_-]{1,64}(,[A-Za-z0-9_-]{1,64}){0,49}$')
          AND me = weespas_doc_runtime_role('app')
          AND EXISTS (SELECT 1 FROM users a WHERE a.id = u AND a.is_active IS TRUE) THEN
        RETURN 'user';
    ELSIF k = 'retention' AND u = '' AND l = '' AND p = '' AND me = weespas_doc_runtime_role('worker') THEN
        RETURN 'retention';
    ELSIF k = 'listing_state' AND u = '' AND l = '' AND p ~ '^[A-Za-z0-9_-]{1,64}$'
          AND me IN (weespas_doc_runtime_role('app'), weespas_doc_runtime_role('worker'))
          AND EXISTS (SELECT 1 FROM properties x WHERE x.id = p) THEN
        RETURN 'listing_state';
    END IF;
    RETURN NULL;
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_user() RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    IF weespas_doc_principal() = 'user' THEN
        RETURN current_setting('weespas.doc_user', true);
    END IF;
    RETURN NULL;
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_unlocked() RETURNS text[]
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    IF weespas_doc_principal() = 'user' AND coalesce(current_setting('weespas.doc_unlocked', true), '') <> '' THEN
        RETURN string_to_array(current_setting('weespas.doc_unlocked', true), ',');
    END IF;
    RETURN ARRAY[]::text[];
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_listing() RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    IF weespas_doc_principal() = 'listing_state' THEN
        RETURN current_setting('weespas.doc_listing', true);
    END IF;
    RETURN NULL;
END;
$$;
""",
    # -- the access rule ------------------------------------------------------------------------------
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_owns_listing(p_listing text, p_account text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    RETURN p_account IS NOT NULL AND EXISTS (
        SELECT 1 FROM properties l JOIN users a ON a.agent_id = l.agent_id
         WHERE l.id = p_listing AND a.id = p_account);
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_shared(p_listing text, p_visibility text, p_deleted_at timestamptz,
                                              p_principal text, p_account text, p_unlocked text[])
    RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    IF p_principal IS NULL OR p_principal NOT IN ('public', 'user') OR p_deleted_at IS NOT NULL
       OR p_visibility NOT IN ('public', 'interested') THEN
        RETURN false;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM properties l WHERE l.id = p_listing AND l.is_active IS TRUE) THEN
        RETURN false;
    END IF;
    IF p_visibility = 'public' THEN
        RETURN true;
    END IF;
    RETURN p_principal = 'user' AND p_account IS NOT NULL
       AND (p_listing = ANY (coalesce(p_unlocked, ARRAY[]::text[]))
            OR EXISTS (SELECT 1 FROM favorites f WHERE f.user_id = p_account AND f.property_id = p_listing));
END;
$$;
""",
    # -- R-13 by the database clock: the six months have ended and the floor plan was never available --
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_retention_due(p_document text, p_uploaded_at timestamptz,
                                                     p_deleted_at timestamptz)
    RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
    WITH bounds AS (
        SELECT ((p_uploaded_at AT TIME ZONE 'UTC') + interval '6 months') AT TIME ZONE 'UTC' AS window_end
    ), history AS (
        SELECT e.effective_at, e.event_type, e.visibility, e.listing_active,
               lead(e.effective_at) OVER (ORDER BY e.effective_at, e.id) AS next_at
          FROM property_document_events e
         WHERE e.document_id = p_document
    )
    SELECT statement_timestamp() >= b.window_end
       AND p_deleted_at >= b.window_end
       AND p_deleted_at <= statement_timestamp() + interval '5 minutes'
       AND EXISTS (SELECT 1 FROM history)
       AND NOT EXISTS (
           SELECT 1 FROM history h
            WHERE h.event_type <> 'deleted'
              AND h.visibility IN ('public', 'interested')
              AND h.listing_active IS TRUE
              AND least(coalesce(h.next_at, b.window_end), b.window_end)
                  > greatest(h.effective_at, p_uploaded_at))
      FROM bounds b
$$;
""",
    # -- the document row guard -------------------------------------------------------------------------
    r"""
CREATE OR REPLACE FUNCTION property_documents_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    who text := weespas_doc_principal();
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.property_id IS DISTINCT FROM OLD.property_id
       OR NEW.kind IS DISTINCT FROM OLD.kind OR NEW.mime_type IS DISTINCT FROM OLD.mime_type
       OR NEW.file_size IS DISTINCT FROM OLD.file_size OR NEW.sha256 IS DISTINCT FROM OLD.sha256
       OR NEW.uploaded_at IS DISTINCT FROM OLD.uploaded_at
       OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
       OR (NEW.uploaded_by_user_id IS DISTINCT FROM OLD.uploaded_by_user_id
           AND NEW.uploaded_by_user_id IS NOT NULL) THEN
        RAISE EXCEPTION 'property_documents: what was uploaded cannot change';
    END IF;
    IF OLD.deleted_at IS NOT NULL THEN
        -- Final. The one permitted change: the uploader reference cleared on account erasure.
        IF (to_jsonb(NEW) - 'uploaded_by_user_id') <> (to_jsonb(OLD) - 'uploaded_by_user_id') THEN
            RAISE EXCEPTION 'property_documents: a deleted document is final';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.visibility NOT IN ('public', 'private', 'interested') THEN
        RAISE EXCEPTION 'property_documents: unknown visibility';
    END IF;
    IF NEW.deleted_at IS NULL THEN
        IF NEW.deletion_reason IS NOT NULL OR NEW.storage_key IS DISTINCT FROM OLD.storage_key THEN
            RAISE EXCEPTION 'property_documents: the file reference changes only when the document is deleted';
        END IF;
    ELSE
        IF NEW.storage_key IS NOT NULL THEN
            RAISE EXCEPTION 'property_documents: a deleted document keeps no file reference';
        END IF;
        IF NEW.deletion_reason = 'owner_request' THEN
            IF who IS DISTINCT FROM 'user' AND NOT weespas_doc_is_table_owner() THEN
                RAISE EXCEPTION 'property_documents: only the listing owner deletes a document on request';
            END IF;
        ELSIF NEW.deletion_reason = 'never_available_6_months' THEN
            IF NEW.kind <> 'floor_plan'
               OR NOT coalesce(weespas_doc_retention_due(OLD.id, OLD.uploaded_at, NEW.deleted_at), false) THEN
                RAISE EXCEPTION 'property_documents: not due for deletion under the six-month floor-plan rule';
            END IF;
        ELSE
            RAISE EXCEPTION 'property_documents: unknown deletion reason';
        END IF;
    END IF;
    IF who = 'retention' AND (NEW.visibility IS DISTINCT FROM OLD.visibility
                              OR NEW.title IS DISTINCT FROM OLD.title) THEN
        RAISE EXCEPTION 'property_documents: the retention job never changes a sharing choice';
    END IF;
    IF who = 'user' AND (NEW.availability_warning_sent_at IS DISTINCT FROM OLD.availability_warning_sent_at
                         OR NEW.deletion_warning_sent_at IS DISTINCT FROM OLD.deletion_warning_sent_at
                         OR NEW.expectation_unmet_notified_at IS DISTINCT FROM OLD.expectation_unmet_notified_at) THEN
        RAISE EXCEPTION 'property_documents: reminders are recorded by the retention job only';
    END IF;
    RETURN NEW;
END;
$$;
""",
    "DROP TRIGGER IF EXISTS trg_property_documents_guard ON property_documents",
    """
CREATE TRIGGER trg_property_documents_guard
    BEFORE UPDATE ON property_documents
    FOR EACH ROW EXECUTE FUNCTION property_documents_guard()
""",
    # -- no policy but these: permissive policies are OR-ed, so any other one could only widen access --
    r"""
DO $$
DECLARE
    p record;
BEGIN
    FOR p IN SELECT pol.polname, pol.polrelid::regclass::text AS rel FROM pg_policy pol
              WHERE pol.polrelid IN ('public.property_documents'::regclass, 'public.property_document_events'::regclass,
                                     'public.property_document_access_log'::regclass)
                AND pol.polname NOT IN ('pd_read', 'pd_create', 'pd_change', 'pd_remove', 'pde_read', 'pde_append',
                                        'pde_owner_change', 'pde_owner_remove', 'pdal_read', 'pdal_append',
                                        'pdal_owner_change', 'pdal_owner_remove')
    LOOP
        EXECUTE format('DROP POLICY %I ON %s', p.polname, p.rel);
    END LOOP;
END
$$;
""",
    # -- property_documents -------------------------------------------------------------------------
    "ALTER TABLE property_documents ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE property_documents FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS pd_read ON property_documents",
    """
CREATE POLICY pd_read ON property_documents FOR SELECT USING (
    (SELECT weespas_doc_is_table_owner())
    OR weespas_doc_owns_listing(property_id, (SELECT weespas_doc_user()))
    OR weespas_doc_shared(property_id, visibility, deleted_at, (SELECT weespas_doc_principal()),
                          (SELECT weespas_doc_user()), (SELECT weespas_doc_unlocked()))
    OR ((SELECT weespas_doc_principal()) = 'retention' AND kind = 'floor_plan'
        AND (deleted_at IS NULL OR deletion_reason = 'never_available_6_months'))
    OR ((SELECT weespas_doc_principal()) = 'listing_state' AND deleted_at IS NULL
        AND property_id = (SELECT weespas_doc_listing()))
)
""",
    "DROP POLICY IF EXISTS pd_create ON property_documents",
    """
CREATE POLICY pd_create ON property_documents FOR INSERT WITH CHECK (
    (SELECT weespas_doc_is_table_owner())
    OR (weespas_doc_owns_listing(property_id, (SELECT weespas_doc_user()))
        AND uploaded_by_user_id = (SELECT weespas_doc_user())
        AND deleted_at IS NULL AND deletion_reason IS NULL AND storage_key IS NOT NULL
        AND visibility IN ('public', 'private', 'interested')
        AND availability_warning_sent_at IS NULL AND deletion_warning_sent_at IS NULL
        AND expectation_unmet_notified_at IS NULL)
)
""",
    "DROP POLICY IF EXISTS pd_change ON property_documents",
    """
CREATE POLICY pd_change ON property_documents FOR UPDATE USING (
    (SELECT weespas_doc_is_table_owner())
    OR weespas_doc_owns_listing(property_id, (SELECT weespas_doc_user()))
    OR ((SELECT weespas_doc_principal()) = 'retention' AND kind = 'floor_plan' AND deleted_at IS NULL)
) WITH CHECK (
    (SELECT weespas_doc_is_table_owner())
    OR weespas_doc_owns_listing(property_id, (SELECT weespas_doc_user()))
    OR ((SELECT weespas_doc_principal()) = 'retention' AND kind = 'floor_plan')
)
""",
    "DROP POLICY IF EXISTS pd_remove ON property_documents",
    """
CREATE POLICY pd_remove ON property_documents FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))
""",
    # -- property_document_events -------------------------------------------------------------------
    "ALTER TABLE property_document_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE property_document_events FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS pde_read ON property_document_events",
    """
CREATE POLICY pde_read ON property_document_events FOR SELECT USING (
    (SELECT weespas_doc_is_table_owner())
    OR EXISTS (SELECT 1 FROM property_documents d
                WHERE d.id = property_document_events.document_id
                  AND (weespas_doc_owns_listing(d.property_id, (SELECT weespas_doc_user()))
                       OR (SELECT weespas_doc_principal()) IN ('retention', 'listing_state')))
)
""",
    "DROP POLICY IF EXISTS pde_append ON property_document_events",
    """
CREATE POLICY pde_append ON property_document_events FOR INSERT WITH CHECK (
    (SELECT weespas_doc_is_table_owner())
    OR EXISTS (
        SELECT 1 FROM property_documents d
         WHERE d.id = property_document_events.document_id
           AND d.visibility = property_document_events.visibility
           AND (
               (weespas_doc_owns_listing(d.property_id, (SELECT weespas_doc_user()))
                AND property_document_events.actor_user_id = (SELECT weespas_doc_user())
                AND property_document_events.listing_active = EXISTS (
                        SELECT 1 FROM properties l WHERE l.id = d.property_id AND l.is_active IS TRUE)
                AND ((property_document_events.event_type IN ('uploaded', 'visibility_changed')
                      AND property_document_events.acknowledged_consequences IS TRUE
                      AND property_document_events.detail IS NULL AND d.deleted_at IS NULL)
                     OR (property_document_events.event_type = 'deleted'
                         AND property_document_events.detail = 'owner_request'
                         AND d.deleted_at IS NOT NULL AND d.deletion_reason = 'owner_request')))
               OR ((SELECT weespas_doc_principal()) = 'retention'
                   AND property_document_events.event_type = 'deleted'
                   AND property_document_events.actor_user_id IS NULL
                   AND property_document_events.detail = 'never_available_6_months'
                   AND d.deleted_at IS NOT NULL AND d.deletion_reason = 'never_available_6_months')
               OR ((SELECT weespas_doc_principal()) = 'listing_state'
                   AND property_document_events.event_type IN ('listing_withdrawn', 'listing_reactivated')
                   AND property_document_events.listing_active
                       = (property_document_events.event_type = 'listing_reactivated')
                   AND property_document_events.actor_user_id IS NULL
                   AND property_document_events.acknowledged_consequences IS FALSE
                   AND property_document_events.detail IS NULL)))
)
""",
    # The table owner (migrations only) reaches the history for UPDATE / DELETE so that its append-only
    # guard — not an empty row set — is what refuses it, exactly as before row security (and the one
    # permitted change, clearing an erased account's actor reference, keeps working for it). The runtime
    # credentials hold no UPDATE / DELETE privilege on it at all.
    "DROP POLICY IF EXISTS pde_owner_change ON property_document_events",
    """
CREATE POLICY pde_owner_change ON property_document_events FOR UPDATE
    USING ((SELECT weespas_doc_is_table_owner())) WITH CHECK ((SELECT weespas_doc_is_table_owner()))
""",
    "DROP POLICY IF EXISTS pde_owner_remove ON property_document_events",
    """
CREATE POLICY pde_owner_remove ON property_document_events FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))
""",
    # -- property_document_access_log -----------------------------------------------------------------
    "ALTER TABLE property_document_access_log ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE property_document_access_log FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS pdal_read ON property_document_access_log",
    """
CREATE POLICY pdal_read ON property_document_access_log FOR SELECT USING ((SELECT weespas_doc_is_table_owner()))
""",
    "DROP POLICY IF EXISTS pdal_owner_change ON property_document_access_log",
    """
CREATE POLICY pdal_owner_change ON property_document_access_log FOR UPDATE
    USING ((SELECT weespas_doc_is_table_owner())) WITH CHECK ((SELECT weespas_doc_is_table_owner()))
""",
    "DROP POLICY IF EXISTS pdal_owner_remove ON property_document_access_log",
    """
CREATE POLICY pdal_owner_remove ON property_document_access_log FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))
""",
    "DROP POLICY IF EXISTS pdal_append ON property_document_access_log",
    """
CREATE POLICY pdal_append ON property_document_access_log FOR INSERT WITH CHECK (
    (SELECT weespas_doc_is_table_owner())
    OR (occurred_at = now()
        AND principal = (SELECT weespas_doc_principal())
        AND actor_user_id IS NOT DISTINCT FROM (SELECT weespas_doc_user()))
)
""",
)

ACCESS_LOG_TRIGGERS = {
    "trg_property_document_access_log_no_update": (_ROW_BEFORE_UPDATE_DELETE, ACCESS_LOG_APPEND_ONLY_SQL[1]),
    "trg_property_document_access_log_no_truncate": (_STATEMENT_BEFORE_TRUNCATE, ACCESS_LOG_APPEND_ONLY_SQL[2]),
}


def _trigger_is_correct(bind, trigger: str, tgtype: int) -> bool:
    row = bind.execute(sa.text(
        "SELECT t.tgtype, t.tgenabled, t.tgfoid = to_regprocedure(:fn) AS right_function "
        "FROM pg_trigger t WHERE t.tgrelid = to_regclass(:tbl) AND t.tgname = :trg AND NOT t.tgisinternal"
    ), {"fn": f"{ACCESS_LOG_FUNCTION}()", "tbl": ACCESS_LOG, "trg": trigger}).first()
    return (row is not None and row.tgtype == tgtype and row.tgenabled in _ENABLED
            and bool(row.right_function))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(ACCESS_LOG):
        op.create_table(
            'property_document_access_log',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
            sa.Column('principal', sa.String(length=16), nullable=False),
            sa.Column('actor_user_id', sa.String(), nullable=True),
            sa.Column('property_id', sa.String(length=64), nullable=True),
            sa.Column('document_id', sa.String(length=64), nullable=True),
            sa.Column('action', sa.String(length=40), nullable=False),
            sa.Column('outcome', sa.String(length=16), nullable=False),
            sa.Column('detail', sa.String(length=64), nullable=True),
            sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_property_document_access_log_document', ACCESS_LOG,
                        ['document_id', 'occurred_at'], unique=False)
        op.create_index('ix_property_document_access_log_property', ACCESS_LOG,
                        ['property_id', 'occurred_at'], unique=False)
    if bind.dialect.name != "postgresql":
        return              # triggers and row-level security are PostgreSQL's
    for table in ("property_documents", "property_document_events"):
        if bind.execute(sa.text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None:
            raise RuntimeError(
                f"document row security: table {table} does not exist. This revision protects the tables "
                "a0b1c2d3e4f5 creates; it does not create them.")
    op.execute(ACCESS_LOG_APPEND_ONLY_SQL[0])
    for trigger, (tgtype, trigger_sql) in ACCESS_LOG_TRIGGERS.items():
        if not _trigger_is_correct(bind, trigger, tgtype):
            op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {ACCESS_LOG}")
            op.execute(trigger_sql)
    for stmt in ROW_SECURITY_SQL:
        op.execute(stmt)
    log.info("document row security: installed on property_documents, property_document_events, %s", ACCESS_LOG)


def downgrade() -> None:
    # Deliberately retains everything (see the module docstring): nothing is removed.
    log.warning("downgrade below c1d2e3f4a5b6: row-level security on the property documents, their guards "
                "and the access log are RETAINED. The previous release sets no document principal, so it "
                "can neither read nor write documents (fail closed) until this revision is applied again. "
                "Removing the policies reopens the direct-read gap; do it explicitly as a DBA if intended.")
