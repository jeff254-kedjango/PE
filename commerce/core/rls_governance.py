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

OD-30 (decided by the Project Owner, 2026-12-08; built 2026-12-15): a MANAGER manages the STAFF of its own scope —
and nothing else. "Its scope" is ``commerce_manager_scopes``: the (business, shop | whole business) of the verified
principal's OWN Manager memberships in force. It is an owner-owned view (the pattern of core/rls.py VIEWS), because
a policy of ``memberships`` cannot itself read ``memberships`` (PostgreSQL refuses the recursion): the view reads
with its owner's rights and returns ONLY the caller's own scopes — rows the caller may read anyway — behind a
security barrier; it is not updatable (DISTINCT). No SECURITY DEFINER function was added.

  * a Manager reaches STAFF rows only (``role = 'staff'``): never a Manager's membership or invitation — appointing
    and removing a Manager stays the Owner's alone;
  * only inside its scope: a shop-scoped Manager reaches the Staff of THAT shop — not of another shop, not the
    business-wide Staff; a business-wide Manager reaches the Staff of the business;
  * never its own row; and a membership is accepted only while its inviter still HOLDS the authority to grant it
    (``commerce_acceptable_invitations``: the business Owner, or — for Staff — a Manager in force covering the scope);
  * a DEACTIVATED (suspended) membership is hidden from its own holder: every policy and guard that derives
    authority from "a membership of the principal" (here, core/rls_operations.py, and any later one) therefore
    finds none on the next statement — it fails closed at the source, not predicate by predicate.

