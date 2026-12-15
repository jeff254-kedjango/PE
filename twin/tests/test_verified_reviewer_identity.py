"""M7 security hardening (twin 0021) — the reviewer and the contributor are what the DATABASE verified.

The defects (reproduced on 8fe34b3; on that code the "spoof" tests below FAIL):
  * twin_restricted_read(wsp_id, section, p_subject, p_role, reason, request_id) recorded the subject and role its
    caller passed — a holder of the twin_reviewer credential read a dwelling in another reviewer's name, or with an
    invented role;
  * twin_reviewer could INSERT restricted_access_audit rows naming anyone;
  * adjudication_request / contribution_submission rows carried the caller's reviewer / contributor;
  * a direct caller that rolled back kept the data and lost the audit row.

Now: the subject and role come from the session authority's assertion that pe_auth verified for the transaction; the
account must be designated by the Owner (twin_operator_designation — EMPTY in production; the suite designates its
synthetic accounts in its disposable databases); a read needs a COMMITTED request. Real credentials, plain SQL.
"""
from __future__ import annotations

import json
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.twin.contributions import service as S
from PE.twin.identity import adjudication as J

from .api_support import Api, api, keys  # noqa: F401
from .conftest import TWIN_TEST_AUTHORITY, twin_assertion
from .operations_support import ops, reviewer_engine, ws1_runs, ws1_template  # noqa: F401
from .test_database_privilege_boundary import dwelling, restricted_read
from .test_identity_matching import setup_scenarios

STAFF, ADMIN, UNDESIGNATED = "weespas-user-0042", "weespas-admin-0001", "weespas-staff-0099"


@pytest.fixture
def world(api):
    s = setup_scenarios(api.ops)
    d = dwelling(api.ops, s["assets"]["FAR"])
    review = reviewer_engine(api.ops.db)
    yield api, d["wsp_id"], review
    review.dispose()


def _audit(api) -> list:
    return api.ops.rows("SELECT subject, role, action, reason, request_id FROM restricted_access_audit ORDER BY at")


def _request(c, wsp_id, section="asset", reason="checking a unit report (synthetic)", rid="req-verified-0001"):
    return c.execute(text("SELECT twin_restricted_read_request(:w, :s, :r, :i)"),
                     {"w": wsp_id, "s": section, "r": reason, "i": rid}).scalar()


def _sqlstate(fn) -> str:
    with pytest.raises(DBAPIError) as exc:
        fn()
    return exc.value.orig.pgcode


def _designate(api, subject, cap="identity_review", action="designate", valid_until=None):
    eng = api.ops.db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, valid_until, designated_by, "
                           "approval_reference) VALUES (:s, :c, :a, :v, 'TEST FIXTURE (synthetic)', 'TEST-ONLY')"),
                      {"s": subject, "c": cap, "a": action, "v": valid_until})
    finally:
        eng.dispose()


# ----------------------------- attribution cannot be spoofed -----------------------------

def test_a_read_is_attributed_to_the_verified_reviewer_never_to_an_argument(world):
    api, wsp, review = world
    # 0018's reader took the subject and role as arguments: it no longer exists
    with review.connect() as c:
        code = _sqlstate(lambda: c.execute(text(
            "SELECT twin_restricted_read(:w, 'asset', 'weespas-admin-0001', 'admin', 'framing someone', 'req-spoof-0001')"),
            {"w": wsp}))
        assert code == "42883"                                            # undefined_function
        c.rollback()
    # the audit trail cannot be written directly any more, in anyone's name
    with review.connect() as c:
        code = _sqlstate(lambda: c.execute(text(
            "INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES "
            "('weespas-admin-0001', 'admin', 'asset.read_restricted', 'framing someone', 'req-spoof-0002')")))
        assert code == "42501"
        c.rollback()
    # no assertion (or only custom settings naming another reviewer): no read, nothing recorded
    with review.connect() as c:
        c.execute(text("SELECT set_config('pe.principal', :s, true), set_config('twin.subject', :s, true)"), {"s": ADMIN})
        assert _sqlstate(lambda: _request(c, wsp)) == "42501"
        c.rollback()
    assert _audit(api) == []
    # the genuine reviewer: both rows name exactly the verified subject and role
    doc = restricted_read(review, wsp, "asset", "checking a unit report (synthetic)", "req-verified-0003", STAFF, "staff")
    assert doc["data"]["wsp_id"] == wsp
    assert [r[:3] for r in _audit(api)] == [(STAFF, "staff", "asset.read_requested"), (STAFF, "staff", "asset.read_restricted")]


