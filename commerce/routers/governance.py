"""Shop governance (M8 / WP-C8) — the people of a business, their authority, and approvals.

    GET  /permissions/catalogue                                   the permission catalogue and the outcomes in force
    GET  /me/memberships                                          the caller's businesses and memberships in force
    GET  /me/invitations                                          invitations addressed to the caller
    POST /me/invitations/{invitation_id}/accept                   the invited person accepts → a membership
    POST /me/invitations/{invitation_id}/decline
    GET  /shops/{shop_id}/permissions/mine                        the caller's role and outcomes in this shop
    GET  /businesses/{business_id}/permissions/mine               … in this business
    GET  /businesses/{business_id}/members                        Owner: the members and their history;
                                                                  a Manager: the Staff of its scope
    POST /businesses/{business_id}/members/{membership_id}/revoke Owner: remove a Manager / Staff member;
                                                                  a Manager: remove a Staff member of its scope
    POST /businesses/{business_id}/members/{membership_id}/deactivate   Owner / Manager in scope: a Staff member
    POST /businesses/{business_id}/members/{membership_id}/reactivate   Owner / Manager in scope: a Staff member
    GET  /businesses/{business_id}/invitations                    Owner; a Manager: Staff invitations of its scope
    POST /businesses/{business_id}/invitations                    Owner: invite a Manager / a Staff member;
                                                                  a Manager: invite a Staff member within its scope
    POST /businesses/{business_id}/invitations/{invitation_id}/revoke

OD-30 (decided by the Project Owner, 2026-12-08): the Owner alone appoints and removes a Manager; a Manager invites,
assigns an approved duty profile to, deactivates, reactivates and removes STAFF within the scope of its own
membership — never a Manager, never itself, never outside that scope (services/memberships.py; the database
policies: core/rls_governance.py). Staff are refused all of it.
    GET  /businesses/{business_id}/permission-decisions           Owner: who did what under which permission
    GET  /shops/{shop_id}/approvals                               approver: the shop's requests; a member: its own
    GET  /shops/{shop_id}/approvals/{approval_id}
    POST /shops/{shop_id}/approvals/{approval_id}/decide          Owner / covering Manager — never the requester
    POST /shops/{shop_id}/approvals/{approval_id}/cancel          the requester

Every route goes through the Weespas session authority (tests/test_authority_coverage.py) and declares its
permission (tests/test_permission_coverage.py). The shop / business in the path is resolved against the caller's
authority on the server (core/shop_context.py): not the Owner and no membership in force → the uniform 404
``not-found``. The acting person is always the verified token ``sub``; a business role is not a Weespas role.
Errors: ``detail`` is ``{"code": "<word>", ...}``.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, get_current_principal, require_scope
from PE.commerce.core.permissions import DISCOVERY, MEMBERSHIP, SCOPE_BUSINESS, SCOPE_SHOP, SELF, declare
from PE.commerce.core.shop_context import Authorised, authorised, governance_error
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import governance as schemas
from PE.commerce.services import authorisation, memberships

router = APIRouter(tags=["governance"])

_require_write = require_scope("create:trades")      # the scope of every seller / owner action (as in M7)


# ----------------------------- introspection -----------------------------

@router.get("/permissions/catalogue", response_model=schemas.CatalogueOut)
@declare(DISCOVERY)
def permission_catalogue(
    _principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.CatalogueOut:
    """The permission catalogue in its nine areas, the duty profiles, and the outcome in force for each role and
    duty profile. Reference data: it describes no business and no person."""
    return schemas.catalogue_out()


@router.get("/me/memberships", response_model=schemas.MyMembershipsOut)
@declare(SELF)
def my_memberships(
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.MyMembershipsOut:
    """Where the caller holds authority now: each business it owns (role ``owner``) and each membership in force
    (``manager`` / ``staff``), with the shop locations it covers. An ended or revoked membership is not listed."""
    return schemas.MyMembershipsOut(
        user_uuid=principal.sub,
        authorities=[schemas.AuthorityOut(**a) for a in memberships.my_authorities(db, principal.sub)])


@router.get("/shops/{shop_id}/permissions/mine", response_model=schemas.PermissionsMineOut)
@declare("staff.membership.read_own", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def my_shop_permissions(shop_id: str, ctx: Authorised = Depends(authorised)) -> schemas.PermissionsMineOut:
    """The caller's role in this shop and the outcome of every permission in use. 404 for a non-member."""
    return schemas.to_permissions_mine(ctx.authority)


