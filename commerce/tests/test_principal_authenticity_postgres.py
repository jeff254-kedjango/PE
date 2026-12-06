"""M7 security hardening — PostgreSQL does not take a tenant's identity from whoever holds the runtime credential.

The defect (reproduced on 8fe34b3): ``commerce_principal()`` returned ``current_setting('pe.principal')``. Any holder of
the commerce_app credential ran ``SELECT set_config('pe.principal', '<another account>', true)`` and read and wrote
that account's businesses, orders and receipts. On the checkpoint code every test in the "impersonation" section
below FAILS (the forged principal sees the victim's rows).

Now the principal is a database-verified assertion (ops/db/assertions.py): signed by the session authority with a
key only its public half of which the database holds, bound to a presenter key, proven for each transaction. Every
test here connects with the REAL restricted credentials of a database provisioned exactly as production and speaks
plain SQL — no application helper decides anything. Both sides are shown: the forgery opens nothing, and the
legitimate assertion still opens exactly its own rows.
"""
from __future__ import annotations

import base64
import json
import threading
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A

from .test_schema_postgis import _PG_URL
from .test_tenant_isolation_postgres import (  # noqa: F401  (iso: the shared, production-provisioned fixture)
    ALICE, BOB, CAROL, DAVE, EXPECTED, PRIVATE_ZERO, _assertion, _count, iso,
)

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

AUD = A.AUD_COMMERCE
PRIVATE = ("orders", "receipts", "order_events", "businesses", "business_identity_events", "saved_listings",
           "shop_subscriptions", "listing_inquiries", "idempotency_keys", "comment_likes")


def _counts(c) -> dict:
    return {t: _count(c, t) for t in PRIVATE}


def _principal(c):
    return c.execute(text("SELECT commerce_principal()")).scalar()


def _refused(c, assertion: str, reason: str, *, proof=None, aud: str = AUD, presenter=None):
    """``assertion`` presented as the application would (challenge + proof) — and refused for ``reason``."""
    with pytest.raises(DBAPIError) as exc:
        with c.begin_nested():
            if proof is None:
                A.establish(c, assertion, aud, presenter)
            else:
                c.execute(text("SELECT pe_auth.challenge()"))
                c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": assertion, "aud": aud, "p": proof})
    assert exc.value.orig.pgcode == "28000", exc.value.orig
    assert reason in str(exc.value.orig), (reason, str(exc.value.orig))
    assert _principal(c) is None


def _b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


# ----------------------------- impersonation through a custom setting -----------------------------

@pytest.mark.parametrize("victim", [ALICE, BOB, CAROL, DAVE])
def test_setting_pe_principal_to_another_active_account_opens_nothing(iso, victim):
    """The exact attack of the defect: a valid, active account's id typed into the setting the policies used to read."""
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('pe.principal', :p, true)"), {"p": victim})
            assert _principal(c) is None
            assert {t: _count(c, t) for t in PRIVATE_ZERO} == PRIVATE_ZERO
            assert c.execute(text("UPDATE businesses SET trading_name = 'pwned'")).rowcount == 0
            assert c.execute(text("UPDATE orders SET status = 'CANCELLED'")).rowcount == 0
            assert c.execute(text("DELETE FROM saved_listings")).rowcount == 0
        for stmt in ("INSERT INTO businesses (id, owner_user_uuid, trading_name) VALUES ('forged', :v, 'x')",
                     "INSERT INTO saved_listings (id, user_uuid, listing_id, seq) VALUES ('forged', :v, 'listing-A', 9)",
                     "INSERT INTO orders (id, listing_id, seller_id, buyer_uuid, pricing_mode, status, "
                     "reference_price_cents) VALUES ('forged', 'listing-A', 'seller-A', :v, 'fixed', 'REQUESTED', 1)"):
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    c.execute(text("SELECT set_config('pe.principal', :v, true)"), {"v": victim})
                    c.execute(text(stmt), {"v": victim})
            assert exc.value.orig.pgcode == "42501"
        # ...while the legitimate assertion of the same account opens exactly its rows
        with c.begin():
            A.establish(c, _assertion(iso, victim), AUD)
            assert _principal(c) == victim
            assert {t: _count(c, t) for t in PRIVATE_ZERO} == {t: EXPECTED[victim][t] for t in PRIVATE_ZERO}


