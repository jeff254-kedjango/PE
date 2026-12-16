"""TEST HELPER (Commerce virtualenv, a DISPOSABLE Commerce database): what the API does when the session-authority
assertion of a request EXPIRES WHILE THE REQUEST RUNS — the root cause of the two HTTP 500s of POST
/businesses/{id}/invitations in the first round-3 volume run.

    python dev/seed/tests/assertion_expiry_check.py      (the seeder's PE_DEMO_SEED_* environment of a test stack)

Deterministic: the owner registers a business; then a Manager invitation is sent with an assertion of 4 s lifetime,
and the invitation's post-commit refresh (services/memberships.py ``invite`` → ``db.refresh(invitation)``, a NEW
transaction that re-establishes the assertion) is delayed 6 s, so the assertion has expired when that transaction
begins. A control request with the seeder's corrected authority (≥ 105 s left) succeeds. Prints one JSON line.
"""
from __future__ import annotations

import json
import sys
import time
import uuid


def main() -> int:
    from PE.dev.seed import commerce as C
    from PE.dev.seed import config, safety
    env = config.Environment.read()
    safety.parse_target("commerce", env.commerce_url)
    app = C.App(env)
    owner = str(uuid.uuid4())
    st, biz = app.call("POST", "/businesses", owner, json={"trading_name": f"Expiry check {owner[:8]} (demo)"})
    assert st == 201, (st, biz)
    bid = biz["business_id"]

    from PE.commerce.models.governance import MembershipInvitation
    from sqlalchemy.orm import Session
    original = Session.refresh
    delay = {"s": 0.0}

    def slow_refresh(self, instance, *a, **k):
        if isinstance(instance, MembershipInvitation) and delay["s"]:
            time.sleep(delay["s"])
        return original(self, instance, *a, **k)
    Session.refresh = slow_refresh

    out = {"seeder_authority_min_remaining_s": app.authority.min_remaining_s}
    # 1. the assertion expires between the commit and the refresh
    short = C.Authority(env.authority_key_path, env.authority_kid, lifetime_s=4, reuse_s=4)
    app.authority.signer, saved = short.signer, app.authority.signer
    app.authority.cache.clear()
    delay["s"] = 6.0
    st, body = app.call("POST", f"/businesses/{bid}/invitations", owner,
                        json={"invitee_user_uuid": str(uuid.uuid4()), "role": "manager", "shop_id": None})
    out["expired_mid_request"] = {"status": st, "detail": body.get("detail") if isinstance(body, dict) else body}
    # 2. control: the corrected stand-in (fresh 120 s assertion, reused ≤ 15 s), same delay
    app.authority.signer = saved
    app.authority.cache.clear()
    st, body = app.call("POST", f"/businesses/{bid}/invitations", owner,
                        json={"invitee_user_uuid": str(uuid.uuid4()), "role": "manager", "shop_id": None})
    out["control"] = {"status": st, "detail": body.get("detail") if isinstance(body, dict) and st >= 400 else None}
    print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
