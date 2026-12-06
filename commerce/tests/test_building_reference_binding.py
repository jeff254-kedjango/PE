"""WP-C7 hardening — a twin reference result applies only to the shop state it was exported for.

The defect this file pins (confirmed on the M7 baseline, commit 3a43f04): ``apply_result`` accepted any
entry whose document hash verified. A hash proves the document was not edited; it says nothing about
whether the shop is still where it was when the bundle was exported. So

  * an ``unlink`` answer cleared the building of a shop that is mapped — and linked;
  * an old answer applied after the owner had moved, re-placed or removed the point;
  * ``action`` was never compared with ``status`` (a ``link`` reference "answered" ``unlinked``).

The contract now (services/building_identity.py):

  * every exported reference carries ``source_state`` — ``mapped:<n>`` / ``unmapped:<n>``, where ``n`` is
    ``shops.location_revision``, bumped by the database on every change of the point — and the twin
    echoes it, with the ``action``, in the result entry (twin/identity/references.py);
  * a DOCUMENT that is inconsistent (an action / status pair the twin never writes, a missing or
    malformed ``source_state``, an ``unlink`` for a ``mapped`` state, a wrong reference count) is refused
    as a whole, before anything is written;
  * an ENTRY whose ``source_state`` is not the shop's state now — read under a row lock — is stale: it
    is refused for that one shop (nothing about the shop changes, no review, no event), counted and
    listed in the summary; the other entries apply. The next round answers for the new state.

Results are built here the way the twin builds them: from the exported bundle, echoing each
reference's ``action`` and ``source_state``. ``test_the_twins_own_code_…`` runs the twin's real bundle
check and result assembly; the registry itself (PostGIS footprints) is exercised in
``twin/tests/test_identity_references.py`` and end to end in ``dev/e2e/ws2_identity_e2e.py``.
"""
import hashlib
import json
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from PE.commerce.models.business import Business, BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.models.seller import Shop
from PE.commerce.scripts import building_references as cli
from PE.commerce.services import building_identity as bi
from PE.commerce.services import businesses

from tests.test_business_identity import (  # noqa: F401  (client is a fixture)
    API, WSP_A, WSP_B, _auth, _business, _by_building, _shop, client,
)

P1, P2, P3 = (-1.29, 36.82), (-1.2650, 36.8040), (-1.31, 36.85)


# ----------------------------- helpers -----------------------------