@router.get("/businesses/{business_id}/permissions/mine", response_model=schemas.PermissionsMineOut)
@declare("staff.membership.read_own", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def my_business_permissions(business_id: str, ctx: Authorised = Depends(authorised)) -> schemas.PermissionsMineOut:
    return schemas.to_permissions_mine(ctx.authority)


# ----------------------------- invitations: the invited person -----------------------------

@router.get("/me/invitations", response_model=schemas.InvitationsOut)
@declare(SELF)
def my_invitations(
    state: Optional[str] = None,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.InvitationsOut:
    """Invitations that name the caller (optionally one ``state``: pending / accepted / declined / revoked /
    expired)."""
    return schemas.InvitationsOut(invitations=[
        schemas.to_invitation_out(i) for i in memberships.my_invitations(db, principal.sub, state)])


@router.post("/me/invitations/{invitation_id}/accept", response_model=schemas.MemberOut, status_code=201)
@declare(SELF)
def accept_invitation(
    invitation_id: str,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.MemberOut:
    """Accept an invitation — only the Weespas person it names can (404 for anybody else, whatever they know).
    409 ``invitation-not-pending``, 410 ``invitation-expired``, 409 ``manager-exists`` / ``membership-exists``."""
    try:
        return schemas.to_member_out(memberships.accept_invitation(db, principal.sub, invitation_id))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/me/invitations/{invitation_id}/decline", response_model=schemas.InvitationOut)
@declare(SELF)
def decline_invitation(
    invitation_id: str,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.InvitationOut:
    try:
        return schemas.to_invitation_out(memberships.decline_invitation(db, principal.sub, invitation_id))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


# ----------------------------- the Owner: members and invitations -----------------------------

@router.get("/businesses/{business_id}/members", response_model=schemas.MembersOut)
@declare("staff.member.read", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def business_members(
    business_id: str,
    include_ended: bool = False,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> schemas.MembersOut:
    """The Owner: the Owner and the members in force. A Manager: the Staff of its scope (the whole business for a
    business-wide membership, its one shop otherwise) — no Manager, and not the Owner's business record. A
    deactivated Staff member is listed with ``state: "deactivated"``; ``include_ended=true`` adds the expired and
    revoked ones (the history)."""
    business, rows = memberships.business_members(db, ctx.authority, include_ended)
    owner = [schemas.owner_member_out(business)] if business is not None else []
    return schemas.MembersOut(business_id=business_id, members=[*owner, *(schemas.to_member_out(m) for m in rows)])


@router.post("/businesses/{business_id}/members/{membership_id}/revoke", response_model=schemas.MemberOut)
@declare("staff.member.remove", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def revoke_membership(
    business_id: str,
    membership_id: str,
    body: schemas.ReasonIn,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.MemberOut:
    """Remove a member: the Owner a Manager or a Staff member, a Manager a Staff member of its scope (anything else
    is the uniform 404 for a Manager). The membership stays as history (who, when, why); the person is refused on
    their next request. 409 ``membership-not-active`` if already revoked."""
    try:
        return schemas.to_member_out(memberships.revoke_membership(
            db, ctx.authority, membership_id, body.reason, operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/businesses/{business_id}/members/{membership_id}/deactivate", response_model=schemas.MemberOut)
@declare("staff.member.deactivate", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def deactivate_membership(
    business_id: str,
    membership_id: str,
    body: schemas.ReasonIn,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.MemberOut:
    """Deactivate a Staff member (the Owner; a Manager within its scope). The membership is kept — same person,
    shop and duty profile — but is not in force: the person is refused on their next request until it is
    reactivated. 404 for a Manager outside its scope; 409 ``deactivation-staff-only`` (a Manager is not
    deactivated), ``membership-deactivated``, ``membership-not-active``."""
    try:
        return schemas.to_member_out(memberships.deactivate_membership(
            db, ctx.authority, membership_id, body.reason, operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/businesses/{business_id}/members/{membership_id}/reactivate", response_model=schemas.MemberOut)
@declare("staff.member.deactivate", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def reactivate_membership(
    business_id: str,
    membership_id: str,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.MemberOut:
    """Lift a deactivation (the Owner; a Manager within its scope): the membership is in force again exactly as it
    was granted. 409 ``membership-not-deactivated``, ``membership-not-active``."""
    try:
        return schemas.to_member_out(memberships.reactivate_membership(
            db, ctx.authority, membership_id, operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.get("/businesses/{business_id}/invitations", response_model=schemas.InvitationsOut)
@declare("staff.invitation.read", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def business_invitations(
    business_id: str,
    state: Optional[str] = None,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> schemas.InvitationsOut:
    return schemas.InvitationsOut(invitations=[
        schemas.to_invitation_out(i) for i in memberships.business_invitations(db, ctx.authority, state)])


@router.post("/businesses/{business_id}/invitations", response_model=schemas.InvitationOut, status_code=201)
@declare("staff.invitation.create", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def create_invitation(
    business_id: str,
    body: schemas.InvitationCreate,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.InvitationOut:
    """Invite ONE Weespas person as Manager (the Owner only), or as Staff with one of the predefined duty profiles
    (the Owner; a Manager within the scope of its own membership) — for the whole business (``shop_id`` null) or one
    of its shop locations. Nothing is granted until that person accepts. For a Manager: 403 ``permission-denied``
    (a Manager invitation), 403 ``outside-scope`` (a shop or the whole business outside its membership), 403
    ``grant-beyond-authority``.
    422 ``role-invalid`` / ``duty-profile-required`` / ``duty-profile-not-allowed`` / ``invitee-invalid`` /
    ``invitee-is-owner`` / ``shop-not-in-business`` / ``expiry-invalid`` / ``membership-end-invalid``;
    409 ``invitation-pending`` / ``membership-exists`` / ``manager-exists``."""
    try:
        return schemas.to_invitation_out(memberships.invite(
            db, ctx.authority, invitee_user_uuid=body.invitee_user_uuid, role=body.role,
            duty_profile=body.duty_profile, shop_id=body.shop_id, expires_in_hours=body.expires_in_hours,
            membership_ends_at=body.membership_ends_at, operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/businesses/{business_id}/invitations/{invitation_id}/revoke", response_model=schemas.InvitationOut)
@declare("staff.invitation.revoke", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def revoke_invitation(
    business_id: str,
    invitation_id: str,
    body: schemas.ReasonIn,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.InvitationOut:
    """Withdraw a pending invitation (a Manager: a Staff invitation of its scope; any other is 404).
    409 ``invitation-not-pending``."""
    ctx.attribute(invitation_id=invitation_id)
    try:
        return schemas.to_invitation_out(memberships.revoke_invitation(
            db, ctx.authority, invitation_id, body.reason, operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.get("/businesses/{business_id}/permission-decisions", response_model=schemas.DecisionsOut)
@declare("staff.audit.read", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def permission_decisions(
    business_id: str,
    shop_id: Optional[str] = None,
    limit: int = 100,
    before: Optional[datetime] = None,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> schemas.DecisionsOut:
    """The attribution log of the business, newest first: the acting person, the shop, the permission used, the
    outcome and — where approval was required — the approver. ``before``: page by ``created_at``."""
    rows = memberships.business_decisions(db, ctx.authority, shop_id=shop_id, limit=limit, before=before)
    return schemas.DecisionsOut(business_id=business_id, decisions=[schemas.to_decision_out(d) for d in rows])


# ----------------------------- approvals -----------------------------

@router.get("/shops/{shop_id}/approvals", response_model=schemas.ApprovalsOut)
@declare("staff.approval.request", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_approvals(
    shop_id: str,
    state: Optional[str] = None,
    mine: bool = False,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> schemas.ApprovalsOut:
    """The Owner / a Manager covering the shop: the shop's approval requests (``mine=true``: only their own). Any
    other member: their own requests. ``state``: pending / approved / rejected / cancelled / voided / expired /
    used."""
    rows = authorisation.shop_approvals(db, ctx.authority, state=state, mine=mine)
    return schemas.ApprovalsOut(shop_id=shop_id, approvals=[schemas.to_approval_out(a) for a in rows])


@router.get("/shops/{shop_id}/approvals/{approval_id}", response_model=schemas.ApprovalOut)
@declare("staff.approval.request", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_approval(
    shop_id: str,
    approval_id: str,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> schemas.ApprovalOut:
    try:
        return schemas.to_approval_out(authorisation.get_approval(db, ctx.authority, approval_id))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/shops/{shop_id}/approvals/{approval_id}/decide", response_model=schemas.ApprovalOut)
@declare("staff.approval.decide", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def decide_approval(
    shop_id: str,
    approval_id: str,
    body: schemas.ApprovalDecideIn,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.ApprovalOut:
    """Approve or reject a pending request — in the app, as the signed-in Owner or Manager covering the shop.
    403 ``self-approval`` for the requester; 409 ``approval-not-pending``; 410 ``approval-expired``."""
    ctx.attribute(approval_id=approval_id, decision=body.decision)
    try:
        return schemas.to_approval_out(authorisation.decide(
            db, ctx.authority, approval_id, approve=body.decision == "approve", note=body.note,
            operation_ref=ctx.operation_ref))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)


@router.post("/shops/{shop_id}/approvals/{approval_id}/cancel", response_model=schemas.ApprovalOut)
@declare("staff.approval.request", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def cancel_approval(
    shop_id: str,
    approval_id: str,
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
    _principal: CommercePrincipal = Depends(_require_write),
) -> schemas.ApprovalOut:
    """The requester withdraws their own pending request. 409 ``approval-not-pending``."""
    try:
        return schemas.to_approval_out(authorisation.cancel(db, ctx.authority, approval_id))
    except memberships.GovernanceError as exc:
        raise governance_error(exc)

