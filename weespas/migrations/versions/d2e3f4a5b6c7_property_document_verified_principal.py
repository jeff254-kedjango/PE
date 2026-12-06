"""verified document principal: PostgreSQL reads WHO a document transaction acts for from an assertion it verifies

The security defect this revision closes (M7 security hardening, 2026-12-06). Revision c1d2e3f4a5b6 put the
property documents under row-level security, but its policies read the principal from transaction-local CUSTOM
SETTINGS — `weespas.doc_principal`, `weespas.doc_user`, `weespas.doc_unlocked`, `weespas.doc_listing`. Any holder of
the runtime credential (weespas_app, weespas_worker) could set them: claim another active account and read its
private documents, forge a location unlock and read interested-only documents, claim `listing_state` for any
listing and read its documents' file names and storage keys (and append withdrawal events to their history), or
claim `retention` from the worker credential. A syntactically valid setting is not an authenticated identity.

From this revision the principal is a DATABASE-VERIFIED assertion (ops/db/assertions.py): an RS256 JWS signed by
the Weespas API (`user`, `listing_state`) or the workers (`retention`, `listing_state`) with keys the database
knows only the PUBLIC halves of, each registered for its purposes and its presenting credential. The
application presents it at every transaction begin (core/db_context.py); `pe_auth.establish` verifies signature,
issuer, audience, purpose, expiry and presenter and binds the claims to that transaction only. The functions
below read `pe_auth.claims('pe-db:weespas')` — the custom settings are no longer read, except
`weespas.doc_principal = 'public'` (anonymous; opens public documents of active listings only, API credential).

Also added:
  * the listing-state principal is bound to one listing AND its new state (`act`): an event that records another
    state is refused (`pde_append`);
  * `trg_property_document_events_listing_state` (DEFERRABLE INITIALLY DEFERRED constraint trigger): at COMMIT a
    withdrawal / reactivation event must agree with the listing's actual state — a withdrawal can never be
    written into the history of a listing that stayed active (which would turn available months into
    unavailable ones for the six-month floor-plan rule, R-13). Its function is SECURITY DEFINER (it reads the
    document's listing whatever the principal at COMMIT) with a pinned search_path and NO EXECUTE for anyone.

Requires the verifier: the schema `pe_auth`, which `python -m PE.ops.db provision --service weespas` installs with
the provisioning (superuser) credential, owned by the NOLOGIN role weespas_verifier. Refused without it (nothing
is changed). Idempotent: every function is CREATE OR REPLACE, every policy / trigger dropped and recreated in this
transaction, and any other policy on the three relations dropped.

The SQL is inlined (a migration must not import application code) and is byte-for-byte the SQL of
models/property_document_security.py, which a fresh install runs; the PostgreSQL tests assert the equality and that
a fresh and an upgraded database end with identical definitions. c1d2e3f4a5b6 keeps its own (earlier) copy.

DOWNGRADE DELIBERATELY RETAINS THE PROTECTION (as c1d2e3f4a5b6 does): restoring the setting-based functions would
reopen the impersonation this revision closes. A downgraded database keeps the verified-principal functions; the
previous release, which sets custom settings and presents no assertion, then reads and writes no document as a
signed-in user (fail closed: documents unavailable, never exposed; anonymous public documents still work) until
the database is upgraded again. A DBA who really intends to restore the earlier functions must run
c1d2e3f4a5b6's SQL by hand, which reopens the gap.

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6
Create Date: 2026-12-06
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd2e3f4a5b6c7'
down_revision: Union[str, Sequence[str], None] = 'c1d2e3f4a5b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

VERIFIER_VERSION = 1

# ---- verbatim copy of models/property_document_security.py ROW_SECURITY_SQL (see the module docstring) ----------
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


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return              # row-level security is PostgreSQL's
    for table in ("property_documents", "property_document_events", "property_document_access_log"):
        if bind.execute(sa.text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None:
            raise RuntimeError(f"verified document principal: table {table} does not exist (apply c1d2e3f4a5b6 first)")
    if bind.execute(sa.text("SELECT to_regnamespace('pe_auth')")).scalar() is None \
            and not bind.execute(sa.text("SELECT current_user::text LIKE '%weespas\\_owner'")).scalar():
        # A single-role DEVELOPMENT database (no provisioned role model — the fresh-install path does the same,
        # models/property_document_security.py ensure_verifier): the verifier owned by the connecting role.
        from PE.ops.db import assertions
        assertions.install_for_development(bind)
        log.info("verified document principal: development verifier installed (single-role database)")
    if bind.execute(sa.text("SELECT to_regprocedure('pe_auth.version()')")).scalar() is None \
            or bind.execute(sa.text("SELECT pe_auth.version()")).scalar() != VERIFIER_VERSION:
        raise RuntimeError(
            "verified document principal: the database assertion verifier (schema pe_auth, version "
            f"{VERIFIER_VERSION}) is not installed. Provision the role model first with the provisioning "
            "credential: python -m PE.ops.db provision --service weespas --database <name>. Nothing was changed.")
    for stmt in ROW_SECURITY_SQL:
        op.execute(stmt)
    log.info("document row security: principal read from database-verified assertions (pe_auth)")


def downgrade() -> None:
    # Deliberately retains everything (see the module docstring): nothing is removed or restored.
    log.warning("downgrade below d2e3f4a5b6c7: the verified-principal document functions are RETAINED (restoring "
                "the setting-based ones would let the runtime credential impersonate any account). The previous "
                "release presents no assertion, so signed-in document access fails closed until this revision is "
                "applied again.")
