"""WP-C7 hardening — who accepted a building review: a label is not an identity.

``building_references accept REVIEW_ID --actor "<person>"`` takes a free-text label. The append-only event
log keeps the row from being rewritten afterwards — it never made the label true. What exists today
that the system itself can vouch for is the DATABASE LOGIN the tool is connected as and the OPERATING-
SYSTEM ACCOUNT running it; Commerce has no per-operator identity (the Weespas token roles ``staff`` /
``admin`` gate HTTP moderation routes, not this tool). So the audit row records both, separately, and says which
is which (since 2026-12-05 the decision itself also needs a reviewer the Project Owner DESIGNATED, identified by the
subject Weespas verified — OD-30 direction, tests/test_reviewer_designation.py; these tests run as such a reviewer):

    event.actor                      the label, as typed (cleaned) — NOT verified
    event.detail.actor_label_verified   false
    event.detail.recorded_by         {db_session_user, db_current_user, os_user, os_uid, assurance}

These tests pin that, and that nothing here turns the label into evidence.
"""
import json
import os
import pwd

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from PE.commerce.models.business import BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.models.seller import Shop
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi
from PE.ops.db import privileges as P

from tests.test_business_identity import (  # noqa: F401  (client is a fixture)
    WSP_A, WSP_B, _link, _shop, _twin_result, client,
)


def _postgres(db) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _open_review(client, db, owner="owner-1"):
    """A shop established in A for which the twin now reports B: one open ``building_changed`` review."""
    shop = _shop(client, owner, "Duka")
    _link(db, {shop["id"]: WSP_A})
    bi.apply_result(db, _twin_result([{"external_id": shop["id"], "status": "relinked", "wsp_id": WSP_B}]))
    review = db.query(ShopBuildingReview).filter(ShopBuildingReview.state == "open").one()
    return shop["id"], review.id


def _events(db, event):
    db.expire_all()
    return db.query(BusinessIdentityEvent).filter(BusinessIdentityEvent.event == event).all()


def _expected_principal(db) -> dict:
    """Read independently of the service: the role this connection authenticated as, the process's account."""
    login = db.execute(text("SELECT session_user")).scalar() if _postgres(db) else None
    return {"db_session_user": login, "db_current_user": login, "os_uid": os.geteuid(),
            "os_user": pwd.getpwuid(os.geteuid()).pw_name}


def test_an_accepted_review_records_the_label_and_the_verified_principal_separately(client, db_session, monkeypatch, designated_reviewer):
    shop_id, review_id = _open_review(client, db_session)
    # the environment is not evidence either: a spoofed login name changes nothing that is recorded
    for name in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        monkeypatch.setenv(name, "root")
    out = bi.accept_review(db_session, review_id, actor="  ops:   C.  Wanjiru ", reviewer=designated_reviewer[0])
    expected = _expected_principal(db_session)

    assert (out["accepted"], out["state"], out["resolved_by"]) == (True, "accepted", "ops: C. Wanjiru")
    attribution = out["attribution"]
    assert attribution["actor_label"] == "ops: C. Wanjiru" and attribution["actor_label_verified"] is False
    recorded = attribution["recorded_by"]
    assert {k: recorded[k] for k in expected} == expected
    assert "no personal identity verified" in recorded["assurance"]

    event = _events(db_session, "shop_building_review_accepted")[0]
    detail = json.loads(event.detail)
    assert (event.actor, event.actor_kind, event.shop_id) == ("ops: C. Wanjiru", "operator", shop_id)
    assert detail["actor_label_verified"] is False and detail["recorded_by"] == recorded
    # the label is not copied into the verified part, and the verified part is not the label
    assert "ops: C. Wanjiru" not in json.dumps(detail["recorded_by"])
    if _postgres(db_session):
        # the suite runs as the restricted runtime role: that — a credential, not a person — is what was verified
        assert recorded["db_session_user"].endswith("commerce_app")


def test_two_different_labels_from_the_same_credential_are_recorded_as_the_same_principal(client, db_session, designated_reviewer):
    """Anybody holding the credential can type any name: the log must show that the two acceptances
    came from ONE verified principal, whatever the labels claim."""
    _, first = _open_review(client, db_session, "owner-1")
    bi.accept_review(db_session, first, actor="Alice (operations)", reviewer=designated_reviewer[0])
    _, second = _open_review(client, db_session, "owner-2")
    bi.accept_review(db_session, second, actor="Bob (support)", reviewer=designated_reviewer[0])
    events = sorted(_events(db_session, "shop_building_review_accepted"), key=lambda e: e.actor)
    assert [e.actor for e in events] == ["Alice (operations)", "Bob (support)"]
    principals = [json.loads(e.detail)["recorded_by"] for e in events]
    assert principals[0] == principals[1]
    assert all(json.loads(e.detail)["actor_label_verified"] is False for e in events)


