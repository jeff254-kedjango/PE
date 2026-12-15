"""Verified Project-Owner decisions for M10 sensitive infrastructure (migration 0027, twin/infrastructure_owner_decisions.py)
on throwaway clusters.

The Project-Owner key used here is a SYNTHETIC TEST KEY generated in memory for the test session and registered ONLY in
the disposable databases these tests create (infrastructure_support.register_owner_key). No Owner key is registered in
any standing database. Every decision below is a test fixture that stands in for an Owner decision that does not exist."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.twin import infrastructure_owner_decisions as OD
from PE.twin import ingest_infrastructure as I

from .infrastructure_support import (AUTHORITY, TEST_STATEMENT, activate_policy, county_squares, generalisation_decision, grant,
                                     grant_decision, ingest, insert_grant, owner_assertion, q, read_request, record_decision,
                                     register_owner_key, restricted, reviewer_engine, revoke_owner_key, synthetic_bundle)

GRANT_KIND = "infrastructure_c4_access_grant"
AREA = {"mode": "area", "county": "KE-30", "family": "utility"}


def _grant_scope(**kw):
    return {"subject": AUTHORITY, "capability": "institutional_read", "family": "utility", "county": "KE-30", "valid_until": None,
            "organisation": "SYNTHETIC Operator (test)", "agreement_reference": "TEST-ONLY agreement", **kw}


def _doc(scope=None, kind=GRANT_KIND):
    return OD.document(kind, scope or _grant_scope(), statement=TEST_STATEMENT, decided_on="2026-12-15")


def _insert(db, kind, document, assertion=None):
    """INSERT a decision with the migration credential; `assertion` None = present nothing."""
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            if assertion is not None:
                A.establish(c, assertion, A.AUD_TWIN)
            return c.execute(text("INSERT INTO twin_owner_decision (decision_kind, document) VALUES (:k, :d) RETURNING decision_uid"),
                             {"k": kind, "d": document}).scalar()
    finally:
        eng.dispose()


def _refused(fn, state="42501", fragment=""):
    with pytest.raises(DBAPIError) as exc:
        fn()
    assert exc.value.orig.pgcode == state and fragment in str(exc.value.orig), str(exc.value.orig)


@pytest.fixture
def infra(twin):
    twin.units = county_squares(twin)
    ingest(twin, synthetic_bundle(per_cell=3))
    return twin


def test_production_default_no_owner_key_nothing_verifiable_everything_closed(infra):
    """The state of every standing database: no pe-project-owner key → no decision can be recorded → no grant, no C4 read,
    no public generalisation, no disclosure policy."""
    assert q(infra, "SELECT twin_owner_kids_in_force()") == [([],)]
    assert q(infra, "SELECT count(*) FROM pe_auth.issuer_key WHERE issuer = 'pe-project-owner'") == [(0,)]
    _refused(lambda: _insert(infra, GRANT_KIND, _doc()), fragment="no verified Owner assertion")
    _refused(lambda: insert_grant(infra, AUTHORITY, "utility", "KE-30"), fragment="needs a verified Project-Owner decision")
    _refused(lambda: insert_policy_activation(infra), fragment="needs a verified")
    rev = reviewer_engine(infra)
    try:
        _refused(lambda: read_request(rev, AREA, "no authority", "req-od-0001", AUTHORITY, "authority"))
    finally:
        rev.dispose()
    assert q(infra, "SELECT count(*) FROM twin_owner_decision") == [(0,)]


def insert_policy_activation(db):
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("""INSERT INTO infrastructure_disclosure_policy (policy, family, admin_unit_uid, cell_size_m, action,
                                  owner_decision_uid) SELECT 'c4_generalised_presence', 'utility', admin_unit_uid, 1000, 'activate',
                                  gen_random_uuid() FROM admin_unit WHERE code = 'KE-30'"""))
    finally:
        eng.dispose()


def test_a_text_approval_or_a_json_document_declaring_itself_approved_is_not_a_decision(infra):
    register_owner_key(infra)
    # a non-empty approval_reference / granted_by alone
    _refused(lambda: insert_grant(infra, AUTHORITY, "utility", "KE-30", approval_reference="Owner approval OD-M10-6, signed 2026-12-15"),
             fragment="needs a verified Project-Owner decision")
    # a JSON document that says it is approved, presented without the Owner's assertion — by the migration credential
    self_approved = '{"format":"pe-twin-owner-decision/1","kind":"infrastructure_c4_access_grant","approved":true,"by":"Project Owner"}'
    _refused(lambda: _insert(infra, GRANT_KIND, self_approved), fragment="no verified Owner assertion")
    _refused(lambda: _insert(infra, GRANT_KIND, _doc()), fragment="no verified Owner assertion")       # migrator, no assertion
    # the superuser cannot record one either (it presents no Owner assertion)
    with infra.superuser().begin() as c:
        with pytest.raises(DBAPIError) as exc:
            c.execute(text("INSERT INTO twin_owner_decision (decision_kind, document) VALUES (:k, :d)"), {"k": GRANT_KIND, "d": _doc()})
    assert "no verified Owner assertion" in str(exc.value.orig)
    # a runtime credential holds no INSERT at all
    w = infra.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            with w.begin() as c:
                c.execute(text("INSERT INTO twin_owner_decision (decision_kind, document) VALUES (:k, :d)"), {"k": GRANT_KIND, "d": _doc()})
        assert "permission denied" in str(exc.value.orig)
    finally:
        w.dispose()
    # the application refuses before the database is asked
    with pytest.raises(OD.NotAuthorised):
        eng = infra.migration_engine()
        try:
            with eng.begin() as c:
                OD.record(c, kind=GRANT_KIND, document_text=_doc(), assertion=None)
        finally:
            eng.dispose()
    assert q(infra, "SELECT count(*) FROM twin_owner_decision") == [(0,)]


@pytest.mark.parametrize("case", ["wrong_issuer", "wrong_purpose", "wrong_digest", "wrong_kind", "wrong_okid", "two_keys",
                                  "malformed_scope"])
def test_a_wrong_issuer_purpose_digest_kind_or_key_is_refused(new_twin, case):
    db = new_twin()
    register_owner_key(db)
    doc = _doc()
    if case == "wrong_issuer":                     # a key of ANOTHER issuer, registered for this profile's presenter
        register_owner_key(db, "test-not-owner", issuer="weespas-authority")
        db_assert = owner_assertion(GRANT_KIND, doc, kid="test-not-owner", issuer="weespas-authority")
        fragment = "is not the Project Owner's"
    elif case == "wrong_purpose":                  # the Owner's issuer, another purpose
        register_owner_key(db, "test-owner-purposes", purposes=("owner_decision", "other_purpose"))
        revoke_owner_key(db)                       # keep ONE Owner key in force
        db_assert = owner_assertion(GRANT_KIND, doc, kid="test-owner-purposes", purpose="other_purpose")
        fragment = "not for an owner decision"
    elif case == "wrong_digest":
        db_assert = owner_assertion(GRANT_KIND, doc, dsh=OD.digest(doc + " "))
        fragment = "digest mismatch"
    elif case == "wrong_kind":
        db_assert = owner_assertion(GRANT_KIND, doc, dkd="infrastructure_disclosure_policy_activation")
        fragment = "signed a infrastructure_disclosure_policy_activation decision"
    elif case == "wrong_okid":
        db_assert = owner_assertion(GRANT_KIND, doc, okid="some-other-key")
        fragment = "is not a Project-Owner key in force"
    elif case == "two_keys":                       # the claimed kid cannot be tied to the signing key
        register_owner_key(db, "test-owner-2")
        db_assert = owner_assertion(GRANT_KIND, doc)
        fragment = "2 Project-Owner keys are in force"
    else:
        doc = doc.replace('"capability":"institutional_read"', '"capability":"everything"')
        db_assert = owner_assertion(GRANT_KIND, doc)
        fragment = "does not state exactly what"
    _refused(lambda: _insert(db, GRANT_KIND, doc, db_assert), "23514" if case == "malformed_scope" else "42501", fragment)
    assert q(db, "SELECT count(*) FROM twin_owner_decision") == [(0,)]


def test_a_valid_synthetic_decision_is_recorded_with_its_verified_claims_and_permits_exactly_its_action(infra):
    register_owner_key(infra)
    uid = grant_decision(infra, AUTHORITY, "utility", "KE-30")
    row = q(infra, """SELECT decision_kind, owner_kid, issuer, purpose, subject, claims ? 'jti', claims ->> 'dkd',
                             document_sha256 = claims ->> 'dsh', authorises ->> 'county', recorded_by
                        FROM twin_owner_decision WHERE decision_uid = CAST(:u AS uuid)""", u=uid)
    assert row == [(GRANT_KIND, "test-owner-1", "pe-project-owner", "owner_decision", "project-owner.synthetic-test-key", False,
                     GRANT_KIND, True, "KE-30", "twin_migrator")]
    # the decision authorises EXACTLY its scope: another county, family, capability, subject or agreement is refused
    for kw in ({"iso": "KE-28"}, {"family": "facility"}, {"capability": "staff_break_glass"}, {"subject": "weespas-authority-9999"}):
        args = {"subject": AUTHORITY, "family": "utility", "iso": "KE-30", **kw}
        _refused(lambda: insert_grant(infra, args["subject"], args["family"], args["iso"], capability=kw.get("capability", "institutional_read"),
                                      decision_uid=uid), fragment="does not authorise exactly")
    _refused(lambda: insert_grant(infra, AUTHORITY, "utility", "KE-30", valid_until="2030-01-01T00:00:00Z", decision_uid=uid),
             fragment="does not authorise exactly")
    # the application-level mirror agrees
    eng = infra.migration_engine()
    try:
        with eng.connect() as c:
            assert OD.require_in_force(c, uid, GRANT_KIND, _grant_scope())["owner_kid"] == "test-owner-1"
            with pytest.raises(OD.NotAuthorised, match="does not authorise exactly"):
                OD.require_in_force(c, uid, GRANT_KIND, _grant_scope(county="KE-28"))
            assert OD.owner_keys(c) == [{"kid": "test-owner-1", "in_force": True}]
    finally:
        eng.dispose()
    insert_grant(infra, AUTHORITY, "utility", "KE-30", decision_uid=uid)                 # exactly its action: permitted
    _refused(lambda: insert_grant(infra, AUTHORITY, "utility", "KE-30", decision_uid=uid), "23505")   # one grant per decision
    rev = reviewer_engine(infra)
    try:
        doc = restricted(rev, AREA, "outage coordination (synthetic test)", "req-od-0002", AUTHORITY, "authority")
        assert doc["count"] == 3 and doc["authority"]["owner_decision_uid"] == uid
    finally:
        rev.dispose()
    # the same document cannot be recorded twice
    _refused(lambda: record_decision_same(infra, uid), "23505")


def record_decision_same(db, uid):
    document = q(db, "SELECT document FROM twin_owner_decision WHERE decision_uid = CAST(:u AS uuid)", u=uid)[0][0]
    return _insert(db, GRANT_KIND, document, owner_assertion(GRANT_KIND, document))


def test_a_revoked_owner_key_withdraws_every_decision_signed_with_it(infra):
    grant(infra, AUTHORITY, "utility", "KE-30")
    uid_unused = grant_decision(infra, AUTHORITY, "utility", "KE-31")
    rev = reviewer_engine(infra)
    try:
        req = read_request(rev, AREA, "before the revocation (synthetic test)", "req-od-0003", AUTHORITY, "authority")
        assert req is not None
        revoke_owner_key(infra)
        assert q(infra, "SELECT twin_owner_kids_in_force()") == [([],)]
        # a committed request is not read any more; a new request is refused
        from .infrastructure_support import read as read_
        _refused(lambda: read_(rev, req, AUTHORITY, "authority"), fragment="no grant in force")
        _refused(lambda: read_request(rev, AREA, "after the revocation", "req-od-0004", AUTHORITY, "authority"))
    finally:
        rev.dispose()
    # a decision of the revoked key cannot found a new grant; nor can a new decision be recorded with that key
    _refused(lambda: insert_grant(infra, AUTHORITY, "utility", "KE-31", decision_uid=uid_unused), fragment="no longer in force")
    _refused(lambda: record_decision(infra, GRANT_KIND, _grant_scope(county="KE-28")), "28000", "key not in force")
    assert q(infra, "SELECT count(*) FROM restricted_access_audit WHERE action = 'infrastructure.read_restricted'") == [(0,)]


def test_public_generalisation_and_disclosure_policies_rest_on_decisions_in_force(new_twin):
    db = new_twin()
    db.units = county_squares(db)
    # a decision for ANOTHER source version cannot open this dataset — the application and the database refuse
    other = generalisation_decision(db, source_version="synthetic-OTHER")
    with pytest.raises(I.Refused, match="names another source version"):
        ingest(db, synthetic_bundle(per_cell=2, c4_public_disclosure="generalised", decision_uid=other))
    w = db.worker()
    try:
        with pytest.raises(DBAPIError) as exc:
            _db_dataset(w, other)
        assert exc.value.orig.pgcode == "42501" and "authorises generalisation of" in str(exc.value.orig)
    finally:
        w.dispose()
    # a grant decision is not a generalisation decision
    wrong_kind = grant_decision(db, AUTHORITY, "utility", "KE-30")
    with pytest.raises(I.Refused, match="not a generalisation decision"):
        ingest(db, synthetic_bundle(per_cell=2, c4_public_disclosure="generalised", decision_uid=wrong_kind))
    ok = generalisation_decision(db)
    ingest(db, synthetic_bundle(per_cell=2, c4_public_disclosure="generalised", decision_uid=ok))
    assert q(db, "SELECT c4_disclosure_decision_ref, c4_disclosure_owner_kid FROM infrastructure_dataset") == [
        (f"twin_owner_decision:{ok}", "test-owner-1")]
    n_cells = q(db, "SELECT count(*) FROM infrastructure_public_generalised")[0][0]
    assert n_cells > 0

    def public():
        api = db.api()
        try:
            with api.connect() as c:
                return c.execute(text("SELECT count(*) FROM infrastructure_public_generalised")).scalar()
        finally:
            api.dispose()
    assert public() == 0                                                  # decided, but no policy is active
    _refused(lambda: insert_policy_activation(db), fragment="needs a verified")   # activation without a decision
    activate_policy(db, "utility", "KE-30")
    some = public()
    assert 0 < some < n_cells                                             # utilities in Nairobi only
    activate_policy(db, "utility", "KE-30", action="deactivate")          # a deactivation needs no decision
    assert public() == 0
    activate_policy(db, "utility", "KE-30")
    assert public() == some
    # append-only: neither a decision nor a policy row can be changed, by anyone
    mig = db.migration_engine()
    try:
        for sql in ("UPDATE twin_owner_decision SET owner_kid = 'x'", "DELETE FROM twin_owner_decision",
                    "UPDATE infrastructure_disclosure_policy SET action = 'activate'", "DELETE FROM infrastructure_disclosure_policy"):
            with pytest.raises(DBAPIError) as exc:
                with mig.begin() as c:
                    c.execute(text(sql))
            assert exc.value.orig.pgcode == "23001", sql
    finally:
        mig.dispose()
    api = db.api()
    try:
        with api.connect() as c:
            with pytest.raises(DBAPIError) as exc:
                c.execute(text("SELECT count(*) FROM twin_owner_decision"))
            assert "permission denied" in str(exc.value.orig)
    finally:
        api.dispose()


def _db_dataset(w, decision_uid):
    """The database's own refusal of a generalised dataset whose decision names another source version."""
    with w.begin() as c:
        gen = c.execute(text("""INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                                    manifest_schema_version, created_at, producer, origin_summary, manifest)
                                VALUES ('infrastructure', 'by-hand-od', repeat('c', 64), 1, now(), '{}', '{simulated}', '{}')
                                RETURNING generation_uid""")).scalar()
        c.execute(text("""INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version, source_version,
                              source_date, licence, licence_state, is_synthetic, labels, crs_declared, bundle_sha256, record_count,
                              evidence_kind, c4_public_disclosure, c4_disclosure_decision_uid)
                          VALUES (:g, 'm10.synthetic_fixture', 'NOT APPLICABLE', 'pe-infrastructure-contract/2', 'synthetic-1',
                                  '2026-06-30', 'x', 'synthetic_no_licence', true, '{SYNTHETIC}', 'EPSG:4326', repeat('c', 64), 1,
                                  'authoritative_register', 'generalised', CAST(:d AS uuid))"""), {"g": gen, "d": decision_uid})