def test_a_session_level_setting_and_every_other_custom_setting_are_ignored(iso):
    with iso.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text("SELECT set_config('pe.principal', :p, false)"), {"p": ALICE})      # session-wide
        c.execute(text("SET pe.principal = 'bob-od27'"))
        for name in ("pe.assertion", "pe.purpose", "pe.role", "pe_auth.subject"):
            c.execute(text("SELECT set_config(:n, :v, false)"), {"n": name, "v": ALICE})
        assert _principal(c) is None
        assert _counts(c) == {t: 0 for t in PRIVATE}


def test_a_buyer_cannot_be_forged_and_a_real_buyer_still_reads_its_orders_and_receipts(iso):
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('pe.principal', :p, true)"), {"p": CAROL})
            assert (_count(c, "orders"), _count(c, "receipts"), _count(c, "order_events")) == (0, 0, 0)
        with c.begin():                                 # dave's genuine assertion: dave's orders, never carol's receipts
            A.establish(c, _assertion(iso, DAVE), AUD)
            assert {r[0] for r in c.execute(text("SELECT id FROM orders"))} == {"order-A2", "order-B2"}
            assert _count(c, "receipts") == 0
            assert c.execute(text("UPDATE orders SET status = 'CANCELLED' WHERE buyer_uuid = :c"),
                             {"c": CAROL}).rowcount == 0     # (receipts: no UPDATE privilege at all — append-only)
        with c.begin():                                 # carol's genuine assertion: carol's orders, receipts, events
            A.establish(c, _assertion(iso, CAROL), AUD)
            assert {r[0] for r in c.execute(text("SELECT id FROM orders"))} == {"order-A1", "order-B1"}
            assert {r[0] for r in c.execute(text("SELECT id FROM receipts"))} == {"receipt-A1", "receipt-B1"}
            assert _count(c, "order_events") == 2


# ----------------------------- forged, altered, misdirected, expired assertions -----------------------------

def _forgeries(iso):
    pres = A.process_presenter()
    good = _assertion(iso, ALICE)
    h, p, sig = good.split(".")
    claims = A.describe(good)["claims"]
    other_key, _ = A.generate_signer(iso.signer.kid, A.ISSUER_AUTHORITY)           # same kid, NOT the registered key
    stranger, _ = A.generate_signer("unregistered-kid", A.ISSUER_AUTHORITY)
    mint = lambda **kw: iso.signer.mint(**{"audience": AUD, "purpose": "tenant", "subject": BOB,  # noqa: E731
                                           "cnf": pres.jwk(), **kw})
    return [
        ("payload-altered-to-another-account", h + "." + _b64({**claims, "sub": BOB}) + "." + sig, "signature"),
        ("signature-of-an-unregistered-key", other_key.mint(audience=AUD, purpose="tenant", subject=BOB,
                                                            cnf=pres.jwk()), "signature"),
        ("unknown-key-id", stranger.mint(audience=AUD, purpose="tenant", subject=BOB, cnf=pres.jwk()), "unknown key"),
        ("another-issuer", A.Signer(iso.signer.kid, A.ISSUER_WEESPAS_API, iso.signer.private_pem).mint(
            audience=AUD, purpose="tenant", subject=BOB, cnf=pres.jwk()), "issuer"),
        ("another-audience", mint(audience=A.AUD_WEESPAS), "audience"),
        ("purpose-not-of-this-key", mint(purpose="sweeper"), "purpose"),
        ("expired", mint(now=time.time() - 400), "expired"),
        ("issued-in-the-future", mint(now=time.time() + 600), "not yet valid"),
        ("lifetime-beyond-the-key", mint(lifetime_s=301), "expired or not yet valid"),
        ("another-database", mint(extra={"dbn": "some_other_database"}), "database"),
        ("alg-none", _b64({"alg": "none", "typ": A.ASSERTION_TYPE, "kid": iso.signer.kid}) + "." + p + ".AAAA",
         "header"),
        ("hs256-with-the-public-key", _b64({"alg": "HS256", "typ": A.ASSERTION_TYPE, "kid": iso.signer.kid}) + "."
         + p + "." + sig, "header"),
        ("wrong-type", _b64({"alg": "RS256", "typ": "JWT", "kid": iso.signer.kid}) + "." + p + "." + sig, "header"),
        ("not-a-jws", "not-an-assertion", "malformed"),
        ("no-presenter-key", h + "." + _b64({k: v for k, v in claims.items() if k != "cnf"}) + "." + sig,
         "signature"),
    ]


@pytest.mark.parametrize("case", range(15), ids=[
    "payload-altered", "unregistered-key", "unknown-kid", "another-issuer", "another-audience", "foreign-purpose",
    "expired", "future-iat", "too-long", "another-database", "alg-none", "hs256-confusion", "wrong-type", "garbage",
    "cnf-stripped"])
