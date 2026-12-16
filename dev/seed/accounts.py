"""Phase 1 (Weespas virtualenv): the synthetic accounts — written exactly as Weespas sign-up writes them.

Weespas has no account-creation path without a phone one-time code: ``start_registration`` parks the details and
texts a code, ``complete_registration`` checks it and inserts ``User(name, email, phone, hashed_password,
phone_verified_at=now)`` (services/auth_service.py). The seeder sends no code to anybody, so it performs only the
second half — the same row, built with the same model and the same hasher (``auth_service.hash_password``: passlib
bcrypt) — exactly as the project's own helpers do (tests/auth_helpers.py ``make_user``,
e2e/seed_auth_e2e.py). Differences, all deliberate:
  * ``id`` is the deterministic demo id (ids.account_id) instead of a random uuid4;
  * ONE bcrypt hash of the shared development password (PE_DEMO_SEED_PASSWORD) is computed per run and stored for
    every synthetic account of that run: 36 000 separate bcrypt rounds would take hours, and the accounts share the
    password anyway. Each account still signs in through the REAL ``login_user`` (tests/login_check.py proves it);
  * no session, no role row, no Weespas role beyond the default ``user`` — business roles are Commerce memberships.

Create-or-verify per batch (one transaction per batch): an account whose demo id exists with the expected e-mail and
telephone is ``already_present`` (never updated — not even its password); a demo id holding anything else, or an
e-mail / telephone already used by ANY other account, is ``blocked`` (collision) and the existing account is never
read beyond those columns, never changed. Nothing is ever deleted.
"""
from __future__ import annotations

import os
import secrets
import time
from datetime import UTC, datetime

from PE.dev.seed import ids, safety
from PE.dev.seed.config import ACCOUNT_ROLES, check_password
from PE.dev.seed.manifest import Manifest
from PE.dev.seed.plan import REASON_PHONE, Layout

STEP = "accounts:{role}"


def configure_weespas_env(env) -> None:
    """The Weespas settings this process may load — set BEFORE any PE.weespas import (settings read at import)."""
    os.environ["DATABASE_URL"] = env.weespas_url
    app_env = (os.environ.get("APP_ENV") or "development").strip().lower()
    if app_env not in ("development", "test"):
        raise safety.Refused(f"APP_ENV={app_env}: the seeder runs Weespas code only as development / test")
    os.environ["APP_ENV"] = app_env
    # A process-local signing secret (no token leaves this process); never printed, never stored.
    os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
    # Redis: the disposable one, or the discard port — never the standing development Redis on 6379.
    os.environ["REDIS_URL"] = safety.redis_url_checked(env.redis_url) or "redis://127.0.0.1:9/0"
    for var in ("AT_API_KEY", "SMS_PROVIDER", "SMS_TEST_OUTBOX_PATH"):
        os.environ.pop(var, None)
    for var in [v for v in os.environ if v.startswith("CELERY_") and v.endswith("_ENABLED")]:
        os.environ[var] = "false"


def _import_weespas():
    from PE.weespas.services import auth_service, otp_service, sms_service
    mods = [sms_service, otp_service]
    for name in ("mpesa_client", "notification_service", "receipt_channels"):
        try:
            mods.append(__import__(f"PE.weespas.services.{name}", fromlist=[name]))
        except Exception:                               # noqa: BLE001 — absent module: nothing to disarm
            pass
    safety.disarm_providers(mods)
    from PE.weespas.core import db_context
    from PE.weespas.models.user import User
    return auth_service, db_context, User


