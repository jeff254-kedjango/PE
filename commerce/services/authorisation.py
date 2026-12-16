"""The permission engine at work (M8 / WP-C8): authorise one action of one person in one shop, with approval where
the outcome demands it, and leave the attribution.

    authority (services/memberships.py)  +  permission (core/permissions.py)  →  allowed | denied | approval_required

  * **allowed** — the action proceeds; a sensitive one appends a ``permission_decisions`` row that commits WITH the
    action (same transaction: no action without its attribution, no attribution of an action that failed).
  * **denied** — refused (403 ``permission-denied``); the refusal is recorded and committed at once.
  * **approval_required** — refused (403 ``approval-required``) unless the request names an approval that is VALID
    for it. The refused attempt itself files the approval request — the server records what was attempted (operation,
    digest of method + path + body, the body for the approver to read), so the approver decides on what the server
    saw, not on a description the requester typed. A Manager whose membership covers the shop, or the business Owner,
    approves or rejects it IN THE APP, signed in as themselves; the actor then repeats the SAME request with the
    approval's id. The approval is bound to the actor, the shop, the permission and the operation digest, is decided
    by another person, expires, and is used once. Both persons are in the decision row.

The approver is a Weespas-authenticated member approving in-app: no second credential exists. A PIN (the plan
mentions "PIN or in-app confirmation") is NOT built: ``confirmation_method`` admits ``in_app`` only. If the Owner
decides for one, it is a confirmation factor bound to the approver's membership — never an identity.

The database keeps the same rules for whoever holds the runtime credential (core/rls_governance.py): who may file,
decide, void and use an approval, that it is used once, and that a decision claiming an approval names a valid one.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Optional

from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.models.governance import (
    APPROVAL_APPROVED, APPROVAL_CANCELLED, APPROVAL_PENDING, APPROVAL_REJECTED, EFFECT_PERFORMED, EFFECT_REFUSED,
    OPERATION_DETAIL_MAX, PermissionApproval, PermissionDecision,
)
from PE.commerce.services.memberships import Authority, GovernanceError, _aware, _clean_reason, record_decision

APPROVAL_HEADER = "X-PE-Approval-Id"


class Refused(GovernanceError):
    """The engine refused the action. ``approval_id``: the request to be approved (approval-required)."""

    def __init__(self, status_code: int, detail: str, *, permission: Optional[str] = None,
                 approval_id: Optional[str] = None) -> None:
        super().__init__(status_code, detail)
        self.permission = permission
        self.approval_id = approval_id


def operation_digest(method: str, path: str, query: str = "", body: bytes = b"") -> str:
    """What an approval is bound to: SHA-256 over the method, the path, the query string and the body bytes."""
    h = hashlib.sha256()
    for part in (method.upper().encode(), path.encode(), query.encode(), body):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


def approval_state(approval: PermissionApproval) -> str:
    if approval.state in (APPROVAL_PENDING, APPROVAL_APPROVED) and approval.consumed_at is None \
            and _aware(approval.expires_at) <= utcnow():
        return "expired"
    if approval.state == APPROVAL_APPROVED and approval.consumed_at is not None:
        return "used"
    return approval.state


def _refuse(db: Session, authority: Authority, permission: str, outcome: str, operation_ref: str, reason: str,
            status: int = 403, approval_id: Optional[str] = None, detail: Optional[dict] = None) -> Refused:
    """Record the refusal (committed now — the request ends here) and build the error."""
    try:
        record_decision(db, authority, permission, outcome=outcome, effect=EFFECT_REFUSED,
                        operation_ref=operation_ref, reason=reason, detail=detail)
        db.commit()
    except DBAPIError:                                    # the database would not take the row: still refused
        db.rollback()
    return Refused(status, reason, permission=permission, approval_id=approval_id)


def authorise(db: Session, authority: Authority, permission: str, *, operation_ref: str,
              digest: Optional[str] = None, operation_detail: Optional[str] = None,
              approval_id: Optional[str] = None) -> Optional[PermissionDecision]:
    """Authorise ``permission`` for ``authority``; raises Refused. Returns the (uncommitted) attribution row of a
    sensitive allowed action — it commits with the caller's action."""
    entry = perms.PERMISSIONS.get(permission)
    if entry is None:
        raise Refused(403, "permission-denied", permission=permission)
    outcome = authority.outcome(permission)
    if outcome == perms.ALLOWED:
        if not entry.sensitive:
            return None
        return record_decision(db, authority, permission, outcome=outcome, effect=EFFECT_PERFORMED,
                               operation_ref=operation_ref)
    if outcome != perms.APPROVAL_REQUIRED:
        raise _refuse(db, authority, permission, perms.DENIED, operation_ref, "permission-denied")
    # --- approval required ---
    if authority.membership_id is None or authority.shop_id is None or digest is None:
        raise _refuse(db, authority, permission, outcome, operation_ref, "permission-denied")
    if approval_id is None:
        approval = _file_request(db, authority, permission, operation_ref, digest, operation_detail)
        raise _refuse(db, authority, permission, outcome, operation_ref, "approval-required",
                      approval_id=str(approval.id), detail={"approval_id": str(approval.id)})
    approval = db.query(PermissionApproval).filter(
        PermissionApproval.id == approval_id, PermissionApproval.requested_by == authority.user_uuid,
    ).populate_existing().with_for_update().one_or_none()
    now = utcnow()
    if (approval is None or approval.state != APPROVAL_APPROVED or approval.consumed_at is not None
            or _aware(approval.expires_at) <= now or approval.shop_id != authority.shop_id
            or approval.business_id != authority.business_id or approval.permission != permission
            or approval.operation_ref != operation_ref or approval.operation_digest != digest
            or approval.decided_by is None or approval.decided_by == authority.user_uuid):
        db.rollback()
        raise _refuse(db, authority, permission, outcome, operation_ref, "approval-invalid")
    row = record_decision(db, authority, permission, outcome=outcome, effect=EFFECT_PERFORMED,
                          operation_ref=operation_ref, approval=approval)
    # The approval is USED when the action commits (below): the decision row is written while the approval is still
    # unused — what the database guard requires — and the approval is marked used in the same transaction.
    db.info.setdefault(_TO_CONSUME, []).append((approval, now))
    return row


