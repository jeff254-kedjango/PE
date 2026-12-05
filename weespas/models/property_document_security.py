"""Property documents — the DATABASE boundary (PostgreSQL row-level security), and the access log.

Until revision c1d2e3f4a5b6 a document's visibility was enforced by the application alone: every
Weespas runtime credential (`weespas_app`, `weespas_worker`, `weespas_authority`) could read every
row of `property_documents` — private and interested-only ones included, with their storage key and
original file name — by plain SQL. From this revision PostgreSQL decides which rows a statement can
see or write, from a TRANSACTION-LOCAL principal the application sets at every transaction begin
(core/db_context.py, from the authenticated server-side user — never from request data).

Relations covered (ENABLE + FORCE ROW LEVEL SECURITY; FORCE binds the table owner too):

  * property_documents             the documents: title, file name, storage key, visibility, deletion
  * property_document_events       their availability history (visibility over time, actors)
  * property_document_access_log   who accessed / was refused / uploaded / changed / was reminded (new)

The principal (custom settings, set with set_config(..., true) — they vanish at COMMIT / ROLLBACK, so
a pooled connection never carries one into the next transaction):

  weespas.doc_principal  public | user | retention | listing_state     anything else: no access
  weespas.doc_user       the signed-in account id (user only)
  weespas.doc_unlocked   listing ids the server verified as location-unlocked for that account in
                         this request (user only; the unlock lives in Redis, which the database
                         cannot read — see "what the database does not decide" below)
  weespas.doc_listing    the listing whose withdrawal / reactivation is being recorded (listing_state)

Each principal is bound to the database credential allowed to use it — `public` / `user`: the API
role; `retention`: the worker role; `listing_state`: the API or the worker role — derived from the
table owner's name under the role model's naming (ops/db/privileges.py: `<prefix>weespas_owner` owns,
`<prefix>weespas_app` / `<prefix>weespas_worker` serve). A missing, empty, malformed or unknown
principal, an unknown or inactive account, or a principal used by the wrong credential matches NOTHING
(fail closed). No principal exists for staff or administrators: their role plays no part (no bypass).

What each principal sees (policy `pd_read`; the others restrict writes in the same terms):

  public          documents that are `public`, not deleted, on an ACTIVE listing
  user            the above; `interested` ones of active listings the account saved (favorites) or has
                  a verified unlock for; and EVERYTHING of the listings whose owning agent the account
                  is (private, deleted, withdrawn listings included) — the listing-owning agent is the
                  building's official person in charge (docs/privacy/README.md §2.3)
  retention       floor plans that are not deleted (and those it deleted itself): the six-month rule
  listing_state   the non-deleted documents of the one listing named, to append the withdrawal /
                  reactivation event to their history
  table owner     everything (migrations only: the owner is NOLOGIN, reached only by the migrator's
                  SET ROLE; it can switch row security off anyway, so this grants nothing new)

Writes the database itself refuses, whatever the application does:
  * a document row is inserted only by the owner of its listing, as its uploader, not deleted;
  * a history row is inserted only for a visibility the document really has; an upload or a change of
    sharing only with the consequences ACKNOWLEDGED; a deletion event only for a deletion of that kind;
  * `trg_property_documents_guard`: what was uploaded never changes; a deleted document is final; the
    retention job never changes a sharing choice; a deletion `never_available_6_months` happens only
    to a floor plan whose six months have ended BY THE DATABASE CLOCK and that was never available to
    users in them, computed in SQL from the stored history (weespas_doc_retention_due);
  * no runtime credential can DELETE a document row (no policy); the history and the access log are
    append-only (guards).

What the database does not decide (the residual trust in the application, documented in the report and
docs/privacy/access-matrix.md §1b): WHO the caller is — the principal is set by the server from the
authenticated session; a credential that can run arbitrary SQL can set any principal — and the
location-unlock half of "interested" (Redis). Column-level minimisation per principal is not
expressible with row-level security: a principal that may see a row sees all its columns.

The SQL below is the ONE definition: create_all runs it on a fresh install (metadata after_create
hook at the bottom), and migration c1d2e3f4a5b6 carries a byte-for-byte copy
(tests/postgres/test_property_document_row_security.py asserts the equality and the parity of the two
installs). The objects are guards / readiness checks of the role model
(ops/db/privileges.py WEESPAS_ROW_SECURITY): production start-up refuses a database without them.
"""
import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, event, func, text