Who reaches what (policies for commerce_app only; a purpose role reaches none of these tables but the purpose log):

  memberships              read: the member (own rows, unless deactivated), the business Owner, a Manager (the Staff
                           of its scope). insert: the INVITED person, for a pending invitation addressed to it (the
                           guard: exactly as offered, by an inviter still in authority). update: the Owner — revoke
                           any member, deactivate / reactivate Staff; a Manager — the same for the Staff of its
                           scope, never itself (the guard admits nothing else). No delete.
  membership_invitations   read: the invited person, the Owner, a Manager (Staff invitations of its scope). insert:
                           the Owner, as itself; a Manager, as itself, for Staff within its scope. update: the Owner
                           revokes; a Manager revokes a Staff invitation of its scope; the invited person accepts
                           (only with its membership) or declines.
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
# OD-30. Three fragments recur in the policies below, written out in full each time (plain literal SQL: no statement
# of this module is built by concatenation or formatting):
#   "a Manager membership in force of the verified principal covers this row's scope" —
#       EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = <table>.business_id
#               AND (ms.shop_id IS NULL OR ms.shop_id = <table>.shop_id))
#     the view holds the principal's OWN Manager scopes only (GOVERNANCE_VIEW_DDL below); a NULL shop is the whole
#     business, so a shop-scoped Manager covers neither another shop nor a business-wide (shop_id NULL) row;
#   "what a governor may leave a membership as" — revoked by ITSELF, or not revoked and, if deactivated, by ITSELF
#     (a reactivation clears the deactivation). The guard decides which change it is and that nothing else moved.
GOVERNANCE_POLICIES: tuple[tuple, ...] = (
    # --- memberships ---------------------------------------------------------------------------------------------
    ("memberships", "pe_member_select", "SELECT",
     "(user_uuid = (SELECT commerce_principal()) AND suspended_at IS NULL) "
     "OR business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR (role = 'staff' AND EXISTS (SELECT 1 FROM commerce_manager_scopes ms "
     "WHERE ms.business_id = memberships.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = memberships.shop_id)))", None, "app"),
    ("memberships", "pe_invitee_insert", "INSERT", None,
     "user_uuid = (SELECT commerce_principal()) AND invitation_id IN (SELECT i.id FROM membership_invitations i "
     "WHERE i.invitee_user_uuid = (SELECT commerce_principal()) AND i.state = 'pending')", "app"),
    ("memberships", "pe_owner_revoke", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()))",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "AND ((revoked_at IS NOT NULL AND revoked_by = (SELECT commerce_principal())) "
     "OR (revoked_at IS NULL AND (suspended_at IS NULL OR suspended_by = (SELECT commerce_principal()))))", "app"),
    # OD-30: a Manager removes, deactivates and reactivates the STAFF of its scope — never a Manager, never itself.
    ("memberships", "pe_manager_staff_update", "UPDATE",
     "role = 'staff' AND user_uuid <> (SELECT commerce_principal()) AND "
     "EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = memberships.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = memberships.shop_id))",
     "role = 'staff' AND user_uuid <> (SELECT commerce_principal()) AND "
     "EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = memberships.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = memberships.shop_id)) AND "
     "((revoked_at IS NOT NULL AND revoked_by = (SELECT commerce_principal())) "
     "OR (revoked_at IS NULL AND (suspended_at IS NULL OR suspended_by = (SELECT commerce_principal()))))", "app"),

    # --- membership_invitations ----------------------------------------------------------------------------------
    ("membership_invitations", "pe_party_select", "SELECT",
     "invitee_user_uuid = (SELECT commerce_principal()) OR business_id IN (SELECT b.id FROM businesses b "
     "WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR (role = 'staff' AND EXISTS (SELECT 1 FROM commerce_manager_scopes ms "
     "WHERE ms.business_id = membership_invitations.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = membership_invitations.shop_id)))", None, "app"),
    # OD-30: a Manager invites STAFF (with one of the approved duty profiles: the table's CHECK) within its scope.
    ("membership_invitations", "pe_manager_staff_insert", "INSERT", None,
     "role = 'staff' AND invited_by = (SELECT commerce_principal()) AND state = 'pending' AND "
     "EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = membership_invitations.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = membership_invitations.shop_id))", "app"),
    ("membership_invitations", "pe_manager_staff_revoke", "UPDATE",
     "role = 'staff' AND "
     "EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = membership_invitations.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = membership_invitations.shop_id))",
     "role = 'staff' AND "
     "EXISTS (SELECT 1 FROM commerce_manager_scopes ms WHERE ms.business_id = membership_invitations.business_id "
     "AND (ms.shop_id IS NULL OR ms.shop_id = membership_invitations.shop_id)) "
     "AND state = 'revoked' AND revoked_by = (SELECT commerce_principal())", "app"),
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
     "AND m.revoked_at IS NULL AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))", None, "app"),
    ("permission_approvals", "pe_member_insert", "INSERT", None,
     "requested_by = (SELECT commerce_principal()) AND state = 'pending' "
     "AND EXISTS (SELECT 1 FROM memberships m WHERE m.id = permission_approvals.requested_membership_id "
     "AND m.user_uuid = (SELECT commerce_principal()) AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) "
     "AND m.revoked_at IS NULL AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))", "app"),
    ("permission_approvals", "pe_approver_decide", "UPDATE",
     "business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) AND m.role = 'manager' "
     "AND m.revoked_at IS NULL AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))",
     "decided_by = (SELECT commerce_principal()) AND requested_by <> (SELECT commerce_principal()) "
     "AND state IN ('approved', 'rejected') AND consumed_at IS NULL "
     "AND (business_id IN (SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
     "OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
     "AND m.business_id = permission_approvals.business_id "
     "AND (m.shop_id IS NULL OR m.shop_id = permission_approvals.shop_id) AND m.role = 'manager' "
     "AND m.revoked_at IS NULL AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())))", "app"),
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
     "AND m.revoked_at IS NULL AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())))", "app"),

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