def test_a_reviewer_role_cannot_be_invented_or_raised(world):
    api, wsp, review = world
    good = twin_assertion(STAFF, "staff")
    h, p, sig = good.split(".")
    claims = A.describe(good)["claims"]
    raised = h + "." + A._b64url(json.dumps({**claims, "rol": "admin"}).encode()) + "." + sig
    with review.connect() as c:
        with c.begin():
            assert _sqlstate(lambda: A.establish(c, raised, A.AUD_TWIN)) == "28000"          # altered: refused
        with c.begin():
            A.establish(c, twin_assertion(STAFF, "user"), A.AUD_TWIN)                        # the authority says 'user'
            assert _sqlstate(lambda: _request(c, wsp)) == "42501"
    assert _audit(api) == []


@pytest.mark.parametrize("state", ["never-designated", "withdrawn", "expired"])
def test_only_a_reviewer_the_owner_designated_and_has_not_withdrawn_may_read(world, state):
    api, wsp, review = world
    subject = UNDESIGNATED
    if state == "withdrawn":
        _designate(api, subject)
        assert restricted_read(review, wsp, "asset", "before the withdrawal", "req-designated-0001", subject, "staff")
        _designate(api, subject, action="withdraw")
    elif state == "expired":
        _designate(api, subject, valid_until="2020-01-01T00:00:00Z")
    before = len(_audit(api))
    with review.connect() as c:
        with c.begin():
            A.establish(c, twin_assertion(subject, "staff"), A.AUD_TWIN)
            with pytest.raises(DBAPIError, match="not a designated identity reviewer"):
                _request(c, wsp, rid="req-designated-0002")
    assert len(_audit(api)) == before


def test_an_unknown_section_is_refused_and_a_read_returns_only_the_section_requested(world):
    api, wsp, review = world
    token = twin_assertion(STAFF, "staff")
    with review.connect() as c:
        with c.begin():
            A.establish(c, token, A.AUD_TWIN)
            with pytest.raises(DBAPIError, match="unknown section"):
                _request(c, wsp, section="everything")
    doc = restricted_read(review, wsp, "xrefs", "checking references (synthetic)", "req-section-0001", STAFF, "staff")
    assert doc["section"] == "xrefs"


# ----------------------------- the audit survives a rollback -----------------------------

def test_a_read_needs_a_committed_request_so_a_rollback_cannot_erase_who_asked(world):
    api, wsp, review = world
    token = twin_assertion(STAFF, "staff")
    with review.connect() as c:
        with c.begin():                                       # request and read in ONE transaction: refused
            A.establish(c, token, A.AUD_TWIN)
            req = _request(c, wsp, rid="req-commit-0001")
            with pytest.raises(DBAPIError, match="must be committed"):
                with c.begin_nested():
                    c.execute(text("SELECT twin_restricted_read(:q)"), {"q": req})
            c.rollback()
    assert _audit(api) == []                                  # rolled back: no request, no data
    with review.connect() as c:
        with c.begin():
            A.establish(c, token, A.AUD_TWIN)
            req = _request(c, wsp, reason="committed first (synthetic)", rid="req-commit-0002")
        tx = c.begin()                                        # the read, then a ROLLBACK by the caller
        A.establish(c, token, A.AUD_TWIN)
        data = c.execute(text("SELECT twin_restricted_read(:q)"), {"q": req}).scalar()
        assert data["data"]["wsp_id"] == wsp
        tx.rollback()
    # the committed request names who asked, why and for which record — whatever the reader did afterwards
    assert _audit(api) == [(STAFF, "staff", "asset.read_requested", "committed first (synthetic)", "req-commit-0002")]
    # another reviewer cannot use it
    with review.connect() as c:
        with c.begin():
            A.establish(c, twin_assertion(ADMIN, "admin"), A.AUD_TWIN)
            with pytest.raises(DBAPIError, match="filed by another reviewer"):
                c.execute(text("SELECT twin_restricted_read(:q)"), {"q": req})


