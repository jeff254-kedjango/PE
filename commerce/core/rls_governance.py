"""Row-level security and guards of the shop-governance tables (M8 / WP-C8) — part of core/rls.py's policy set.

Plain literal SQL (no statement is built by formatting). The same boundary as the API (services/memberships.py,
services/authorisation.py), enforced by PostgreSQL for whoever holds the runtime credential:

  * the principal is the DATABASE-VERIFIED assertion's (``commerce_principal()`` → pe_auth.claims) — never a setting;
  * a MEMBERSHIP is derived, never asserted: a policy joins the principal to ``memberships`` and counts a row only
    while it is in force — not revoked and not past its end, judged at ``statement_timestamp()``. An ended or revoked
    membership therefore opens nothing on the NEXT statement, inside a live Weespas session, inside an open
    transaction, on any pooled connection (nothing is cached in a setting);
  * the Owner is ``businesses.owner_user_uuid`` (as in every M7 owner policy);
  * the scope of a membership is its business, and — when it names a shop — that one shop.

Who reaches what (policies for commerce_app only; a purpose role reaches none of these tables but the purpose log):

  memberships              read: the member (own rows) and the business Owner. insert: the INVITED person, for a
                           pending invitation addressed to it (the guard checks it is created exactly as offered).
                           update: the Owner, to revoke (the guard admits nothing else). No delete.
  membership_invitations   read: the invited person and the Owner. insert: the Owner, as itself. update: the Owner
                           revokes; the invited person accepts (only with its membership) or declines.
  permission_approvals     read: the requester, the Owner, a Manager whose scope covers the shop. insert: an active
                           member of the shop, as itself. update: the Owner / a covering Manager decides (never the
                           requester: guard); the Owner voids; the requester cancels or uses it once.
  permission_decisions     read: the actor, the approver, the Owner. insert: the actor, as itself, in a business it
                           owns or a shop its active membership covers. Append-only.
  service_purpose_records  insert: each purpose role, its OWN purpose only, under its real session_user. Nobody else.
                           Append-only. Read by the owner / backup credentials (no runtime role).
"""
from __future__ import annotations

