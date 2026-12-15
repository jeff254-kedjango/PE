"""Shop governance (M8 / WP-C8): the caller's authority in a shop or business, invitations and memberships.

The rules this module keeps (the same boundary the database keeps: core/rls_governance.py):

  * **Identity is Weespas's.** A membership names a Weespas ``user_uuid``; the acting person is always the verified
    token ``sub``. Nothing here stores or checks a credential, and a Weespas role (staff / admin) opens nothing.
  * **The shop context is resolved, never taken.** ``shop_authority`` / ``business_authority`` derive the caller's
    role from ``businesses.owner_user_uuid`` and the caller's memberships IN FORCE (not revoked, not past their end)
    — on every request. A request names a ``shop_id`` in its path; what the caller may do there is this lookup's
    answer. No header, body field or setting carries a trusted scope.
  * **The Owner is the business owner** (``businesses.owner_user_uuid``) — not a membership row, and never the owner
    of a building.
  * **The Owner — and only the Owner — appoints and removes a Manager** (OD-30, decided 2026-12-08) and may assign
    Staff with a duty profile — by INVITATION: a membership exists only when the invited person, signed in as the
    Weespas subject the invitation names, accepts. There is no invitation token; knowing an invitation's id gives
    nobody else anything.
  * **A Manager manages the STAFF of its own scope, and nothing else** (OD-30): it invites a Staff member with one
    of the predefined approved duty profiles (OD-29), deactivates, reactivates and removes Staff — for the whole
    business when its membership is business-wide, for its ONE shop otherwise (not another shop, not business-wide
    Staff). Never a Manager, never itself, never outside that scope (``_governs``). **Staff grant nothing.**
  * **Nobody grants beyond their own authority** (``grant_within_authority``): the granter must itself be allowed
    everything the granted role and duty profile would be.
  * **History.** A membership is never deleted and what was granted is never edited; it is revoked once, with who,
    when and why. A Staff membership may be DEACTIVATED (who, when, why) and reactivated exactly as it was: while
    deactivated it is not in force — the person is refused on the next request, as after a removal.

Not addressed by the Owner's decision and kept on their safe minimum (docs/commerce/shop-governance.md §6): one
Manager in force per scope; a replacement is "remove, then invite" (no notice, no hand-over); when a Manager is
removed its unused approvals are voided and its unanswered Staff invitations are withdrawn, while the Staff
memberships already accepted stand.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.core.tenancy import ScopeError, validate_principal
from PE.commerce.models.business import Business
from PE.commerce.models.governance import (
    APPROVAL_APPROVED, APPROVAL_VOIDED, EFFECT_PERFORMED, EFFECT_REFUSED, INVITATION_ACCEPTED, INVITATION_DECLINED,
    INVITATION_PENDING, INVITATION_REVOKED, REASON_MAX, Membership, MembershipInvitation, PermissionApproval,
    PermissionDecision,
)
from PE.commerce.models.seller import Shop

STATE_ACTIVE, STATE_EXPIRED, STATE_REVOKED, STATE_DEACTIVATED = "active", "expired", "revoked", "deactivated"


class GovernanceError(Exception):
    """A governance action was refused. ``detail`` is a fixed word, safe to return."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Authority:
    """What the caller IS in a business (and, for a shop-scoped request, in that shop) right now."""
    user_uuid: str
    business_id: str
    shop_id: Optional[str]                  # the shop the request is about (None: a business-level request)
    role: str                               # owner | manager | staff
    duty_profile: Optional[str] = None
    membership_id: Optional[str] = None     # None: the Owner
    membership_shop_id: Optional[str] = None    # the scope of the membership (None: the whole business)

    def outcome(self, permission: str) -> str:
        return perms.evaluate(permission, self.role, self.duty_profile)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        from datetime import timezone
        return value.replace(tzinfo=timezone.utc)
    return value


def in_force(membership: Membership, now: Optional[datetime] = None) -> bool:
    now = now or utcnow()
    ends = _aware(membership.ends_at)
    return (membership.revoked_at is None and membership.suspended_at is None
            and (ends is None or ends > now))


