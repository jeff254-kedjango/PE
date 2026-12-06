"""OD-30 (Owner direction of 2026-12-05) — a building review is decided only by a reviewer the Project Owner designated.

services/reviewer_authority.py, services/building_identity.py ``accept_review``, scripts/building_references.py:

  * the reviewer is the subject WEESPAS verified (the operator's own Commerce token: RS256 signature, expiry, scope,
    then the session authority) — never the ``--actor`` label, a role or the database credential;
  * designated = the subject's latest row in ``building_reviewer_designations`` is a ``designate`` in force (database
    time). Nobody by default; staff / admin / a "manager" token decide nothing without a designation;
  * a refusal changes nothing and is RECORDED (``shop_building_review_refused``) in the review's business log;
  * the designations are append-only and written by the migration credential only; no seed, migration, fixture
    file or configuration installs one;
  * acceptance stays idempotent, never touches ``business_id``, and keeps the review's source-state binding.

There is no "reject" (the WP-C7 contract defines none): only acceptance is gated, because only acceptance exists.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from PE.commerce.models.business import BuildingReviewerDesignation, BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.models.seller import Shop
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi
from PE.commerce.services import reviewer_authority as ra

from tests.conftest import TEST_REVIEWER_SUBJECT, mint_commerce_token, owner_engine_for, record_designation
from tests.test_business_identity import WSP_A, WSP_B, _link, _shop, _twin_result, client  # noqa: F401

REPO = Path(__file__).resolve().parents[2]


def _open_review(client, db, owner="owner-1"):
    shop = _shop(client, owner, "Duka")
    _link(db, {shop["id"]: WSP_A})
    bi.apply_result(db, _twin_result([{"external_id": shop["id"], "status": "relinked", "wsp_id": WSP_B}]))
    review = db.query(ShopBuildingReview).filter(ShopBuildingReview.state == "open").one()
    return shop["id"], review.id


def _state(db, shop_id):
    db.expire_all()
    s = db.query(Shop).filter(Shop.id == shop_id).one()
    return s.wsp_id, s.building_identity_status, s.business_id


def _refusals(db):
    db.expire_all()
    return [json.loads(e.detail) | {"actor": e.actor} for e in db.query(BusinessIdentityEvent)
            .filter(BusinessIdentityEvent.event == "shop_building_review_refused").all()]


def _reviewer(sub, role="user"):
    return ra.verify_reviewer_token(mint_commerce_token(sub, role=role, sid=f"sid-{sub}"))


# ----------------------------- refusal: nobody by default, no role grants it -----------------------------

def test_by_default_nobody_is_designated_and_an_operator_is_refused_and_recorded(client, db_session):
    shop_id, review_id = _open_review(client, db_session)
    before = _state(db_session, shop_id)
    assert db_session.query(BuildingReviewerDesignation).count() == 0          # a fresh install designates nobody
    with pytest.raises(bi.Refused, match="not authorised"):
        bi.accept_review(db_session, review_id, actor="ops: C. Wanjiru", reviewer=_reviewer("some-operator"))
    with pytest.raises(bi.Refused, match="not authorised"):                     # no verified identity at all
        bi.accept_review(db_session, review_id, actor="ops: C. Wanjiru")
    assert _state(db_session, shop_id) == before
    assert db_session.query(ShopBuildingReview).filter(ShopBuildingReview.id == review_id).one().state == "open"
    refusals = _refusals(db_session)
    assert [(r["reviewer_subject"], r["reviewer_verified"], r["review_id"], r["actor"]) for r in refusals] == [
        ("some-operator", True, review_id, "ops: C. Wanjiru"), (None, False, review_id, "ops: C. Wanjiru")]
    assert all(r["actor_label_verified"] is False and "recorded_by" in r for r in refusals)


@pytest.mark.parametrize("role", ["staff", "admin", "manager", "owner"])
def test_staff_admin_or_manager_tokens_are_refused_without_a_designation(client, db_session, role):
    shop_id, review_id = _open_review(client, db_session)
    with pytest.raises(bi.Refused, match="not authorised"):
        bi.accept_review(db_session, review_id, actor="ops", reviewer=_reviewer(f"{role}-1", role=role))
    assert _state(db_session, shop_id)[:2] == (WSP_A, "review")


def test_a_designation_of_another_subject_authorises_nobody_else(client, db_session, request):
    record_designation(request, db_session, "the-designated-one")
    _, review_id = _open_review(client, db_session)
    with pytest.raises(bi.Refused, match="not authorised"):
        bi.accept_review(db_session, review_id, actor="the-designated-one", reviewer=_reviewer("impostor"))


# ----------------------------- the designated reviewer -----------------------------

def test_a_designated_reviewer_accepts_and_the_audit_names_subject_verification_and_designation(
        client, db_session, designated_reviewer):
    reviewer, _token = designated_reviewer
    shop_id, review_id = _open_review(client, db_session)
    business = _state(db_session, shop_id)[2]
    out = bi.accept_review(db_session, review_id, actor="ops: C. Wanjiru", reviewer=reviewer)
    assert out["accepted"] is True and out["attribution"]["reviewer_subject"] == TEST_REVIEWER_SUBJECT
    assert _state(db_session, shop_id) == (WSP_B, "linked", business)          # the business never changes
    event = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "shop_building_review_accepted").one()
    detail = json.loads(event.detail)
    assert detail["reviewer_subject"] == TEST_REVIEWER_SUBJECT and detail["designation_id"] == out["attribution"][
        "designation_id"] and detail["designation_approval_reference"] == "TEST-ONLY synthetic approval"
    v = detail["reviewer_verification"]
    assert (v["issuer"], v["subject"], v["session_id"]) == ("weespas", TEST_REVIEWER_SUBJECT, "od30-test-session")
    assert len(v["token_sha256"]) == 64 and _token not in json.dumps(detail)    # the token itself is never stored
    assert event.actor == "ops: C. Wanjiru" and detail["actor_label_verified"] is False
    # idempotent: the decision is made once; a second accept changes nothing and is refused
    with pytest.raises(bi.Refused, match="no open review"):
        bi.accept_review(db_session, review_id, actor="ops", reviewer=reviewer)
    assert _state(db_session, shop_id) == (WSP_B, "linked", business)


def test_a_withdrawn_designation_is_refused_and_a_renewed_one_works(client, db_session, request):
    record_designation(request, db_session, "rev-w")
    record_designation(request, db_session, "rev-w", action="withdraw")
    _, review_id = _open_review(client, db_session)
    with pytest.raises(bi.Refused, match="no designation in force"):
        bi.accept_review(db_session, review_id, actor="ops", reviewer=_reviewer("rev-w"))
    record_designation(request, db_session, "rev-w")                            # designated again: the latest row
    assert bi.accept_review(db_session, review_id, actor="ops", reviewer=_reviewer("rev-w"))["accepted"] is True
    history = [r.action for r in db_session.query(BuildingReviewerDesignation)
               .filter(BuildingReviewerDesignation.subject == "rev-w").order_by(BuildingReviewerDesignation.id)]
    assert history == ["designate", "withdraw", "designate"]                    # the audit history is whole


def test_a_designation_that_is_not_yet_effective_is_refused(client, db_session, request):
    record_designation(request, db_session, "rev-later",
                       effective_from=datetime.now(timezone.utc) + timedelta(days=1))
    _, review_id = _open_review(client, db_session)
    with pytest.raises(bi.Refused, match="no designation in force"):
        bi.accept_review(db_session, review_id, actor="ops", reviewer=_reviewer("rev-later"))


def test_the_session_authority_decides_whether_the_reviewer_is_signed_in(monkeypatch):
    from PE.commerce.core.config import settings
    from PE.commerce.services import session_authority
    monkeypatch.setattr(settings, "session_authority_mode", "required")
    monkeypatch.setattr(settings, "weespas_introspection_secret", "x" * 40)
    token = mint_commerce_token("rev-sa", sid="s1")
    asked = []                                   # the reviewer's token is introspected for the building_review purpose
    monkeypatch.setattr(session_authority, "check",
                        lambda t, p, purpose=None: asked.append(purpose) or session_authority.Answer(active=False))
    with pytest.raises(ra.ReviewerRefused, match="no longer in force"):
        ra.verify_reviewer_token(token)

    assert asked == ["building_review"]

    def unavailable(t, p, purpose=None):
        raise session_authority.AuthorityUnavailable("down")
    monkeypatch.setattr(session_authority, "check", unavailable)
    with pytest.raises(ra.ReviewerRefused, match="fail closed"):
        ra.verify_reviewer_token(token)
    monkeypatch.setattr(session_authority, "check",
                        lambda t, p, purpose=None: session_authority.Answer(active=True, role="user"))
    assert ra.verify_reviewer_token(mint_commerce_token("rev-sa", role="staff", sid="s1")).role == "user"
    v = ra.verify_reviewer_token(token)
    assert (v.subject, v.authority) == ("rev-sa", "weespas session authority")
    for bad in ("", "not.a.token", mint_commerce_token("rev-sa", minutes=-5)):
        with pytest.raises(ra.ReviewerRefused):
            ra.verify_reviewer_token(bad)


# ----------------------------- the designation record itself -----------------------------

def test_designations_are_append_only_for_every_role(db_session, request):
    record_designation(request, db_session, "rev-ao")
    eng = owner_engine_for(request, db_session)                                 # the OWNER (writes designations)
    for stmt in ("UPDATE building_reviewer_designations SET action = 'designate'",
                 "DELETE FROM building_reviewer_designations"):
        with pytest.raises((DBAPIError, IntegrityError, OperationalError)):
            with eng.begin() as c:
                c.execute(text(stmt))
    if db_session.get_bind().dialect.name == "postgresql":
        # the runtime role cannot write one at all (migration-only), not even with the harness' fixture context
        with pytest.raises(DBAPIError, match="permission denied"):
            db_session.execute(text("INSERT INTO building_reviewer_designations (subject, action, designated_by, "
                                    "approval_reference) VALUES ('me', 'designate', 'me', 'me')"))
        db_session.rollback()
    assert db_session.query(BuildingReviewerDesignation).filter(
        BuildingReviewerDesignation.subject == "rev-ao").count() == 1


def test_no_seed_migration_fixture_or_configuration_installs_a_designation():
    """A test reviewer cannot leak into production: outside the tests, only the operator command writes the table,
    and no file of the repository names the synthetic test subject."""
    writers = []
    for path in list((REPO / "commerce").rglob("*.py")) + list((REPO / "dev").rglob("*.py")):
        if {"tests", ".venv", "node_modules"} & set(path.parts) or path.name == "building_references.py":
            continue
        src = path.read_text(errors="ignore")
        if re.search(r"INSERT\s+INTO\s+building_reviewer_designations", src, re.I) or \
                re.search(r"BuildingReviewerDesignation\(", src):
            writers.append(str(path.relative_to(REPO)))
    assert writers == ["commerce/models/business.py"] or writers == [], writers   # the class definition only
    for root in ("commerce", "deploy", "ops", "dev", "ci"):
        for path in (REPO / root).rglob("*"):
            if not path.is_file() or {"tests", "node_modules", ".venv", "__pycache__"} & set(path.parts) \
                    or path.suffix not in (".py", ".sh", ".env", ".example", ".yml", ".yaml", ".md") \
                    or path.stat().st_size > 2_000_000:
                continue
            assert TEST_REVIEWER_SUBJECT not in path.read_text(errors="ignore"), path
    from PE.commerce.core.database import _ADDITIVE_DDL
    assert not any("building_reviewer_designations" in s and "INSERT" in s.upper() for s in _ADDITIVE_DDL)


def test_the_cli_designates_with_the_migration_credential_and_the_reviewer_accepts(
        client, db_session, monkeypatch, tmp_path, capsys, request):
    """designate-reviewer / withdraw-reviewer / reviewers through the migration credential of THIS database (the
    owner role on PostgreSQL); the runtime credential is refused. Then accept with --token-file."""
    from sqlalchemy.orm import sessionmaker

    from PE.commerce.core import database
    bind = db_session.get_bind()
    postgres = bind.dialect.name == "postgresql"
    if postgres:
        _admin, _url, _tmpl, model = request.getfixturevalue("_pg_template")
        migrator = bind.url.set(username=model.migrator, password=None).render_as_string(hide_password=False)
        runtime = bind.url.render_as_string(hide_password=False)
        monkeypatch.setenv("COMMERCE_MIGRATION_DATABASE_URL", runtime)               # the runtime credential …
        assert cli.main(["designate-reviewer", "--subject", "cli-reviewer", "--designated-by", "Owner",
                         "--approval-reference", "OD-30 test"]) == 2               # … cannot designate
        assert "permission denied" in capsys.readouterr().err
        monkeypatch.setenv("COMMERCE_MIGRATION_DATABASE_URL", migrator)
        monkeypatch.setenv("COMMERCE_MIGRATION_SET_ROLE", model.owner)
    else:
        db_file = tmp_path / "dev.sqlite"
        file_engine = create_engine(f"sqlite:///{db_file}")
        database.Base.metadata.create_all(file_engine)
        monkeypatch.setenv("COMMERCE_MIGRATION_DATABASE_URL", f"sqlite:///{db_file}")
    assert cli.main(["designate-reviewer", "--subject", "cli-reviewer", "--designated-by", "  the  Owner ",
                     "--approval-reference", "OD-30 test"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "designate"
    assert cli.main(["designate-reviewer", "--subject", " ", "--designated-by", "x",
                     "--approval-reference", "y"]) == 2
    capsys.readouterr()
    assert cli.main(["reviewers"]) == 0
    listed = json.loads(capsys.readouterr().out)["designations"]
    assert [(d["subject"], d["action"], d["designated_by"]) for d in listed] == [("cli-reviewer", "designate",
                                                                                  "the Owner")]
    assert listed[0]["recorded_at"] and listed[0]["effective_from"]
    if not postgres:
        return                                     # the SQLite file is not db_session's database: accept below is PG
    _, review_id = _open_review(client, db_session)
    db_session.commit()
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=bind))
    token_file = tmp_path / "token"
    token_file.write_text(mint_commerce_token("cli-reviewer", sid="cli-s"))
    assert cli.main(["accept", review_id, "--actor", "ops", "--token-file", str(token_file)]) == 0
    assert json.loads(capsys.readouterr().out)["attribution"]["reviewer_subject"] == "cli-reviewer"
    assert cli.main(["withdraw-reviewer", "--subject", "cli-reviewer", "--designated-by", "Owner",
                     "--approval-reference", "OD-30 withdrawn"]) == 0
    capsys.readouterr()
    _, second = _open_review(client, db_session, owner="owner-2")
    db_session.commit()
    assert cli.main(["accept", second, "--actor", "ops", "--token-file", str(token_file)]) == 2
    assert "no designation in force" in capsys.readouterr().err
