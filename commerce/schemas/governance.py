"""Request / response shapes of shop governance (M8 / WP-C8): authority, invitations, members, approvals, decisions.

Private to the business: every response here is returned only to the person it concerns, the business Owner, or
(approval requests) a Manager covering the shop. Staff and membership data never appear in a public response
(15-commerce-development-plan §14.2). A person is always a Weespas ``user_uuid`` — Commerce holds no name, phone or
credential of a member.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from PE.commerce.core import permissions as perms
from PE.commerce.services import authorisation, memberships


# ----------------------------- the caller's authority -----------------------------

class ShopRef(BaseModel):
    shop_id: str
    name: str


class AuthorityOut(BaseModel):
    business_id: str
    business_name: Optional[str] = None        # the public trading name
    shop_id: Optional[str] = None              # null: the whole business
    role: Literal["owner", "manager", "staff"]
    duty_profile: Optional[str] = None
    membership_id: Optional[str] = None        # null: the Owner (the Owner is not a membership)
    granted_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    shops: list[ShopRef] = []                  # the shop locations this authority covers


class MyMembershipsOut(BaseModel):
    user_uuid: str
    authorities: list[AuthorityOut]


class PermissionsMineOut(BaseModel):
    business_id: str
    shop_id: Optional[str] = None
    role: Literal["owner", "manager", "staff"]
    duty_profile: Optional[str] = None
    membership_id: Optional[str] = None
    policy: str
    permissions: dict[str, Literal["allowed", "denied", "approval_required"]]


def to_permissions_mine(authority) -> PermissionsMineOut:
    return PermissionsMineOut(
        business_id=authority.business_id, shop_id=authority.shop_id, role=authority.role,
        duty_profile=authority.duty_profile, membership_id=authority.membership_id, policy=perms.policy_label(),
        permissions=perms.outcomes_for(authority.role, authority.duty_profile))


# ----------------------------- the catalogue -----------------------------

class CataloguePermission(BaseModel):
    key: str
    title: str
    kind: str
    sensitive: bool
    planned: Optional[str] = None              # the work package that will use it; null: in use
    owner: str
    manager: str
    staff: dict[str, str]                      # duty profile → outcome


class CatalogueArea(BaseModel):
    key: str
    title: str
    permissions: list[CataloguePermission]


class DutyProfileOut(BaseModel):
    key: str
    title: str
    permissions: list[str]                     # the bundle in force (empty until the grid is approved: OD-29)


class CatalogueOut(BaseModel):
    policy: str
    roles: list[str]
    outcomes: list[str]
    duty_profiles: list[DutyProfileOut]
    areas: list[CatalogueArea]


def catalogue_out() -> CatalogueOut:
    areas = []
    for area, title in perms.AREAS.items():
        areas.append(CatalogueArea(key=area, title=title, permissions=[
            CataloguePermission(
                key=p.key, title=p.title, kind=p.kind, sensitive=p.sensitive, planned=p.planned or None,
                owner=perms.evaluate(p.key, perms.OWNER), manager=perms.evaluate(p.key, perms.MANAGER),
                staff={d: perms.evaluate(p.key, perms.STAFF, d) for d in perms.DUTY_PROFILES})
            for p in perms.CATALOGUE if p.area == area]))
    profiles = [DutyProfileOut(key=k, title=t, permissions=sorted(
        p.key for p in perms.CATALOGUE if p.kind == perms.OPERATION
        and perms.evaluate(p.key, perms.STAFF, k) != perms.DENIED)) for k, t in perms.DUTY_PROFILES.items()]
    return CatalogueOut(policy=perms.policy_label(), roles=list(perms.ROLES), outcomes=list(perms.OUTCOMES),
                        duty_profiles=profiles, areas=areas)


# ----------------------------- invitations -----------------------------

class InvitationCreate(BaseModel):
    invitee_user_uuid: str = Field(min_length=1, max_length=255)    # the Weespas person invited
    role: Literal["manager", "staff"]
    duty_profile: Optional[str] = Field(default=None, max_length=32)   # required for staff; refused for manager
    shop_id: Optional[str] = Field(default=None, max_length=64)        # null: the whole business
    expires_in_hours: Optional[int] = Field(default=None, ge=1)        # how long it can be accepted
    membership_ends_at: Optional[datetime] = None                      # the end date of the membership, if any


class InvitationOut(BaseModel):
    invitation_id: str
    business_id: str
    business_name: str
    shop_id: Optional[str] = None
    invitee_user_uuid: str
    role: Literal["manager", "staff"]
    duty_profile: Optional[str] = None
    invited_by: str
    created_at: datetime
    expires_at: datetime
    membership_ends_at: Optional[datetime] = None
    state: Literal["pending", "accepted", "declined", "revoked", "expired"]
    responded_at: Optional[datetime] = None
    revoked_by: Optional[str] = None
    revoked_at: Optional[datetime] = None
    revocation_reason: Optional[str] = None


class InvitationsOut(BaseModel):
    invitations: list[InvitationOut]


def to_invitation_out(i) -> InvitationOut:
    return InvitationOut(
        invitation_id=str(i.id), business_id=str(i.business_id), business_name=i.business_name, shop_id=i.shop_id,
        invitee_user_uuid=i.invitee_user_uuid, role=i.role, duty_profile=i.duty_profile, invited_by=i.invited_by,
        created_at=i.created_at, expires_at=i.expires_at, membership_ends_at=i.membership_ends_at,
        state=memberships.invitation_state(i), responded_at=i.responded_at, revoked_by=i.revoked_by,
        revoked_at=i.revoked_at, revocation_reason=i.revocation_reason)


# ----------------------------- members -----------------------------

class ReasonIn(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class MemberOut(BaseModel):
    membership_id: Optional[str] = None        # null: the Owner
    business_id: str
    shop_id: Optional[str] = None              # null: the whole business
    user_uuid: str
    role: Literal["owner", "manager", "staff"]
    duty_profile: Optional[str] = None
    state: Literal["active", "deactivated", "expired", "revoked"]
    invitation_id: Optional[str] = None
    granted_by: Optional[str] = None
    granted_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    revoked_by: Optional[str] = None
    revoked_at: Optional[datetime] = None
    revocation_reason: Optional[str] = None
    # OD-30: a Staff membership that is deactivated (not in force until reactivated) — who, when, why
    deactivated_by: Optional[str] = None
    deactivated_at: Optional[datetime] = None
    deactivation_reason: Optional[str] = None


class MembersOut(BaseModel):
    business_id: str
    members: list[MemberOut]


def to_member_out(m) -> MemberOut:
    return MemberOut(
        membership_id=str(m.id), business_id=str(m.business_id), shop_id=m.shop_id, user_uuid=m.user_uuid,
        role=m.role, duty_profile=m.duty_profile, state=memberships.membership_state(m),
        invitation_id=str(m.invitation_id), granted_by=m.granted_by, granted_at=m.granted_at, ends_at=m.ends_at,
        revoked_by=m.revoked_by, revoked_at=m.revoked_at, revocation_reason=m.revocation_reason,
        deactivated_by=m.suspended_by, deactivated_at=m.suspended_at, deactivation_reason=m.suspension_reason)


def owner_member_out(business) -> MemberOut:
    """The Owner, presented with the members: derived from the business record — not a membership row."""
    return MemberOut(business_id=str(business.id), user_uuid=business.owner_user_uuid, role="owner", state="active",
                     granted_at=business.created_at)


# ----------------------------- approvals -----------------------------

class ApprovalDecideIn(BaseModel):
    decision: Literal["approve", "reject"]
    note: Optional[str] = Field(default=None, max_length=500)


class ApprovalOut(BaseModel):
    approval_id: str
    business_id: str
    shop_id: str
    permission: str
    operation_ref: str                         # "METHOD /path" of the refused attempt
    operation_detail: Optional[str] = None     # the body of the refused attempt, as the server received it
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    state: Literal["pending", "approved", "rejected", "cancelled", "voided", "expired", "used"]
    decided_by: Optional[str] = None
    decided_role: Optional[Literal["owner", "manager"]] = None
    decided_at: Optional[datetime] = None
    decision_note: Optional[str] = None
    confirmation_method: Literal["in_app"] = "in_app"
    consumed_at: Optional[datetime] = None


class ApprovalsOut(BaseModel):
    shop_id: str
    approvals: list[ApprovalOut]


def to_approval_out(a) -> ApprovalOut:
    return ApprovalOut(
        approval_id=str(a.id), business_id=str(a.business_id), shop_id=str(a.shop_id), permission=a.permission,
        operation_ref=a.operation_ref, operation_detail=a.operation_detail, requested_by=a.requested_by,
        requested_at=a.requested_at, expires_at=a.expires_at, state=authorisation.approval_state(a),
        decided_by=a.decided_by, decided_role=a.decided_role, decided_at=a.decided_at,
        decision_note=a.decision_note, confirmation_method=a.confirmation_method, consumed_at=a.consumed_at)


# ----------------------------- the decision log -----------------------------

class DecisionOut(BaseModel):
    decision_id: str
    created_at: datetime
    actor_user_uuid: str
    actor_role: Literal["owner", "manager", "staff"]
    duty_profile: Optional[str] = None
    membership_id: Optional[str] = None
    business_id: str
    shop_id: Optional[str] = None
    permission: str
    outcome: Literal["allowed", "denied", "approval_required"]
    effect: Literal["performed", "refused"]
    reason: Optional[str] = None
    operation_ref: str
    approval_id: Optional[str] = None
    approver_user_uuid: Optional[str] = None
    detail: Optional[str] = None               # a small JSON object of identifiers


class DecisionsOut(BaseModel):
    business_id: str
    decisions: list[DecisionOut]


def to_decision_out(d) -> DecisionOut:
    return DecisionOut(
        decision_id=str(d.id), created_at=d.created_at, actor_user_uuid=d.actor_user_uuid, actor_role=d.actor_role,
        duty_profile=d.duty_profile, membership_id=d.membership_id, business_id=str(d.business_id),
        shop_id=d.shop_id, permission=d.permission, outcome=d.outcome, effect=d.effect, reason=d.reason,
        operation_ref=d.operation_ref, approval_id=d.approval_id, approver_user_uuid=d.approver_user_uuid,
        detail=d.detail)