def membership_state(membership: Membership, now: Optional[datetime] = None) -> str:
    if membership.revoked_at is not None:
        return STATE_REVOKED
    ends = _aware(membership.ends_at)
    if ends is not None and ends <= (now or utcnow()):
        return STATE_EXPIRED
    return STATE_DEACTIVATED if membership.suspended_at is not None else STATE_ACTIVE


def _active(query, now: datetime):
    """In force: not revoked, not deactivated, not past its end."""
    return query.filter(Membership.revoked_at.is_(None), Membership.suspended_at.is_(None),
                        or_(Membership.ends_at.is_(None), Membership.ends_at > now))


def _strongest(rows: list[Membership], shop_id: Optional[str]) -> Optional[Membership]:
    """Manager before Staff; then the membership that names this shop before a business-wide one."""
    if not rows:
        return None
    return sorted(rows, key=lambda m: (m.role != perms.MANAGER, m.shop_id != shop_id if shop_id else m.shop_id is not None,
                                       str(m.id)))[0]


def _is_owner(db: Session, business_id: str, user_uuid: str) -> bool:
    return db.query(Business.id).filter(Business.id == business_id,
                                        Business.owner_user_uuid == user_uuid).first() is not None


def business_authority(db: Session, user_uuid: str, business_id: str) -> Optional[Authority]:
    """The caller's authority in the business: its Owner, or an active member (any scope). None → the uniform 404."""
    if _is_owner(db, business_id, user_uuid):
        return Authority(user_uuid, business_id, None, perms.OWNER)
    rows = _active(db.query(Membership).filter(Membership.business_id == business_id,
                                               Membership.user_uuid == user_uuid), utcnow()).all()
    m = _strongest(rows, None)
    if m is None:
        return None
    return Authority(user_uuid, business_id, None, m.role, m.duty_profile, str(m.id), m.shop_id)


def shop_authority(db: Session, user_uuid: str, shop_id: str) -> Optional[Authority]:
    """The caller's authority in THIS shop: the Owner of its business, or a member whose membership in force covers
    the shop (the shop itself, or the whole business). None — an unknown shop, another business's shop, an ended or
    revoked membership — is answered with the uniform 404."""
    row = db.query(Shop.id, Shop.business_id).filter(Shop.id == shop_id).first()
    if row is None:
        return None
    business_id = str(row.business_id)
    if _is_owner(db, business_id, user_uuid):
        return Authority(user_uuid, business_id, shop_id, perms.OWNER)
    rows = _active(db.query(Membership).filter(
        Membership.business_id == business_id, Membership.user_uuid == user_uuid,
        or_(Membership.shop_id.is_(None), Membership.shop_id == shop_id)), utcnow()).all()
    m = _strongest(rows, shop_id)
    if m is None:
        return None
    return Authority(user_uuid, business_id, shop_id, m.role, m.duty_profile, str(m.id), m.shop_id)


def my_authorities(db: Session, user_uuid: str) -> list[dict]:
    """Every business the caller owns and every membership in force — what the seller console offers the person."""
    out: list[dict] = []
    owned = db.query(Business).filter(Business.owner_user_uuid == user_uuid).order_by(Business.created_at,
                                                                                     Business.id).all()
    for b in owned:
        out.append({"business_id": str(b.id), "business_name": b.trading_name, "shop_id": None, "role": perms.OWNER,
                    "duty_profile": None, "membership_id": None, "granted_at": b.created_at, "ends_at": None,
                    "shops": _shops(db, str(b.id), None)})
    rows = _active(db.query(Membership).filter(Membership.user_uuid == user_uuid), utcnow()).order_by(
        Membership.granted_at, Membership.id).all()
    names = {}
    if rows:
        names = {str(i.id): i.business_name for i in db.query(MembershipInvitation).filter(
            MembershipInvitation.id.in_([m.invitation_id for m in rows])).all()}
    for m in rows:
        out.append({"business_id": str(m.business_id), "business_name": names.get(str(m.invitation_id)),
                    "shop_id": m.shop_id, "role": m.role, "duty_profile": m.duty_profile, "membership_id": str(m.id),
                    "granted_at": m.granted_at, "ends_at": m.ends_at,
                    "shops": _shops(db, str(m.business_id), m.shop_id)})
    return out


