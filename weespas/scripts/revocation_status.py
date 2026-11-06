"""Operator tool for session revocation (runbook: PE/SECURITY.md §11.12).

    python -m PE.weespas.scripts.revocation_status                      # authority health + recent counts
    python -m PE.weespas.scripts.revocation_status --sid <id>           # is THIS session refused everywhere?
    python -m PE.weespas.scripts.revocation_status --fence-legacy-store # retire the pre-M3 Redis checkpoint
    python -m PE.weespas.scripts.revocation_status --cleanup-days N     # prune log rows older than N days

Read-only except --fence-legacy-store (deletes one Redis key that only un-upgraded commerce /
InSAR instances read — they then refuse every token) and --cleanup-days. Prints no tokens.
Exit code 1 when the answer is "not safe": the session is still active (--sid), the authority
cannot decide, or the legacy checkpoint is present.
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--sid")
    g.add_argument("--fence-legacy-store", action="store_true")
    g.add_argument("--cleanup-days", type=int)
    args = p.parse_args(argv)

    from PE.weespas.core.database import AuthoritySession
    from PE.weespas.services import revocation_outbox as log
    from PE.weespas.services import session_authority

    db = AuthoritySession()
    ok = True
    try:
        if args.sid:
            out = log.session_report(db, args.sid)
            ok = out["refused_everywhere"]
        elif args.fence_legacy_store:
            out = {"legacy_store_checkpoint": log.fence_legacy_store(),
                   "now": log.legacy_store_status()}
            ok = out["now"] != "PRESENT"
        elif args.cleanup_days is not None:
            # The one write: on the request pool — the authority pool is read-only (autocommit).
            from PE.weespas.core.database import SessionLocal
            with SessionLocal() as wdb:
                out = {"deleted": log.cleanup(wdb, older_than_days=args.cleanup_days)}
        else:
            try:
                out = session_authority.primary_reachable(db)
                out.update(log.stats(db))
            except Exception as exc:
                out = {"database": f"unavailable ({type(exc).__name__})"}
                ok = False
            out["legacy_store_checkpoint"] = log.legacy_store_status()
            ok = ok and out.get("primary", True) and out["legacy_store_checkpoint"] != "PRESENT"
    finally:
        db.close()
    print(json.dumps(out, indent=2, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
