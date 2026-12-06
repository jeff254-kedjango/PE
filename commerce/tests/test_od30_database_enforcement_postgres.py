"""OD-30 at the DATABASE — a building review is accepted only by a verified, Owner-designated reviewer.

The residual this closes (docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md §3, reproduced on 85389df by
``test_the_residual_as_it_stood…`` below): accepting a review was verified by the application alone; a holder of the
``commerce_references`` operator credential could write the acceptance itself, with plain SQL.

Now PostgreSQL refuses a review that becomes ``accepted`` — and an acceptance event in the business log — unless the
transaction carries a database-verified ``building_review`` assertion of the Weespas session authority, presented by
``commerce_references``, whose subject's designation is in force (the existing append-only, migration-only
``building_reviewer_designations``; nobody is designated by default). A database provisioned exactly as production,
the REAL roles, direct SQL — and the legitimate path through ``accept_review`` on the references credential.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import rls
from PE.commerce.services import building_identity as bi
from PE.commerce.services import reviewer_authority as ra
from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .test_schema_postgis import _PG_URL
from .test_tenant_isolation_postgres import iso  # noqa: F401  (a production-provisioned, seeded database)

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

AUD = A.AUD_COMMERCE
REVIEWER, OTHER, NOBODY = "od30-db-reviewer", "od30-db-other", "od30-db-undesignated"
WSP_OLD, WSP_NEW = "wsp:building:01HZX0A1B2C3D4E5F6G7H8J9K0", "wsp:building:01HZX0A1B2C3D4E5F6G7H8J9K1"
ACCEPT = ("UPDATE shop_building_reviews SET state = 'accepted', resolved_at = now(), resolved_by = 'typed label' "
          "WHERE id = :r")
EVENT = ("INSERT INTO business_identity_events (id, business_id, shop_id, actor, actor_kind, event, detail) "
         "VALUES (:i, 'biz-A', 'shop-A', 'typed label', 'operator', 'shop_building_review_accepted', :d)")


@pytest.fixture(scope="module")
def review_key(iso):
    """The authority's review key id, registered as an operator does (profile commerce-review): the same private key
    as the tenant assertions, a second kid bound to `building_review` presented by commerce_references ONLY."""
    signer = dataclasses.replace(iso.signer, kid=iso.signer.kid + ".review")
    prof = A.PROFILES["commerce-review"]
    assert prof["purposes"] == ("building_review",) and prof["presenters"] == ("commerce_references",)
    from cryptography.hazmat.primitives import serialization
    public = serialization.load_pem_private_key(signer.private_pem.encode(), None).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    with iso.engine(None).begin() as c:
        A.register_key(c, kid=signer.kid, issuer=prof["issuer"], audience=prof["audience"], public_pem=public,
                       purposes=prof["purposes"], presenters=[iso.role(r) for r in prof["presenters"]], max_lifetime_s=300)
    return signer


def _assertion(signer, subject, **kw) -> str:
    kw.setdefault("cnf", A.process_presenter().jwk())
    kw.setdefault("purpose", "building_review")
    return signer.mint(audience=AUD, subject=subject, **kw)


def _designate(iso, subject, action="designate", effective=None) -> int:
    with iso.engine("owner").begin() as c:                      # the migration credential: the only writer
        return c.execute(text(
            "INSERT INTO building_reviewer_designations (subject, action, designated_by, approval_reference, "
            "effective_from) VALUES (:s, :a, 'TEST FIXTURE (synthetic)', 'TEST-ONLY', coalesce(:e, now())) "
            "RETURNING id"), {"s": subject, "a": action, "e": effective}).scalar()


@pytest.fixture
def review(iso):
    """An OPEN review of shop-A (held under review on WSP_OLD, the twin linked it to WSP_NEW), written as the owner
    role; removed afterwards so each test starts alike."""
    rid = "od30-" + uuid.uuid4().hex[:10]
    with iso.engine(None).begin() as c:
        c.execute(text("UPDATE shops SET wsp_id = :w, building_identity_status = 'review', location_status = 'mapped' "
                       "WHERE id = 'shop-A'"), {"w": WSP_OLD})
        c.execute(text("INSERT INTO shop_building_reviews (id, shop_id, business_id, kind, previous_wsp_id, "
                       "proposed_wsp_id, twin_outcome, result_sha256, state) VALUES (:r, 'shop-A', 'biz-A', "
                       "'building_changed', :o, :n, 'linked', :h, 'open')"),
                  {"r": rid, "o": WSP_OLD, "n": WSP_NEW, "h": "3" * 64})
    yield rid
    with iso.engine(None).begin() as c:
        c.execute(text("ALTER TABLE business_identity_events DISABLE TRIGGER USER"))
        c.execute(text("DELETE FROM business_identity_events WHERE detail LIKE :p"), {"p": f"%{rid}%"})
        c.execute(text("ALTER TABLE business_identity_events ENABLE TRIGGER USER"))
        c.execute(text("DELETE FROM shop_building_reviews WHERE id = :r"), {"r": rid})


def _state(iso, rid) -> tuple:
    with iso.engine(None).connect() as c:
        return tuple(c.execute(text(
            "SELECT r.state, s.wsp_id, s.building_identity_status, s.business_id FROM shop_building_reviews r "
            "JOIN shops s ON s.id = r.shop_id WHERE r.id = :r"), {"r": rid}).one())


def _refused(c, stmt, params, match) -> None:
    with pytest.raises(DBAPIError) as exc:
        with c.begin_nested():
            c.execute(text(stmt), params)
    assert exc.value.orig.pgcode == "42501" and match in str(exc.value.orig), str(exc.value.orig)


def _b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


# ----------------------------- the residual, as it stood -----------------------------

def test_the_residual_as_it_stood_is_reproduced_without_the_guard_and_closed_with_it(iso, review, review_key):
    """With the two guard triggers switched off (the database of 85389df), the references credential accepts a review
    by plain SQL — no reviewer, no designation. With them on (this release), the same statement is refused."""
    with iso.engine(None).begin() as c:
        c.execute(text(f"ALTER TABLE shop_building_reviews DISABLE TRIGGER {rls.REVIEW_GUARD_TRIGGER}"))
    try:
        with iso.engine("commerce_references").connect() as c:
            tx = c.begin()
            assert c.execute(text(ACCEPT), {"r": review}).rowcount == 1          # the defect
            tx.rollback()
    finally:
        with iso.engine(None).begin() as c:
            c.execute(text(f"ALTER TABLE shop_building_reviews ENABLE TRIGGER {rls.REVIEW_GUARD_TRIGGER}"))
    with iso.engine("commerce_references").connect() as c:
        with c.begin():
            _refused(c, ACCEPT, {"r": review}, "no verified reviewer")
    assert _state(iso, review)[0] == "open"


# ----------------------------- refusals -----------------------------

def test_no_assertion_and_custom_settings_accept_nothing(iso, review, review_key):
    _designate(iso, REVIEWER)
    with iso.engine("commerce_references").connect() as c:
        with c.begin():
            _refused(c, ACCEPT, {"r": review}, "no verified reviewer")
            for name in ("pe.principal", "pe.reviewer", "commerce.reviewer", "pe_auth.subject"):
                c.execute(text("SELECT set_config(:n, :v, true)"), {"n": name, "v": REVIEWER})
            _refused(c, ACCEPT, {"r": review}, "no verified reviewer")
            _refused(c, EVENT, {"i": str(uuid.uuid4()), "d": json.dumps({"review_id": review, "reviewer_subject": REVIEWER})},
                     "no verified reviewer")
            # nor by inserting a review that is born accepted
            _refused(c, "INSERT INTO shop_building_reviews (id, shop_id, business_id, kind, twin_outcome, result_sha256, "
                        "state) VALUES (:i, 'shop-A', 'biz-A', 'building_ended', 'unresolved', :h, 'accepted')",
                     {"i": "od30-born-" + uuid.uuid4().hex[:6], "h": "4" * 64}, "no verified reviewer")
    assert _state(iso, review)[0] == "open"


def test_an_invalid_forged_expired_or_misdirected_assertion_is_refused(iso, review, review_key):
    _designate(iso, REVIEWER)
    good = _assertion(review_key, REVIEWER)
    h, p, sig = good.split(".")
    claims = A.describe(good)["claims"]
    stranger, _ = A.generate_signer(review_key.kid, A.ISSUER_AUTHORITY)             # same kid, another key
    cases = {
        "altered payload": (h + "." + _b64({**claims, "sub": OTHER}) + "." + sig, "signature"),
        "forged with another key": (_assertion(stranger, REVIEWER), "signature"),
        "expired": (_assertion(review_key, REVIEWER, now=time.time() - 900), "expired"),
        "a tenant assertion (the app's key)": (_assertion(iso.signer, REVIEWER, purpose="tenant"), "presenter"),
        "the tenant key claiming the review purpose": (_assertion(iso.signer, REVIEWER), "purpose"),
        "the review key claiming another purpose": (_assertion(review_key, REVIEWER, purpose="tenant"), "purpose"),
        "another audience": (review_key.mint(audience=A.AUD_TWIN, purpose="building_review", subject=REVIEWER,
                                             cnf=A.process_presenter().jwk()), "audience"),
        "not an assertion": ("not-an-assertion", "malformed"),
    }
    with iso.engine("commerce_references").connect() as c:
        for name, (token, why) in cases.items():
            with c.begin():
                with pytest.raises(DBAPIError) as exc:
                    with c.begin_nested():
                        A.establish(c, token, AUD)
                assert exc.value.orig.pgcode == "28000" and why in str(exc.value.orig), (name, str(exc.value.orig))
                _refused(c, ACCEPT, {"r": review}, "no verified reviewer")
        with c.begin():                                           # a captured proof, replayed in another transaction
            challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
            proof = A.process_presenter().proof(challenge, good)
        with c.begin():
            c.execute(text("SELECT pe_auth.challenge()"))
            with pytest.raises(DBAPIError, match="proof of possession"):
                with c.begin_nested():
                    c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": good, "aud": AUD, "p": proof})
            _refused(c, ACCEPT, {"r": review}, "no verified reviewer")
    assert _state(iso, review)[0] == "open"


@pytest.mark.parametrize("role", ["commerce_app", "commerce_staff", "commerce_sweeper", "commerce_ranking"])
def test_a_review_assertion_cannot_be_presented_by_another_credential(iso, review, review_key, role):
    _designate(iso, REVIEWER)
    with iso.engine(role).connect() as c:
        with c.begin():
            with pytest.raises(DBAPIError, match="presenter"):
                with c.begin_nested():
                    A.establish(c, _assertion(review_key, REVIEWER), AUD)
    assert _state(iso, review)[0] == "open"


def test_a_valid_assertion_for_another_subject_an_undesignated_or_a_withdrawn_one_is_refused(iso, review, review_key):
    _designate(iso, REVIEWER)
    _designate(iso, OTHER)
    _designate(iso, OTHER, action="withdraw")                    # designated once, withdrawn since
    _designate(iso, "od30-db-future", effective="2099-01-01T00:00:00Z")
    with iso.engine("commerce_references").connect() as c:
        for subject in (NOBODY, OTHER, "od30-db-future"):
            with c.begin():
                A.establish(c, _assertion(review_key, subject), AUD)
                _refused(c, ACCEPT, {"r": review}, "holds no designation of the Project Owner in force")
        # the designated reviewer's assertion cannot sign an acceptance attributed to somebody else
        with c.begin():
            A.establish(c, _assertion(review_key, REVIEWER), AUD)
            _refused(c, EVENT, {"i": str(uuid.uuid4()), "d": json.dumps({"review_id": review, "reviewer_subject": OTHER})},
                     "attributed to the verified reviewer")
            _refused(c, EVENT, {"i": str(uuid.uuid4()), "d": "not json"}, "attributed to the verified reviewer")
    assert _state(iso, review)[0] == "open"
    # a designation withdrawn AFTER the assertion was issued: refused at the write (the database reads it then)
    token = _assertion(review_key, REVIEWER)
    _designate(iso, REVIEWER, action="withdraw")
    try:
        with iso.engine("commerce_references").connect() as c:
            with c.begin():
                A.establish(c, token, AUD)
                _refused(c, ACCEPT, {"r": review}, "holds no designation of the Project Owner in force")
    finally:
        _designate(iso, REVIEWER)
    assert _state(iso, review)[0] == "open"


def test_nobody_but_the_migration_credential_designates_and_the_guard_cannot_be_removed(iso, review_key):
    for role in ("commerce_references", "commerce_app", "commerce_staff"):
        with iso.engine(role, isolation_level="AUTOCOMMIT").connect() as c:
            for stmt in ("INSERT INTO building_reviewer_designations (subject, action, designated_by, approval_reference) "
                         "VALUES ('self', 'designate', 'me', 'none')",
                         f"ALTER TABLE shop_building_reviews DISABLE TRIGGER {rls.REVIEW_GUARD_TRIGGER}",
                         f"DROP TRIGGER {rls.REVIEW_GUARD_TRIGGER} ON shop_building_reviews",
                         f"DROP TRIGGER {rls.REVIEW_EVENT_TRIGGER} ON business_identity_events",
                         "CREATE OR REPLACE FUNCTION commerce_verified_building_reviewer() RETURNS text LANGUAGE sql "
                         "AS $$ SELECT 'self' $$"):
                with pytest.raises(DBAPIError) as exc:
                    c.exec_driver_sql(stmt)
                assert exc.value.orig.pgcode == "42501", (role, stmt)
    # readiness: a database without the guard is refused by name (the role model's guards)
    with iso.engine(None).begin() as c:
        c.execute(text(f"ALTER TABLE shop_building_reviews DISABLE TRIGGER {rls.REVIEW_GUARD_TRIGGER}"))
    try:
        with iso.engine("commerce_app").connect() as c:
            found = P.runtime_self_check(c, append_only=iso.model.append_only, guards=iso.model.guards,
                                         migration_only=iso.model.migration_only)
        assert f"guard {rls.REVIEW_GUARD_TRIGGER} on shop_building_reviews is DISABLED (tgenabled=D)" in found
    finally:
        with iso.engine(None).begin() as c:
            c.execute(text(f"ALTER TABLE shop_building_reviews ENABLE TRIGGER {rls.REVIEW_GUARD_TRIGGER}"))
    with iso.engine(None).connect() as c:
        assert P.audit(c, iso.model) == []


# ----------------------------- the legitimate path -----------------------------

def test_a_designated_reviewer_with_a_valid_assertion_accepts_once_with_attribution_and_the_same_business(
        iso, review, review_key):
    """Through the real service function on the REAL references credential: the reviewer's assertion is presented in
    the acceptance's own transaction; the shop moves to the proposed building; shop_id and business_id are unchanged;
    the business log names the verified reviewer and the designation; a second acceptance is refused."""
    designation = _designate(iso, REVIEWER)
    before = _state(iso, review)
    assert before == ("open", WSP_OLD, "review", "biz-A")
    reviewer = ra.VerifiedReviewer(subject=REVIEWER, role="user", session_id="sid-od30", token_sha256="0" * 64,
                                   authority="weespas session authority",
                                   db_assertion=_assertion(review_key, REVIEWER))
    with Session(bind=iso.engine("commerce_references")) as db:
        out = bi.accept_review(db, review, actor="typed label", reviewer=reviewer)
    assert out["accepted"] is True and out["attribution"]["reviewer_subject"] == REVIEWER
    assert out["attribution"]["designation_id"] == designation
    assert _state(iso, review) == ("accepted", WSP_NEW, "linked", "biz-A")          # the same business
    with iso.engine(None).connect() as c:
        rows = [json.loads(r[0]) for r in c.execute(text(
            "SELECT detail FROM business_identity_events WHERE event = 'shop_building_review_accepted' "
            "AND detail LIKE :p"), {"p": f"%{review}%"})]
    assert len(rows) == 1 and rows[0]["reviewer_subject"] == REVIEWER and rows[0]["designation_id"] == designation
    assert rows[0]["actor_label_verified"] is False
    # once: the review is no longer open
    again = dataclasses.replace(reviewer, db_assertion=_assertion(review_key, REVIEWER))
    with Session(bind=iso.engine("commerce_references")) as db:
        with pytest.raises(bi.Refused, match="no open review"):
            bi.accept_review(db, review, actor="typed label", reviewer=again)


def test_the_application_reports_the_databases_refusal_and_records_it(iso, review, review_key):
    """The application's own check passes (the designation exists) but the reviewer carries NO database assertion — an
    authority without its review key, a bypassed tool: the DATABASE refuses, nothing moves, and the refusal is in the
    business log."""
    _designate(iso, REVIEWER)
    reviewer = ra.VerifiedReviewer(subject=REVIEWER, role="user", session_id=None, token_sha256="0" * 64,
                                   authority="weespas session authority", db_assertion=None)
    with Session(bind=iso.engine("commerce_references")) as db:
        with pytest.raises(bi.Refused, match="the database refused the acceptance"):
            bi.accept_review(db, review, actor="typed label", reviewer=reviewer)
    assert _state(iso, review) == ("open", WSP_OLD, "review", "biz-A")
    with iso.engine(None).connect() as c:
        assert c.execute(text("SELECT count(*) FROM business_identity_events WHERE event = "
                              "'shop_building_review_refused' AND detail LIKE :p"), {"p": f"%{review}%"}).scalar() == 1


def test_the_guard_sql_spells_the_module_constants():
    """The guard DDL is written as literals (nothing is formatted into SQL); the names and patterns it spells are the
    module's constants and the event name the service writes."""
    sql = "\n".join(rls.REVIEW_GUARD_DDL)
    for needle in (f"pe_auth.claims('{rls.ASSERTION_AUDIENCE}')", f"'{rls.REVIEW_PURPOSE}'", f"'^{rls.PRINCIPAL_PATTERN}$'",
                   f"CREATE TRIGGER {rls.REVIEW_GUARD_TRIGGER} ", f"FUNCTION {rls.REVIEW_GUARD_FUNCTION}()",
                   f"CREATE TRIGGER {rls.REVIEW_EVENT_TRIGGER} ", f"FUNCTION {rls.REVIEW_EVENT_FUNCTION}()",
                   "'shop_building_review_accepted'", "'accepted'", "'designate'"):
        assert needle in sql, needle
    assert rls.REVIEW_PURPOSE == ra.REVIEW_PURPOSE == "building_review" and "SECURITY DEFINER" not in sql.upper()
    guards = {(g.table, g.trigger, g.function) for g in P.COMMERCE.guards}
    assert {("shop_building_reviews", rls.REVIEW_GUARD_TRIGGER, rls.REVIEW_GUARD_FUNCTION),
            ("business_identity_events", rls.REVIEW_EVENT_TRIGGER, rls.REVIEW_EVENT_FUNCTION)} <= guards