def test_an_expired_request_is_refused(world):
    api, wsp, review = world
    su = api.ops.db.superuser()
    try:
        with su.begin() as c:                                 # a request whose five minutes have passed
            req = c.execute(text(
                "INSERT INTO restricted_read_request (request_uid, subject, role, section, asset_uid, reason, request_id, "
                "xact, requested_at, expires_at) SELECT gen_random_uuid(), :s, 'staff', 'asset', asset_uid, 'old', "
                "'req-old-0001', pg_current_xact_id(), now() - interval '1 hour', now() - interval '55 minutes' "
                "FROM asset WHERE wsp_id = :w RETURNING request_uid"), {"s": STAFF, "w": wsp}).scalar()   # committed
    finally:
        su.dispose()
    with review.connect() as c:
        with c.begin():
            A.establish(c, twin_assertion(STAFF, "staff"), A.AUD_TWIN)
            with pytest.raises(DBAPIError, match="expired"):
                c.execute(text("SELECT twin_restricted_read(:q)"), {"q": req})


# ----------------------------- decisions and contributions name the verified caller -----------------------------

def _proposal(api):
    return api.ops.rows("SELECT proposal_uid::text, evidence_fingerprint FROM match_proposal ORDER BY 1 LIMIT 1")[0]


def test_a_decision_cannot_be_filed_in_another_reviewers_name(world):
    api, _wsp, review = world
    puid, fp = _proposal(api)
    base = dict(proposal_uid=puid, evidence_fingerprint=fp, outcome="different", reason="separate buildings (synthetic)",
                authorization_evidence={"authority": "TEST"})
    saved, J.TEST_ASSERTION_SOURCE = J.TEST_ASSERTION_SOURCE, None
    try:
        for label, kw in (
                ("no assertion at all", dict(reviewer_subject=STAFF, reviewer_role="staff", db_assertion=None)),
                ("another reviewer's name", dict(reviewer_subject=ADMIN, reviewer_role="admin",
                                                 db_assertion=twin_assertion(STAFF, "staff"))),
                ("a raised role", dict(reviewer_subject=STAFF, reviewer_role="admin",
                                       db_assertion=twin_assertion(STAFF, "staff"))),
                ("an undesignated account", dict(reviewer_subject=UNDESIGNATED, reviewer_role="staff",
                                                 db_assertion=twin_assertion(UNDESIGNATED, "staff")))):
            with pytest.raises(J.AdjudicationNotAuthorised):
                J.submit(review, idempotency_key=f"spoof-{uuid.uuid4().hex[:12]}", **base, **kw)
            assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0, label
        filed = J.submit(review, idempotency_key="genuine-0001", reviewer_subject=STAFF, reviewer_role="staff",
                         db_assertion=twin_assertion(STAFF, "staff"), **base)
        assert filed["replay"] is False
        assert api.ops.rows("SELECT reviewer_subject, reviewer_role FROM adjudication_request") == [(STAFF, "staff")]
    finally:
        J.TEST_ASSERTION_SOURCE = saved


def test_a_contribution_cannot_be_filed_in_another_contributors_name(world):
    api, _wsp, _review = world
    contributor = api.ops.db.engine("twin_contributor")
    args = dict(contributor_role="user", authorization_evidence={"authority": "TEST"},
                declaration={"purpose": "match_evaluation", "dataset_key": "synthetic"}, content=b"a,b\n1,2\n",
                filename="x.csv", content_type="text/csv", declared_sha256=None, request_id="req-contrib-0001")
    saved, S.TEST_ASSERTION_SOURCE = S.TEST_ASSERTION_SOURCE, None
    try:
        for subject, assertion in (("weespas-eng-0100", None),
                                   ("weespas-eng-0100", twin_assertion("weespas-surveyor-0200", "user")),
                                   ("weespas-user-0007", twin_assertion("weespas-user-0007", "user"))):
            with pytest.raises(S.SubmissionNotAuthorised):
                S.submit(contributor, contributor_subject=subject, db_assertion=assertion, **args)
        assert api.ops.scalar("SELECT count(*) FROM contribution_submission") == 0
        out = S.submit(contributor, contributor_subject="weespas-eng-0100",
                       db_assertion=twin_assertion("weespas-eng-0100", "user"), **args)
        assert out["replay"] is False
        assert api.ops.rows("SELECT contributor_subject FROM contribution_submission") == [("weespas-eng-0100",)]
    finally:
        S.TEST_ASSERTION_SOURCE = saved
        contributor.dispose()


# ----------------------------- the assertion itself -----------------------------

