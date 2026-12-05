"""M7 / WP-C7 — a building event never moves a shop or touches a business (F-06, D-R7; AC-C7-6).

The twin owns buildings. When the registry merges two identities, splits one or retires one, the next
reference result says something new about shops whose building was already established. Applying that
blindly would move shops between buildings — and it must never be read as two businesses becoming one.
``services/building_identity.apply_result`` therefore REPORTS such an entry for review:

    established A, result links to B     → the shop stays on A (status ``review``); review A → B
    established A, twin reports conflict → A held under ``conflict`` (as before M7); review A → B
    established A, no building any more  → explicitly not linked (as before M7); review A → none

and ``accept_review`` — a named person, one shop — is the only thing that ever replaces an established
building. Result documents here are written exactly as ``twin/identity/references.py`` writes them
for these events; the same sequence runs against a real twin in ``dev/e2e/ws2_identity_e2e.py``.
"""
import json

import pytest
from sqlalchemy.orm import sessionmaker

from PE.commerce.models.business import Business, BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.models.seller import Shop
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi

from tests.test_business_identity import (  # noqa: F401  (client is a fixture)
    API, WSP_A, WSP_B, _auth, _business, _by_building, _link, _shop, _twin_result, client,
)

WSP_C = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CF"


def _state(db, shop_id):
    db.expire_all()
    s = db.query(Shop).filter(Shop.id == shop_id).one()
    return s.wsp_id, s.building_identity_status


def _identities(db):
    """Everything a building event must leave alone: every business row and every shop → business link."""
    db.expire_all()
    return (sorted((b.id, b.owner_user_uuid, b.trading_name, b.legal_name, b.registration_reference,
                    b.registration_reference_key, b.status, b.origin_seller_id) for b in db.query(Business).all()),
            sorted((s.id, s.business_id, s.seller_id, s.name, s.floor, s.unit, s.lat, s.lng) for s in db.query(Shop).all()))


def _reviews(db, **where):
    db.expire_all()
    q = db.query(ShopBuildingReview)
    for k, v in where.items():
        q = q.filter(getattr(ShopBuildingReview, k) == v)
    return q.order_by(ShopBuildingReview.created_at, ShopBuildingReview.id).all()


@pytest.fixture
def two_buildings(client, db_session):
    """Building A: two businesses (one shop each). Building B: a third business's shop."""
    alpha = _business(client, "owner-1", trading_name="Alpha", registration_reference="PVT-1")
    beta = _business(client, "owner-2", trading_name="Beta", registration_reference="PVT-2")
    gamma = _business(client, "owner-3", trading_name="Gamma", registration_reference="PVT-3")
    shops = {"alpha": _shop(client, "owner-1", "Alpha shop", business_id=alpha["business_id"], floor="G", unit="1"),
             "beta": _shop(client, "owner-2", "Beta shop", business_id=beta["business_id"], floor="G", unit="2"),
             "gamma": _shop(client, "owner-3", "Gamma shop", business_id=gamma["business_id"], floor="G", unit="1")}
    _link(db_session, {shops["alpha"]["id"]: WSP_A, shops["beta"]["id"]: WSP_A, shops["gamma"]["id"]: WSP_B})
    return {k: v["id"] for k, v in shops.items()}


# ----------------------------- merge: the registry carried the references to the survivor -----------------------------