def _shops(db: Session, business_id: str, shop_id: Optional[str]) -> list[dict]:
    """The shop locations an authority covers — public identifiers only (shop_id, name)."""
    q = db.query(Shop.id, Shop.name).filter(Shop.business_id == business_id)
    if shop_id is not None:
        q = q.filter(Shop.id == shop_id)
    return [{"shop_id": str(i), "name": n} for i, n in q.order_by(Shop.created_at, Shop.id).all()]


# ----------------------------- attribution -----------------------------

def record_decision(db: Session, authority: Authority, permission: str, *, outcome: str, effect: str,
                    operation_ref: str, reason: Optional[str] = None, approval: Optional[PermissionApproval] = None,
                    detail: Optional[dict] = None, shop_id: Optional[str] = None) -> PermissionDecision:
    """Append who did what under which permission (flushed and committed with the caller's transaction)."""
    row = PermissionDecision(
        actor_user_uuid=authority.user_uuid, actor_role=authority.role, duty_profile=authority.duty_profile,
        membership_id=authority.membership_id, business_id=authority.business_id,
        # the shop the action was about; for a business-level request of a shop-scoped member, the member's shop
        shop_id=(shop_id if shop_id is not None else authority.shop_id) or authority.membership_shop_id,
        permission=permission, outcome=outcome,
        effect=effect, reason=reason, operation_ref=operation_ref[:300],
        approval_id=str(approval.id) if approval is not None else None,
        approver_user_uuid=approval.decided_by if approval is not None else None,
        detail=json.dumps(detail, sort_keys=True) if detail else None)
    db.add(row)
    return row


def grant_within_authority(granter: Authority, role: str, duty_profile: Optional[str]) -> bool:
    """Nobody grants beyond their own authority: everything the granted role (and duty profile) would be allowed —
    or allowed with approval — the granter must itself be allowed outright."""
    for permission in perms.CATALOGUE:
        if perms.evaluate(permission.key, role, duty_profile) != perms.DENIED \
                and granter.outcome(permission.key) != perms.ALLOWED:
            return False
    return True


def _require(authority: Authority, permission: str) -> None:
    if authority.outcome(permission) != perms.ALLOWED:
        raise GovernanceError(403, "permission-denied")


# ----------------------------- who governs whom (OD-30, decided 2026-12-08) -----------------------------
OUTSIDE_SCOPE = "outside-scope"


def _refused(db: Session, authority: Authority, permission: str, operation_ref: str, reason: str, *,
             status: int = 403, code: Optional[str] = None, shop_id: Optional[str] = None,
             detail: Optional[dict] = None) -> GovernanceError:
    """A governance action was refused: nothing of it is kept (rollback), the refusal itself is attributed and
    committed at once, and the error is built. ``code`` is what the caller is told (default: ``reason``)."""
    db.rollback()
    try:
        record_decision(db, authority, permission, outcome=perms.DENIED, effect=EFFECT_REFUSED,
                        operation_ref=operation_ref, reason=reason, shop_id=shop_id, detail=detail)
        db.commit()
    except DBAPIError:                                    # the database would not take the row: still refused
        db.rollback()
    return GovernanceError(status, code or reason)


def _manager_memberships(db: Session, authority: Authority) -> list[Membership]:
    """The caller's own Manager memberships in force in this business (a person may manage more than one shop)."""
    return _active(db.query(Membership).filter(
        Membership.business_id == authority.business_id, Membership.user_uuid == authority.user_uuid,
        Membership.role == perms.MANAGER), utcnow()).order_by(Membership.granted_at, Membership.id).all()


def _governs(db: Session, authority: Authority, *, role: str, shop_id: Optional[str],
             user_uuid: Optional[str] = None, mine: Optional[list[Membership]] = None) -> Optional[Authority]:
    """The authority under which the caller governs a member (or an invitation) of ``role`` in the scope
    ``shop_id`` (None: the whole business) — or None when it does not.

      * the Owner governs every member of its business;
      * a Manager governs STAFF only, only inside the scope of one of its own Manager memberships in force — the
        whole business for a business-wide membership, its ONE shop otherwise (so a shop-scoped Manager reaches
        neither another shop nor a business-wide Staff member) — and never itself;
      * Staff govern nobody.

    The returned authority names the Manager membership that covers the scope: it is what the attribution row
    carries, and what the database policy of that row requires."""
    if authority.role == perms.OWNER:
        return authority
    if role != perms.STAFF or (user_uuid is not None and user_uuid == authority.user_uuid):
        return None
    for m in (_manager_memberships(db, authority) if mine is None else mine):
        if m.shop_id is None or m.shop_id == shop_id:
            return Authority(authority.user_uuid, authority.business_id, authority.shop_id, perms.MANAGER, None,
                             str(m.id), m.shop_id)
    return None