# OD-30 (decided 2026-12-08). Two owner-owned views — created by the migration credential with the guards, before
# the policies that read them; granted like every relation of the schema (ops/db/privileges.py apply_grants). Each
# reads with its OWNER's rights (the owner's all-rows policy), returns only facts about the VERIFIED principal's own
# rows, sits behind a security barrier (a caller's own predicate is never evaluated on a row the view filters out),
# and is NOT updatable (DISTINCT): the DML privilege a read-write role holds on it writes nothing.
#   commerce_manager_scopes           the principal's own Manager memberships in force: (business, shop | NULL).
#   commerce_acceptable_invitations   the principal's own pending, unexpired invitations whose INVITER still holds
#                                     the authority to grant them: the business Owner, or — Staff only — a Manager
#                                     in force whose scope covers the invitation's.
GOVERNANCE_VIEWS: tuple[str, ...] = ("commerce_manager_scopes", "commerce_acceptable_invitations")
GOVERNANCE_VIEW_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE VIEW commerce_manager_scopes WITH (security_barrier = true) AS
SELECT DISTINCT m.business_id, m.shop_id
  FROM memberships m
 WHERE m.user_uuid = (SELECT commerce_principal()) AND m.role = 'manager'
   AND m.revoked_at IS NULL AND m.suspended_at IS NULL
   AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())
""",
    r"""
CREATE OR REPLACE VIEW commerce_acceptable_invitations WITH (security_barrier = true) AS
SELECT DISTINCT i.id AS invitation_id
  FROM membership_invitations i
 WHERE i.invitee_user_uuid = (SELECT commerce_principal()) AND i.state = 'pending'
   AND i.expires_at > statement_timestamp()
   AND (EXISTS (SELECT 1 FROM businesses b WHERE b.id = i.business_id AND b.owner_user_uuid = i.invited_by)
        OR (i.role = 'staff' AND EXISTS (
               SELECT 1 FROM memberships g
                WHERE g.user_uuid = i.invited_by AND g.business_id = i.business_id AND g.role = 'manager'
                  AND (g.shop_id IS NULL OR g.shop_id = i.shop_id)
                  AND g.revoked_at IS NULL AND g.suspended_at IS NULL
                  AND (g.ends_at IS NULL OR g.ends_at > statement_timestamp()))))
""",
)

# The guards are plain plpgsql running with the CALLER's rights (never SECURITY DEFINER): each reads only rows the
# acting principal's own policies show it (its invitation, its membership, its business, its approval request).
GOVERNANCE_GUARD_DDL: tuple[str, ...] = (
    *GOVERNANCE_VIEW_DDL,
    r"""
CREATE OR REPLACE FUNCTION commerce_append_only() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
END $fn$
""",
    # ---- memberships: created only as the accepted invitation offered, by an inviter still in authority; the only
    #      changes are the revocation, once, and the deactivation / reactivation of a STAFF membership (OD-30) ------
    r"""