def test_ac_c7_6_a_building_merge_moves_no_shop_and_merges_no_business(client, db_session, two_buildings):
    """Buildings A and B turn out to be ONE (the twin's duplicate correction): the registry now answers
    ``already_linked`` to B for the two shops that were in A. Gamma, already in B, even has the same
    floor / unit as Alpha — three businesses in one building after the merge, still three."""
    before = _identities(db_session)
    doc = _twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_B},
        {"external_id": two_buildings["beta"], "status": "already_linked", "wsp_id": WSP_B},
        {"external_id": two_buildings["gamma"], "status": "already_linked", "wsp_id": WSP_B},
    ])
    summary = bi.apply_result(db_session, doc)

    assert _identities(db_session) == before                           # no business_id, no business row changed
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "review")     # not moved: A is held
    assert _state(db_session, two_buildings["beta"]) == (WSP_A, "review")
    assert _state(db_session, two_buildings["gamma"]) == (WSP_B, "linked")
    assert summary["review_required"] == 2 and summary["reviews_opened"] == 2
    assert summary["counts"] == {"review": 2, "linked": 1}
    reported = {c["shop_id"]: c for c in summary["building_changes"]}
    assert set(reported) == {two_buildings["alpha"], two_buildings["beta"]}
    for shop_id, change in reported.items():
        assert (change["kind"], change["previous_wsp_id"], change["proposed_wsp_id"], change["twin_outcome"]) == \
            ("building_changed", WSP_A, WSP_B, "already_linked")
        assert change["business_id"] == db_session.query(Shop).filter(Shop.id == shop_id).one().business_id
    # discovery shows neither shop in the building it was NOT moved to — and no longer as verified in A
    assert [s["shop_id"] for s in _by_building(client, [WSP_B])] == [two_buildings["gamma"]]
    assert _by_building(client, [WSP_A]) == []
    r = client.get(f"{API}/shops/{two_buildings['alpha']}/building", headers=_auth("anyone", ("read:feed",)))
    assert r.json() == {"shop_id": two_buildings["alpha"], "wsp_id": WSP_A, "status": "review"}
    # attributed, append-only
    events = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "shop_building_review_opened").all()
    assert len(events) == 2 and {e.actor_kind for e in events} == {"operator"}
    assert json.loads(events[0].detail)["result_sha256"] == doc["result_sha256"]

    # the same result again: nothing new, still reported as pending
    again = bi.apply_result(db_session, doc)
    assert (again["changed"], again["reviews_opened"], again["review_required"]) == (0, 0, 2)
    assert len(_reviews(db_session)) == 2 and _identities(db_session) == before


def test_accepting_a_review_moves_exactly_one_shop_by_a_named_person(client, db_session, two_buildings, designated_reviewer):
    before = _identities(db_session)
    bi.apply_result(db_session, _twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_B},
        {"external_id": two_buildings["beta"], "status": "already_linked", "wsp_id": WSP_B}]))
    alpha_review = _reviews(db_session, shop_id=two_buildings["alpha"])[0]
    with pytest.raises(bi.Refused):
        bi.accept_review(db_session, alpha_review.id, actor="  ", reviewer=designated_reviewer[0])       # nobody: refused
    out = bi.accept_review(db_session, alpha_review.id, actor="ops: C. Wanjiru", reviewer=designated_reviewer[0])
    assert (out["state"], out["resolved_by"], out["proposed_wsp_id"]) == ("accepted", "ops: C. Wanjiru", WSP_B)
    assert _state(db_session, two_buildings["alpha"]) == (WSP_B, "linked")
    assert _state(db_session, two_buildings["beta"]) == (WSP_A, "review")       # the other shop waits for its own
    assert _identities(db_session) == before                           # still no business touched
    # Alpha and Gamma now share building, floor and unit — two businesses, not a duplicate
    in_b = _by_building(client, [WSP_B])
    assert sorted(s["shop_id"] for s in in_b) == sorted([two_buildings["alpha"], two_buildings["gamma"]])
    assert len({s["business_id"] for s in in_b}) == 2
    event = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "shop_building_review_accepted").one()
    assert (event.actor, event.actor_kind, event.shop_id) == ("ops: C. Wanjiru", "operator", two_buildings["alpha"])
    with pytest.raises(bi.Refused):
        bi.accept_review(db_session, alpha_review.id, actor="again", reviewer=designated_reviewer[0])    # not open any more
    # the next round confirms it and changes nothing
    again = bi.apply_result(db_session, _twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_B}]))
    assert (again["changed"], again["review_required"]) == (0, 0)


# ----------------------------- merge / split: the registry still holds the old reference -----------------------------