@pytest.mark.parametrize("actor", ["", "   ", None, 7, "x" * 201, "ops\x00root", "ops\x1b[31m", "line one\x07"])
def test_a_missing_or_unprintable_label_is_refused_and_nothing_is_written(client, db_session, actor, designated_reviewer):
    shop_id, review_id = _open_review(client, db_session)
    events = db_session.query(BusinessIdentityEvent).count()
    with pytest.raises(bi.Refused):
        bi.accept_review(db_session, review_id, actor=actor, reviewer=designated_reviewer[0])
    db_session.expire_all()
    shop = db_session.query(Shop).filter(Shop.id == shop_id).one()
    assert (shop.wsp_id, shop.building_identity_status) == (WSP_A, "review")
    assert db_session.query(ShopBuildingReview).filter(ShopBuildingReview.id == review_id).one().state == "open"
    assert db_session.query(BusinessIdentityEvent).count() == events


def test_a_label_with_line_breaks_is_stored_as_one_line(client, db_session, designated_reviewer):
    _, review_id = _open_review(client, db_session)
    out = bi.accept_review(db_session, review_id, actor="ops\n2026-12-05 accepted by: somebody else", reviewer=designated_reviewer[0])
    assert out["resolved_by"] == "ops 2026-12-05 accepted by: somebody else"      # one row, one line: no forged second entry


def test_the_review_a_result_opens_records_which_credential_applied_it(client, db_session, designated_reviewer):
    _open_review(client, db_session)
    event = _events(db_session, "shop_building_review_opened")[0]
    detail = json.loads(event.detail)
    assert (event.actor, event.actor_kind) == (bi.APPLY_ACTOR, "operator")         # the tool's name: not a person
    expected = _expected_principal(db_session)
    assert {k: detail["recorded_by"][k] for k in expected} == expected


def test_the_attribution_cannot_be_rewritten_by_the_credential_that_wrote_it(client, db_session, designated_reviewer):
    """PostgreSQL, as the runtime role (the role the tool connects as): the event is INSERT-only. On
    SQLite there are no privileges — the statement is only checked to be the one refused in production."""
    _, review_id = _open_review(client, db_session)
    bi.accept_review(db_session, review_id, actor="ops", reviewer=designated_reviewer[0])
    db_session.rollback()
    statements = ("UPDATE business_identity_events SET actor = 'somebody else'",
                  "DELETE FROM business_identity_events",
                  "TRUNCATE business_identity_events")
    if not _postgres(db_session):
        assert "business_identity_events" in P.COMMERCE.append_only
        return
    for statement in statements:
        with pytest.raises(DBAPIError, match="permission denied"):
            db_session.execute(text(statement))
        db_session.rollback()
    assert [e.actor for e in _events(db_session, "shop_building_review_accepted")] == ["ops"]


def test_a_review_is_not_accepted_once_any_writer_changed_the_shops_point(client, db_session, designated_reviewer):
    """The owner's edit supersedes the review (tests/test_building_reference_binding.py). A writer that
    goes around the service — here a direct UPDATE — leaves the review open, but the database counted
    the change: the review was filed for another location state and is refused."""
    shop_id, review_id = _open_review(client, db_session)
    db_session.execute(text("UPDATE shops SET lat = -1.4, lng = 36.9 WHERE id = :i"), {"i": shop_id})
    db_session.commit()
    with pytest.raises(bi.Refused, match="no longer in the state"):
        bi.accept_review(db_session, review_id, actor="ops", reviewer=designated_reviewer[0])
    db_session.expire_all()
    shop = db_session.query(Shop).filter(Shop.id == shop_id).one()
    assert (shop.wsp_id, shop.building_identity_status) == (WSP_A, "review")
    assert _events(db_session, "shop_building_review_accepted") == []


@pytest.fixture
def cli_db(db_session, monkeypatch):
    from PE.commerce.core import database
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return db_session


def test_cli_accept_prints_the_label_as_unverified_next_to_the_recorded_principal(client, cli_db, capsys,
                                                                                  designated_reviewer, tmp_path):
    _, review_id = _open_review(client, cli_db)
    cli_db.rollback()
    token_file = tmp_path / "token"
    token_file.write_text(designated_reviewer[1])
    assert cli.main(["accept", review_id, "--actor", "ops: reviewer", "--token-file", str(token_file)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["attribution"]["actor_label"] == "ops: reviewer" and out["attribution"]["actor_label_verified"] is False
    assert out["attribution"]["recorded_by"]["os_uid"] == os.geteuid()
    assert cli.main(["accept", review_id, "--actor", "\x1b[2J", "--token-file", str(token_file)]) == 2
    assert "refused" in capsys.readouterr().err
    with pytest.raises(SystemExit):                                              # the label stays required
        cli.main(["accept", review_id])