_TO_CONSUME = "pe_approvals_to_consume"


def consume_approvals_now(db: Session) -> int:
    """Use the approvals of this transaction's admitted actions NOW, in the order the database requires — for an
    action whose own row is checked against its approval in the same transaction (2026-12-16, C10 defect 1B: a
    Manager financial write under ``approval_required``; ``financial_records_guard`` requires the approval to be
    consumed by this transaction BEFORE the record is inserted, and the record is flushed long before commit).

      1. flush: the permission-decision row is written while the approval is still approved and unused (what
         ``permission_decisions_guard`` requires);
      2. mark each approval used and flush that update;
      — then the caller inserts its record. All of it commits, or none of it: a rollback undoes the consumption
      (``after_rollback`` forgets the pending list), so a failed action never leaves an approval used.

    Returns the number of approvals consumed. Idempotent: the pending list is emptied, so ``before_commit`` does
    nothing more for them."""
    pending = db.info.pop(_TO_CONSUME, None)
    if not pending:
        return 0
    db.flush()
    for approval, when in pending:
        approval.consumed_at = when
    db.flush()
    return len(pending)


@event.listens_for(Session, "before_commit")
def _consume_approvals(session):
    pending = session.info.pop(_TO_CONSUME, None)
    if pending:
        session.flush()                                   # the decision rows first …
        for approval, when in pending:
            approval.consumed_at = when                   # … then each approval is used, once, in this commit


@event.listens_for(Session, "after_rollback")
def _forget_approvals(session):
    session.info.pop(_TO_CONSUME, None)                   # nothing was performed: nothing was used


def _file_request(db: Session, authority: Authority, permission: str, operation_ref: str, digest: str,
                  operation_detail: Optional[str]) -> PermissionApproval:
    """The pending approval request of this actor for exactly this operation (one per actor / shop / permission /
    digest: a repeated attempt returns the same request)."""
    if operation_detail is not None and len(operation_detail) > OPERATION_DETAIL_MAX:
        raise _refuse(db, authority, permission, perms.APPROVAL_REQUIRED, operation_ref,
                      "operation-too-large-for-approval", status=413)
    now = utcnow()

    def pending():
        return db.query(PermissionApproval).filter(
            PermissionApproval.requested_by == authority.user_uuid, PermissionApproval.shop_id == authority.shop_id,
            PermissionApproval.permission == permission, PermissionApproval.operation_digest == digest,
            PermissionApproval.state == APPROVAL_PENDING).first()

    existing = pending()
    if existing is not None:
        if _aware(existing.expires_at) > now:
            return existing
        existing.state = APPROVAL_CANCELLED                # an expired request is closed; a new one replaces it
        db.flush()
    approval = PermissionApproval(
        business_id=authority.business_id, shop_id=authority.shop_id, permission=permission,
        operation_ref=operation_ref[:300], operation_digest=digest, operation_detail=operation_detail,
        requested_by=authority.user_uuid, requested_membership_id=authority.membership_id, requested_at=now,
        expires_at=now + timedelta(minutes=max(1, settings.approval_ttl_minutes)))
    db.add(approval)
    try:
        db.commit()
    except IntegrityError:                                # a concurrent attempt filed it
        db.rollback()
        approval = pending()
        if approval is None:
            raise
    return approval


