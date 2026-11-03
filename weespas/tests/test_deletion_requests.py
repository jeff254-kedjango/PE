"""Staff deletion requests can never delete an admin.

Admins can carry a different primary `users.role` than `admin` (multi-role accounts —
e.g. `promote_to_agent` rewrites the primary role to AGENT while `admin` stays in
user_roles). The guard must therefore look at the full role set, both when staff file
the request and again when an admin approves it (the target may have become an admin
in between).
"""
import pytest
from fastapi import HTTPException

from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.routers import admin as admin_router
from PE.weespas.routers import staff as staff_router
from PE.weespas.schemas.auth import DeletionRequestCreate, DeletionReviewRequest

from tests.auth_helpers import make_user, memory_sessionmaker

REASON = "Duplicate account reported by the owner"


@pytest.fixture()
def db():
    s = memory_sessionmaker()()
    try:
        yield s
    finally:
        s.close()


def _people(db):
    staff = make_user(db, role=UserRole.STAFF, roles=["staff"])
    approver = make_user(db, role=UserRole.ADMIN, roles=["admin"])
    return staff, approver


def test_staff_cannot_request_deletion_of_multi_role_admin(db):
    staff, _ = _people(db)
    # Primary role AGENT, but an admin by role set.
    target = make_user(db, role=UserRole.AGENT, roles=["agent", "admin"])
    with pytest.raises(HTTPException) as exc:
        staff_router.request_deletion(
            body=DeletionRequestCreate(target_user_id=target.id, reason=REASON),
            current_user=staff, db=db)
    assert exc.value.status_code == 403


def test_approval_rechecks_admin_role(db):
    staff, approver = _people(db)
    target = make_user(db, role=UserRole.USER, roles=["user"])
    req = staff_router.request_deletion(
        body=DeletionRequestCreate(target_user_id=target.id, reason=REASON),
        current_user=staff, db=db)

    # The target is made an admin after the request was filed.
    db.add(UserRoleRow(user_id=target.id, role="admin"))
    db.commit()
    db.expire_all()

    with pytest.raises(HTTPException) as exc:
        admin_router.review_deletion_request(
            request_id=req.id, body=DeletionReviewRequest(status="approved"),
            current_user=approver, db=db)
    assert exc.value.status_code == 403
    db.rollback()
    assert db.query(User).filter(User.id == target.id).first() is not None


def test_ordinary_user_deletion_still_works(db):
    staff, approver = _people(db)
    target = make_user(db, role=UserRole.USER, roles=["user"])
    req = staff_router.request_deletion(
        body=DeletionRequestCreate(target_user_id=target.id, reason=REASON),
        current_user=staff, db=db)
    out = admin_router.review_deletion_request(
        request_id=req.id, body=DeletionReviewRequest(status="approved"),
        current_user=approver, db=db)
    assert out.status == "approved"
    assert db.query(User).filter(User.id == target.id).first() is None
