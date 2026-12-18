"""TEST-ONLY: put a SYNTHETIC financial authority in force in the THROWAWAY Commerce database of run-auth-e2e.sh —
or withdraw it — for the shop-side finance browser journeys (finance.e2e.cjs).

    python finance_test_authority.py grant|withdraw <pg-port> [<database>]      (database default: commerce_e2e)

How (exactly the mechanism of commerce/tests/owner_decision_support.py — nothing is weakened or bypassed):
  1. a SYNTHETIC Project-Owner key pair is generated in this process's memory (it dies with the process);
  2. its PUBLIC key is registered in the throwaway database by the provisioning superuser of that cluster — the same
     step the Owner's real public key would need (``pe_auth``; profile commerce-owner-decision);
  3. the decision is recorded by the migration credential (commerce_migrator, SET ROLE commerce_owner) under an
     assertion that key signed; PostgreSQL itself verifies it (owner_decisions_guard) before the row is admitted.

It is NOT policy and NOT an Owner decision. It refuses to run against anything but a loopback database whose name
ends in ``_e2e`` (the run-auth-e2e.sh convention: a cluster made by initdb in a temp directory, trust on loopback),
and against a production setting. No file, seed, migration or configuration is written.
"""
from __future__ import annotations

import os
import sys
import uuid

HOST = "127.0.0.1"
TEST_NOTE = "TEST-ONLY synthetic financial authority (weespas-frontend/e2e/finance_test_authority.py) — not policy"


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] not in ("grant", "withdraw") or not argv[2].isdigit():
        print(__doc__, file=sys.stderr)
        return 2
    action, port, database = argv[1], int(argv[2]), (argv[3] if len(argv) > 3 else "commerce_e2e")
    if not database.endswith("_e2e"):
        print(f"refused: {database!r} is not a throwaway e2e database", file=sys.stderr)
        return 2
    if os.environ.get("COMMERCE_ENV", "").strip().lower() == "production":
        print("refused: COMMERCE_ENV=production", file=sys.stderr)
        return 2

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from PE.commerce.core import financial_authority as fa
    from PE.commerce.tests import owner_decision_support as ODS

    document = ({"note": TEST_NOTE, "manager": {k: "allowed" for k in sorted(fa.MANAGER_KEYS)},
                 "delegable": sorted(fa.PAYMENT_ACTIONS)}
                if action == "grant" else
                {"note": "TEST-ONLY withdrawal — default deny", "manager": {}, "delegable": []})
    fa.validate(document)

    url = make_url(f"postgresql+psycopg2://weespas_e2e@{HOST}:{port}/{database}")
    owner = ODS.TestOwner(f"e2e-{uuid.uuid4().hex[:8]}")
    admin = create_engine(url)                               # the throwaway cluster's provisioning superuser
    try:
        with admin.begin() as conn:
            owner.register(conn, "commerce_migrator")
    finally:
        admin.dispose()
    migration = ODS.owner_engine(url, "commerce_migrator", "commerce_owner")
    try:
        decision_id = ODS.pg_recorder(migration, owner)("financial_authority", ODS.text_of(document))
    finally:
        migration.dispose()
    print(f"{action}: owner decision #{decision_id} recorded in {database} (SYNTHETIC test Owner key {owner.kid})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