def test_a_physical_merge_or_split_reported_as_conflict_is_filed_for_review(client, db_session, two_buildings, designated_reviewer):
    """A was absorbed into B (or split, and the shop's point is in the child B): the twin still holds
    the reference to A and answers ``conflict`` — it changed nothing, and neither does commerce."""
    before = _identities(db_session)
    doc = _twin_result([{"external_id": two_buildings["alpha"], "status": "conflict", "open_reference": WSP_A,
                         "requested": WSP_B, "reason": "an open reference to another building exists"}])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "conflict")
    assert _identities(db_session) == before
    assert [(c["kind"], c["previous_wsp_id"], c["proposed_wsp_id"]) for c in summary["building_changes"]] == \
        [("building_changed", WSP_A, WSP_B)]
    review = _reviews(db_session)[0]
    with pytest.raises(bi.Refused, match="settle the reference in the twin"):
        bi.accept_review(db_session, review.id, actor="ops", reviewer=designated_reviewer[0])            # the registry has not moved it
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "conflict")

    # the registry settles it (link-references --replace): STILL not applied silently — a new review
    relinked = _twin_result([{"external_id": two_buildings["alpha"], "status": "relinked", "wsp_id": WSP_B,
                              "previous": WSP_A}])
    summary = bi.apply_result(db_session, relinked)
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "review")
    assert summary["reviews_opened"] == 1 and _identities(db_session) == before
    states = [(r.state, r.twin_outcome) for r in _reviews(db_session)]
    assert sorted(states) == [("open", "relinked"), ("superseded", "conflict")]
    open_review = _reviews(db_session, state="open")[0]
    bi.accept_review(db_session, open_review.id, actor="ops", reviewer=designated_reviewer[0])
    assert _state(db_session, two_buildings["alpha"]) == (WSP_B, "linked") and _identities(db_session) == before


@pytest.mark.parametrize("entry, stored", [
    ({"status": "unresolved", "closed_reference": WSP_A, "reason": "the point lies in no active building footprint"},
     (None, "unresolved")),                                             # retired / demolished
    ({"status": "ambiguous", "closed_reference": WSP_A, "candidates": [WSP_B, WSP_C]}, (None, "ambiguous")),   # split
    ({"status": "invalid", "reason": "the identity is retired"}, (None, "invalid")),
])
def test_a_building_that_ended_leaves_the_shop_explicitly_not_linked_and_is_reported(
        client, db_session, two_buildings, entry, stored):
    before = _identities(db_session)
    doc = _twin_result([{"external_id": two_buildings["alpha"], **entry}])
    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, two_buildings["alpha"]) == stored        # moved nowhere, guessed nothing
    assert _identities(db_session) == before
    assert [(c["kind"], c["previous_wsp_id"], c["proposed_wsp_id"], c["twin_outcome"]) for c in summary["building_changes"]] \
        == [("building_ended", WSP_A, None, entry["status"])]
    assert bi.apply_result(db_session, doc)["reviews_opened"] == 0     # idempotent
    # a later link — to a child of the split, to a new building on the site — is still not applied silently
    later = bi.apply_result(db_session, _twin_result(
        [{"external_id": two_buildings["alpha"], "status": "linked", "wsp_id": WSP_C}]))
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "review")
    assert [(c["kind"], c["proposed_wsp_id"]) for c in later["building_changes"]] == [("building_changed", WSP_C)]
    assert _identities(db_session) == before


def test_the_twin_confirming_the_established_building_closes_the_review(client, db_session, two_buildings):
    bi.apply_result(db_session, _twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_B}]))
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "review")
    summary = bi.apply_result(db_session, _twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_A}]))
    assert _state(db_session, two_buildings["alpha"]) == (WSP_A, "linked") and summary["review_required"] == 0
    assert [r.state for r in _reviews(db_session)] == ["superseded"]