# ----------------------------- invitations -----------------------------

def _clean_reason(reason: Optional[str]) -> Optional[str]:
    if reason is None:
        return None
    reason = " ".join(reason.split())
    return reason[:REASON_MAX] or None


def invite(db: Session, authority: Authority, *, invitee_user_uuid: str, role: str,
           duty_profile: Optional[str] = None, shop_id: Optional[str] = None,
           expires_in_hours: Optional[int] = None, membership_ends_at: Optional[datetime] = None,
           operation_ref: str = "invite") -> MembershipInvitation:
    """ONE named Weespas person is offered a role — for the whole business or one shop. The Owner offers a Manager
    or a Staff role; a Manager offers a STAFF role with one of the predefined approved duty profiles, inside the
    scope of its own membership (OD-29 / OD-30). Refusals of a member are attributed."""
    if role not in perms.MEMBERSHIP_ROLES:
        raise GovernanceError(422, "role-invalid")
    if role == perms.STAFF and duty_profile not in perms.DUTY_PROFILES:
        raise GovernanceError(422, "duty-profile-required")       # only a predefined, approved duty profile (OD-29)
    if role == perms.MANAGER and duty_profile is not None:
        raise GovernanceError(422, "duty-profile-not-allowed")
    permission = "staff.manager.appoint" if role == perms.MANAGER else "staff.staff.assign"
    if authority.outcome(permission) != perms.ALLOWED:            # a Manager never appoints a Manager; Staff: nothing
        raise _refused(db, authority, permission, operation_ref, "permission-denied")
    acting = _governs(db, authority, role=role, shop_id=shop_id)
    if acting is None:                                            # a Manager outside the scope of its membership
        raise _refused(db, authority, permission, operation_ref, OUTSIDE_SCOPE)
    authority = acting
    if not grant_within_authority(authority, role, duty_profile):
        raise _refused(db, authority, permission, operation_ref, "grant-beyond-authority", shop_id=shop_id)
    try:
        invitee = validate_principal(invitee_user_uuid)
    except ScopeError:
        raise GovernanceError(422, "invitee-invalid")
    if authority.role == perms.OWNER:
        business = db.query(Business).filter(Business.id == authority.business_id).one_or_none()
        if business is None:
            raise GovernanceError(404, "not-found")
        owner_uuid, business_name = business.owner_user_uuid, business.trading_name
    else:
        # A Manager does not read the business record (it holds the private legal name and registration reference).
        # What it needs is on its own rows: a Manager is appointed by the Owner alone, so the Owner is who granted
        # its membership; the business's public trading name is the snapshot on its own invitation.
        own = db.query(Membership).filter(Membership.id == authority.membership_id,
                                          Membership.user_uuid == authority.user_uuid).one_or_none()
        offer = None if own is None else db.query(MembershipInvitation).filter(
            MembershipInvitation.id == own.invitation_id).one_or_none()
        if own is None or offer is None:
            raise GovernanceError(404, "not-found")
        owner_uuid, business_name = own.granted_by, offer.business_name
    if invitee == owner_uuid or invitee == authority.user_uuid:
        raise GovernanceError(422, "invitee-is-owner")
    if shop_id is not None and db.query(Shop.id).filter(
            Shop.id == shop_id, Shop.business_id == authority.business_id).first() is None:
        raise GovernanceError(422, "shop-not-in-business")
    now = utcnow()
    hours = settings.membership_invitation_ttl_hours if expires_in_hours is None else expires_in_hours
    if hours < 1 or hours > settings.membership_invitation_max_ttl_hours:
        raise GovernanceError(422, "expiry-invalid")
    expires_at = now + timedelta(hours=hours)
    ends_at = _aware(membership_ends_at)
    if ends_at is not None and ends_at <= expires_at:
        raise GovernanceError(422, "membership-end-invalid")

    scope = (Membership.business_id == authority.business_id,
             Membership.shop_id.is_(None) if shop_id is None else Membership.shop_id == shop_id)
    # A membership past its end still holds its place in the history indexes until it is closed: close it.
    for stale in db.query(Membership).filter(*scope, Membership.revoked_at.is_(None), Membership.ends_at.isnot(None),
                                             Membership.ends_at <= now).all():
        if _governs(db, authority, role=stale.role, shop_id=stale.shop_id, user_uuid=stale.user_uuid) is None:
            continue                                      # not the caller's to close (a Manager: only Staff, not itself)
        stale.revoked_by, stale.revoked_at, stale.revocation_reason = authority.user_uuid, now, "ended (expired)"
    db.flush()
    if db.query(Membership.id).filter(*scope, Membership.user_uuid == invitee,
                                      Membership.revoked_at.is_(None)).first() is not None:
        db.rollback()
        raise GovernanceError(409, "membership-exists")
    if role == perms.MANAGER and db.query(Membership.id).filter(
            *scope, Membership.role == perms.MANAGER, Membership.revoked_at.is_(None)).first() is not None:
        db.rollback()
        raise GovernanceError(409, "manager-exists")          # safe minimum (OD-30): remove, then appoint
    pending = db.query(MembershipInvitation).filter(
        MembershipInvitation.business_id == authority.business_id,
        MembershipInvitation.shop_id.is_(None) if shop_id is None else MembershipInvitation.shop_id == shop_id,
        MembershipInvitation.invitee_user_uuid == invitee, MembershipInvitation.state == INVITATION_PENDING).first()
    if pending is not None:
        if _aware(pending.expires_at) > now:
            db.rollback()
            raise GovernanceError(409, "invitation-pending")
        pending.state, pending.revoked_by, pending.revoked_at = INVITATION_REVOKED, authority.user_uuid, now
        pending.revocation_reason = "expired"
        db.flush()
    invitation = MembershipInvitation(
        business_id=authority.business_id, shop_id=shop_id, business_name=business_name,
        invitee_user_uuid=invitee, role=role, duty_profile=duty_profile, invited_by=authority.user_uuid,
        created_at=now, expires_at=expires_at, membership_ends_at=ends_at)
    db.add(invitation)
    try:
        db.flush()
        record_decision(db, authority, "staff.manager.appoint" if role == perms.MANAGER else "staff.staff.assign",
                        outcome=perms.ALLOWED, effect=EFFECT_PERFORMED, operation_ref=operation_ref, shop_id=shop_id,
                        detail={"invitation_id": str(invitation.id), "invitee": invitee, "role": role,
                                "duty_profile": duty_profile})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise GovernanceError(409, "invitation-pending")
    db.refresh(invitation)
    return invitation


