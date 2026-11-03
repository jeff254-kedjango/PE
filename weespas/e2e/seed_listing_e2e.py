#!/usr/bin/env python3
"""Test-only seeding for browser e2e that needs a listing (weespas-frontend/e2e/map-popup-xss.e2e.cjs).

Listings are created through the real API (`POST /properties`, as an agent), but that API can
only attach a listing to a property CATEGORY that already exists, and no endpoint creates
categories — in a developer database they come from `seed.py`. A throwaway e2e database is
empty, so this helper inserts the one category row the e2e needs and nothing else. It creates
no users, no listings and no roles.

Not an HTTP endpoint on purpose, and it refuses to run unless the app is explicitly in a test
environment (APP_ENV=test), like seed_auth_e2e.py.

Usage (from the directory that contains PE/, with the app's test environment loaded):
    python -m PE.weespas.e2e.seed_listing_e2e category <slug>
`<slug>` must be one of the API's category values (e.g. "apartment"). Idempotent. Exit 0 on
success; 2 on a refused / bad invocation.
"""
from __future__ import annotations

import sys

from PE.weespas.core.config import settings


def main(argv: list[str]) -> int:
    if (settings.app_env or "").strip().lower() != "test":
        print("refused: seed_listing_e2e only runs with APP_ENV=test", file=sys.stderr)
        return 2
    if len(argv) != 3 or argv[1] != "category":
        print(__doc__, file=sys.stderr)
        return 2

    from PE.weespas.schemas.property import PropertyCategory as CategorySlug

    try:
        slug = CategorySlug(argv[2]).value
    except ValueError:
        print(f"refused: unknown category slug {argv[2]!r}", file=sys.stderr)
        return 2

    # Imported after the guards so a refused run never touches the database.
    from PE.weespas.core.database import SessionLocal
    from PE.weespas.models.property import PropertyCategory

    db = SessionLocal()
    try:
        if db.query(PropertyCategory.id).filter(PropertyCategory.slug == slug).first() is None:
            db.add(PropertyCategory(name=slug.replace("_", " ").title(), slug=slug))
            db.commit()
        print(slug)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
