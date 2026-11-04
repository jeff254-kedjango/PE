"""Operator tool for revocation propagation (runbook: PE/SECURITY.md §11.11).

    python -m PE.weespas.scripts.revocation_status                 # summary (same as /health/revocation)
    python -m PE.weespas.scripts.revocation_status --sid <id>      # did THIS session's sign-out reach the store?
    python -m PE.weespas.scripts.revocation_status --failing       # pending events, oldest first, with errors
    python -m PE.weespas.scripts.revocation_status --retry-now     # make every pending event due immediately
    python -m PE.weespas.scripts.revocation_status --recover       # rebuild the store from the database now

Read-only except --retry-now / --recover. Prints no tokens. --recover is always safe: it starts
a new store incarnation and replays every retained revocation (commerce / InSAR refuse with 503
for the moment it takes, then accept again).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--sid")
    g.add_argument("--failing", action="store_true")
    g.add_argument("--retry-now", action="store_true")
    g.add_argument("--recover", action="store_true")
    p.add_argument("--limit", type=int, default=50)
    args = p.parse_args(argv)

    from PE.weespas.core.database import SessionLocal
    from PE.weespas.models.revocation_outbox import RevocationEvent
    from PE.weespas.services import revocation_outbox as outbox

    db = SessionLocal()
    try:
        if args.sid:
            out = outbox.session_report(db, args.sid)
        elif args.failing:
            rows = (db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None))
                    .order_by(RevocationEvent.id).limit(args.limit).all())
            out = [{"id": e.id, "kind": e.kind, "user_id": e.user_id, "sid": e.sid,
                    "created_at": outbox._aware(e.created_at).isoformat(), "attempts": e.attempts,
                    "next_attempt_at": outbox._aware(e.next_attempt_at).isoformat(),
                    "locked_by": e.locked_by, "last_error": e.last_error} for e in rows]
        elif args.retry_now:
            n = (db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None))
                 .update({RevocationEvent.next_attempt_at: datetime.now(timezone.utc),
                          RevocationEvent.locked_until: None}, synchronize_session=False))
            db.commit()
            out = {"made_due": n}
        elif args.recover:
            out = {"events_replayed": outbox.recover(db, "operator: revocation_status --recover",
                                                     worker_id="operator"),
                   "check": outbox.verify_and_checkpoint(db, worker_id="operator").__dict__}
        else:
            out = outbox.stats(db)
    finally:
        db.close()
    print(json.dumps(out, indent=2, default=str))
    if isinstance(out, dict) and out.get("enforced_downstream") is False:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