def invitation_state(invitation: MembershipInvitation, now: Optional[datetime] = None) -> str:
    if invitation.state == INVITATION_PENDING and _aware(invitation.expires_at) <= (now or utcnow()):
        return "expired"
    return invitation.state


def business_invitations(db: Session, authority: Authority, state: Optional[str] = None) -> list[MembershipInvitation]:
    """The Owner: every invitation of the business. A Manager: the Staff invitations of its scope."""
    rows = db.query(MembershipInvitation).filter(MembershipInvitation.business_id == authority.business_id).order_by(
        MembershipInvitation.created_at.desc(), MembershipInvitation.id).all()
    mine = [] if authority.role == perms.OWNER else _manager_memberships(db, authority)
    return [r for r in rows if (state is None or invitation_state(r) == state)
            and _governs(db, authority, role=r.role, shop_id=r.shop_id, mine=mine) is not None]


def my_invitations(db: Session, user_uuid: str, state: Optional[str] = None) -> list[MembershipInvitation]:
    rows = db.query(MembershipInvitation).filter(MembershipInvitation.invitee_user_uuid == user_uuid).order_by(
        MembershipInvitation.created_at.desc(), MembershipInvitation.id).all()
    return [r for r in rows if state is None or invitation_state(r) == state]


def _my_invitation(db: Session, user_uuid: str, invitation_id: str) -> MembershipInvitation:
    """The invitation, only for the person it names. Anybody else — the Owner included — gets the uniform 404 here:
    an invitation is answered by the invited person and nobody else."""
    q = db.query(MembershipInvitation).filter(MembershipInvitation.id == invitation_id,
                                              MembershipInvitation.invitee_user_uuid == user_uuid)
    invitation = q.populate_existing().with_for_update().one_or_none()
    if invitation is None:
        db.rollback()
        raise GovernanceError(404, "not-found")
    return invitation