# (table, policy name, command, USING, WITH CHECK, to)
GOVERNANCE_POLICIES: tuple[tuple, ...] = (
    # --- memberships ---------------------------------------------------------------------------------------------
    ("memberships", "pe_member_select", "SELECT",
     "user_uuid = (SELECT commerce_principal()) OR business_id IN (SELECT b.id FROM businesses b "
     "WHERE b.owner_user_uuid = (SELECT commerce_principal()))", None, "app"),
    ("memberships", "pe_invitee_insert", "INSERT", None,
     "user_uuid = (SELECT commerce_principal()) AND invitation_id IN (SELECT i.id FROM membership_invitations i "
     "WHERE i.invitee_user_uuid = (SELECT commerce_principal()) AND i.state = 'pending')", "app"),
    ("memberships", "pe_owner_revoke", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()))",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "AND revoked_by = (SELECT commerce_principal()) AND revoked_at IS NOT NULL", "app"),

    # --- membership_invitations ----------------------------------------------------------------------------------
    ("membership_invitations", "pe_party_select", "SELECT",
     "invitee_user_uuid = (SELECT commerce_principal()) OR business_id IN (SELECT b.id FROM businesses b "
     "WHERE b.owner_user_uuid = (SELECT commerce_principal()))", None, "app"),
    ("membership_invitations", "pe_owner_insert", "INSERT", None,
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "AND invited_by = (SELECT commerce_principal()) AND state = 'pending'", "app"),
    ("membership_invitations", "pe_owner_revoke", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()))",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "AND state = 'revoked' AND revoked_by = (SELECT commerce_principal())", "app"),
    ("membership_invitations", "pe_invitee_respond", "UPDATE",
     "invitee_user_uuid = (SELECT commerce_principal())",
     "invitee_user_uuid = (SELECT commerce_principal()) AND state IN ('accepted', 'declined')", "app"),

    # --- permission_approvals ------------------------------------------------------------------------------------
    ("permission_approvals", "pe_party_select", "SELECT",
     "requested_by = (SELECT commerce_principal()) "
     "OR business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) AND m.role = 'manager' "
     "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))", None, "app"),
    ("permission_approvals", "pe_member_insert", "INSERT", None,
     "requested_by = (SELECT commerce_principal()) AND state = 'pending' "
     "AND EXISTS (SELECT 1 FROM memberships m WHERE m.id = permission_approvals.requested_membership_id "
     "AND m.user_uuid = (SELECT commerce_principal()) AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) "
     "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))", "app"),
    ("permission_approvals", "pe_approver_decide", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) AND m.role = 'manager' "
     "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))",
     "decided_by = (SELECT commerce_principal()) AND requested_by <> (SELECT commerce_principal()) "
     "AND state IN ('approved', 'rejected') AND consumed_at IS NULL "
     "AND (business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) AND m.role = 'manager' "
     "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())))", "app"),
    ("permission_approvals", "pe_owner_void", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()))",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "AND state = 'voided'", "app"),
    ("permission_approvals", "pe_requester_update", "UPDATE",
     "requested_by = (SELECT commerce_principal())",
     "requested_by = (SELECT commerce_principal()) AND (state = 'cancelled' "
     "OR (state = 'approved' AND consumed_at IS NOT NULL))", "app"),

    # --- permission_decisions (append-only) ----------------------------------------------------------------------
    ("permission_decisions", "pe_party_select", "SELECT",
     "actor_user_uuid = (SELECT commerce_principal()) OR approver_user_uuid = (SELECT commerce_principal()) "
     "OR business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()))",
     None, "app"),
    ("permission_decisions", "pe_actor_insert", "INSERT", None,
     "actor_user_uuid = (SELECT commerce_principal()) "
     "AND (business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_decisions.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_decisions.shop_id) "
     "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())))", "app"),

    # --- service_purpose_records (append-only; AC-C8-8) ----------------------------------------------------------
    ("service_purpose_records", "pe_sweeper_insert", "INSERT", None,
     "purpose = 'sweeper' AND db_role = session_user::text", "sweeper"),
    ("service_purpose_records", "pe_references_insert", "INSERT", None,
     "purpose = 'references' AND db_role = session_user::text", "references"),
    ("service_purpose_records", "pe_staff_insert", "INSERT", None,
     "purpose = 'staff' AND db_role = session_user::text", "staff"),
    ("service_purpose_records", "pe_ranking_insert", "INSERT", None,
     "purpose = 'ranking' AND db_role = session_user::text", "ranking"),
    ("service_purpose_records", "pe_weesstock_insert", "INSERT", None,
     "purpose = 'weesstock' AND db_role = session_user::text", "weesstock"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards, so a production
# start-up refuses a database without one of them (tests/test_governance_readiness_postgres.py keeps the lists equal).
# tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
GOVERNANCE_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("memberships", "trg_memberships_guard", "memberships_guard", 1 | 2 | 4 | 8 | 16),
    ("membership_invitations", "trg_membership_invitations_guard", "membership_invitations_guard", 1 | 2 | 4 | 8 | 16),
    ("permission_approvals", "trg_permission_approvals_guard", "permission_approvals_guard", 1 | 2 | 4 | 8 | 16),
    ("permission_decisions", "trg_permission_decisions_guard", "permission_decisions_guard", 1 | 2 | 4),
    ("permission_decisions", "trg_permission_decisions_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("service_purpose_records", "trg_service_purpose_records_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
)

# The guards are plain plpgsql running with the CALLER's rights (never SECURITY DEFINER): each reads only rows the
# acting principal's own policies show it (its invitation, its membership, its business, its approval request).
GOVERNANCE_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION commerce_append_only() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
END $fn$
""",
    # ---- memberships: created only as the accepted invitation offered; the only change is the revocation, once ----
    r"""
CREATE OR REPLACE FUNCTION memberships_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    i record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'memberships: a membership is never deleted (it is revoked)' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.revoked_at IS NOT NULL OR NEW.revoked_by IS NOT NULL OR NEW.revocation_reason IS NOT NULL THEN
            RAISE EXCEPTION 'memberships: a membership is not created revoked' USING ERRCODE = '23514';
        END IF;
        IF NEW.shop_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
            RAISE EXCEPTION 'memberships: the shop is not a shop location of the business' USING ERRCODE = '23514';
        END IF;
        SELECT x.* INTO i FROM membership_invitations x WHERE x.id = NEW.invitation_id;
        IF NOT FOUND OR i.state <> 'pending' OR i.expires_at <= now()
           OR i.invitee_user_uuid IS DISTINCT FROM NEW.user_uuid OR i.business_id IS DISTINCT FROM NEW.business_id
           OR i.shop_id IS DISTINCT FROM NEW.shop_id OR i.role IS DISTINCT FROM NEW.role
           OR i.duty_profile IS DISTINCT FROM NEW.duty_profile OR i.invited_by IS DISTINCT FROM NEW.granted_by
           OR i.membership_ends_at IS DISTINCT FROM NEW.ends_at THEN
            RAISE EXCEPTION 'memberships: a membership is created only by the invited person accepting a pending, unexpired invitation, exactly as it was offered'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'memberships: a revoked membership is history and is not changed' USING ERRCODE = '42501';
    END IF;
    IF (to_jsonb(NEW) - 'revoked_by' - 'revoked_at' - 'revocation_reason')
       IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_by' - 'revoked_at' - 'revocation_reason')
       OR NEW.revoked_at IS NULL OR NEW.revoked_by IS NULL THEN
        RAISE EXCEPTION 'memberships: the only change of a membership is its revocation (who, when, why)'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_memberships_guard'
                      AND tgrelid = 'memberships'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_memberships_guard BEFORE INSERT OR UPDATE OR DELETE ON memberships
            FOR EACH ROW EXECUTE FUNCTION memberships_guard();
    END IF;
END $$
""",
    # ---- invitations: offered by a person to ANOTHER person; answered or revoked once; accepted only with its
    #      membership (written in the same transaction by the invited person) -------------------------------------
    r"""
CREATE OR REPLACE FUNCTION membership_invitations_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'membership_invitations: an invitation is never deleted' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'pending' OR NEW.responded_at IS NOT NULL OR NEW.revoked_at IS NOT NULL
           OR NEW.revoked_by IS NOT NULL THEN
            RAISE EXCEPTION 'membership_invitations: an invitation starts pending' USING ERRCODE = '23514';
        END IF;
        IF NEW.shop_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
            RAISE EXCEPTION 'membership_invitations: the shop is not a shop location of the business'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.state <> 'pending' THEN
        RAISE EXCEPTION 'membership_invitations: an answered or revoked invitation is history' USING ERRCODE = '42501';
    END IF;
    IF (to_jsonb(NEW) - 'state' - 'responded_at' - 'revoked_by' - 'revoked_at' - 'revocation_reason')
       IS DISTINCT FROM (to_jsonb(OLD) - 'state' - 'responded_at' - 'revoked_by' - 'revoked_at' - 'revocation_reason')
    THEN
        RAISE EXCEPTION 'membership_invitations: what was offered is not changed' USING ERRCODE = '42501';
    END IF;
    IF NEW.state = 'accepted' THEN
        IF NEW.responded_at IS NULL OR NEW.revoked_at IS NOT NULL OR NEW.revoked_by IS NOT NULL
           OR NOT EXISTS (SELECT 1 FROM memberships m WHERE m.invitation_id = NEW.id
                             AND m.user_uuid = NEW.invitee_user_uuid) THEN
            RAISE EXCEPTION 'membership_invitations: accepted only together with the invited person''s membership'
                USING ERRCODE = '42501';
        END IF;
    ELSIF NEW.state = 'declined' THEN
        IF NEW.responded_at IS NULL OR NEW.revoked_at IS NOT NULL OR NEW.revoked_by IS NOT NULL THEN
            RAISE EXCEPTION 'membership_invitations: a decline records when' USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.state = 'revoked' THEN
        IF NEW.revoked_at IS NULL OR NEW.revoked_by IS NULL OR NEW.responded_at IS NOT NULL THEN
            RAISE EXCEPTION 'membership_invitations: a revocation records who and when' USING ERRCODE = '23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'membership_invitations: a pending invitation is answered or revoked, not rewritten'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_membership_invitations_guard'
                      AND tgrelid = 'membership_invitations'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_membership_invitations_guard BEFORE INSERT OR UPDATE OR DELETE ON membership_invitations
            FOR EACH ROW EXECUTE FUNCTION membership_invitations_guard();
    END IF;
END $$
""",
    # ---- approvals: requested by an active member; decided once by the Owner or a covering Manager who is NOT the
    #      requester and IS the verified principal; voided by the Owner; used once by the requester -----------------
    r"""
CREATE OR REPLACE FUNCTION permission_approvals_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'permission_approvals: an approval is never deleted' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'pending' OR NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL
           OR NEW.decided_role IS NOT NULL OR NEW.decided_membership_id IS NOT NULL
           OR NEW.consumed_at IS NOT NULL THEN
            RAISE EXCEPTION 'permission_approvals: an approval request starts pending and undecided'
                USING ERRCODE = '23514';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
            RAISE EXCEPTION 'permission_approvals: the shop is not a shop location of the business'
                USING ERRCODE = '23514';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM memberships m WHERE m.id = NEW.requested_membership_id
                          AND m.user_uuid = NEW.requested_by AND m.business_id = NEW.business_id
                          AND (m.shop_id IS NULL OR m.shop_id = NEW.shop_id)
                          AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > now())) THEN
            RAISE EXCEPTION 'permission_approvals: requested only by an active member of the shop'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - 'state' - 'decided_by' - 'decided_role' - 'decided_membership_id' - 'decided_at'
            - 'decision_note' - 'consumed_at')
       IS DISTINCT FROM (to_jsonb(OLD) - 'state' - 'decided_by' - 'decided_role' - 'decided_membership_id'
            - 'decided_at' - 'decision_note' - 'consumed_at') THEN
        RAISE EXCEPTION 'permission_approvals: what was requested is not changed' USING ERRCODE = '42501';
    END IF;
    IF OLD.state = 'pending' THEN
        IF NEW.state IN ('approved', 'rejected') THEN
            IF NEW.decided_by IS NULL OR NEW.decided_at IS NULL OR NEW.decided_by = NEW.requested_by
               OR NEW.consumed_at IS NOT NULL OR (p IS NOT NULL AND NEW.decided_by IS DISTINCT FROM p) THEN
                RAISE EXCEPTION 'permission_approvals: decided by another, verified person, and not used at once'
                    USING ERRCODE = '42501';
            END IF;
            IF OLD.expires_at <= now() THEN
                RAISE EXCEPTION 'permission_approvals: the request has expired' USING ERRCODE = '42501';
            END IF;
            IF NEW.decided_role = 'owner' AND NEW.decided_membership_id IS NULL AND EXISTS (
                    SELECT 1 FROM businesses b WHERE b.id = NEW.business_id AND b.owner_user_uuid = NEW.decided_by)
            THEN
                RETURN NEW;
            END IF;
            IF NEW.decided_role = 'manager' AND EXISTS (
                    SELECT 1 FROM memberships m WHERE m.id = NEW.decided_membership_id
                       AND m.user_uuid = NEW.decided_by AND m.business_id = NEW.business_id
                       AND (m.shop_id IS NULL OR m.shop_id = NEW.shop_id) AND m.role = 'manager'
                       AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > now())) THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'permission_approvals: decided only by the business Owner or an active Manager of the shop'
                USING ERRCODE = '42501';
        ELSIF NEW.state = 'cancelled' THEN
            IF NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL OR NEW.consumed_at IS NOT NULL THEN
                RAISE EXCEPTION 'permission_approvals: a cancelled request carries no decision' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'permission_approvals: a pending request is decided or cancelled' USING ERRCODE = '42501';
    ELSIF OLD.state = 'approved' AND OLD.consumed_at IS NULL THEN
        IF (to_jsonb(NEW) - 'state' - 'consumed_at') IS DISTINCT FROM (to_jsonb(OLD) - 'state' - 'consumed_at') THEN
            RAISE EXCEPTION 'permission_approvals: a decision is not rewritten' USING ERRCODE = '42501';
        END IF;
        IF NEW.state = 'approved' AND NEW.consumed_at IS NOT NULL THEN
            RETURN NEW;                                  -- used, once
        ELSIF NEW.state = 'voided' AND NEW.consumed_at IS NULL THEN
            RETURN NEW;                                  -- the Owner withdrew it before it was used
        END IF;
        RAISE EXCEPTION 'permission_approvals: an approval is used once or voided' USING ERRCODE = '42501';
    END IF;
    RAISE EXCEPTION 'permission_approvals: a closed request is history' USING ERRCODE = '42501';
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_permission_approvals_guard'
                      AND tgrelid = 'permission_approvals'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_permission_approvals_guard BEFORE INSERT OR UPDATE OR DELETE ON permission_approvals
            FOR EACH ROW EXECUTE FUNCTION permission_approvals_guard();
    END IF;
