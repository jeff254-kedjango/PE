"""Shop governance (M8 / WP-C8): who holds which authority in a business, how they got it, and what they did with it.

Identity is Weespas's: every ``*_user_uuid`` / ``*_by`` here is a Weespas subject (the token ``sub`` the session
authority confirmed) — never a foreign key (separate database), never a credential. A business role is not a
Weespas role.

THE OWNER IS NOT A ROW HERE. The Owner authority of a business is — and stays — ``businesses.owner_user_uuid``
(models/business.py): one place, written when the business is registered (or by the M7 migration), read by every
owner policy of the database (core/rls.py MY_BUSINESSES). ``memberships.role`` admits only ``manager`` and
``staff`` (a CHECK), so a second Owner authority cannot be written by anybody, and a business that existed before
this release needs no data change to keep working: its Owner is already where the Owner is read from.

  memberships              a person's Manager or Staff role in a business — business-wide (``shop_id`` NULL) or for one
                           shop location. Created ONLY by the invited person accepting a pending invitation, exactly
                           as it was offered (a database guard, whoever writes). HISTORY: a row is never deleted and
                           what was granted is never edited; the changes it admits are its revocation, once (who,
                           when, why), and — a STAFF membership only — its DEACTIVATION and reactivation
                           (``suspended_*``: who, when, why; OD-30, decided 2026-12-08). A deactivated membership is
                           not in force: it opens nothing on the next request, exactly as a revoked one, and comes
                           back exactly as it was granted. An end date (``ends_at``) is fixed when granted.
  membership_invitations   the offer to ONE named Weespas person — by the Owner (a Manager or a Staff member) or, for
                           Staff within the scope of its own membership, by a Manager (OD-30). No token: only that
                           person, signed in, can accept or decline it; it can be revoked while pending; it expires.
  permission_approvals     a Manager's (or the Owner's) in-app approval of ONE approval-required operation of a
                           member: bound to the actor, the shop, the permission and the operation; decided once, by
                           another person; used once.
  permission_decisions     APPEND-ONLY attribution of every sensitive action: the acting person, the shop, the
                           permission used, the outcome, and the approver when approval was required.
  service_purpose_records  APPEND-ONLY: each cross-shop service operation, written by the purpose's OWN database role
                           (core/tenancy.py purpose_session) — the role is the database's ``session_user``.

Safe minimum, not addressed by the Owner's decision of 2026-12-08 (how many Managers may hold one scope is still the
Owner's): at most ONE active Manager per scope (the business as a whole, and each shop location) —
``uq_memberships_active_manager``; relaxing it is one index.
"""
import uuid

from sqlalchemy import (
    DDL, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text, event, text,
)
from sqlalchemy.sql import func

from PE.commerce.core.database import Base, utcnow

ROLE_MANAGER, ROLE_STAFF = "manager", "staff"
_PROFILES = ("'sales_assistant', 'cashier', 'stock_assistant', 'catalogue_assistant', 'customer_assistant', "
             "'fulfilment_assistant'")
_ROLE_PROFILE_CHECK = (
    "(role = 'manager' AND duty_profile IS NULL) OR "
    "(role = 'staff' AND duty_profile IN (" + _PROFILES + "))")

# Only a Staff membership is deactivated, and a deactivation names who and when (the same text is the PostgreSQL
# upgrade's constraint: core/rls_governance.py GOVERNANCE_ADDITIVE_DDL).
SUSPENSION_CHECK = ("(suspended_at IS NULL AND suspended_by IS NULL AND suspension_reason IS NULL) OR "
                    "(suspended_at IS NOT NULL AND suspended_by IS NOT NULL AND role = 'staff')")

INVITATION_PENDING, INVITATION_ACCEPTED, INVITATION_DECLINED, INVITATION_REVOKED = (
    "pending", "accepted", "declined", "revoked")
APPROVAL_PENDING, APPROVAL_APPROVED, APPROVAL_REJECTED, APPROVAL_CANCELLED, APPROVAL_VOIDED = (
    "pending", "approved", "rejected", "cancelled", "voided")
CONFIRMATION_IN_APP = "in_app"          # the only confirmation built; a PIN is documented, not built
EFFECT_PERFORMED, EFFECT_REFUSED = "performed", "refused"

REASON_MAX = 500
OPERATION_REF_MAX = 300
OPERATION_DETAIL_MAX = 4000


def _id() -> str:
    return str(uuid.uuid4())