from PE.weespas.core.database import Base, guard_on_create
from PE.weespas.models.property_document import PropertyDocument, PropertyDocumentEvent

# ---- the access log -----------------------------------------------------------------------------

ACTION_LIST = "list"                       # the documents of a listing were listed for the caller
ACTION_DOWNLOAD = "download"               # a file was served / refused
ACTION_OWNER_VIEW = "owner_view"           # an owner-only route (detail, options) was used / refused
ACTION_UPLOAD = "upload"
ACTION_VISIBILITY_CHANGE = "visibility_change"
ACTION_DELETE = "delete"
ACTION_RETENTION_DELETED = "retention_deleted"
ACTION_RETENTION_AVAILABILITY_WARNING = "retention_availability_warning"
ACTION_RETENTION_DELETION_WARNING = "retention_deletion_warning"
ACTION_RETENTION_EXPECTATION_UNMET = "retention_expectation_unmet"

OUTCOME_ALLOWED = "allowed"
OUTCOME_REFUSED = "refused"


class PropertyDocumentAccessLog(Base):
    """One access decision or document action (INSERT-only; RLS: no runtime credential reads it).

    Holds no secret, no file name, no storage key, no title and no IP address: the principal kind, the
    account id when one is signed in, the ids requested, the action, the outcome and a short machine
    code. `occurred_at` is the DATABASE clock (the row-security policy requires it)."""
    __tablename__ = "property_document_access_log"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    occurred_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    principal = Column(String(16), nullable=False)
    actor_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Plain ids, not foreign keys: a refusal names what was REQUESTED, which may not exist.
    property_id = Column(String(64), nullable=True)
    document_id = Column(String(64), nullable=True)
    action = Column(String(40), nullable=False)
    outcome = Column(String(16), nullable=False)
    detail = Column(String(64), nullable=True)

    __table_args__ = (
        Index("ix_property_document_access_log_document", "document_id", "occurred_at"),
        Index("ix_property_document_access_log_property", "property_id", "occurred_at"),
    )


# Append-only, with the one change account erasure makes (actor_user_id ON DELETE SET NULL), exactly
# like property_document_events (models/property_document.py; migration b0c1d2e3f4a5).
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
guard_on_create(PropertyDocumentAccessLog.__table__, *ACCESS_LOG_APPEND_ONLY_SQL)


# ---- row-level security --------------------------------------------------------------------------
# Idempotent (CREATE OR REPLACE / DROP … IF EXISTS + CREATE in one transaction: never a moment without
# a policy or a guard visible to another session). Every function is plain SQL / plpgsql, NOT
# SECURITY DEFINER: each runs with the caller's rights, so none is a path around a policy.

ROW_SECURITY_TABLES = ("property_documents", "property_document_events", "property_document_access_log")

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

# The relations the policies read besides their own: a create_all of a SUBSET of the tables (some
# tests do) cannot install the functions, which PostgreSQL validates against the catalog.
_REFERENCED_TABLES = ("users", "properties", "favorites", *ROW_SECURITY_TABLES)
_PENDING = "pe_document_row_security_pending"


def _mark_pending(_table, connection, **_kw) -> None:
    if connection.dialect.name == "postgresql":
        connection.info[_PENDING] = True


def _install_row_security(_metadata, connection, **_kw) -> None:
    """After create_all: when it created one of the three tables (a fresh install), install the row
    security. Never otherwise — the runtime credential cannot, and an existing database gets it from
    migration c1d2e3f4a5b6."""
    if connection.dialect.name != "postgresql" or not connection.info.pop(_PENDING, False):
        return
    present = {r[0] for r in connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(:t)"), {"t": list(_REFERENCED_TABLES)})}
    if not set(_REFERENCED_TABLES) <= present:
        return
    for stmt in ROW_SECURITY_SQL:
        connection.execute(text(stmt))


for _model in (PropertyDocument, PropertyDocumentEvent, PropertyDocumentAccessLog):
    event.listen(_model.__table__, "after_create", _mark_pending)
event.listen(Base.metadata, "after_create", _install_row_security)
