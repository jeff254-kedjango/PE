"""Grant the FIRST administrator — the explicit replacement for the old startup seed.

Application startup used to promote whichever account held one hard-coded email
address to admin, on every boot. Emails are not verified, so on any database where
that address was unclaimed (fresh deploy, staging, a restore) the first person to
register it became admin at the next restart. Startup now grants nothing. The first
admin is created by an operator running THIS script, once:

    # from the directory that contains PE/, with the app's environment loaded
    python -m PE.weespas.scripts.bootstrap_admin --email owner@example.com --phone-last4 5678

What makes this a controlled procedure rather than another back door:

  * There is no HTTP route. It needs a shell on the host AND the application's
    DATABASE_URL — i.e. someone who could already edit the database directly.
  * It creates no account and sets no password, so there are no default
    credentials. The target must ALREADY exist, be active, and have a VERIFIED
    phone (they signed up and proved their number like anyone else).
  * The target is pinned by its VERIFIED phone, not by its email alone. Emails are
    not verified: a stranger can sign up with the owner's address and their own
    phone. `--phone-last4` (the last four digits of the intended admin's phone,
    which the operator knows out-of-band) must match the account's verified
    number, so that look-alike account is refused.
  * It is a bootstrap: it refuses when a usable (active, verified) admin already
    exists. After the first admin, further admins are granted by an admin through
    the role endpoints (PATCH /admin/users/{id}/roles). `--allow-additional`
    overrides this for break-glass recovery and says so loudly.
  * It shows the account (name, email, masked phone, sign-up date) and asks the
    operator to type CONFIRM (skip with --yes for non-interactive use). The grant
    is written to the application log with the OS user who ran it.

Exit codes: 0 = granted (or already an admin), 2 = a precondition was not met.
"""
from __future__ import annotations

import argparse
import getpass
import logging
import sys
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.services.role_service import grant_role_additive
from PE.weespas.services.sms_service import mask_phone

logger = logging.getLogger(__name__)


class BootstrapError(Exception):
    """A precondition for granting admin was not met. The message is operator-facing."""


@dataclass(frozen=True)
class BootstrapResult:
    user_id: str
    email: str
    roles: list[str]
    already_admin: bool


def _find_target(db: Session, *, email: Optional[str], user_id: Optional[str]) -> User:
    if bool(email) == bool(user_id):
        raise BootstrapError("Pass exactly one of --email or --user-id.")
    query = db.query(User)
    user = (
        query.filter(User.email == email.strip().lower()).first()
        if email
        else query.filter(User.id == user_id.strip()).first()
    )
    if user is None:
        raise BootstrapError(
            "No such account. The person must first sign up in the app and verify "
            "their phone number; this script never creates accounts."
        )
    return user


def active_admin_count(db: Session, *, excluding_user_id: Optional[str] = None) -> int:
    """Accounts that can actually ACT as admin: active, phone-verified, and holding
    `admin` via the primary role column OR a user_roles row (the two can disagree on
    rows that predate the multi-role table).

    An unverified admin row does not count: it cannot hold a session, so treating it
    as "an admin exists" would make this script refuse on a database whose only admin
    is an unusable seed/legacy row — leaving the system with no way to get one."""
    query = (
        db.query(User.id)
        .outerjoin(UserRoleRow, UserRoleRow.user_id == User.id)
        .filter(
            User.is_active == True,  # noqa: E712
            User.phone_verified_at.isnot(None),
            or_(User.role == UserRole.ADMIN, UserRoleRow.role == UserRole.ADMIN.value),
        )
    )
    if excluding_user_id:
        query = query.filter(User.id != excluding_user_id)
    return query.distinct().count()


def _check_phone_last4(user: User, phone_last4: Optional[str]) -> None:
    digits = "".join(c for c in (phone_last4 or "") if c.isdigit())
    if len(digits) != 4:
        raise BootstrapError(
            "Pass --phone-last4 with the last four digits of the intended admin's "
            "phone number (you must know it independently of this database)."
        )
    if not (user.phone or "").endswith(digits):
        # Deliberately does not say what the real digits are.
        raise BootstrapError(
            "The phone digits do not match that account's verified number. Check that "
            "this is really the intended person's account — anyone can sign up with "
            "someone else's email address."
        )