class Membership(Base):
    __tablename__ = "memberships"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    # NULL = the whole business (every shop location of it); else this one shop location, which belongs to
    # ``business_id`` (a database guard).
    shop_id = Column(String, ForeignKey("shops.id"), nullable=True, index=True)
    user_uuid = Column(String, nullable=False, index=True)
    role = Column(String(16), nullable=False)
    duty_profile = Column(String(32), nullable=True)
    # The accepted invitation this membership came from — exactly one membership per invitation.
    invitation_id = Column(String, ForeignKey("membership_invitations.id"), nullable=False, unique=True)
    granted_by = Column(String, nullable=False)                 # who invited: the Owner, or (Staff) a Manager
    granted_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    ends_at = Column(DateTime(timezone=True), nullable=True)    # fixed at the grant; NULL = until revoked
    revoked_by = Column(String, nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revocation_reason = Column(String(REASON_MAX), nullable=True)
    # OD-30 (decided 2026-12-08): a STAFF membership may be DEACTIVATED — not in force while ``suspended_at`` is set,
    # reversible (reactivation clears the three columns; the history of both is in permission_decisions).
    suspended_by = Column(String, nullable=True)
    suspended_at = Column(DateTime(timezone=True), nullable=True)
    suspension_reason = Column(String(REASON_MAX), nullable=True)

    __table_args__ = (
        CheckConstraint("role IN ('manager', 'staff')", name="ck_memberships_role"),
        CheckConstraint(_ROLE_PROFILE_CHECK, name="ck_memberships_duty_profile"),
        CheckConstraint("(revoked_at IS NULL AND revoked_by IS NULL AND revocation_reason IS NULL) OR "
                        "(revoked_at IS NOT NULL AND revoked_by IS NOT NULL)", name="ck_memberships_revocation"),
        CheckConstraint("ends_at IS NULL OR ends_at > granted_at", name="ck_memberships_ends_after_grant"),
        CheckConstraint(SUSPENSION_CHECK, name="ck_memberships_suspension"),
        # One membership in force per person and scope; one Manager in force per scope (safe minimum, OD-30).
        Index("uq_memberships_active_scope", "business_id", text("coalesce(shop_id, '')"), "user_uuid", unique=True,
              postgresql_where=text("revoked_at IS NULL"), sqlite_where=text("revoked_at IS NULL")),
        Index("uq_memberships_active_manager", "business_id", text("coalesce(shop_id, '')"), unique=True,
              postgresql_where=text("role = 'manager' AND revoked_at IS NULL"),
              sqlite_where=text("role = 'manager' AND revoked_at IS NULL")),
    )


class MembershipInvitation(Base):
    __tablename__ = "membership_invitations"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=True)
    # The public trading name at the time of the offer: the invited person is not a member yet and cannot read the
    # business record (which also holds the private legal name and registration reference).
    business_name = Column(String(160), nullable=False)
    invitee_user_uuid = Column(String, nullable=False, index=True)
    role = Column(String(16), nullable=False)
    duty_profile = Column(String(32), nullable=True)
    invited_by = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    membership_ends_at = Column(DateTime(timezone=True), nullable=True)   # the end date the membership will carry
    state = Column(String(16), nullable=False, default=INVITATION_PENDING, server_default=INVITATION_PENDING)
    responded_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(String, nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revocation_reason = Column(String(REASON_MAX), nullable=True)

    __table_args__ = (
        CheckConstraint("role IN ('manager', 'staff')", name="ck_membership_invitations_role"),
        CheckConstraint(_ROLE_PROFILE_CHECK, name="ck_membership_invitations_duty_profile"),
        CheckConstraint("state IN ('pending', 'accepted', 'declined', 'revoked')",
                        name="ck_membership_invitations_state"),
        CheckConstraint("invitee_user_uuid <> invited_by", name="ck_membership_invitations_not_self"),
        CheckConstraint("expires_at > created_at", name="ck_membership_invitations_expiry"),
        CheckConstraint("membership_ends_at IS NULL OR membership_ends_at > expires_at",
                        name="ck_membership_invitations_membership_end"),
        Index("uq_membership_invitations_pending", "business_id", text("coalesce(shop_id, '')"), "invitee_user_uuid",
              unique=True, postgresql_where=text("state = 'pending'"), sqlite_where=text("state = 'pending'")),
    )


class PermissionApproval(Base):
    __tablename__ = "permission_approvals"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    permission = Column(String(80), nullable=False)
    # What exactly is approved, as the SERVER saw the refused attempt: the operation ("METHOD path"), the SHA-256 of
    # method + path + body, and the body for the approver to read. The retry must present the same operation.
    operation_ref = Column(String(OPERATION_REF_MAX), nullable=False)
    operation_digest = Column(String(64), nullable=False)
    operation_detail = Column(Text, nullable=True)
    requested_by = Column(String, nullable=False, index=True)
    requested_membership_id = Column(String, ForeignKey("memberships.id"), nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(16), nullable=False, default=APPROVAL_PENDING, server_default=APPROVAL_PENDING)
    decided_by = Column(String, nullable=True)
    decided_role = Column(String(16), nullable=True)            # owner | manager — the authority that decided
    decided_membership_id = Column(String, ForeignKey("memberships.id"), nullable=True)   # NULL: the Owner
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decision_note = Column(String(REASON_MAX), nullable=True)
    confirmation_method = Column(String(16), nullable=False, default=CONFIRMATION_IN_APP,
                                 server_default=CONFIRMATION_IN_APP)
    consumed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("state IN ('pending', 'approved', 'rejected', 'cancelled', 'voided')",
                        name="ck_permission_approvals_state"),
        CheckConstraint("decided_by IS NULL OR decided_by <> requested_by", name="ck_permission_approvals_not_self"),
        CheckConstraint("decided_role IS NULL OR decided_role IN ('owner', 'manager')",
                        name="ck_permission_approvals_decided_role"),
        CheckConstraint("confirmation_method IN ('in_app')", name="ck_permission_approvals_confirmation"),
        CheckConstraint("expires_at > requested_at", name="ck_permission_approvals_expiry"),
        Index("uq_permission_approvals_pending", "requested_by", "shop_id", "permission", "operation_digest",
              unique=True, postgresql_where=text("state = 'pending'"), sqlite_where=text("state = 'pending'")),
    )


