"""M7 security hardening — the Weespas document principal is what PostgreSQL VERIFIED, not what a credential typed.

The defects (reproduced on 8fe34b3, revision c1d2e3f4a5b6 — on that code every "forgery" test below FAILS):
  * user impersonation   weespas_app set weespas.doc_principal = 'user', weespas.doc_user = <another active account>
                         and read that account's private documents (file names, storage keys) and history;
  * unlock forgery       weespas.doc_unlocked = <any listing ids> opened their interested-users-only documents;
  * listing-state        weespas.doc_principal = 'listing_state', weespas.doc_listing = <any listing> read every
                         non-deleted document of it and could append withdrawal events to their history;
  * retention            weespas_worker set weespas.doc_principal = 'retention' and acted as the six-month job.

Now (revision d2e3f4a5b6c7, ops/db/assertions.py) the principal is an RS256 assertion the API's key (user,
listing_state; presented by weespas_app only) or the workers' key (retention, listing_state; weespas_worker only)
signed, bound to the presenting process's key and proven for each transaction. Real roles, plain SQL; both sides.
"""
from __future__ import annotations

import base64
import json
import random
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.weespas.core import db_context

from .conftest import TEST_ASSERTION_KEYS
from .test_privilege_separation import fresh_separated  # noqa: F401  (fixture)
from .test_property_document_row_security import (  # noqa: F401  (world: the shared, production-installed fixture)
    DOCS, EVENTS, _expected, _ids, _principal, world,
)

AUD = A.AUD_WEESPAS


def _keys():
    return TEST_ASSERTION_KEYS["api"], TEST_ASSERTION_KEYS["worker"]


def _mint(signer, purpose: str, subject=None, **extra) -> str:
    return signer.mint(audience=AUD, purpose=purpose, subject=subject, extra=extra or None,
                       cnf=A.process_presenter().jwk())


def _seen(c, table: str = DOCS) -> set:
    return {r[0] for r in c.execute(text(f"SELECT id FROM {table}"))}


def _refused(c, assertion: str, reason: str) -> None:
    with pytest.raises(DBAPIError) as exc:
        with c.begin_nested():
            A.establish(c, assertion, AUD)
    assert exc.value.orig.pgcode == "28000" and reason in str(exc.value.orig), str(exc.value.orig)


def _b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


# ----------------------------- user impersonation -----------------------------

@pytest.mark.parametrize("victim", ["owner", "other", "saver", "revealer"])
def test_the_api_credential_cannot_claim_another_active_account(world, victim):
    w = world
    with w.engines["app"].connect() as c:
        with c.begin():
            for name, value in (("weespas.doc_principal", "user"), ("weespas.doc_user", w.uid[victim]),
                                ("weespas.doc_unlocked", w.main_id), ("weespas.doc_listing", w.main_id)):
                c.execute(text("SELECT set_config(:n, :v, true)"), {"n": name, "v": value})
            assert c.execute(text("SELECT weespas_doc_principal(), weespas_doc_user()")).one() == (None, None)
            assert _seen(c) == set() and _seen(c, EVENTS) == set()
            # writes in the victim's name are refused as well
            assert c.execute(text("UPDATE property_documents SET visibility = 'public'")).rowcount == 0
        with c.begin():                              # the victim's genuine principal (the API's assertion): its rows
            db_context.apply(c, _principal(w, victim))
            assert c.execute(text("SELECT weespas_doc_user()")).scalar() == w.uid[victim]
            assert _seen(c) & set(w.ids.values()) == _expected(w, victim)


def test_a_user_assertion_cannot_be_altered_to_name_another_account(world):
    api, _ = _keys()
    good = _mint(api, "user", world.uid["user"], unl=[])
    h, p, sig = good.split(".")
    claims = A.describe(good)["claims"]
    with world.engines["app"].connect() as c:
        with c.begin():
            _refused(c, h + "." + _b64({**claims, "sub": world.owner_id}) + "." + sig, "signature")
            assert _seen(c) == set()