def accept_invitation(db: Session, user_uuid: str, invitation_id: str) -> Membership:
    """The INVITED person accepts: the membership is created exactly as offered, in the same transaction."""
    invitation = _my_invitation(db, user_uuid, invitation_id)
    now = utcnow()
    if invitation.state != INVITATION_PENDING:
        db.rollback()
        raise GovernanceError(409, "invitation-not-pending")
    if _aware(invitation.expires_at) <= now:
        db.rollback()
        raise GovernanceError(410, "invitation-expired")
    membership = Membership(
        business_id=invitation.business_id, shop_id=invitation.shop_id, user_uuid=user_uuid, role=invitation.role,
        duty_profile=invitation.duty_profile, invitation_id=str(invitation.id), granted_by=invitation.invited_by,
        granted_at=now, ends_at=invitation.membership_ends_at)
    db.add(membership)
    try:
        db.flush()
        invitation.state, invitation.responded_at = INVITATION_ACCEPTED, now
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        text_ = str(getattr(exc, "orig", exc))
        raise GovernanceError(409, "manager-exists" if "active_manager" in text_ else "membership-exists")
    except DBAPIError:
        db.rollback()                                     # a database guard refused it (e.g. it expired meanwhile)
        raise GovernanceError(409, "invitation-not-acceptable")
    db.refresh(membership)
    return membership


def decline_invitation(db: Session, user_uuid: str, invitation_id: str) -> MembershipInvitation:
    invitation = _my_invitation(db, user_uuid, invitation_id)
    if invitation.state != INVITATION_PENDING:
        db.rollback()
        raise GovernanceError(409, "invitation-not-pending")
    invitation.state, invitation.responded_at = INVITATION_DECLINED, utcnow()
    db.commit()
    db.refresh(invitation)
    return invitation


def revoke_invitation(db: Session, authority: Authority, invitation_id: str,
                      reason: Optional[str] = None, operation_ref: str = "revoke-invitation") -> MembershipInvitation:
    """The Owner withdraws a pending invitation; a Manager a pending STAFF invitation of its scope (any other is
    the uniform 404 for it, and the attempt is attributed)."""
    _require(authority, "staff.invitation.revoke")
    invitation = db.query(MembershipInvitation).filter(
        MembershipInvitation.id == invitation_id,
        MembershipInvitation.business_id == authority.business_id).populate_existing().with_for_update().one_or_none()
    if invitation is None or _governs(db, authority, role=invitation.role, shop_id=invitation.shop_id) is None:
        if authority.role != perms.OWNER:
            raise _refused(db, authority, "staff.invitation.revoke", operation_ref, OUTSIDE_SCOPE, status=404,
                           code="not-found")
        db.rollback()
        raise GovernanceError(404, "not-found")
    if invitation.state != INVITATION_PENDING:
        db.rollback()
        raise GovernanceError(409, "invitation-not-pending")
    invitation.state, invitation.revoked_by, invitation.revoked_at = INVITATION_REVOKED, authority.user_uuid, utcnow()
    invitation.revocation_reason = _clean_reason(reason)
    db.commit()                               # with the attribution row the engine added (core/shop_context.py)
    db.refresh(invitation)
    return invitation


# ----------------------------- memberships -----------------------------

def business_members(db: Session, authority: Authority,
                     include_ended: bool = False) -> tuple[Optional[Business], list[Membership]]:
    """The Owner: the business record and every member. A Manager: the STAFF of its scope (no business record — a
    member does not read it — and no Manager). A deactivated Staff member is listed (state ``deactivated``): it is
    what the governor reactivates or removes; ``include_ended`` adds the expired and revoked ones."""
    business = None
    if authority.role == perms.OWNER:
        business = db.query(Business).filter(Business.id == authority.business_id).one()
    rows = db.query(Membership).filter(Membership.business_id == authority.business_id).order_by(
        Membership.granted_at, Membership.id).all()
    mine = [] if authority.role == perms.OWNER else _manager_memberships(db, authority)
    rows = [m for m in rows if _governs(db, authority, role=m.role, shop_id=m.shop_id, user_uuid=m.user_uuid,
                                        mine=mine) is not None]
    if not include_ended:
        rows = [m for m in rows if membership_state(m) in (STATE_ACTIVE, STATE_DEACTIVATED)]
    return business, rows