class PermissionDecision(Base):
    __tablename__ = "permission_decisions"

    id = Column(String, primary_key=True, default=_id)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    actor_user_uuid = Column(String, nullable=False, index=True)
    actor_role = Column(String(16), nullable=False)             # owner | manager | staff
    duty_profile = Column(String(32), nullable=True)
    membership_id = Column(String, ForeignKey("memberships.id"), nullable=True)     # NULL: the Owner
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=True, index=True)
    permission = Column(String(80), nullable=False)
    outcome = Column(String(20), nullable=False)                # allowed | denied | approval_required
    effect = Column(String(12), nullable=False)                 # performed | refused
    reason = Column(String(60), nullable=True)
    operation_ref = Column(String(OPERATION_REF_MAX), nullable=False)
    approval_id = Column(String, ForeignKey("permission_approvals.id"), nullable=True)
    approver_user_uuid = Column(String, nullable=True)
    detail = Column(Text, nullable=True)                        # a small JSON object of identifiers

    __table_args__ = (
        CheckConstraint("actor_role IN ('owner', 'manager', 'staff')", name="ck_permission_decisions_role"),
        CheckConstraint("outcome IN ('allowed', 'denied', 'approval_required')",
                        name="ck_permission_decisions_outcome"),
        CheckConstraint("effect IN ('performed', 'refused')", name="ck_permission_decisions_effect"),
        CheckConstraint("effect = 'refused' OR outcome <> 'denied'", name="ck_permission_decisions_denied_refused"),
        # an approval-required action is performed only with its approval, and names the approver
        CheckConstraint("NOT (outcome = 'approval_required' AND effect = 'performed') OR approval_id IS NOT NULL",
                        name="ck_permission_decisions_needs_approval"),
        CheckConstraint("(approval_id IS NULL AND approver_user_uuid IS NULL) OR "
                        "(approval_id IS NOT NULL AND approver_user_uuid IS NOT NULL AND effect = 'performed' "
                        "AND outcome = 'approval_required')", name="ck_permission_decisions_approver"),
        # an approval is used once
        Index("uq_permission_decisions_approval", "approval_id", unique=True,
              postgresql_where=text("approval_id IS NOT NULL"), sqlite_where=text("approval_id IS NOT NULL")),
        Index("ix_permission_decisions_business_created", "business_id", "created_at"),
    )


class ServicePurposeRecord(Base):
    __tablename__ = "service_purpose_records"

    id = Column(String, primary_key=True, default=_id)
    purpose = Column(String(24), nullable=False, index=True)
    operation = Column(String(80), nullable=False)
    db_role = Column(String(128), nullable=False)               # the database's session_user (a policy checks it)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    detail = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("purpose IN ('sweeper', 'references', 'staff', 'ranking', 'weesstock')",
                        name="ck_service_purpose_records_purpose"),
    )


