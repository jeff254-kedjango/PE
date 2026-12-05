"""Who may decide a building review (OD-30 — Owner direction of 2026-12-05).

The Owner's direction: accepting (or rejecting) a building-reference review requires a reviewer SPECIFICALLY
DESIGNATED by the Project Owner. Implemented as:

  * WHO: a Weespas-verified subject. The operator presents a Commerce token Weespas minted for their own signed-in
    account (``--token-file``; never on the command line). It is verified exactly as an API request is: RS256
    signature with the PUBLIC key, expiry, the commerce scope (core/auth.py ``verify_token``), then the Weespas
    session authority confirms the session is in force NOW and names the account's current role
    (services/session_authority.py — fail closed: no answer, no decision). The ``sub`` it confirms is the reviewer.
    The free-text ``--actor`` label stays descriptive audit text only; the database login and the OS account stay
    supporting evidence only (building_identity.system_principal).
  * DESIGNATED: the subject's latest row in ``building_reviewer_designations`` (models/business.py) is a
    ``designate`` in force (``effective_from`` <= database now). The table is append-only and written ONLY by the
    migration credential (``building_references designate-reviewer`` / ``withdraw-reviewer``) — the runtime and
    service roles may only read it, so no Commerce process can designate itself.
  * DEFAULT: nobody. An empty table refuses every operator. No role grants it — a Weespas ``staff`` / ``admin``
    token, or a Commerce Manager (which does not exist yet: WP-C8), decides nothing without a designation.

``reject``: the WP-C7 contract defines no rejection of a review (its states are open / accepted / superseded;
``superseded`` is written by the system, never by a person). Only acceptance is gated here because only acceptance
exists; a rejection decision, once the Owner defines it, goes through ``require_designated`` the same way.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from PE.commerce.models.business import DESIGNATE, BuildingReviewerDesignation

SUBJECT_MAX = 255


class ReviewerRefused(RuntimeError):
    """The operator is not an authenticated, designated reviewer. ``subject`` is the verified subject (or None)."""

    def __init__(self, reason: str, *, subject: Optional[str] = None, evidence: Optional[dict] = None):
        super().__init__(reason)
        self.reason = reason
        self.subject = subject
        self.evidence = evidence or {}


@dataclass(frozen=True)
class VerifiedReviewer:
    """An operator identity verified by Weespas — what a decision records about how its reviewer was authenticated.
    Never a credential: the token is kept only as its SHA-256."""
    subject: str
    role: str
    session_id: Optional[str]
    token_sha256: str
    authority: str                         # "weespas session authority" | "disabled (not a production mode)"
    verified_at_unix: float = field(default_factory=time.time)

    def evidence(self) -> dict:
        return {"issuer": "weespas", "subject": self.subject, "role_at_decision": self.role,
                "session_id": self.session_id, "token_sha256": self.token_sha256, "authority": self.authority,
                "verified_at_unix": round(self.verified_at_unix, 3)}


def verify_reviewer_token(token: str) -> VerifiedReviewer:
    """The operator's Commerce token → a verified reviewer identity, or ReviewerRefused. Offline checks first
    (signature, expiry, scope), then the Weespas session authority (revoked → refused; no answer → refused)."""
    from fastapi import HTTPException

    from PE.commerce.core.auth import verify_token
    from PE.commerce.core.config import settings
    from PE.commerce.services import session_authority

    token = (token or "").strip()
    if not token:
        raise ReviewerRefused("no reviewer token was presented (--token-file): the reviewer is not identified")
    if not settings.auth_enabled:
        raise ReviewerRefused("token verification is not configured (no JWT public key): the reviewer cannot be "
                              "identified")
    try:
        payload = verify_token(token)
    except HTTPException as exc:
        raise ReviewerRefused(f"the reviewer token is not valid ({exc.detail})") from None
    try:
        answer = session_authority.check(token, payload)
    except session_authority.AuthorityUnavailable:
        raise ReviewerRefused("the Weespas session authority could not confirm the reviewer's session "
                              "(fail closed)", subject=str(payload.get("sub"))) from None
    if not answer.active:
        raise ReviewerRefused("the reviewer's Weespas session is no longer in force", subject=str(payload.get("sub")))
    role = str(payload.get("role", "user"))
    if answer.role is not None and role != "user" and role != answer.role:
        role = "user"                       # a role the account no longer holds is not honoured (core/auth.py)
    subject = str(payload["sub"])
    if len(subject) > SUBJECT_MAX:
        raise ReviewerRefused("the reviewer subject is malformed")
    return VerifiedReviewer(
        subject=subject, role=role, session_id=str(payload["sid"]) if payload.get("sid") else None,
        token_sha256=hashlib.sha256(token.encode()).hexdigest(),
        authority=("weespas session authority" if settings.session_authority_required
                   else "disabled (not a production mode)"))


def designation_in_force(db: Session, subject: str) -> Optional[BuildingReviewerDesignation]:
    """The subject's designation in force now (database time), or None: its LATEST row must be a ``designate``
    whose ``effective_from`` has come. A later ``withdraw`` ends it; a designation that is not yet effective is
    not one."""
    if not isinstance(subject, str) or not subject.strip():
        return None
    latest = (db.query(BuildingReviewerDesignation)
              .filter(BuildingReviewerDesignation.subject == subject)
              .order_by(BuildingReviewerDesignation.id.desc()).first())
    if latest is None or latest.action != DESIGNATE:
        return None
    effective = db.query(func.now() >= BuildingReviewerDesignation.effective_from).filter(
        BuildingReviewerDesignation.id == latest.id).scalar()
    return latest if effective else None


def require_designated(db: Session, reviewer: Optional[VerifiedReviewer]) -> BuildingReviewerDesignation:
    """The designation that authorises ``reviewer`` to decide a building review — or ReviewerRefused."""
    if reviewer is None:
        raise ReviewerRefused("a building review is decided only by a reviewer the Project Owner designated, "
                              "identified through Weespas (--token-file); none was presented")
    designation = designation_in_force(db, reviewer.subject)
    if designation is None:
        raise ReviewerRefused("the verified operator is not a building-review reviewer designated by the Project "
                              "Owner (no designation in force)", subject=reviewer.subject,
                              evidence=reviewer.evidence())
    return designation