def run(env, layout: Layout, manifest: Manifest, *, batch: int, log=print) -> dict:
    check_password(env.password)
    configure_weespas_env(env)
    safety.install_network_guard()
    auth_service, db_context, User = _import_weespas()
    from sqlalchemy import create_engine, or_
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(env.weespas_url, pool_size=2, max_overflow=0,
                           connect_args={"application_name": "pe-dev-seed:accounts", "connect_timeout": 5,
                                         "options": "-c statement_timeout=60000"})
    SessionLocal = sessionmaker(bind=engine, autoflush=False, info={db_context.KEY: db_context.NONE})
    password_hash = auth_service.hash_password(env.password)        # once per run; the password is never logged
    started = time.monotonic()
    manifest.start()
    for entity, role in ACCOUNT_ROLES:
        requested, planned = layout.targets.account_count(role), layout.accounts[role]
        for county in ("nairobi", "mombasa", "nakuru", "unassigned"):
            manifest.set_plan(entity, county, 0, 0)
        for i in range(planned):
            cell = manifest._cell(entity, layout.account_county(role, i))
            cell["requested"] += 1
            cell["planned"] += 1
        manifest._cell(entity, "unassigned")["requested"] += requested - planned
        if requested > planned:
            manifest.count(entity, "unassigned", "blocked", requested - planned,
                           reason=REASON_PHONE.format(cap=ids.phone_capacity(role)))
        step = STEP.format(role=role)
        for ci, lo in enumerate(range(0, planned, batch)):
            hi = min(lo + batch, planned)
            # a chunk completed by an earlier run is re-verified in ONE query (all present → already_present)
            outcome = _chunk(SessionLocal, User, IntegrityError, or_, layout, role, lo, hi, password_hash)
            for i, (status, reason) in outcome.items():
                manifest.count(entity, layout.account_county(role, i), status, reason=reason,
                               example=f"{role}:{i}" if reason else None)
            manifest.mark_chunk(step, ci, _summary(outcome))
        log(f"accounts: {role}: requested {requested}, planned {planned}, " +
            ", ".join(f"{k} {v}" for k, v in manifest.totals(entity).items() if k not in ("requested", "planned")))
    engine.dispose()
    manifest.note("accounts_seconds", round(time.monotonic() - started, 1))
    manifest.note("password_hash_scheme", "bcrypt (PE.weespas.services.auth_service.hash_password), one per run")
    manifest.note("phone_allocator", {"scheme": ids.PHONE_ALLOCATOR, "range": "+254 199 XXX XXX (CA Kenya numbering "
                                      "plan May 2025, NDC 199: internal network-testing resource)",
                                      "blocks": ids.PHONE_BLOCKS, "otp_sms_whatsapp_voice_sent": 0})
    manifest.note("tripwire", safety.TRIPWIRE.report())
    manifest.finish()
    return manifest.data


def _summary(outcome: dict) -> dict:
    out: dict = {}
    for status, _r in outcome.values():
        out[status] = out.get(status, 0) + 1
    return out


def expected(layout: Layout, role: str, i: int) -> dict:
    return {"id": ids.account_id(role, i), "email": ids.email(role, i),
            "phone": ids.phone(role, i), "name": ids.person_name(role, i)}


def _chunk(SessionLocal, User, IntegrityError, or_, layout, role, lo, hi, password_hash) -> dict:
    want = {i: expected(layout, role, i) for i in range(lo, hi)}
    outcome: dict = {}
    with SessionLocal() as db:
        rows = db.query(User.id, User.email, User.phone).filter(or_(
            User.id.in_([w["id"] for w in want.values()]),
            User.email.in_([w["email"] for w in want.values()]),
            User.phone.in_([w["phone"] for w in want.values()]))).all()
        by_id = {r.id: r for r in rows}
        emails = {r.email: r.id for r in rows}
        phones = {r.phone: r.id for r in rows}
        new = []
        for i, w in want.items():
            row = by_id.get(w["id"])
            if row is not None:
                if row.email == w["email"] and row.phone == w["phone"]:
                    outcome[i] = ("already_present", None)
                else:
                    outcome[i] = ("blocked", "collision: the demo id holds a record that is not this demo account")
            elif emails.get(w["email"]) not in (None, w["id"]) or phones.get(w["phone"]) not in (None, w["id"]):
                outcome[i] = ("blocked", "collision: an existing account already holds this e-mail or telephone "
                                         "(it is never touched)")
            else:
                new.append(i)
        if not new:
            return outcome
        now = datetime.now(UTC)

        def user(i):
            w = want[i]
            # the row complete_registration inserts (services/auth_service.py), with the demo id
            return User(id=w["id"], name=w["name"], email=w["email"], phone=w["phone"],
                        hashed_password=password_hash, phone_verified_at=now)
        db.add_all([user(i) for i in new])
        try:
            db.commit()
            for i in new:
                outcome[i] = ("created", None)
        except IntegrityError:
            db.rollback()
            # a concurrent writer took a value between the check and the insert: one by one, each its own transaction
            for i in new:
                db.add(user(i))
                try:
                    db.commit()
                    outcome[i] = ("created", None)
                except IntegrityError:
                    db.rollback()
                    outcome[i] = ("blocked", "collision at insert (unique e-mail / telephone / id)")
    return outcome