def _governed_member(db: Session, authority: Authority, membership_id: str, general: str,
                     operation_ref: str) -> tuple[Membership, Authority]:
    """The membership (locked) and the authority under which the caller governs it. A membership of another
    business, an unknown one, and — for a Manager — a Manager's, its own or one outside its scope are the SAME
    uniform 404; a member's attempt is attributed under the route's general permission."""
    membership = db.query(Membership).filter(
        Membership.id == membership_id,
        Membership.business_id == authority.business_id).populate_existing().with_for_update().one_or_none()
    acting = None if membership is None else _governs(
        db, authority, role=membership.role, shop_id=membership.shop_id, user_uuid=membership.user_uuid)
    if membership is None or acting is None:
        if authority.role != perms.OWNER:
            raise _refused(db, authority, general, operation_ref, OUTSIDE_SCOPE, status=404, code="not-found")
        db.rollback()
        raise GovernanceError(404, "not-found")
    return membership, acting


def revoke_membership(db: Session, authority: Authority, membership_id: str, reason: Optional[str] = None,
                      operation_ref: str = "revoke-membership") -> Membership:
    """The Owner removes a Manager or a Staff member; a Manager removes a STAFF member of its scope (OD-30) —
    effective on the member's NEXT request, whatever the state of that person's Weespas session.

    A removed Manager (the Owner's act alone) leaves nothing half-granted — safe minimum, the Owner's decision does
    not say what happens to a removed Manager's grants: the approvals it gave and that were not yet used are voided,
    and the Staff invitations it issued and that nobody answered yet are withdrawn (unless another Manager membership
    of the same person still covers them). Staff memberships already accepted stand; the Owner sees who granted
    each."""
    membership, authority = _governed_member(db, authority, membership_id, "staff.member.remove", operation_ref)
    permission = "staff.manager.remove" if membership.role == perms.MANAGER else "staff.staff.remove"
    if authority.outcome(permission) != perms.ALLOWED:
        raise _refused(db, authority, permission, operation_ref, "permission-denied", shop_id=membership.shop_id)
    if membership.revoked_at is not None:
        db.rollback()
        raise GovernanceError(409, "membership-not-active")
    now = utcnow()
    membership.revoked_by, membership.revoked_at = authority.user_uuid, now
    membership.revocation_reason = _clean_reason(reason)
    voided = withdrawn = 0
    if membership.role == perms.MANAGER:
        for approval in db.query(PermissionApproval).filter(
                PermissionApproval.business_id == authority.business_id,
                PermissionApproval.decided_membership_id == str(membership.id),
                PermissionApproval.state == APPROVAL_APPROVED, PermissionApproval.consumed_at.is_(None)).all():
            approval.state = APPROVAL_VOIDED
            voided += 1
        others = [m for m in _active(db.query(Membership).filter(
            Membership.business_id == authority.business_id, Membership.user_uuid == membership.user_uuid,
            Membership.role == perms.MANAGER, Membership.id != membership.id), now).all()]
        for invitation in db.query(MembershipInvitation).filter(
                MembershipInvitation.business_id == authority.business_id,
                MembershipInvitation.invited_by == membership.user_uuid,
                MembershipInvitation.state == INVITATION_PENDING).all():
            if any(o.shop_id is None or o.shop_id == invitation.shop_id for o in others):
                continue
            invitation.state, invitation.revoked_by, invitation.revoked_at = INVITATION_REVOKED, authority.user_uuid, now
            invitation.revocation_reason = "the inviting Manager was removed"
            withdrawn += 1
    record_decision(db, authority, permission, outcome=perms.ALLOWED, effect=EFFECT_PERFORMED,
                    operation_ref=operation_ref, shop_id=membership.shop_id,
                    detail={"membership_id": str(membership.id), "member": membership.user_uuid,
                            "approvals_voided": voided, "invitations_withdrawn": withdrawn})
    db.commit()
    db.refresh(membership)
    return membership