def bootstrap_admin(
    db: Session,
    *,
    email: Optional[str] = None,
    user_id: Optional[str] = None,
    phone_last4: Optional[str] = None,
    allow_additional: bool = False,
    operator: str = "unknown",
) -> BootstrapResult:
    """Grant `admin` to one existing, active, phone-verified account, identified by
    email or id AND confirmed by the last four digits of its verified phone.

    Raises BootstrapError (and changes nothing) unless every precondition holds.
    Commits on success. Adds the role — it never removes one."""
    user = _find_target(db, email=email, user_id=user_id)

    if not user.is_active:
        raise BootstrapError(
            "That account is deactivated. Reactivate it deliberately first; this "
            "script will not grant admin to a deactivated account."
        )
    if user.phone_verified_at is None:
        raise BootstrapError(
            "That account has not verified its phone number. Have the person sign in "
            "with a phone code first."
        )
    _check_phone_last4(user, phone_last4)

    if user.has_role(UserRole.ADMIN) and user.role == UserRole.ADMIN:
        return BootstrapResult(user.id, user.email, list(user.roles), already_admin=True)

    others = active_admin_count(db, excluding_user_id=user.id)
    if others > 0 and not allow_additional:
        raise BootstrapError(
            f"{others} usable administrator(s) already exist. This script only "
            "creates the FIRST admin — ask an existing admin to grant the role in the "
            "admin panel. (Break-glass: re-run with --allow-additional.)"
        )

    # Rows that predate the user_roles table carry their role only in `users.role`
    # (User.roles falls back to it). Materialise that role first so adding `admin`
    # extends the set instead of silently replacing it.
    has_rows = (
        db.query(UserRoleRow.user_id).filter(UserRoleRow.user_id == user.id).first()
        is not None
    )
    if not has_rows and user.role is not None:
        db.add(UserRoleRow(user_id=user.id, role=user.role.value))
        db.flush()

    roles = grant_role_additive(db, user, UserRole.ADMIN.value)
    db.commit()
    db.refresh(user)
    logger.warning(
        "admin.bootstrap granted admin user_id=%s by os_user=%s additional=%s",
        user.id, operator, bool(others),
    )
    return BootstrapResult(user.id, user.email, roles, already_admin=False)


def _parse(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m PE.weespas.scripts.bootstrap_admin",
        description="Grant the first administrator to an existing, verified account.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--email", help="email of the existing account to promote")
    target.add_argument("--user-id", help="id of the existing account to promote")
    parser.add_argument(
        "--phone-last4", required=True, metavar="DDDD",
        help="last four digits of the intended admin's phone (must match the account's verified number)",
    )
    parser.add_argument(
        "--allow-additional", action="store_true",
        help="break-glass: grant even though an active admin already exists",
    )
    parser.add_argument(
        "--yes", action="store_true",
        help="skip the interactive confirmation (for non-interactive use)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse(argv)
    # Imported here, not at module top, so importing this module (e.g. from tests)
    # never opens a database connection.
    from PE.weespas.core.database import SessionLocal

    db = SessionLocal()
    try:
        try:
            target = _find_target(db, email=args.email, user_id=args.user_id)
        except BootstrapError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            return 2

        if not args.yes:
            print("About to grant ADMIN to this account:")
            print(f"  name     : {target.name}")
            print(f"  email    : {target.email}  (emails are NOT verified)")
            print(f"  phone    : {mask_phone(target.phone)}  "
                  f"({'verified' if target.phone_verified_at else 'NOT verified'})")
            print(f"  signed up: {target.created_at}")
            print(f"  id       : {target.id}")
            if input("Type CONFIRM to proceed: ").strip() != "CONFIRM":
                print("Refused: not confirmed. Nothing was changed.", file=sys.stderr)
                return 2

        try:
            result = bootstrap_admin(
                db,
                user_id=target.id,
                phone_last4=args.phone_last4,
                allow_additional=args.allow_additional,
                operator=getpass.getuser(),
            )
        except BootstrapError as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2

        if result.already_admin:
            print(f"No change: {result.email} is already an administrator.")
        else:
            print(f"Granted: {result.email} now has roles {result.roles}.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(main())