def test_a_twin_assertion_is_bound_to_its_credential_transaction_and_presenter(world):
    api, wsp, review = world
    token = twin_assertion(STAFF, "staff")
    for role in ("twin_api", "twin_worker"):                  # neither may present a reviewer session
        eng = api.ops.db.engine(role)
        try:
            with eng.connect() as c:
                with c.begin():
                    with pytest.raises(DBAPIError, match="presenter|permission denied"):
                        A.establish(c, token, A.AUD_TWIN)
        finally:
            eng.dispose()
    with review.connect() as c:
        with c.begin():                                       # the proof of one transaction, replayed in the next
            challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
            proof = A.process_presenter().proof(challenge, token)
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": A.AUD_TWIN, "p": proof})
        with c.begin():
            c.execute(text("SELECT pe_auth.challenge()"))
            with pytest.raises(DBAPIError, match="proof of possession"):
                c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": A.AUD_TWIN, "p": proof})
        with c.begin():                                       # an expired assertion, or one for Commerce
            for bad, why in ((TWIN_TEST_AUTHORITY["signer"].mint(audience=A.AUD_TWIN, purpose="session", subject=STAFF,
                                                                  extra={"rol": "staff"}, cnf=A.process_presenter().jwk(),
                                                                  now=time.time() - 900), "expired"),
                             (TWIN_TEST_AUTHORITY["signer"].mint(audience=A.AUD_COMMERCE, purpose="session",
                                                                  subject=STAFF, extra={"rol": "staff"},
                                                                  cnf=A.process_presenter().jwk()), "audience")):
                with pytest.raises(DBAPIError, match=why):
                    with c.begin_nested():
                        A.establish(c, bad, A.AUD_TWIN)


def test_through_the_api_the_database_refuses_a_reviewer_the_owner_withdrew(world, keys):
    """The API's own grant (TWIN_IDENTITY_REVIEWER_SUBJECTS) and the database's designation are both required: with the
    designation withdrawn the API's request is refused by the DATABASE (403), and nothing is served or recorded."""
    from .test_dwelling_access_matrix import bearer
    api, wsp, _review = world
    reason = {"X-Access-Reason": "checking a unit report (synthetic)"}
    assert api.client.get(f"/v1/assets/{wsp}", headers={**api.staff(), **reason}).status_code == 200
    n = len(_audit(api))
    _designate(api, STAFF, action="withdraw")
    r = api.client.get(f"/v1/assets/{wsp}", headers={**api.staff(), **reason})
    assert r.status_code == 403, r.text
    assert len(_audit(api)) == n


# ----------------------------- upgrade from the previous release (schema version 20) -----------------------------

def test_upgrading_a_version_20_database_closes_the_spoofing_and_keeps_every_audit_row(new_twin, ws1_runs):
    """The schema of 8fe34b3 is version 20. There a holder of the reviewer credential reads a dwelling in ANOTHER
    reviewer's name and writes audit rows naming anyone — reproduced. After 0021 both are refused, every earlier audit
    row is kept (append-only), and the designated reviewer reads through the verified path."""
    from .conftest import designate_test_operators
    from .operations_support import Ops, install_policies
    db = new_twin(target=20)
    ops_ = Ops(db, ws1_runs)
    ops_.import_run("a")
    install_policies(db)
    d = dwelling(ops_, ops_.admit(ops_.candidate("FAR")))
    review = reviewer_engine(db)
    su = db.superuser()
    try:
        # the previous release's grant (its role model let the reviewer INSERT the audit trail; this release's model
        # no longer grants it, and 0021 revokes it explicitly)
        with su.begin() as c:
            c.execute(text(f"GRANT INSERT ON restricted_access_audit TO {db.model.submitter_roles[0]}"))
        with review.begin() as c:                              # the defect, on version 20
            c.execute(text("SELECT twin_restricted_read(:w, 'asset', 'weespas-admin-0001', 'admin', 'framing someone', "
                           "'req-spoof-v20-01')"), {"w": d["wsp_id"]})
            c.execute(text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES "
                           "('weespas-admin-0001', 'admin', 'asset.read_restricted', 'framing someone', 'req-spoof-v20-02')"))
        with su.connect() as c:
            before = [tuple(r) for r in c.execute(text(
                "SELECT audit_uid, subject, role, action, request_id FROM restricted_access_audit ORDER BY at"))]
        assert [r[1:3] for r in before] == [("weespas-admin-0001", "admin")] * 2
        assert db.migrate() == [21, 22, 23, 24, 25, 26, 27]     # 0021, and what this release adds after it (0022; 0023, 0024 — M8 flood; 0025 — M9 landslide; 0026, 0027 — M10 infrastructure)
        designate_test_operators(db)
        with su.connect() as c:                                # every earlier row is kept, unchanged
            assert [tuple(r) for r in c.execute(text(
                "SELECT audit_uid, subject, role, action, request_id FROM restricted_access_audit ORDER BY at"))] == before
        with review.connect() as c:
            assert _sqlstate(lambda: c.execute(text(
                "SELECT twin_restricted_read(:w, 'asset', 'weespas-admin-0001', 'admin', 'framing someone', "
                "'req-spoof-v21-01')"), {"w": d["wsp_id"]})) == "42883"
            c.rollback()
            assert _sqlstate(lambda: c.execute(text(
                "INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES "
                "('weespas-admin-0001', 'admin', 'asset.read_restricted', 'framing someone', 'req-spoof-v21-02')"))) == "42501"
            c.rollback()
        doc = restricted_read(review, d["wsp_id"], "asset", "after the upgrade (synthetic)", "req-v21-0001", STAFF, "staff")
        assert doc["data"]["wsp_id"] == d["wsp_id"]
    finally:
        review.dispose()
        su.dispose()