def deactivate_membership(db: Session, authority: Authority, membership_id: str, reason: Optional[str] = None,
                          operation_ref: str = "deactivate-membership") -> Membership:
    """The Owner, or a Manager within its scope, DEACTIVATES a Staff member (OD-30): the membership stays — same
    person, shop and duty profile — but is not in force, so the person is refused on the NEXT request, as after a
    removal, until it is reactivated. Who, when and why are on the row; the act is in the decision log.
    409 ``deactivation-staff-only`` (a Manager is appointed and removed by the Owner; it is not deactivated),
    ``membership-not-active`` (revoked or past its end), ``membership-deactivated`` (already)."""
    membership, authority = _governed_member(db, authority, membership_id, "staff.member.deactivate", operation_ref)
    if membership.role != perms.STAFF:
        db.rollback()
        raise GovernanceError(409, "deactivation-staff-only")
    if authority.outcome("staff.staff.deactivate") != perms.ALLOWED:
        raise _refused(db, authority, "staff.staff.deactivate", operation_ref, "permission-denied",
                       shop_id=membership.shop_id)
    state = membership_state(membership)
    if state != STATE_ACTIVE:
        db.rollback()
        raise GovernanceError(409, "membership-deactivated" if state == STATE_DEACTIVATED else "membership-not-active")
    membership.suspended_by, membership.suspended_at = authority.user_uuid, utcnow()
    membership.suspension_reason = _clean_reason(reason)
    record_decision(db, authority, "staff.staff.deactivate", outcome=perms.ALLOWED, effect=EFFECT_PERFORMED,
                    operation_ref=operation_ref, shop_id=membership.shop_id,
                    detail={"membership_id": str(membership.id), "member": membership.user_uuid})
    db.commit()
    db.refresh(membership)
    return membership


def reactivate_membership(db: Session, authority: Authority, membership_id: str,
                          operation_ref: str = "reactivate-membership") -> Membership:
    """The Owner, or a Manager within its scope, lifts a deactivation: the membership is in force again EXACTLY as
    it was granted (nothing is granted anew, so nothing can be widened). 409 ``membership-not-deactivated``;
    ``membership-not-active`` when it was revoked or reached its end meanwhile."""
    membership, authority = _governed_member(db, authority, membership_id, "staff.member.deactivate", operation_ref)
    if authority.outcome("staff.staff.reactivate") != perms.ALLOWED:
        raise _refused(db, authority, "staff.staff.reactivate", operation_ref, "permission-denied",
                       shop_id=membership.shop_id)
    state = membership_state(membership)
    if state != STATE_DEACTIVATED:
        db.rollback()
        raise GovernanceError(409, "membership-not-deactivated" if state == STATE_ACTIVE else "membership-not-active")
    if not grant_within_authority(authority, membership.role, membership.duty_profile):
        raise _refused(db, authority, "staff.staff.reactivate", operation_ref, "grant-beyond-authority",
                       shop_id=membership.shop_id)
    previous = {"deactivated_by": membership.suspended_by}
    membership.suspended_by = membership.suspended_at = membership.suspension_reason = None
    record_decision(db, authority, "staff.staff.reactivate", outcome=perms.ALLOWED, effect=EFFECT_PERFORMED,
                    operation_ref=operation_ref, shop_id=membership.shop_id,
                    detail={"membership_id": str(membership.id), "member": membership.user_uuid, **previous})
    db.commit()
    db.refresh(membership)
    return membership


def business_decisions(db: Session, authority: Authority, *, shop_id: Optional[str] = None, limit: int = 100,
                       before: Optional[datetime] = None) -> list[PermissionDecision]:
    q = db.query(PermissionDecision).filter(PermissionDecision.business_id == authority.business_id)
    if shop_id is not None:
        q = q.filter(PermissionDecision.shop_id == shop_id)
    if before is not None:
        q = q.filter(PermissionDecision.created_at < before)
    return q.order_by(PermissionDecision.created_at.desc(), PermissionDecision.id).limit(max(1, min(limit, 500))).all()