CREATE OR REPLACE FUNCTION memberships_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    i record;
    p text := commerce_principal();
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'memberships: a membership is never deleted (it is revoked)' USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.revoked_at IS NOT NULL OR NEW.revoked_by IS NOT NULL OR NEW.revocation_reason IS NOT NULL THEN
            RAISE EXCEPTION 'memberships: a membership is not created revoked' USING ERRCODE = '23514';
        END IF;
        IF NEW.suspended_at IS NOT NULL OR NEW.suspended_by IS NOT NULL OR NEW.suspension_reason IS NOT NULL THEN
            RAISE EXCEPTION 'memberships: a membership is not created deactivated' USING ERRCODE = '23514';
        END IF;
        IF NEW.role = 'staff' AND NEW.duty_profile IS NULL THEN          -- OD-29 (a CHECK passes on NULL)
            RAISE EXCEPTION 'memberships: a Staff member holds one of the predefined duty profiles'
                USING ERRCODE = '23514';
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
        -- OD-30: nobody grants beyond their own authority. The inviter must STILL hold the authority to grant this
        -- membership when it is accepted: the business Owner, or (Staff only) a Manager in force covering the scope.
        -- (A verified principal accepts; the migration credential, which has none, is the schema owner.)
        IF p IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM commerce_acceptable_invitations v WHERE v.invitation_id = NEW.invitation_id) THEN
            RAISE EXCEPTION 'memberships: the inviter no longer holds the authority to grant this membership'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'memberships: a revoked membership is history and is not changed' USING ERRCODE = '42501';
    END IF;
    IF (to_jsonb(NEW) - 'revoked_by' - 'revoked_at' - 'revocation_reason'
            - 'suspended_by' - 'suspended_at' - 'suspension_reason')
       IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_by' - 'revoked_at' - 'revocation_reason'
            - 'suspended_by' - 'suspended_at' - 'suspension_reason') THEN
        RAISE EXCEPTION 'memberships: what was granted is not changed (the only change of a membership is its revocation, or the deactivation / reactivation of a Staff membership)'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.revoked_at IS NOT NULL THEN
        -- the revocation (who, when, why), once; a deactivation it finds stays as it was
        IF NEW.revoked_by IS NULL OR NEW.suspended_at IS DISTINCT FROM OLD.suspended_at
           OR NEW.suspended_by IS DISTINCT FROM OLD.suspended_by
           OR NEW.suspension_reason IS DISTINCT FROM OLD.suspension_reason THEN
            RAISE EXCEPTION 'memberships: the only change of a membership is its revocation (who, when, why)'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.revoked_by IS NOT NULL OR NEW.revocation_reason IS NOT NULL THEN
        RAISE EXCEPTION 'memberships: the only change of a membership is its revocation (who, when, why)'
            USING ERRCODE = '42501';
    END IF;
    IF OLD.suspended_at IS NULL AND NEW.suspended_at IS NOT NULL THEN
        IF NEW.role <> 'staff' OR NEW.suspended_by IS NULL OR (p IS NOT NULL AND NEW.suspended_by IS DISTINCT FROM p)
        THEN
            RAISE EXCEPTION 'memberships: only a Staff membership is deactivated, by the verified person who does it'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    ELSIF OLD.suspended_at IS NOT NULL AND NEW.suspended_at IS NULL THEN
        IF NEW.suspended_by IS NOT NULL OR NEW.suspension_reason IS NOT NULL THEN
            RAISE EXCEPTION 'memberships: a reactivation clears the deactivation' USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'memberships: the only change of a membership is its revocation (who, when, why), or the deactivation / reactivation of a Staff membership'
        USING ERRCODE = '42501';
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
        -- OD-29: Staff authority is a predefined duty profile and nothing else. (The table's CHECK lists the
        -- profiles, but a CHECK passes on NULL: "Staff with no profile at all" is refused here, for every writer.)
        IF NEW.role = 'staff' AND NEW.duty_profile IS NULL THEN
            RAISE EXCEPTION 'membership_invitations: a Staff member is offered one of the predefined duty profiles'
                USING ERRCODE = '23514';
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
                          AND m.revoked_at IS NULL AND m.suspended_at IS NULL
                          AND (m.ends_at IS NULL OR m.ends_at > now())) THEN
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
                       AND m.revoked_at IS NULL AND m.suspended_at IS NULL
                          AND (m.ends_at IS NULL OR m.ends_at > now())) THEN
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

# ----------------------------- additive schema evolution (core/database.py _ADDITIVE_DDL) -----------------------------
# OD-30 (decided 2026-12-08; built 2026-12-15): the deactivation of a Staff membership. Three NULLable columns on
# ``memberships`` and their CHECK (models/governance.py SUSPENSION_CHECK — the same text): no existing row changes
# (every existing membership is "not deactivated"), nothing is dropped, every statement is idempotent. The guard,
# the two views and the policies above are (re)installed by core/rls.py install, after these.
GOVERNANCE_ADDITIVE_DDL: tuple[str, ...] = (
    "ALTER TABLE memberships ADD COLUMN IF NOT EXISTS suspended_by VARCHAR",
    "ALTER TABLE memberships ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMP WITH TIME ZONE",
    "ALTER TABLE memberships ADD COLUMN IF NOT EXISTS suspension_reason VARCHAR(500)",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_memberships_suspension' "
    "AND conrelid = 'memberships'::regclass) THEN "
    "ALTER TABLE memberships ADD CONSTRAINT ck_memberships_suspension CHECK ("
    "(suspended_at IS NULL AND suspended_by IS NULL AND suspension_reason IS NULL) OR "
    "(suspended_at IS NOT NULL AND suspended_by IS NOT NULL AND role = 'staff')); END IF; END $$",
)
