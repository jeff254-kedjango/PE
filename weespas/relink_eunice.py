#!/usr/bin/env python3
"""
One-shot fix: restore Eunice's access to her property listings.

Background: an earlier role-change (Agent -> Staff) cleared her users.agent_id,
which orphaned her from her property listings. We now keep agent_id on every
role change. This script:

  1. Finds her user row by email (set EUNICE_EMAIL or pass --email).
  2. Relinks users.agent_id: to --agent-id if given, otherwise to the ONE Agent record whose
     agent_name contains her name (case-insensitive) — see find_agent(). If no agent, or more
     than one, matches, it refuses and asks for --agent-id: linking the wrong agent would hand
     her another agent's listings. (An earlier version of this docstring also promised a match
     by phone; the code never did that, and it is not added here.)
  3. Sets her roles to [agent, staff] (or whatever you pass via --roles).

Safe to re-run. Importing this module does no database work (no connection, no query): all of
it is in main() / find_agent().

Usage:
  python relink_eunice.py --email eunice@example.com [--agent-id <uuid>] \
      [--roles agent staff]
"""

import argparse
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from PE.weespas.core.database import SessionLocal
from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.models.property import Property

# Agent model lives in models/property.py per the existing import patterns;
# fall back to a query by name if needed.
try:
    from PE.weespas.models.property import Agent  # noqa: F401
except ImportError:
    Agent = None


class AgentNotFound(Exception):
    """No single Agent record can be chosen for the user; the message says what to do."""


def find_agent(db, user):
    """The one Agent whose agent_name contains `user.name` (case-insensitive, SQL ILIKE).

    The original lookup was `or_(Agent.name.ilike(f"%{user.name}%"),)` — a one-arm or_, i.e. this
    ILIKE alone — on a column that does not exist (the model's column is `agent_name`), behind an
    import (`from sqlalchemy import or`) that was a syntax error, so it never ran. Same match,
    on the real column. It never guesses: a blank name, no match, or several matches raise
    AgentNotFound (with `.first()`, several matches would have linked an arbitrary one)."""
    name = (user.name or "").strip()
    if not name:
        raise AgentNotFound("the user has no name to match an Agent by. Pass --agent-id explicitly.")
    matches = db.query(Agent).filter(Agent.agent_name.ilike(f"%{name}%")).limit(2).all()
    if not matches:
        raise AgentNotFound("could not locate an Agent record by name. Pass --agent-id explicitly.")
    if len(matches) > 1:
        raise AgentNotFound(
            f"more than one Agent record matches the name {name!r}. Pass --agent-id explicitly."
        )
    return matches[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", default=os.getenv("EUNICE_EMAIL"))
    parser.add_argument("--agent-id", help="If known, link directly to this Agent UUID")
    parser.add_argument("--roles", nargs="+", default=["agent", "staff"])
    args = parser.parse_args()

    if not args.email:
        print("ERROR: pass --email or set EUNICE_EMAIL")
        sys.exit(2)

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == args.email.lower()).first()
        if not user:
            print(f"ERROR: no user found with email={args.email}")
            sys.exit(1)
        print(f"Found user: id={user.id} name={user.name} email={user.email}")
        print(f"  Current role={user.role}, agent_id={user.agent_id}, roles={user.roles}")

        # Re-link agent_id if missing.
        if not user.agent_id:
            if args.agent_id:
                user.agent_id = args.agent_id
                print(f"  Linking agent_id -> {args.agent_id} (from --agent-id)")
            else:
                # Try to find an Agent record that owns properties created
                # while she was an agent. The Property.agent_id column points
                # at agents.id — find the most-used one historically by name.
                if Agent is None:
                    print("ERROR: Agent model not importable; pass --agent-id explicitly")
                    sys.exit(1)
                try:
                    candidate = find_agent(db, user)
                except AgentNotFound as exc:
                    print(f"ERROR: {exc}")
                    sys.exit(1)
                user.agent_id = candidate.id
                print(f"  Linking agent_id -> {candidate.id} (matched Agent.agent_name)")

        # Replace roles.
        db.query(UserRoleRow).filter(UserRoleRow.user_id == user.id).delete(
            synchronize_session=False
        )
        for r in args.roles:
            db.add(UserRoleRow(user_id=user.id, role=r))

        priority = ["admin", "staff", "agent", "user"]
        primary = next((p for p in priority if p in args.roles), args.roles[0])
        user.role = UserRole(primary)

        db.commit()
        db.refresh(user)

        # Sanity-check that listings now resolve.
        listing_count = (
            db.query(Property)
            .filter(Property.agent_id == user.agent_id, Property.is_active == True)
            .count()
        )
        print(f"\nDone. role={user.role.value}, roles={user.roles}, "
              f"agent_id={user.agent_id}, active listings={listing_count}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