def _seal(doc: dict) -> dict:
    body = {k: v for k, v in doc.items() if k != "result_sha256"}
    doc["result_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return doc


def _twin(bundle: dict, outcomes: dict | None = None) -> dict:
    """The result the twin writes for ``bundle`` (twin/identity/references.py apply_bundle): one entry per
    reference, in order, with the reference's ``action`` and ``source_state`` echoed and the registry's
    outcome. ``outcomes`` maps a shop id to that outcome; the default is what the registry answers for
    a reference it has never seen (``linked`` to WSP_A for a point in a footprint, ``not_linked`` for an unlink)."""
    outcomes = outcomes or {}
    results = []
    for ref in bundle["references"]:
        default = {"status": "not_linked", "wsp_id": None} if ref["action"] == "unlink" else \
            {"status": "linked", "wsp_id": WSP_A, "match_method": "ws2:point_in_footprint"}
        entry = {"external_id": ref["external_id"], "action": ref["action"],
                 **outcomes.get(ref["external_id"], default)}
        if "source_state" in ref:
            entry["source_state"] = ref["source_state"]
        results.append(entry)
    counts: dict = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return _seal({"format": "pe-identity-reference-result/1", "bundle_sha256": bundle["bundle_sha256"],
                  "source_id": bundle["source_id"], "source_version": bundle["source_version"],
                  "producer": bundle["producer"], "dry_run": False, "replace": False, "references": len(results),
                  "counts": counts, "changed": 0, "results": results})


def _handmade(entries: list[dict], **top) -> dict:
    """A result that did NOT come from a bundle of this database: whatever the entries say."""
    return _seal({"format": "pe-identity-reference-result/1", "bundle_sha256": "0" * 64, "source_id": "commerce.shop",
                  "source_version": "UNKNOWN", "producer": "commerce", "dry_run": False, "replace": False,
                  "references": len(entries), "counts": {}, "changed": 0, "results": entries, **top})


def _round(db, outcomes: dict | None = None) -> tuple[dict, dict]:
    """One whole reference round: export, the twin's answer, apply. Returns (result document, summary)."""
    bundle, _ = bi.export_bundle(db)
    doc = _twin(bundle, outcomes)
    return doc, bi.apply_result(db, doc)


def _patch(client, sub, shop_id, **body):
    r = client.patch(f"{API}/shops/{shop_id}/location", json=body, headers=_auth(sub))
    assert r.status_code == 200, r.text
    return r.json()


def _row(db, shop_id) -> Shop:
    db.expire_all()
    return db.query(Shop).filter(Shop.id == shop_id).one()


def _state(db, shop_id):
    s = _row(db, shop_id)
    return s.wsp_id, s.building_identity_status


def _everything(db):
    """Every shop's building and location state, every review and the number of audit events — what a
    refused document or a stale entry must leave exactly as it was."""
    db.expire_all()
    return (sorted((s.id, s.business_id, s.wsp_id, s.building_identity_status, s.building_identity_checked_at,
                    s.location_status, s.lat, s.lng) for s in db.query(Shop).all()),
            sorted((r.id, r.shop_id, r.kind, r.state, r.previous_wsp_id, r.proposed_wsp_id)
                   for r in db.query(ShopBuildingReview).all()),
            db.query(BusinessIdentityEvent).count())


def _refused_whole(db, doc, match=None):
    before = _everything(db)
    with pytest.raises(bi.Refused, match=match):
        bi.apply_result(db, doc)
    assert _everything(db) == before


def _stale(db, doc, shop_ids):
    """Apply ``doc``; every shop in ``shop_ids`` must be refused as stale and nothing at all may change."""
    before = _everything(db)
    summary = bi.apply_result(db, doc)
    assert _everything(db) == before, "a stale entry changed the database"
    assert summary["skipped_stale"] == len(shop_ids)
    assert sorted(summary["skipped_stale_shop_ids"]) == sorted(shop_ids)
    assert summary["changed"] == 0 and summary["review_required"] == 0
    return summary


# ----------------------------- the bundle carries the state it was exported for -----------------------------

def test_every_exported_reference_names_the_location_state_it_was_exported_for(client, db_session):
    mapped = _shop(client, "owner-1", "Mapped")
    unmapped = _shop(client, "owner-1", "Unmapped", lat=None)
    bundle, _ = bi.export_bundle(db_session)
    refs = {r["external_id"]: r for r in bundle["references"]}
    assert refs[mapped["id"]] == {"external_id": mapped["id"], "action": "link", "lon": 36.82, "lat": -1.29,
                                  "source_state": "mapped:0"}
    assert refs[unmapped["id"]] == {"external_id": unmapped["id"], "action": "unlink", "source_state": "unmapped:0"}
    # every change of the point is a new state; an edit of the details is not
    _patch(client, "owner-1", mapped["id"], floor="2", entrance="east")
    assert _row(db_session, mapped["id"]).location_revision == 0
    _patch(client, "owner-1", mapped["id"], lat=P2[0], lng=P2[1])
    _patch(client, "owner-1", unmapped["id"], lat=P3[0], lng=P3[1])
    _patch(client, "owner-1", unmapped["id"], unmapped=True)
    refs = {r["external_id"]: r for r in bi.export_bundle(db_session)[0]["references"]}
    assert refs[mapped["id"]]["source_state"] == "mapped:1"
    assert refs[unmapped["id"]]["source_state"] == "unmapped:2"


def test_the_database_counts_a_change_of_the_point_whoever_makes_it(client, db_session):
    """The revision is the database's (a trigger on both engines), not a courtesy of one code path: a
    direct UPDATE of the point bumps it, it cannot be wound back, and an unrelated UPDATE leaves it."""
    shop = _shop(client, "owner-1", "Duka")

    def revision():
        db_session.rollback()
        return db_session.execute(text("SELECT location_revision FROM shops WHERE id = :i"), {"i": shop["id"]}).scalar()

    assert revision() == 0
    db_session.execute(text("UPDATE shops SET name = 'Duka la kona' WHERE id = :i"), {"i": shop["id"]})
    db_session.commit()
    assert revision() == 0
    db_session.execute(text("UPDATE shops SET lat = -1.4 WHERE id = :i"), {"i": shop["id"]})
    db_session.commit()
    assert revision() == 1
    db_session.execute(text("UPDATE shops SET lat = NULL, lng = NULL, location_status = 'unmapped' WHERE id = :i"),
                       {"i": shop["id"]})
    db_session.commit()
    assert revision() == 2
    # winding it back — alone, or together with a move — is not possible
    db_session.execute(text("UPDATE shops SET location_revision = 0 WHERE id = :i"), {"i": shop["id"]})
    db_session.commit()
    assert revision() == 2
    db_session.execute(text("UPDATE shops SET lat = -1.29, lng = 36.82, location_status = 'mapped', "
                            "location_revision = 0 WHERE id = :i"), {"i": shop["id"]})
    db_session.commit()
    assert revision() == 3
    assert bi.export_bundle(db_session)[0]["references"][0]["source_state"] == "mapped:3"


# ----------------------------- the owner's unmapping: the normal flow -----------------------------

def test_the_owner_removes_the_point_and_the_matching_unlink_result_applies_idempotently(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    _round(db_session)
    assert _state(db_session, shop["id"]) == (WSP_A, "linked")

    out = _patch(client, "owner-1", shop["id"], unmapped=True)
    assert (out["location_status"], out["wsp_id"], out["building_identity_status"]) == ("unmapped", None, "unchecked")
    bundle, _ = bi.export_bundle(db_session)
    assert [(r["external_id"], r["action"]) for r in bundle["references"]] == [(shop["id"], "unlink")]
    doc = _twin(bundle, {shop["id"]: {"status": "unlinked", "wsp_id": WSP_A}})   # the registry closes its reference

    first = bi.apply_result(db_session, doc)
    assert _state(db_session, shop["id"]) == (None, "unlinked")
    assert first["counts"] == {"unlinked": 1} and first["changed"] == 1
    assert first.get("skipped_stale", 0) == 0 and first["review_required"] == 0
    after = _everything(db_session)

    second = bi.apply_result(db_session, doc)                                    # the same result again
    assert (second["changed"], second["unchanged"], second.get("skipped_stale", 0)) == (0, 1, 0)
    assert second["counts"] == first["counts"]
    assert _everything(db_session) == after                                      # incl. the checked_at time

    # the next round (the registry now has nothing to unlink) changes nothing either
    _, third = _round(db_session)
    assert (third["changed"], third["counts"]) == (0, {"unlinked": 1})
    assert _everything(db_session) == after


def test_a_correct_current_link_result_reapplies_idempotently(client, db_session):
    a, b = _shop(client, "owner-1", "A"), _shop(client, "owner-2", "B", lat=P2[0], lng=P2[1])
    doc, first = _round(db_session, {b["id"]: {"status": "unresolved", "wsp_id": None, "reason": "no footprint"}})
    assert first["changed"] == 2 and first.get("skipped_stale", 0) == 0
    after = _everything(db_session)
    second = bi.apply_result(db_session, doc)
    assert (second["changed"], second["unchanged"], second.get("skipped_stale", 0)) == (0, 2, 0)
    assert _everything(db_session) == after
    assert _state(db_session, a["id"]) == (WSP_A, "linked") and _state(db_session, b["id"]) == (None, "unresolved")


# ----------------------------- an unlink answer never clears a mapped shop -----------------------------

@pytest.mark.parametrize("status, wsp_id", [("unlinked", WSP_A), ("not_linked", None)])
def test_a_linked_shop_that_receives_an_unlink_result_is_refused_and_unmodified(client, db_session, status, wsp_id):
    shop = _shop(client, "owner-1", "Duka")
    other = _shop(client, "owner-2", "Other")
    _round(db_session)
    assert _state(db_session, shop["id"]) == (WSP_A, "linked")
    # as an unlink answer for a state the shop is not in (it claims the shop had no point) …
    doc = _handmade([{"external_id": shop["id"], "action": "unlink", "status": status, "wsp_id": wsp_id,
                      "source_state": "unmapped:0"}])
    _stale(db_session, doc, [shop["id"]])
    assert _state(db_session, shop["id"]) == (WSP_A, "linked")
    assert [s["shop_id"] for s in _by_building(client, [WSP_A])] == sorted([shop["id"], other["id"]])
    # … and as one that names the shop's real, mapped state: no such answer exists — the document is refused
    _refused_whole(db_session, _handmade([{"external_id": shop["id"], "action": "unlink", "status": status,
                                           "wsp_id": wsp_id, "source_state": "mapped:0"}]))
    assert _state(db_session, shop["id"]) == (WSP_A, "linked")


@pytest.mark.parametrize("status, wsp_id", [("unlinked", WSP_A), ("not_linked", None)])
def test_a_mapped_shop_that_receives_an_unlink_result_is_refused_and_unmodified(client, db_session, status, wsp_id):
    """Mapped, not yet checked: it must stay "unchecked" (the next round decides), never become "unlinked"."""
    shop = _shop(client, "owner-1", "Duka")
    doc = _handmade([{"external_id": shop["id"], "action": "unlink", "status": status, "wsp_id": wsp_id,
                      "source_state": "unmapped:0"}])
    _stale(db_session, doc, [shop["id"]])
    assert _state(db_session, shop["id"]) == (None, None)
    _refused_whole(db_session, _handmade([{"external_id": shop["id"], "action": "unlink", "status": status,
                                           "wsp_id": wsp_id, "source_state": "mapped:0"}]))


# ----------------------------- an old result after the location changed -----------------------------

def test_an_old_unlink_result_that_arrives_after_the_owner_remapped_the_shop_is_refused(client, db_session):
    """The sequence of the confirmed failure: the shop had no point when the bundle was exported; the
    owner places it; the next round links it; then the OLD result arrives. Before the fix it cleared
    the new association."""
    shop = _shop(client, "owner-1", "Duka", lat=None)
    old_bundle, _ = bi.export_bundle(db_session)
    old = _twin(old_bundle)                                                      # unlink → not_linked
    assert old["results"][0]["action"] == "unlink"

    _patch(client, "owner-1", shop["id"], lat=P1[0], lng=P1[1])                  # the owner maps the shop
    _round(db_session)
    assert _state(db_session, shop["id"]) == (WSP_A, "linked")

    before = _everything(db_session)
    summary = bi.apply_result(db_session, old)                                   # the old answer arrives late
    assert _state(db_session, shop["id"]) == (WSP_A, "linked"), "a stale unlink cleared a newer association"
    assert _everything(db_session) == before
    assert (summary["skipped_stale"], summary["skipped_stale_shop_ids"], summary["changed"]) == (1, [shop["id"]], 0)
    assert [s["shop_id"] for s in _by_building(client, [WSP_A])] == [shop["id"]]


def test_an_old_link_result_that_arrives_after_the_owner_moved_the_shop_is_refused(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    old = _twin(bi.export_bundle(db_session)[0])                                 # linked to A — for the point P1
    _patch(client, "owner-1", shop["id"], lat=P2[0], lng=P2[1])
    _stale(db_session, old, [shop["id"]])
    assert _state(db_session, shop["id"]) == (None, None)                        # still to be decided, for P2
    _, summary = _round(db_session, {shop["id"]: {"status": "linked", "wsp_id": WSP_B}})
    assert summary["counts"] == {"linked": 1} and _state(db_session, shop["id"]) == (WSP_B, "linked")
    _stale(db_session, old, [shop["id"]])                                        # and still refused afterwards
    assert _state(db_session, shop["id"]) == (WSP_B, "linked")


def test_an_old_result_that_arrives_after_several_location_changes_is_refused(client, db_session):
    """The point came back to exactly where it was (P1 → P2 → P1) and the shop is unmapped again
    (none → P3 → none): the old answers describe the same coordinates — but not the same state. What
    the registry held in between is unknown, so neither is taken for current."""
    moved = _shop(client, "owner-1", "Moved")
    placed = _shop(client, "owner-2", "Placed", lat=None)
    old = _twin(bi.export_bundle(db_session)[0])
    assert {r["external_id"]: r["action"] for r in old["results"]} == {moved["id"]: "link", placed["id"]: "unlink"}

    _patch(client, "owner-1", moved["id"], lat=P2[0], lng=P2[1])
    _patch(client, "owner-1", moved["id"], lat=P1[0], lng=P1[1])
    _patch(client, "owner-2", placed["id"], lat=P3[0], lng=P3[1])
    _patch(client, "owner-2", placed["id"], unmapped=True)
    row = _row(db_session, moved["id"])
    assert (row.lat, row.lng, row.location_status) == (P1[0], P1[1], "mapped")
    assert _row(db_session, placed["id"]).location_status == "unmapped"

    _stale(db_session, old, [moved["id"], placed["id"]])
    assert _state(db_session, moved["id"]) == (None, None) and _state(db_session, placed["id"]) == (None, None)
    # a round for the state they are in now applies
    _, summary = _round(db_session)
    assert summary["counts"] == {"linked": 1, "unlinked": 1} and summary["skipped_stale"] == 0


def test_a_stale_entry_is_refused_alone_and_the_other_entries_of_the_result_apply(client, db_session):
    """Per-entry refusal — the same rule as an unknown shop id: one owner moving one shop between
    export and apply does not void the answers for every other shop of the round."""
    stays, moves = _shop(client, "owner-1", "Stays"), _shop(client, "owner-2", "Moves")
    doc = _twin(bi.export_bundle(db_session)[0])
    _patch(client, "owner-2", moves["id"], lat=P2[0], lng=P2[1])
    events = db_session.query(BusinessIdentityEvent).count()

    summary = bi.apply_result(db_session, doc)
    assert _state(db_session, stays["id"]) == (WSP_A, "linked")
    assert _state(db_session, moves["id"]) == (None, None)
    assert (summary["changed"], summary["counts"]) == (1, {"linked": 1})
    assert (summary["skipped_stale"], summary["skipped_stale_shop_ids"]) == (1, [moves["id"]])
    assert db_session.query(ShopBuildingReview).count() == 0
    assert db_session.query(BusinessIdentityEvent).count() == events             # a refusal writes nothing


# ----------------------------- inconsistent documents: refused whole, before any write -----------------------------

@pytest.mark.parametrize("action, status", [
    ("link", "unlinked"), ("link", "not_linked"),                                # a link is never an unlink result
    ("unlink", "linked"), ("unlink", "already_linked"), ("unlink", "refreshed"), ("unlink", "relinked"),
    ("unlink", "conflict"), ("unlink", "unresolved"), ("unlink", "ambiguous"),
    (None, "linked"), ("replace", "linked"), ("LINK", "linked"),
])
def test_an_action_and_status_the_twin_never_writes_together_refuse_the_whole_result(client, db_session, action, status):
    good, bad = _shop(client, "owner-1", "Good"), _shop(client, "owner-2", "Bad", lat=None)
    entry = {"external_id": bad["id"], "status": status, "wsp_id": WSP_B,
             "source_state": "mapped:0" if action == "link" else "unmapped:0"}
    if action is not None:
        entry["action"] = action
    doc = _handmade([{"external_id": good["id"], "action": "link", "status": "linked", "wsp_id": WSP_A,
                      "source_state": "mapped:0"}, entry])
    _refused_whole(db_session, doc)
    assert _state(db_session, good["id"]) == (None, None)                        # not even the valid entry before it


@pytest.mark.parametrize("source_state", [None, "", 7, "mapped", "mapped:", "mapped:-1", "mapped:1.0", "moved:0",
                                          "Mapped:0", " mapped:0", "mapped:0 ", "mapped:00x", "unmapped:0"])
def test_a_result_entry_without_a_well_formed_matching_source_state_refuses_the_whole_result(
        client, db_session, source_state):
    """An entry that does not say which state it answers for cannot be shown to be current. (The last
    case is well formed but contradicts its own ``link`` action.)"""
    good, bad = _shop(client, "owner-1", "Good"), _shop(client, "owner-2", "Bad")
    entry = {"external_id": bad["id"], "action": "link", "status": "linked", "wsp_id": WSP_B}
    if source_state is not None:
        entry["source_state"] = source_state
    _refused_whole(db_session, _handmade([{"external_id": good["id"], "action": "link", "status": "linked",
                                           "wsp_id": WSP_A, "source_state": "mapped:0"}, entry]))


def test_a_result_whose_reference_count_is_not_its_entries_is_refused(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    entries = [{"external_id": shop["id"], "action": "link", "status": "linked", "wsp_id": WSP_A,
                "source_state": "mapped:0"}]
    _refused_whole(db_session, _handmade(entries, references=2))
    doc = _handmade(entries)
    del doc["references"]
    _refused_whole(db_session, _seal(doc))


def test_a_duplicated_or_tampered_result_is_refused(client, db_session):
    shop = _shop(client, "owner-1", "Duka", lat=None)
    doc = _twin(bi.export_bundle(db_session)[0])
    # the same shop twice — even with the identical, current entry
    _refused_whole(db_session, _handmade([dict(doc["results"][0]), dict(doc["results"][0])]), match="twice")
    # edited after the twin wrote it: the state it answers for, the action, the outcome
    for key, value in (("source_state", "unmapped:1"), ("action", "link"), ("status", "unlinked")):
        tampered = json.loads(json.dumps(doc))
        tampered["results"][0][key] = value
        _refused_whole(db_session, tampered, match="SHA-256")
    assert _state(db_session, shop["id"]) == (None, None)
    assert bi.apply_result(db_session, doc)["counts"] == {"unlinked": 1}         # the untouched document applies


@pytest.mark.parametrize("source_id", ["weespas.property", "insar.building_id", "commerce.listing", None])
def test_a_result_for_another_source_is_still_refused_whole(client, db_session, source_id):
    shop = _shop(client, "owner-1", "Duka")
    doc = _twin(bi.export_bundle(db_session)[0])
    doc["source_id"] = source_id
    _refused_whole(db_session, _seal(doc))
    assert _state(db_session, shop["id"]) == (None, None)


def test_an_unknown_shop_is_still_skipped_and_counted_never_created(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    doc = _twin(bi.export_bundle(db_session)[0])
    doc["results"].append({"external_id": "shop-gone", "action": "unlink", "status": "unlinked", "wsp_id": WSP_B,
                           "source_state": "unmapped:4"})
    doc["references"] = 2
    summary = bi.apply_result(db_session, _seal(doc))
    assert (summary["skipped_unknown_shops"], summary["skipped_unknown_shop_ids"]) == (1, ["shop-gone"])
    assert summary["skipped_stale"] == 0 and summary["counts"] == {"linked": 1}
    assert [s.id for s in db_session.query(Shop).all()] == [shop["id"]]


# ----------------------------- the twin's own outcomes keep their meaning -----------------------------

@pytest.mark.parametrize("outcome, stored", [
    ({"status": "unresolved", "wsp_id": None, "closed_reference": WSP_A,
      "reason": "the point lies in no active building footprint"}, (None, "unresolved")),
    ({"status": "ambiguous", "wsp_id": None, "closed_reference": WSP_A, "candidates": [WSP_B]}, (None, "ambiguous")),
    ({"status": "invalid", "wsp_id": None, "reason": "the identity is retired"}, (None, "invalid")),
])
def test_a_building_that_ended_is_still_reported_for_review_and_the_shop_is_moved_nowhere(
        client, db_session, outcome, stored):
    """The shop did not move; the BUILDING ended. That answer is for the shop's current state, so it is
    not stale: it follows the review model exactly as before (explicitly not linked + ``building_ended``)."""
    shop = _shop(client, "owner-1", "Duka", floor="G", unit="1")
    _round(db_session)
    business = _row(db_session, shop["id"]).business_id
    doc, summary = _round(db_session, {shop["id"]: outcome})
    assert _state(db_session, shop["id"]) == stored
    assert summary["skipped_stale"] == 0 and summary["reviews_opened"] == 1
    assert [(c["kind"], c["previous_wsp_id"], c["proposed_wsp_id"], c["twin_outcome"])
            for c in summary["building_changes"]] == [("building_ended", WSP_A, None, outcome["status"])]
    assert _row(db_session, shop["id"]).business_id == business
    again = bi.apply_result(db_session, doc)                                     # idempotent
    assert (again["changed"], again["reviews_opened"], again["review_required"]) == (0, 0, 1)
    # a later link to a new building on the site is still not applied silently
    _, later = _round(db_session, {shop["id"]: {"status": "linked", "wsp_id": WSP_B}})
    assert _state(db_session, shop["id"]) == (WSP_A, "review")
    assert [(c["kind"], c["proposed_wsp_id"]) for c in later["building_changes"]] == [("building_changed", WSP_B)]


def test_a_building_change_and_a_conflict_are_still_held_for_review_under_the_binding(client, db_session):
    a, b = _shop(client, "owner-1", "A"), _shop(client, "owner-2", "B")
    _round(db_session)
    _, summary = _round(db_session, {
        a["id"]: {"status": "already_linked", "wsp_id": WSP_B},
        b["id"]: {"status": "conflict", "wsp_id": None, "open_reference": WSP_A, "requested": WSP_B}})
    assert _state(db_session, a["id"]) == (WSP_A, "review") and _state(db_session, b["id"]) == (WSP_A, "conflict")
    assert summary["review_required"] == 2 and summary["skipped_stale"] == 0
    # the owner moving the shop answers the question: the review is superseded, and the result that
    # opened it can no longer be applied to the shop
    old = _twin(bi.export_bundle(db_session)[0], {a["id"]: {"status": "already_linked", "wsp_id": WSP_B}})
    _patch(client, "owner-1", a["id"], lat=P2[0], lng=P2[1])
    assert [r.state for r in db_session.query(ShopBuildingReview).filter(ShopBuildingReview.shop_id == a["id"])] == \
        ["superseded"]
    summary = bi.apply_result(db_session, old)
    assert a["id"] in summary["skipped_stale_shop_ids"] and _state(db_session, a["id"]) == (None, None)


def test_a_review_cannot_be_accepted_after_the_owner_moved_the_shop(client, db_session, designated_reviewer):
    shop = _shop(client, "owner-1", "Duka")
    _round(db_session)
    _round(db_session, {shop["id"]: {"status": "relinked", "wsp_id": WSP_B, "previous": WSP_A}})
    review = db_session.query(ShopBuildingReview).filter(ShopBuildingReview.state == "open").one()
    _patch(client, "owner-1", shop["id"], lat=P2[0], lng=P2[1])
    with pytest.raises(bi.Refused, match="no open review"):      # superseded by the move; a DESIGNATED reviewer too
        bi.accept_review(db_session, review.id, actor="ops", reviewer=designated_reviewer[0])
    assert _state(db_session, shop["id"]) == (None, None)


# ----------------------------- application is atomic with the shop's current state -----------------------------

def _postgres(db) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def test_apply_reads_the_state_under_a_row_lock_so_an_in_flight_owner_remap_wins(client, db_session):
    """PostgreSQL: the owner's change of the point is in flight (not yet committed) when the old result
    is applied. Apply must WAIT for it and then see the new state — not decide on the old snapshot and
    overwrite. On SQLite (one connection, no row locks) the same steps run one after the other."""
    shop = _shop(client, "owner-1", "Duka", lat=None)
    old = _twin(bi.export_bundle(db_session)[0])                                 # an unlink answer: no point
    db_session.rollback()
    place = text("UPDATE shops SET lat = -1.3, lng = 36.8, location_status = 'mapped' WHERE id = :i")

    if not _postgres(db_session):
        db_session.execute(place, {"i": shop["id"]})
        db_session.commit()
        summary = bi.apply_result(db_session, old)
    else:
        # OD-27 (2026-12-05): each side on the credential and context it has in production — the apply on the
        # references purpose role, the owner's change as the runtime role under the owner's principal.
        from PE.commerce.core import tenancy
        engine = db_session.get_bind()
        apply_engine = tenancy.purpose_engine("references") or engine
        out: dict = {}

        def apply():
            session = sessionmaker(bind=apply_engine)()
            try:
                out["summary"] = bi.apply_result(session, old)
            except Exception as exc:                                             # reported by the assertions below
                out["error"] = exc
            finally:
                session.close()

        owner = engine.connect()
        try:
            from PE.ops.db import assertions as A                                  # the owner's verified principal
            A.establish(owner, tenancy.ASSERTION_SOURCE("owner-1"), A.AUD_COMMERCE)
            owner.execute(place, {"i": shop["id"]})                              # in flight: the row is locked
            worker = threading.Thread(target=apply)
            worker.start()
            worker.join(timeout=1.5)
            assert worker.is_alive(), "apply did not wait for the owner's in-flight change"
            owner.commit()
            worker.join(timeout=30)
            assert not worker.is_alive()
        finally:
            owner.close()
        assert "error" not in out, out
        summary = out["summary"]

    row = _row(db_session, shop["id"])
    assert (row.location_status, row.lat, row.wsp_id, row.building_identity_status) == ("mapped", -1.3, None, None), \
        "an unlink answer was stored on a shop the owner had just mapped"
    assert (summary["skipped_stale"], summary["changed"]) == (1, 0)


def test_an_owner_move_waits_for_an_in_flight_apply_and_then_ends_what_it_stored(client, db_session):
    """PostgreSQL: a result is being applied (the shop's row is locked, the new link not yet committed)
    when the owner moves the shop. The move must wait, then see the link and END it — the link was
    established for the OLD point. Deciding on the snapshot from before the apply would leave the
    shop at the new point still carrying the old point's building."""
    shop = _shop(client, "owner-1", "Duka")
    db_session.rollback()
    link = text("UPDATE shops SET wsp_id = :w, building_identity_status = 'linked' WHERE id = :i")
    params = {"w": WSP_A, "i": shop["id"]}
    move = {"lat": P2[0], "lng": P2[1]}

    if not _postgres(db_session):
        db_session.execute(link, params)
        db_session.commit()
        assert businesses.update_shop_location(db_session, "owner-1", shop["id"], move) is not None
    else:
        from PE.commerce.core import tenancy                                     # OD-27: real roles, see above
        engine = db_session.get_bind()
        out: dict = {}

        def owner_moves():
            session = sessionmaker(bind=engine)()
            tenancy.bind(session, tenancy.principal_scope("owner-1"))
            try:
                out["shop"] = businesses.update_shop_location(session, "owner-1", shop["id"], move) is not None
            except Exception as exc:
                out["error"] = exc
            finally:
                session.close()

        applying = (tenancy.purpose_engine("references") or engine).connect()
        try:
            applying.execute(link, params)                                       # in flight
            worker = threading.Thread(target=owner_moves)
            worker.start()
            worker.join(timeout=1.5)
            assert worker.is_alive(), "the owner's move did not wait for the in-flight apply"
            applying.commit()
            worker.join(timeout=30)
            assert not worker.is_alive()
        finally:
            applying.close()
        assert out == {"shop": True}, out

    row = _row(db_session, shop["id"])
    assert (row.lat, row.lng) == (P2[0], P2[1])
    assert (row.wsp_id, row.building_identity_status) == (None, None), \
        "the shop moved but kept the building of its old point"
    assert row.location_revision == 1
    assert _by_building(client, [WSP_A]) == []


def test_a_failure_while_applying_rolls_every_entry_back(client, db_session, monkeypatch):
    """One transaction: an error on a later entry leaves nothing of the earlier ones."""
    first, second = _shop(client, "owner-1", "A"), _shop(client, "owner-2", "B")
    doc = _twin(bi.export_bundle(db_session)[0])
    before = _everything(db_session)
    real = businesses.duplicate_location
    calls = []

    def failing(db, shop, **kw):
        calls.append(shop.id)
        if len(calls) == 2:
            raise RuntimeError("database went away")
        return real(db, shop, **kw)

    monkeypatch.setattr(businesses, "duplicate_location", failing)
    with pytest.raises(RuntimeError, match="went away"):
        bi.apply_result(db_session, doc)
    assert len(calls) == 2 and _everything(db_session) == before
    monkeypatch.setattr(businesses, "duplicate_location", real)
    assert bi.apply_result(db_session, doc)["changed"] == 2
    assert {first["id"], second["id"]} == {s["shop_id"] for s in _by_building(client, [WSP_A])}


# ----------------------------- CLI -----------------------------

@pytest.fixture
def cli_db(db_session, monkeypatch):
    from PE.commerce.core import database
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return db_session


def test_cli_round_trip_and_a_stale_result_is_reported_not_applied(client, cli_db, tmp_path, capsys):
    shop = _shop(client, "owner-1", "Duka", lat=None)
    cli_db.rollback()
    bundle_path, old_path, new_path = tmp_path / "bundle.json", tmp_path / "old.json", tmp_path / "new.json"
    assert cli.main(["export", "--out", str(bundle_path)]) == 0
    capsys.readouterr()
    old_path.write_text(json.dumps(_twin(json.loads(bundle_path.read_text()))))

    _patch(client, "owner-1", shop["id"], lat=P1[0], lng=P1[1])
    cli_db.rollback()
    assert cli.main(["export", "--out", str(bundle_path)]) == 0
    capsys.readouterr()
    new_path.write_text(json.dumps(_twin(json.loads(bundle_path.read_text()))))
    assert cli.main(["apply", str(new_path)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {"linked": 1}

    # CHANGED 2026-12-05 (Owner requirement, release outcome with stale entries): this apply used to exit 0. A release
    # with an unapplied stale entry is not an unqualified success: status "partial" and exit EXIT_PARTIAL (3).
    assert cli.main(["apply", str(old_path)]) == cli.EXIT_PARTIAL == 3            # nothing of it applied
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert (summary["skipped_stale"], summary["skipped_stale_shop_ids"], summary["changed"]) == (1, [shop["id"]], 0)
    assert (summary["status"], summary["applied_entries"], summary["not_applied_stale"]) == ("partial", 0, 1)
    assert "PARTIAL" in captured.err
    assert _state(cli_db, shop["id"]) == (WSP_A, "linked")

    # an inconsistent document is refused before the database is opened: exit 2, nothing printed on stdout
    bad = json.loads(new_path.read_text())
    bad["results"][0]["status"] = "unlinked"
    (tmp_path / "bad.json").write_text(json.dumps(_seal(bad)))
    assert cli.main(["apply", str(tmp_path / "bad.json")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "refused" in captured.err
    assert _state(cli_db, shop["id"]) == (WSP_A, "linked")


# ----------------------------- the contract with the twin's own code -----------------------------

def test_the_twins_own_code_accepts_the_bundle_and_its_result_applies(client, db_session, monkeypatch):
    """Commerce's bundle → the twin's REAL ``check_bundle`` and ``apply_bundle`` (the code that assembles
    and seals the result document) → commerce's apply. Only the registry decision is replaced — it
    needs the twin database and its footprints (twin/tests/test_identity_references.py covers it there,
    dev/e2e/ws2_identity_e2e.py with every process real)."""
    from PE.twin.identity import references as twin

    linked = _shop(client, "owner-1", "In a building")
    nowhere = _shop(client, "owner-2", "In no footprint", lat=P2[0], lng=P2[1])
    unmapped = _shop(client, "owner-1", "No point", lat=None)
    seen = []

    def link_tx(cur, *, external_id, lon, lat, **kw):
        seen.append(("link", external_id, lon, lat))
        if external_id == nowhere["id"]:
            return {"status": "unresolved", "wsp_id": None, "reason": "the point lies in no active building footprint"}
        return {"status": "linked", "wsp_id": WSP_A, "match_method": twin.BY_POINT}

    def unlink_tx(cur, *, external_id, **kw):
        seen.append(("unlink", external_id))
        return {"status": "not_linked", "wsp_id": None}

    monkeypatch.setattr(twin, "link_tx", link_tx)
    monkeypatch.setattr(twin, "unlink_tx", unlink_tx)
    monkeypatch.setattr(twin, "_guarded", lambda engine, fn: fn(None))
    # the identity's lifecycle status, which the twin reads with every outcome naming a wsp_id (2026-12-05): faked like
    # the rest of the database here — the result Commerce applies carries `asset_status` as the real one does
    monkeypatch.setattr(twin, "_identity_status", lambda cur, wsp_id: "active")

    bundle, _ = bi.export_bundle(db_session)
    wire = json.loads(json.dumps(bundle))                                        # as read from the file
    result = twin.apply_bundle(None, twin.check_bundle(wire))
    assert result["format"] == bi.RESULT_FORMAT and result["bundle_sha256"] == bundle["bundle_sha256"]
    by_id = {r["external_id"]: r for r in result["results"]}
    for ref in bundle["references"]:                                             # the binding is echoed, untouched
        assert (by_id[ref["external_id"]]["action"], by_id[ref["external_id"]]["source_state"]) == \
            (ref["action"], ref["source_state"])
    assert sorted(s[:2] for s in seen) == sorted(
        [("link", linked["id"]), ("link", nowhere["id"]), ("unlink", unmapped["id"])])

    summary = bi.apply_result(db_session, bi.check_result(json.loads(json.dumps(result))))
    assert summary["counts"] == {"linked": 1, "unresolved": 1, "unlinked": 1} and summary["skipped_stale"] == 0
    assert _state(db_session, linked["id"]) == (WSP_A, "linked")
    assert _state(db_session, nowhere["id"]) == (None, "unresolved")
    assert _state(db_session, unmapped["id"]) == (None, "unlinked")
    # the same exchange after the owner placed the unmapped shop: the twin's old result no longer applies to it
    _patch(client, "owner-1", unmapped["id"], lat=P3[0], lng=P3[1])
    again = bi.apply_result(db_session, result)
    assert again["skipped_stale_shop_ids"] == [unmapped["id"]] and again["changed"] == 0
    assert _state(db_session, unmapped["id"]) == (None, None)


def test_no_business_is_ever_touched_by_a_result_stale_or_current(client, db_session):
    alpha = _business(client, "owner-1", trading_name="Alpha", registration_reference="PVT-1")
    a = _shop(client, "owner-1", "A", business_id=alpha["business_id"])
    b = _shop(client, "owner-1", "B", business_id=alpha["business_id"], lat=None)

    def identities():
        db_session.expire_all()
        return (sorted((x.id, x.owner_user_uuid, x.trading_name, x.registration_reference_key, x.origin_seller_id)
                       for x in db_session.query(Business).all()),
                sorted((s.id, s.business_id, s.seller_id) for s in db_session.query(Shop).all()))

    before = identities()
    old, _ = _round(db_session)
    _patch(client, "owner-1", a["id"], unmapped=True)
    _patch(client, "owner-1", b["id"], lat=P2[0], lng=P2[1])
    bi.apply_result(db_session, old)
    _round(db_session)
    assert identities() == before