# ----------------------------- the approver's side -----------------------------

def shop_approvals(db: Session, authority: Authority, *, state: Optional[str] = None,
                   mine: bool = False) -> list[PermissionApproval]:
    """The shop's approval requests for an approver (Owner / covering Manager); a member's own otherwise."""
    q = db.query(PermissionApproval).filter(PermissionApproval.shop_id == authority.shop_id)
    if mine or authority.outcome("staff.approval.read") != perms.ALLOWED:
        q = q.filter(PermissionApproval.requested_by == authority.user_uuid)
    rows = q.order_by(PermissionApproval.requested_at.desc(), PermissionApproval.id).limit(200).all()
    return [r for r in rows if state is None or approval_state(r) == state]


def get_approval(db: Session, authority: Authority, approval_id: str, *, for_update: bool = False) -> PermissionApproval:
    q = db.query(PermissionApproval).filter(PermissionApproval.id == approval_id,
                                            PermissionApproval.shop_id == authority.shop_id)
    if authority.outcome("staff.approval.read") != perms.ALLOWED:
        q = q.filter(PermissionApproval.requested_by == authority.user_uuid)
    if for_update:
        q = q.populate_existing().with_for_update()
    approval = q.one_or_none()
    if approval is None:
        db.rollback()
        raise GovernanceError(404, "not-found")
    return approval


def decide(db: Session, authority: Authority, approval_id: str, *, approve: bool, note: Optional[str] = None,
           operation_ref: str = "decide-approval") -> PermissionApproval:
    """The Owner or a Manager covering the shop approves or rejects — as themselves, in the app, once; never the
    person who asked."""
    if authority.outcome("staff.approval.decide") != perms.ALLOWED:
        raise _refuse(db, authority, "staff.approval.decide", perms.DENIED, operation_ref, "permission-denied")
    approval = get_approval(db, authority, approval_id, for_update=True)
    if approval.requested_by == authority.user_uuid:
        db.rollback()
        raise _refuse(db, authority, "staff.approval.decide", perms.DENIED, operation_ref, "self-approval")
    if approval.state != APPROVAL_PENDING:
        db.rollback()
        raise GovernanceError(409, "approval-not-pending")
    now = utcnow()
    if _aware(approval.expires_at) <= now:
        db.rollback()
        raise GovernanceError(410, "approval-expired")
    approval.state = APPROVAL_APPROVED if approve else APPROVAL_REJECTED
    approval.decided_by, approval.decided_role = authority.user_uuid, authority.role
    approval.decided_membership_id, approval.decided_at = authority.membership_id, now
    approval.decision_note = _clean_reason(note)
    try:
        db.commit()                           # with the attribution row the engine added (core/shop_context.py)
    except DBAPIError:
        db.rollback()
        raise GovernanceError(409, "approval-not-decidable")
    db.refresh(approval)
    return approval


def cancel(db: Session, authority: Authority, approval_id: str) -> PermissionApproval:
    """The requester withdraws their own pending request."""
    approval = db.query(PermissionApproval).filter(
        PermissionApproval.id == approval_id, PermissionApproval.shop_id == authority.shop_id,
        PermissionApproval.requested_by == authority.user_uuid).populate_existing().with_for_update().one_or_none()
    if approval is None:
        db.rollback()
        raise GovernanceError(404, "not-found")
    if approval.state != APPROVAL_PENDING:
        db.rollback()
        raise GovernanceError(409, "approval-not-pending")
    approval.state = APPROVAL_CANCELLED
    db.commit()
    db.refresh(approval)
    return approval