# ----------------------------- reference provenance: 0020's legacy residual, closed by 0021 (fail closed) -----------------

def test_a_legacy_independent_reference_with_a_forged_author_is_not_trusted_after_0021(new_twin, ws1_runs):
    """0020's stated residual: an `independent_reference` label set written BEFORE 0020 by a runtime credential with a
    forged `created_by` naming the migration credential reads as `real_reference` — reproduced here on version 20.
    Whether a production database holds such a row is NOT VERIFIED (none was available to engineering); 0021 fails
    closed: every independent reference that exists when it runs is recorded as legacy and reads
    `runtime_declared_unverified` until a reviewed migration attests it. One recorded afterwards by the migration
    credential (0020's database-stamped rule) is a real reference again."""
    from .operations_support import Ops
    db = new_twin(target=19)
    Ops(db, ws1_runs).import_run("a")
    worker, su = db.worker(), db.superuser()
    klass = "SELECT twin_match_label_set_evidence_class(:s)"
    try:
        with worker.begin() as c:                              # before 0020: the worker forges the migration credential
            c.execute(text("INSERT INTO match_label_set (label_set_id, run_no, reference_class, description, purpose, created_by) "
                           "SELECT 'legacy.forged', run_no, 'independent_reference', 'written by the worker before 0020', "
                           "'independent_evaluation', :m FROM m4_run LIMIT 1"), {"m": db.model.migrator})
        assert db.migrate(target=20) == [20]
        with su.connect() as c:
            assert c.execute(text(klass), {"s": "legacy.forged"}).scalar() == "real_reference"    # the residual, reproduced
        assert db.migrate() == [21, 22, 23, 24, 25, 26, 27]     # 0021, and what this release adds after it (0022; 0023, 0024 — M8 flood; 0025 — M9 landslide; 0026, 0027 — M10 infrastructure)
        with su.connect() as c:
            assert c.execute(text(klass), {"s": "legacy.forged"}).scalar() == "runtime_declared_unverified"
            assert c.execute(text("SELECT label_set_id FROM match_label_set_legacy")).all() == [("legacy.forged",)]
        # the worker can neither remove the legacy mark nor add a set to it, nor reclassify
        for stmt in ("DELETE FROM match_label_set_legacy", "UPDATE match_label_set_legacy SET reason = 'x'",
                     "INSERT INTO match_label_set_legacy (label_set_id, reason) VALUES ('legacy.forged', 'x')",
                     "UPDATE match_label_set SET reference_class = 'independent_reference' WHERE label_set_id = 'legacy.forged'"):
            with pytest.raises(DBAPIError):
                with worker.begin() as c:
                    c.execute(text(stmt))
        mig = db.migration_engine()
        try:                                                   # the reviewed path still records a real reference
            with mig.begin() as c:
                c.execute(text("INSERT INTO match_label_set (label_set_id, run_no, reference_class, description, purpose) "
                               "SELECT 'reviewed.after', run_no, 'independent_reference', 'a reviewed migration (SYNTHETIC)', "
                               "'independent_evaluation' FROM m4_run LIMIT 1"))
        finally:
            mig.dispose()
        with su.connect() as c:
            assert c.execute(text(klass), {"s": "reviewed.after"}).scalar() == "real_reference"
    finally:
        worker.dispose()
        su.dispose()