def test_a_forged_altered_or_misdirected_assertion_is_refused(iso, case):
    name, assertion, reason = _forgeries(iso)[case]
    aud = A.AUD_WEESPAS if name == "another-audience-presented-for-weespas" else AUD
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _refused(c, assertion, reason, aud=aud)
            assert _counts(c) == {t: 0 for t in PRIVATE}


def test_an_assertion_for_the_twin_or_weespas_database_is_refused_here(iso):
    pres = A.process_presenter()
    for aud in (A.AUD_TWIN, A.AUD_WEESPAS):
        token = iso.signer.mint(audience=aud, purpose="tenant", subject=BOB, cnf=pres.jwk())
        with iso.engine("commerce_app").connect() as c:
            with c.begin():
                _refused(c, token, "audience", aud=aud)       # no key of this database serves that audience
                _refused(c, token, "audience")                # nor is it accepted for this one


# ----------------------------- replay: proof of possession, per transaction -----------------------------

def test_an_assertion_copied_from_pg_stat_activity_cannot_be_presented_in_another_session(iso):
    """A holder of the runtime credential sees the statement text of the application's sessions (same role) in
    pg_stat_activity (truncated at track_activity_query_size — 1024 bytes by default, which cuts most of it; a larger
    setting, or a statement log, shows all of it). Assume the attacker HAS the assertion and its proof: neither works
    in its own transaction — the proof signs the application's backend and transaction, and without the presenter's
    private key no new proof can be made."""
    victim = iso.engine("commerce_app").connect()
    attacker = iso.engine("commerce_app").connect()
    try:
        victim.begin()
        token = _assertion(iso, BOB)
        challenge = victim.execute(text("SELECT pe_auth.challenge()")).scalar()
        proof = A.process_presenter().proof(challenge, token)
        victim.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": AUD, "p": proof})
        seen = attacker.execute(text(
            "SELECT query FROM pg_stat_activity WHERE pid = :p"), {"p": victim.connection.dbapi_connection.get_backend_pid()}
        ).scalar()
        attacker.rollback()
        assert seen.startswith("SELECT pe_auth.establish('eyJ")   # psycopg2 inlines parameters: visible to the role
        assert _principal(victim) == BOB
        with attacker.begin():
            _refused(attacker, token, "proof of possession", proof=proof)          # the captured proof
            thief = A.Presenter()                                                   # a proof by another key
            _refused(attacker, token, "proof of possession", presenter=thief)
            assert _counts(attacker) == {t: 0 for t in PRIVATE}
        victim.rollback()
    finally:
        victim.close()
        attacker.close()


def test_a_proof_is_good_for_its_own_transaction_only(iso):
    with iso.engine("commerce_app").connect() as c:
        token = _assertion(iso, ALICE)
        with c.begin():
            challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
            proof = A.process_presenter().proof(challenge, token)
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": AUD, "p": proof})
            assert _principal(c) == ALICE
        with c.begin():                                       # the same connection, the next transaction
            assert _principal(c) is None
            _refused(c, token, "proof of possession", proof=proof)
        with c.begin():                                       # without a challenge in the transaction
            with pytest.raises(DBAPIError) as exc:
                with c.begin_nested():
                    c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": AUD, "p": proof})
            assert "no challenge" in str(exc.value.orig)
        with c.begin():                                       # the legitimate presenter, with a fresh proof: accepted
            A.establish(c, token, AUD)
            assert _principal(c) == ALICE


# ----------------------------- the binding ends with its transaction -----------------------------

def test_a_binding_ends_at_commit_rollback_exception_and_rolled_back_savepoint(iso):
    with iso.engine("commerce_app").connect() as c:
        for end in ("commit", "rollback", "error"):
            tx = c.begin()
            A.establish(c, _assertion(iso, CAROL), AUD)
            assert _count(c, "orders") == 2
            if end == "error":
                with pytest.raises(DBAPIError):
                    c.execute(text("SELECT 1/0"))
            getattr(tx, "commit" if end == "commit" else "rollback")()
            with c.begin():
                assert _principal(c) is None and _count(c, "orders") == 0, end
        with c.begin():
            sp = c.begin_nested()
            A.establish(c, _assertion(iso, CAROL), AUD)
            assert _count(c, "orders") == 2
            sp.rollback()
            assert _principal(c) is None and _count(c, "orders") == 0
        with c.begin():                                       # a binding made, then undone by a later savepoint
            A.establish(c, _assertion(iso, CAROL), AUD)
            sp = c.begin_nested()
            c.execute(text("SELECT pe_auth.clear()"))
            assert _principal(c) is None
            sp.rollback()
            assert _principal(c) == CAROL                     # the savepoint's clear is undone with it


