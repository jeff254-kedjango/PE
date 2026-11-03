#!/usr/bin/env python3
"""Test-only seeding for the authentication browser e2e (weespas-frontend/e2e/auth.e2e.cjs).

The auth e2e needs one account state that NO API can produce any more — and that is the point
of the hardening it tests: an account that exists but has never verified its phone (every row
created before `users.phone_verified_at` existed is in this state). Sign-up now creates a user
only after the phone code is confirmed, so the only way to stage a "legacy unverified" account
is to insert it directly. This helper does exactly that and nothing else.

It is NOT an HTTP endpoint on purpose, and it refuses to run unless the app is explicitly in a
test environment (APP_ENV=test) — the same switch that permits the test SMS outbox. It never
marks anything verified and never grants a role: every account it creates is an ordinary,
UNVERIFIED user, i.e. strictly less capable than one made through the real sign-up.

Usage (from the directory that contains PE/, with the app's test environment loaded):
    python -m PE.weespas.e2e.seed_auth_e2e legacy-unverified <email> <phone> <password>
Prints the new user's id. Exit 0 on success; 2 on a refused / bad invocation.
"""
from __future__ import annotations

import sys

from PE.weespas.core.config import settings


def main(argv: list[str]) -> int:
    if (settings.app_env or "").strip().lower() != "test":
        print("refused: seed_auth_e2e only runs with APP_ENV=test", file=sys.stderr)
        return 2
    if len(argv) != 5 or argv[1] != "legacy-unverified":
        print(__doc__, file=sys.stderr)
        return 2
    _, _, email, phone, password = argv

    # Imported after the environment guard so a refused run never touches the database.
    from PE.weespas.core.database import SessionLocal
    from PE.weespas.models.user import User
    from PE.weespas.schemas.auth import normalize_phone
    from PE.weespas.services.auth_service import hash_password

    db = SessionLocal()
    try:
        user = User(
            name="Legacy Account",
            email=email.strip().lower(),
            phone=normalize_phone(phone),
            hashed_password=hash_password(password),
            phone_verified_at=None,          # the whole point: never verified
        )
        db.add(user)
        db.commit()
        print(user.id)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