# ----------------------------- interested-document unlock forgery -----------------------------

def test_an_unlock_cannot_be_manufactured(world):
    w = world
    api, _ = _keys()
    interested = w.ids["int"]
    user = w.uid["user"]                                # signed in, has neither saved nor unlocked MAIN
    with w.engines["app"].connect() as c:
        with c.begin():                                 # the user's genuine principal: no unlock, no interested doc
            db_context.apply(c, db_context.for_user(type("U", (), {"id": user})()))
            assert interested not in _seen(c)
        with c.begin():                                 # a forged unlock in a custom setting: ignored
            db_context.apply(c, db_context.for_user(type("U", (), {"id": user})()))
            c.execute(text("SELECT set_config('weespas.doc_unlocked', :l, true)"), {"l": w.main_id})
            assert interested not in _seen(c)
        good = _mint(api, "user", user, unl=[])
        h, _p, sig = good.split(".")
        forged = h + "." + _b64({**A.describe(good)["claims"], "unl": [w.main_id]}) + "." + sig
        with c.begin():                                 # the assertion altered to carry the unlock: refused
            _refused(c, forged, "signature")
            assert interested not in _seen(c)
        with c.begin():                                 # an unlock the API's key really signed: opens it
            A.establish(c, _mint(api, "user", user, unl=[w.main_id]), AUD)
            assert interested in _seen(c)
        with c.begin():                                 # one malformed unlock fails the whole principal closed
            A.establish(c, _mint(api, "user", user, unl=[w.main_id, "x;DROP"]), AUD)
            assert _seen(c) == set()
    with w.engines["worker"].connect() as c:            # the workers' key does not sign users at all
        _, worker = _keys()
        with c.begin():
            _refused(c, _mint(worker, "user", user, unl=[w.main_id]), "purpose")


# ----------------------------- listing-state escalation -----------------------------

def test_the_listing_state_purpose_cannot_be_claimed_with_a_setting(world):
    w = world
    for kind in ("app", "worker"):
        with w.engines[kind].connect() as c:
            with c.begin():
                c.execute(text("SELECT set_config('weespas.doc_principal', 'listing_state', true), "
                               "set_config('weespas.doc_listing', :l, true)"), {"l": w.other_listing_id})
                assert c.execute(text("SELECT weespas_doc_principal()")).scalar() is None
                assert _seen(c) == set()


def test_a_listing_state_assertion_reaches_one_listing_and_records_only_the_real_change(world):
    w = world
    api, worker = _keys()
    keys = {"app": api, "worker": worker}
    for kind in ("app", "worker"):
        with w.engines[kind].connect() as c:
            with c.begin():                             # the genuine purpose: that listing's live documents only
                A.establish(c, _mint(keys[kind], "listing_state", lst=w.main_id, act=False), AUD)
                assert _seen(c) == {w.ids[k] for k in ("pub", "int", "priv")}
    # the other process's key on this credential: refused
    with w.engines["app"].connect() as c:
        with c.begin():
            _refused(c, _mint(worker, "listing_state", lst=w.main_id, act=False), "presenter")
    ev = ("INSERT INTO property_document_events (id, document_id, event_type, visibility, listing_active, effective_at, "
          "actor_user_id, acknowledged_consequences) VALUES (:i, :d, :t, :v, :a, now() + interval '1 day', NULL, false)")
    with w.engines["app"].connect() as c:
        # a withdrawal asserted for MAIN, which is ACTIVE and stays active: refused at COMMIT (deferred guard) —
        # it would turn months of availability into unavailable time for the six-month rule
        tx = c.begin()
        A.establish(c, _mint(api, "listing_state", lst=w.main_id, act=False), AUD)
        c.execute(text(ev), {"i": str(uuid.uuid4()), "d": w.ids["pub"], "t": "listing_withdrawn", "v": "public",
                             "a": False})
        with pytest.raises(DBAPIError) as exc:
            tx.commit()
        assert exc.value.orig.pgcode == "23514"
        c.rollback()
        # an assertion of one state cannot record the other
        with c.begin():
            A.establish(c, _mint(api, "listing_state", lst=w.main_id, act=False), AUD)
            with pytest.raises(DBAPIError) as exc:
                with c.begin_nested():
                    c.execute(text(ev), {"i": str(uuid.uuid4()), "d": w.ids["pub"], "t": "listing_reactivated",
                                         "v": "public", "a": True})
            assert exc.value.orig.pgcode == "42501"
        # the other agent's listing is not reached through MAIN's assertion
        with c.begin():
            A.establish(c, _mint(api, "listing_state", lst=w.main_id, act=False), AUD)
            assert w.ids["o_pub"] not in _seen(c) and w.ids["o_priv"] not in _seen(c)


