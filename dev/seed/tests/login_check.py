"""TEST HELPER (Weespas virtualenv): sign synthetic accounts in through the REAL Weespas password login.

    python dev/seed/tests/login_check.py <role> <i> [<i> ...]     (DATABASE_URL = the disposable Weespas database,
                                                                   PE_DEMO_SEED_PASSWORD = the run's password)

Calls services/auth_service.login_user exactly as POST /auth/login does — email + password, AND telephone + password
(the NDC 199 number, normalised by the real LoginRequest validator) — and prints one JSON line per account:
{"role", "i", "ok", "status", "has_token", "phone_ok", …}. Also tries ONE wrong password per account (must fail).
The phone-only (OTP) path is never called: it would text a code.
The login creates a Weespas device session (auth_sessions) for the synthetic account — in the disposable database only.
"""
from __future__ import annotations

import json
import os
import secrets
import sys


def main(argv) -> int:
    role, indices = argv[0], [int(x) for x in argv[1:]]
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:9/0")      # discard port: rate limits fail open
    from PE.dev.seed import ids, safety
    safety.install_network_guard()
    from fastapi import HTTPException
    from PE.weespas.core.database import SessionLocal
    from PE.weespas.schemas.auth import LoginRequest
    from PE.weespas.services import auth_service
    password = os.environ["PE_DEMO_SEED_PASSWORD"]
    for i in indices:
        email = ids.email(role, i)
        out = {"role": role, "i": i}
        with SessionLocal() as db:
            try:
                res = auth_service.login_user(db, LoginRequest(email=email, password=password))
                out.update(ok=True, status=200, has_token=bool(res.get("token")),
                           sub_matches=res.get("user", {}).get("id") == ids.account_id(role, i))
            except HTTPException as exc:
                out.update(ok=False, status=exc.status_code, has_token=False)
        with SessionLocal() as db:
            try:
                req = LoginRequest(phone=ids.phone(role, i), password=password)
                out["phone_normalised"] = req.phone
                res = auth_service.login_user(db, req)
                out.update(phone_ok=True, phone_sub_matches=res.get("user", {}).get("id") == ids.account_id(role, i))
            except HTTPException as exc:
                out.update(phone_ok=False, phone_status=exc.status_code)
        with SessionLocal() as db:
            try:
                auth_service.login_user(db, LoginRequest(email=email, password=password + "-wrong"))
                out["wrong_password_refused"] = False
            except HTTPException as exc:
                out["wrong_password_refused"] = exc.status_code == 401
        print(json.dumps(out), flush=True)
    print(json.dumps({"tripwire": safety.TRIPWIRE.report()}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