# ----------------------------- SQLite (development / tests): the same history rules -----------------------------
# PostgreSQL: core/rls_governance.py GOVERNANCE_GUARD_DDL (registered guards of ops/db/privileges.py COMMERCE — a
# production start-up refuses a database without them). SQLite has no row security and no plpgsql: these triggers
# keep the history rules; who may do what is the service's (services/memberships.py, services/authorisation.py).
# They reference the governance tables only — never ``shops``: SQLite re-checks every trigger that names a table
# when that table is rebuilt, and the M7 upgrade of a pre-M7 SQLite database rebuilds ``shops``
# (core/database.py _upgrade_sqlite_business_identity; tests/test_business_migration.py). That a membership's shop
# belongs to its business is checked by the service on SQLite and by the guard on PostgreSQL.
SQLITE_GOVERNANCE_DDL: tuple[tuple[str, str], ...] = (
    ("memberships",
     "CREATE TRIGGER IF NOT EXISTS trg_memberships_guard_d BEFORE DELETE ON memberships "
     "BEGIN SELECT RAISE(ABORT, 'memberships: a membership is never deleted (it is revoked)'); END"),
    ("memberships",
     "CREATE TRIGGER IF NOT EXISTS trg_memberships_guard_u BEFORE UPDATE ON memberships "
     "WHEN OLD.revoked_at IS NOT NULL "
     "OR NEW.id IS NOT OLD.id OR NEW.business_id IS NOT OLD.business_id OR NEW.shop_id IS NOT OLD.shop_id "
     "OR NEW.user_uuid IS NOT OLD.user_uuid OR NEW.role IS NOT OLD.role OR NEW.duty_profile IS NOT OLD.duty_profile "
     "OR NEW.invitation_id IS NOT OLD.invitation_id OR NEW.granted_by IS NOT OLD.granted_by "
     "OR NEW.granted_at IS NOT OLD.granted_at OR NEW.ends_at IS NOT OLD.ends_at "
     # exactly one of: the revocation (once; a deactivation it finds stays as it was) — the deactivation of a Staff
     # membership (who, when) — its reactivation (the three columns cleared)
     "OR NOT ((NEW.revoked_at IS NOT NULL AND NEW.revoked_by IS NOT NULL "
     "AND NEW.suspended_at IS OLD.suspended_at AND NEW.suspended_by IS OLD.suspended_by "
     "AND NEW.suspension_reason IS OLD.suspension_reason) "
     "OR (NEW.revoked_at IS NULL AND NEW.revoked_by IS NULL AND NEW.revocation_reason IS NULL "
     "AND OLD.suspended_at IS NULL AND NEW.suspended_at IS NOT NULL AND NEW.suspended_by IS NOT NULL "
     "AND NEW.role = 'staff') "
     "OR (NEW.revoked_at IS NULL AND NEW.revoked_by IS NULL AND NEW.revocation_reason IS NULL "
     "AND OLD.suspended_at IS NOT NULL AND NEW.suspended_at IS NULL AND NEW.suspended_by IS NULL "
     "AND NEW.suspension_reason IS NULL)) "
     "BEGIN SELECT RAISE(ABORT, 'memberships: the only changes of a membership are its revocation, once, and the "
     "deactivation or reactivation of a Staff membership'); END"),
    ("memberships",
     "CREATE TRIGGER IF NOT EXISTS trg_memberships_guard_i BEFORE INSERT ON memberships "
     "WHEN NEW.revoked_at IS NOT NULL OR NEW.suspended_at IS NOT NULL OR NEW.suspended_by IS NOT NULL "
     "OR (NEW.role = 'staff' AND NEW.duty_profile IS NULL) "      # OD-29 (a CHECK passes on NULL)
     "OR NOT EXISTS (SELECT 1 FROM membership_invitations i "
     "WHERE i.id = NEW.invitation_id AND i.state = 'pending' AND i.invitee_user_uuid = NEW.user_uuid "
     "AND i.business_id = NEW.business_id AND i.shop_id IS NEW.shop_id AND i.role = NEW.role "
     "AND i.duty_profile IS NEW.duty_profile AND i.invited_by = NEW.granted_by) "
     "BEGIN SELECT RAISE(ABORT, 'memberships: created only by the invited person accepting a pending invitation'); "
     "END"),
    ("membership_invitations",
     "CREATE TRIGGER IF NOT EXISTS trg_membership_invitations_guard_d BEFORE DELETE ON membership_invitations "
     "BEGIN SELECT RAISE(ABORT, 'membership_invitations: an invitation is never deleted'); END"),
    ("membership_invitations",
     "CREATE TRIGGER IF NOT EXISTS trg_membership_invitations_guard_u BEFORE UPDATE ON membership_invitations "
     "WHEN OLD.state <> 'pending' OR NEW.state = 'pending' OR NEW.business_id IS NOT OLD.business_id "
     "OR NEW.shop_id IS NOT OLD.shop_id OR NEW.invitee_user_uuid IS NOT OLD.invitee_user_uuid "
     "OR NEW.role IS NOT OLD.role OR NEW.duty_profile IS NOT OLD.duty_profile OR NEW.invited_by IS NOT OLD.invited_by "
     "OR NEW.expires_at IS NOT OLD.expires_at OR NEW.membership_ends_at IS NOT OLD.membership_ends_at "
     "OR (NEW.state = 'accepted' AND NOT EXISTS (SELECT 1 FROM memberships m WHERE m.invitation_id = NEW.id)) "
     "BEGIN SELECT RAISE(ABORT, 'membership_invitations: an invitation is answered or revoked once'); END"),
    ("permission_approvals",
     "CREATE TRIGGER IF NOT EXISTS trg_permission_approvals_guard_d BEFORE DELETE ON permission_approvals "
     "BEGIN SELECT RAISE(ABORT, 'permission_approvals: an approval is never deleted'); END"),
    ("permission_approvals",
     "CREATE TRIGGER IF NOT EXISTS trg_permission_approvals_guard_u BEFORE UPDATE ON permission_approvals "
     "WHEN OLD.state IN ('rejected', 'cancelled', 'voided') OR OLD.consumed_at IS NOT NULL "
     "OR NEW.requested_by IS NOT OLD.requested_by OR NEW.shop_id IS NOT OLD.shop_id "
     "OR NEW.business_id IS NOT OLD.business_id OR NEW.permission IS NOT OLD.permission "
     "OR NEW.operation_ref IS NOT OLD.operation_ref OR NEW.operation_digest IS NOT OLD.operation_digest "
     "OR NEW.expires_at IS NOT OLD.expires_at "
     "OR (OLD.state = 'approved' AND NEW.state NOT IN ('approved', 'voided')) "
     "OR (OLD.state = 'approved' AND NEW.decided_by IS NOT OLD.decided_by) "
     "OR (OLD.state = 'pending' AND NEW.state IN ('approved', 'rejected') AND (NEW.decided_by IS NULL "
     "OR NEW.decided_by = NEW.requested_by OR NEW.consumed_at IS NOT NULL)) "
     "BEGIN SELECT RAISE(ABORT, 'permission_approvals: decided once by another person, used once'); END"),
    ("permission_decisions",
     "CREATE TRIGGER IF NOT EXISTS trg_permission_decisions_append_only_u BEFORE UPDATE ON permission_decisions "
     "BEGIN SELECT RAISE(ABORT, 'permission_decisions is append-only'); END"),
    ("permission_decisions",
     "CREATE TRIGGER IF NOT EXISTS trg_permission_decisions_append_only_d BEFORE DELETE ON permission_decisions "
     "BEGIN SELECT RAISE(ABORT, 'permission_decisions is append-only'); END"),
    ("permission_decisions",
     "CREATE TRIGGER IF NOT EXISTS trg_permission_decisions_guard_i BEFORE INSERT ON permission_decisions "
     "WHEN NEW.approval_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM permission_approvals a "
     "WHERE a.id = NEW.approval_id AND a.state = 'approved' AND a.consumed_at IS NULL "
     "AND a.requested_by = NEW.actor_user_uuid AND a.shop_id IS NEW.shop_id AND a.permission = NEW.permission "
     "AND a.operation_ref = NEW.operation_ref AND a.decided_by IS NEW.approver_user_uuid) "
     "BEGIN SELECT RAISE(ABORT, 'permission_decisions: the approval is not a valid approval of this action'); END"),
    ("service_purpose_records",
     "CREATE TRIGGER IF NOT EXISTS trg_service_purpose_records_append_only_u BEFORE UPDATE ON service_purpose_records "
     "BEGIN SELECT RAISE(ABORT, 'service_purpose_records is append-only'); END"),
    ("service_purpose_records",
     "CREATE TRIGGER IF NOT EXISTS trg_service_purpose_records_append_only_d BEFORE DELETE ON service_purpose_records "
     "BEGIN SELECT RAISE(ABORT, 'service_purpose_records is append-only'); END"),
)
_TABLES = {t.__tablename__: t.__table__ for t in (Membership, MembershipInvitation, PermissionApproval,
                                                  PermissionDecision, ServicePurposeRecord)}
for _table, _stmt in SQLITE_GOVERNANCE_DDL:
    event.listen(_TABLES[_table], "after_create", DDL(_stmt).execute_if(dialect="sqlite"))