# ----------------------------- retention escalation -----------------------------

def test_retention_authority_cannot_be_manufactured(world):
    w = world
    api, worker = _keys()
    floor_plans = {w.ids["priv"], w.ids["o_priv"]}
    with w.engines["worker"].connect() as c:
        with c.begin():                                 # a setting on the worker's own credential: nothing
            c.execute(text("SELECT set_config('weespas.doc_principal', 'retention', true)"))
            assert c.execute(text("SELECT weespas_doc_principal()")).scalar() is None and _seen(c) == set()
        with c.begin():                                 # the API's key asserting retention: refused
            _refused(c, _mint(api, "retention"), "purpose")
        with c.begin():                                 # the genuine purpose: the workers' key on the worker credential
            A.establish(c, _mint(worker, "retention"), AUD)
            assert floor_plans <= _seen(c)
    with w.engines["app"].connect() as c:
        with c.begin():                                 # the workers' assertion presented by the API credential
            _refused(c, _mint(worker, "retention"), "presenter")
            assert _seen(c) == set()
    with w.engines["worker"].connect() as c:            # retention never carries a subject
        with c.begin():
            A.establish(c, _mint(worker, "retention", subject=w.owner_id), AUD)
            assert c.execute(text("SELECT weespas_doc_principal()")).scalar() is None and _seen(c) == set()


# ----------------------------- replay and lifetime -----------------------------

def test_a_document_assertion_is_useless_outside_the_transaction_and_process_it_was_proven_for(world):
    w = world
    api, _ = _keys()
    token = _mint(api, "user", w.owner_id, unl=[])
    with w.engines["app"].connect() as c:
        with c.begin():
            challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
            proof = A.process_presenter().proof(challenge, token)
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": AUD, "p": proof})
            assert w.ids["priv"] in _seen(c)
        with c.begin():                                 # the captured proof in the next transaction
            assert _seen(c) == set()
            with pytest.raises(DBAPIError) as exc:
                with c.begin_nested():
                    c.execute(text("SELECT pe_auth.challenge()"))
                    c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": AUD, "p": proof})
            assert "proof of possession" in str(exc.value.orig)
        with c.begin():                                 # a thief's own key
            with pytest.raises(DBAPIError):
                with c.begin_nested():
                    A.establish(c, token, AUD, A.Presenter())
            assert _seen(c) == set()
        with c.begin():                                 # expired, or meant for Commerce
            _refused(c, api.mint(audience=AUD, purpose="user", subject=w.owner_id, cnf=A.process_presenter().jwk(),
                                 now=time.time() - 600), "expired")
            _refused(c, api.mint(audience=A.AUD_COMMERCE, purpose="user", subject=w.owner_id,
                                 cnf=A.process_presenter().jwk()), "audience")


# ----------------------------- the verifier's arithmetic -----------------------------

