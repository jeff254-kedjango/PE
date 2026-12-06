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

The principal. Revision c1d2e3f4a5b6 read it from custom settings (weespas.doc_principal / doc_user /
doc_unlocked / doc_listing) — which any holder of the runtime credential could set to another account, a
forged unlock or another listing. Since revision d2e3f4a5b6c7 (M7 security hardening, 2026-12-06) it is a
DATABASE-VERIFIED assertion (ops/db/assertions.py; core/db_context.py presents it at every transaction
begin, pe_auth.establish verifies the RS256 signature, issuer, audience pe-db:weespas, purpose, expiry and
presenting credential, and binds it to that transaction only):

  user           sub = the signed-in account; unl = listing ids the API verified as location-unlocked
                 for that account in this request (the unlock lives in Redis — the database verifies
                 that the API's key signed it, not the Redis entry itself)
  retention      no subject (the workers' key only, presented by the worker credential only)
  listing_state  lst = the one listing, act = its NEW state (API or worker key, each on its own credential)
  public         the one principal without an assertion: weespas.doc_principal = 'public', API credential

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
docs/privacy/access-matrix.md §1b): it verifies that the Weespas API (or worker) process ISSUED the principal —
a holder of the runtime credential alone can no longer name another account, forge an unlock, claim a
listing's state or the retention purpose — but it cannot tell whether a compromised issuer process lied
(that process holds the signing key; the API also holds the HS256 secret that is the root of every Weespas
session). The location-unlock half of "interested" is the API's signed statement of what Redis said. Column-level minimisation per principal is not
expressible with row-level security: a principal that may see a row sees all its columns.

The SQL below is the ONE definition: create_all runs it on a fresh install (metadata after_create
hook at the bottom), and migration d2e3f4a5b6c7 carries a byte-for-byte copy (c1d2e3f4a5b6 keeps the
earlier, setting-based definition it installed — a historical migration is never rewritten)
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
# a policy or a guard visible to another session). Every helper function is plain SQL / plpgsql, NOT
# SECURITY DEFINER: each runs with the caller's rights, so none is a path around a policy. The one exception is the
# deferred listing-state guard's trigger function (no EXECUTE for anyone; it reads one row and returns nothing).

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
    # M7 security hardening (2026-12-06, revision d2e3f4a5b6c7): WHO is asking is a DATABASE-VERIFIED assertion
    # (pe_auth.claims — ops/db/assertions.py), never a custom setting. The settings weespas.doc_user /
    # doc_unlocked / doc_listing are not read at all; weespas.doc_principal is read for the anonymous 'public'
    # principal only (it opens public documents of active listings, nothing a visitor could not see anyway).
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_principal() RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    c jsonb := pe_auth.claims('pe-db:weespas');
    me text := current_user::text;
BEGIN
    IF c IS NOT NULL THEN
        IF c ->> 'pur' = 'user' AND me = weespas_doc_runtime_role('app')
           AND (c ->> 'sub') ~ '^[A-Za-z0-9_-]{1,64}$'
           AND jsonb_typeof(coalesce(c -> 'unl', '[]'::jsonb)) = 'array'
           AND jsonb_array_length(coalesce(c -> 'unl', '[]'::jsonb)) <= 50
           -- one malformed unlock and the whole principal fails closed (not just that element)
           AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(c -> 'unl', '[]'::jsonb)) e
                            WHERE jsonb_typeof(e) <> 'string' OR (e #>> '{}') !~ '^[A-Za-z0-9_-]{1,64}$')
           AND EXISTS (SELECT 1 FROM users a WHERE a.id = c ->> 'sub' AND a.is_active IS TRUE) THEN
            RETURN 'user';
        ELSIF c ->> 'pur' = 'retention' AND NOT c ? 'sub' AND me = weespas_doc_runtime_role('worker') THEN
            RETURN 'retention';
        ELSIF c ->> 'pur' = 'listing_state' AND NOT c ? 'sub'
              AND me IN (weespas_doc_runtime_role('app'), weespas_doc_runtime_role('worker'))
              AND (c ->> 'lst') ~ '^[A-Za-z0-9_-]{1,64}$' AND jsonb_typeof(c -> 'act') = 'boolean'
              AND EXISTS (SELECT 1 FROM properties x WHERE x.id = c ->> 'lst') THEN
            RETURN 'listing_state';
        END IF;
        RETURN NULL;
    END IF;
    IF coalesce(current_setting('weespas.doc_principal', true), '') = 'public'
       AND me = weespas_doc_runtime_role('app') THEN
        RETURN 'public';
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
        RETURN pe_auth.claims('pe-db:weespas') ->> 'sub';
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
    IF weespas_doc_principal() = 'user' THEN
        RETURN coalesce((SELECT array_agg(u) FROM jsonb_array_elements_text(pe_auth.claims('pe-db:weespas') -> 'unl') u
                          WHERE u ~ '^[A-Za-z0-9_-]{1,64}$'), ARRAY[]::text[]);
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
        RETURN pe_auth.claims('pe-db:weespas') ->> 'lst';
    END IF;
    RETURN NULL;
END;
$$;
""",
    r"""
CREATE OR REPLACE FUNCTION weespas_doc_listing_active() RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    IF weespas_doc_principal() = 'listing_state' THEN
        RETURN (pe_auth.claims('pe-db:weespas') ->> 'act')::boolean;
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
                   AND property_document_events.listing_active = (SELECT weespas_doc_listing_active())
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
    # -- the recorded listing state is the listing's actual state at COMMIT (M7, d2e3f4a5b6c7) ----------------
    # A withdrawal / reactivation event removes or restores "available to users" time (R-13 counts only time in
    # which users could retrieve the document): a withdrawal written into the history of a listing that stayed
    # active would turn available months into unavailable ones. Checked when the transaction COMMITS, so the
    # application's order (events in the flush before the listing's UPDATE) is free; a later listing-state event of
    # the same document in the same transaction supersedes an earlier one. The function reads the document's
    # listing whatever the principal at COMMIT is, so it runs as the table owner (SECURITY DEFINER, search_path
    # pinned); no role holds EXECUTE on it — it only ever runs as this trigger — and it returns nothing.
    r"""
CREATE OR REPLACE FUNCTION property_document_events_listing_state_check() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$
DECLARE
    v_active boolean;
BEGIN
    IF EXISTS (SELECT 1 FROM property_document_events e
                WHERE e.document_id = NEW.document_id
                  AND e.event_type IN ('listing_withdrawn', 'listing_reactivated')
                  AND (e.effective_at > NEW.effective_at OR (e.effective_at = NEW.effective_at AND e.id > NEW.id))) THEN
        RETURN NULL;
    END IF;
    SELECT l.is_active INTO v_active
      FROM property_documents d JOIN properties l ON l.id = d.property_id
     WHERE d.id = NEW.document_id;
    IF v_active IS DISTINCT FROM NEW.listing_active THEN
        RAISE EXCEPTION 'property_document_events: a listing withdrawal / reactivation is recorded only together with '
                        'that change of the listing (document %)', NEW.document_id USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
""",
    "REVOKE ALL ON FUNCTION property_document_events_listing_state_check() FROM PUBLIC",
    "DROP TRIGGER IF EXISTS trg_property_document_events_listing_state ON property_document_events",
    """
CREATE CONSTRAINT TRIGGER trg_property_document_events_listing_state
    AFTER INSERT ON property_document_events DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.event_type IN ('listing_withdrawn', 'listing_reactivated'))
    EXECUTE FUNCTION property_document_events_listing_state_check()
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


def ensure_verifier(connection) -> None:
    """The database assertion verifier (pe_auth) must exist before a policy can read it. A provisioned role model
    (the tables are owned by <prefix>weespas_owner): ``provision`` installs it with the superuser credential — its
    absence is an error, never a fallback. A development single-role database: installed now, owned by the
    connecting role."""
    from PE.ops.db import assertions
    if assertions.installed_version(connection) == assertions.VERSION:
        return
    me = connection.execute(text("SELECT current_user::text")).scalar()
    if me.endswith("weespas_owner"):
        raise RuntimeError("the database assertion verifier (schema pe_auth) is not installed or outdated: "
                           "provision the role model first (python -m PE.ops.db provision --service weespas)")
    assertions.install_for_development(connection)


def _install_row_security(_metadata, connection, **_kw) -> None:
    """After create_all: when it created one of the three tables (a fresh install), install the row
    security. Never otherwise — the runtime credential cannot, and an existing database gets it from
    migrations c1d2e3f4a5b6 and d2e3f4a5b6c7."""
    if connection.dialect.name != "postgresql" or not connection.info.pop(_PENDING, False):
        return
    present = {r[0] for r in connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(:t)"), {"t": list(_REFERENCED_TABLES)})}
    if not set(_REFERENCED_TABLES) <= present:
        return
    ensure_verifier(connection)
    for stmt in ROW_SECURITY_SQL:
        connection.execute(text(stmt))


for _model in (PropertyDocument, PropertyDocumentEvent, PropertyDocumentAccessLog):
    event.listen(_model.__table__, "after_create", _mark_pending)
event.listen(Base.metadata, "after_create", _install_row_security)