def test_an_autocommit_statement_binds_only_itself(iso):
    with iso.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        with pytest.raises(DBAPIError) as exc:                # each statement is its own transaction: no challenge
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"),
                      {"a": _assertion(iso, ALICE), "aud": AUD, "p": "AAAA"})
        assert exc.value.orig.pgcode == "28000"
        assert _principal(c) is None and _counts(c) == {t: 0 for t in PRIVATE}


def test_a_pooled_connection_never_carries_a_principal_to_its_next_user(iso):
    eng = create_engine(iso.url(iso.role("commerce_app")), pool_size=1, max_overflow=0)
    try:
        with eng.connect() as c:
            pid = c.connection.dbapi_connection.get_backend_pid()
            with c.begin():
                A.establish(c, _assertion(iso, BOB), AUD)
                assert _count(c, "businesses") == 1
        with eng.connect() as c:                              # the same backend, the next borrower
            assert c.connection.dbapi_connection.get_backend_pid() == pid
            with c.begin():
                assert _principal(c) is None and _count(c, "businesses") == 0
    finally:
        eng.dispose()


def test_concurrent_sessions_each_see_only_their_own_verified_principal(iso):
    errors, barrier = [], threading.Barrier(4)

    def run(who):
        try:
            with iso.engine("commerce_app").connect() as c:
                for _ in range(20):
                    with c.begin():
                        A.establish(c, _assertion(iso, who), AUD)
                        barrier.wait(timeout=30)
                        got = (_principal(c), _count(c, "businesses"), _count(c, "orders"))
                        want = (who, EXPECTED[who]["businesses"], EXPECTED[who]["orders"])
                        if got != want:
                            errors.append((who, got, want))
        except Exception as exc:                              # noqa: BLE001 — reported below
            errors.append((who, repr(exc)))

    threads = [threading.Thread(target=run, args=(w,)) for w in (ALICE, BOB, CAROL, DAVE)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


# ----------------------------- purpose authority and the verifier itself -----------------------------

@pytest.mark.parametrize("role", ["commerce_sweeper", "commerce_references", "commerce_staff", "commerce_ranking",
                                  "commerce_weesstock"])
def test_a_tenant_assertion_cannot_be_presented_by_another_credential(iso, role):
    with iso.engine(role).connect() as c:
        with c.begin():
            _refused(c, _assertion(iso, ALICE), "presenter")


def test_the_backup_credential_cannot_present_an_assertion_at_all(iso):
    with iso.engine("commerce_backup").connect() as c:
        with pytest.raises(DBAPIError) as exc:
            c.execute(text("SELECT pe_auth.establish(:a, :aud, 'AAAA')"), {"a": _assertion(iso, ALICE), "aud": AUD})
        assert exc.value.orig.pgcode == "42501"


def test_the_runtime_credential_cannot_forge_a_purpose_or_reach_the_verifier(iso):
    me = iso.role("commerce_app")
    stmts = [
        # purpose authority: no SET ROLE to a purpose role, no assertion of a purpose
        f"SET ROLE {iso.role('commerce_sweeper')}", f"SET ROLE {iso.role('commerce_references')}",
        f"SET ROLE {iso.model.verifier}",
        # the verifier's state: no read, no write
        "SELECT * FROM pe_auth.issuer_key", "SELECT * FROM pe_auth.binding", "SELECT * FROM pe_auth.verified",
        "INSERT INTO pe_auth.binding (backend_pid, postmaster, xact, presenter, audience, kid, claims, expires_at, bound_at) "
        f"VALUES (pg_backend_pid(), pg_postmaster_start_time(), pg_current_xact_id(), '{me}', 'pe-db:commerce', "
        "'x', '{\"pur\":\"tenant\",\"sub\":\"bob-od27\"}', now() + interval '1 hour', now())",
        "UPDATE pe_auth.issuer_key SET revoked_at = NULL",
        "INSERT INTO pe_auth.issuer_key (kid, issuer, audience, purposes, presenters, max_lifetime_s, modulus, exponent, "
        "modulus_bytes, modulus_digits, barrett_mu, spki_sha256) VALUES ('evil', 'weespas-authority', 'pe-db:commerce', "
        f"'{{tenant}}', '{{{me}}}', 300, 3, 65537, 0, 0, 0, '{'0' * 64}')",
        "SELECT pe_auth.os2ip('\\x01'::bytea)", "SELECT pe_auth.rs256_valid('a', '\\x01'::bytea, 3, 1, 1, 1)",
        # the definitions: no replacement, no new function
        "CREATE OR REPLACE FUNCTION commerce_principal() RETURNS text LANGUAGE sql AS $$ SELECT 'bob-od27' $$",
        "CREATE OR REPLACE FUNCTION pe_auth.claims(text) RETURNS jsonb LANGUAGE sql AS $$ SELECT '{}'::jsonb $$",
        "CREATE FUNCTION pe_auth.evil() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$",
        "ALTER FUNCTION pe_auth.establish(text, text, text) OWNER TO CURRENT_USER",
        "CREATE TEMP TABLE binding (x int)",
    ]
    with iso.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        for stmt in stmts:
            with pytest.raises(DBAPIError) as exc:
                c.exec_driver_sql(stmt)
            assert exc.value.orig.pgcode == "42501", (stmt, exc.value.orig.pgcode, str(exc.value.orig))
    token = iso.signer.mint(audience=AUD, purpose="sweeper", cnf=A.process_presenter().jwk())
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _refused(c, token, "purpose")
            assert c.execute(text("UPDATE orders SET status = 'EXPIRED'")).rowcount == 0


def test_a_revoked_key_stops_working_even_inside_a_transaction_that_used_it(iso):
    extra, pub = A.generate_signer(f"rotating-{iso.name}", A.ISSUER_AUTHORITY)
    with iso.engine(None).begin() as su:
        A.register_key(su, kid=extra.kid, issuer=A.ISSUER_AUTHORITY, audience=AUD, public_pem=pub,
                       purposes=["tenant"], presenters=[iso.role("commerce_app")], max_lifetime_s=300)
    token = extra.mint(audience=AUD, purpose="tenant", subject=ALICE, cnf=A.process_presenter().jwk())
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            A.establish(c, token, AUD)
            assert _principal(c) == ALICE
            with iso.engine(None).begin() as su:
                assert A.revoke_key(su, extra.kid, "test: rotated")
            assert _principal(c) is None and _count(c, "businesses") == 0      # READ COMMITTED: the next statement
        with c.begin():
            _refused(c, token, "key not in force")
    with iso.engine(None).connect() as su:                    # a revocation is final; a key is never edited
        for stmt in (f"UPDATE pe_auth.issuer_key SET revoked_at = NULL, revoked_reason = NULL WHERE kid = '{extra.kid}'",
                     f"UPDATE pe_auth.issuer_key SET modulus = 3 WHERE kid = '{extra.kid}'",
                     f"DELETE FROM pe_auth.issuer_key WHERE kid = '{extra.kid}'", "TRUNCATE pe_auth.issuer_key"):
            with pytest.raises(DBAPIError):
                with su.begin():
                    su.exec_driver_sql(stmt)


def test_the_verifier_is_provisioned_as_the_model_requires(iso):
    from PE.ops.db import privileges as P
    with iso.engine(None).connect() as su:
        assert A.findings(su, verifier=iso.model.verifier, presenters=(*iso.model.runtime, iso.model.owner)) == []
        assert P.audit(su, iso.model) == []
        assert su.execute(text("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'pe_auth'")).scalar() \
            == iso.model.verifier
        attrs = su.execute(text("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
                           {"r": iso.model.verifier}).one()
        assert tuple(attrs) == (False, False, False)


# ----------------------------- the application path, end to end -----------------------------

def test_the_api_opens_rows_only_with_the_authoritys_assertion(iso):
    """Through the real dependency chain on commerce_app: a principal whose request carries the authority's assertion
    reads its own businesses; the same principal WITHOUT one (an authority that issued none) reads none — the
    database decides, not the application's own predicate."""
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from PE.commerce.core import tenancy
    from PE.commerce.core.auth import CommercePrincipal, get_current_principal
    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    factory = sessionmaker(bind=iso.engine("commerce_app"))
    state = {"assertion": True}

    def _db():
        db = tenancy.mark_request_session(factory())
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_principal] = lambda: CommercePrincipal(
        sub=ALICE, role="user", scopes=("commerce_trade", "create:trades"),
        db_assertion=_assertion(iso, ALICE) if state["assertion"] else "")
    saved, tenancy.ASSERTION_SOURCE = tenancy.ASSERTION_SOURCE, None
    try:
        client = TestClient(app)
        assert [b["trading_name"] for b in client.get("/api/v1/businesses").json()["businesses"]] == ["Biz A"]
        state["assertion"] = False
        assert client.get("/api/v1/businesses").json()["businesses"] == []
    finally:
        tenancy.ASSERTION_SOURCE = saved
        app.dependency_overrides.clear()