END $$
""",
    # ---- decisions: an action performed under an approval names THAT approval — approved, unused, unexpired, of
    #      this actor, shop, permission and operation — and its approver ---------------------------------------------
    r"""
CREATE OR REPLACE FUNCTION permission_decisions_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    a record;
BEGIN
    IF NEW.shop_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
        RAISE EXCEPTION 'permission_decisions: the shop is not a shop location of the business' USING ERRCODE = '23514';
    END IF;
    IF NEW.approval_id IS NOT NULL THEN
        SELECT x.* INTO a FROM permission_approvals x WHERE x.id = NEW.approval_id;
        IF NOT FOUND OR a.state <> 'approved' OR a.consumed_at IS NOT NULL OR a.expires_at <= now()
           OR a.requested_by IS DISTINCT FROM NEW.actor_user_uuid OR a.shop_id IS DISTINCT FROM NEW.shop_id
           OR a.business_id IS DISTINCT FROM NEW.business_id OR a.permission IS DISTINCT FROM NEW.permission
           OR a.operation_ref IS DISTINCT FROM NEW.operation_ref
           OR a.decided_by IS DISTINCT FROM NEW.approver_user_uuid THEN
            RAISE EXCEPTION 'permission_decisions: the approval is not a valid, unused approval of this action by this person'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_permission_decisions_guard'
                      AND tgrelid = 'permission_decisions'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_permission_decisions_guard BEFORE INSERT ON permission_decisions
            FOR EACH ROW EXECUTE FUNCTION permission_decisions_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_permission_decisions_append_only'
                      AND tgrelid = 'permission_decisions'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_permission_decisions_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON permission_decisions FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_service_purpose_records_append_only'
                      AND tgrelid = 'service_purpose_records'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_service_purpose_records_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON service_purpose_records FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
END $$
""",
)