def test_a_first_link_is_not_a_move_and_needs_no_review(client, db_session):
    shop = _shop(client, "owner-1", "New")
    for outcome in ("unresolved", "linked"):
        summary = bi.apply_result(db_session, _twin_result(
            [{"external_id": shop["id"], "status": outcome, **({"wsp_id": WSP_A} if outcome == "linked" else {})}]))
        assert summary["review_required"] == 0
    assert _state(db_session, shop["id"]) == (WSP_A, "linked") and _reviews(db_session) == []


# ----------------------------- the shop-location key at apply time -----------------------------

def test_a_link_that_would_duplicate_a_sibling_shops_location_is_reported_not_applied(client, db_session, designated_reviewer):
    business = _business(client, "owner-1", trading_name="Alpha")
    first = _shop(client, "owner-1", "Alpha 1", business_id=business["business_id"], floor="2", unit="7")
    second = _shop(client, "owner-1", "Alpha 2", business_id=business["business_id"], floor="2", unit="7")
    other = _shop(client, "owner-2", "Beta", floor="2", unit="7")       # another business: free to share it
    summary = bi.apply_result(db_session, _twin_result(
        [{"external_id": s["id"], "status": "linked", "wsp_id": WSP_A} for s in (first, second, other)]))
    assert _state(db_session, first["id"]) == (WSP_A, "linked")
    assert _state(db_session, other["id"]) == (WSP_A, "linked")
    assert _state(db_session, second["id"]) == (None, "review")
    assert [(c["shop_id"], c["kind"], c["proposed_wsp_id"]) for c in summary["building_changes"]] == \
        [(second["id"], "duplicate_location", WSP_A)]
    review = _reviews(db_session)[0]
    with pytest.raises(bi.Refused, match="floor / unit"):
        bi.accept_review(db_session, review.id, actor="ops", reviewer=designated_reviewer[0])
    # the owner corrects the unit; then the link can be accepted
    assert client.patch(f"{API}/shops/{second['id']}/location", json={"unit": "8"},
                        headers=_auth("owner-1")).status_code == 200
    bi.accept_review(db_session, review.id, actor="ops", reviewer=designated_reviewer[0])
    assert _state(db_session, second["id"]) == (WSP_A, "linked")
    assert len(_by_building(client, [WSP_A])) == 3


# ----------------------------- CLI -----------------------------

@pytest.fixture
def cli_db(db_session, monkeypatch):
    from PE.commerce.core import database
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return db_session


def test_cli_apply_reports_and_reviews_lists_and_accept_settles(client, cli_db, two_buildings, tmp_path, capsys,
                                                                  designated_reviewer):
    before = _identities(cli_db)
    path = tmp_path / "result.json"
    path.write_text(json.dumps(_twin_result([
        {"external_id": two_buildings["alpha"], "status": "already_linked", "wsp_id": WSP_B}])))
    assert cli.main(["apply", str(path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["review_required"] == 1 and summary["building_changes"][0]["shop_id"] == two_buildings["alpha"]

    assert cli.main(["reviews"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["open_reviews"] == 1
    review = listed["reviews"][0]
    assert (review["shop_id"], review["previous_wsp_id"], review["proposed_wsp_id"], review["state"]) == \
        (two_buildings["alpha"], WSP_A, WSP_B, "open")

    token_file = tmp_path / "reviewer.token"
    token_file.write_text(designated_reviewer[1])
    assert cli.main(["accept", "no-such-review", "--actor", "ops", "--token-file", str(token_file)]) == 2
    assert "refused" in capsys.readouterr().err
    # OD-30: without the designated reviewer's verified identity the same accept is refused
    assert cli.main(["accept", review["review_id"], "--actor", "ops: reviewer"]) == 2
    assert "not authorised" in capsys.readouterr().err
    assert cli.main(["accept", review["review_id"], "--actor", "ops: reviewer", "--token-file", str(token_file)]) == 0
    assert json.loads(capsys.readouterr().out)["accepted"] is True
    assert _state(cli_db, two_buildings["alpha"]) == (WSP_B, "linked")
    assert cli.main(["reviews"]) == 0 and json.loads(capsys.readouterr().out)["open_reviews"] == 0
    assert _identities(cli_db) == before