def test_the_verifiers_rsa_arithmetic_matches_python_for_random_keys(world):
    """pe_auth verifies RS256 in PL/pgSQL (Barrett reduction over numeric). Checked against Python's pow() for random
    2048 / 3072 / 4096-bit moduli — including the exact floor of the Barrett constant (div(), not '/', which rounds)."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    rnd = random.Random(20261206)
    eng = create_engine(world.sep.admin_url)
    mismatches, checks = [], 0
    try:
        with eng.connect() as c:
            for _ in range(12):
                bits = rnd.choice((2048, 3072, 4096))
                n = rsa.generate_private_key(public_exponent=65537, key_size=bits).public_key().public_numbers().n
                k = len(str(n))
                mu = c.execute(text("SELECT div(('1e' || :e)::numeric, CAST(:n AS numeric))::text"),
                               {"e": 2 * k, "n": str(n)}).scalar()
                assert int(mu) == 10 ** (2 * k) // n
                for _ in range(4):
                    s = rnd.randrange(1, n)
                    got = c.execute(text("SELECT pe_auth.modexp65537(CAST(:s AS numeric), CAST(:n AS numeric), "
                                         "CAST(:mu AS numeric), :k)::text"), {"s": str(s), "n": str(n), "mu": mu, "k": k}
                                    ).scalar()
                    checks += 1
                    if int(got) != pow(s, 65537, n):
                        mismatches.append(bits)
    finally:
        eng.dispose()
    assert checks == 48 and mismatches == []


# ----------------------------- upgrade from the previous release -----------------------------

def test_upgrading_a_database_of_the_previous_release_closes_the_impersonation(fresh_separated):
    """A database at c1d2e3f4a5b6 (the setting-based principal of 8fe34b3, installed from that revision's own SQL):
    the impersonation WORKS there — the gap reproduced — and after `db_migrate upgrade` (d2e3f4a5b6c7) the very same
    statements open nothing, while the owner's genuine assertion still opens the owner's documents."""
    from sqlalchemy.orm import sessionmaker

    from PE.weespas.models.user import UserRole
    from tests.building_identity_helpers import make_agent, make_listing, make_user

    from .test_privilege_separation import _migrate
    from .test_property_document_row_security import ROW_SECURITY_MIGRATION, _migration_module

    sep = fresh_separated()
    adm = create_engine(sep.admin_url)
    with sessionmaker(bind=adm)() as db:
        agent = make_agent(db)
        owner = make_user(db, UserRole.AGENT, agent=agent)
        listing_id, owner_id = make_listing(db, agent=agent).id, owner.id
    with adm.begin() as c:
        c.execute(text("INSERT INTO property_documents (id, property_id, kind, mime_type, file_size, sha256, storage_key, "
                       "visibility, uploaded_at) VALUES ('secret-plan', :l, 'floor_plan', 'application/pdf', 1, "
                       "repeat('0', 64), 'k.pdf', 'private', now())"), {"l": listing_id})
    previous = _migration_module(ROW_SECURITY_MIGRATION)
    owner_eng = create_engine(sep.url(sep.model.migrator))
    with owner_eng.begin() as c:                                # the previous release's functions and policies
        c.execute(text(f"SET ROLE {sep.model.owner}"))
        for stmt in previous.ROW_SECURITY_SQL:
            c.execute(text(stmt))
    with adm.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = 'c1d2e3f4a5b6'"))
    app = create_engine(sep.url(sep.app))
    forge = ("SELECT set_config('weespas.doc_principal', 'user', true), set_config('weespas.doc_user', :u, true), "
             "set_config('weespas.doc_unlocked', '', true), set_config('weespas.doc_listing', '', true)")
    try:
        with app.connect() as c:
            with c.begin():
                c.execute(text(forge), {"u": owner_id})
                assert _seen(c) == {"secret-plan"}             # the defect, on the previous release's schema
        r = _migrate(sep, "upgrade")
        assert r.returncode == 0 and "upgrade: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
        with app.connect() as c:
            with c.begin():
                c.execute(text(forge), {"u": owner_id})
                assert _seen(c) == set()                       # closed
            with c.begin():
                A.establish(c, _mint(_keys()[0], "user", owner_id, unl=[]), AUD)
                assert _seen(c) == {"secret-plan"}             # the owner, genuinely
    finally:
        app.dispose()
        owner_eng.dispose()
        adm.dispose()
