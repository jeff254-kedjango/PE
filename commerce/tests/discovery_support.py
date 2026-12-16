"""Shared world of the M11 / WP-C11 discovery suites (test_discovery_contract.py, test_discovery_public_fields.py,
test_area_filters.py) — SYNTHETIC TEST FIXTURE: every business, shop, product, building identity and rating here is
made up for an isolated, disposable test database. The building identities are canonical-FORM test identifiers (they
name no real building); the twin result that links shops to them is built exactly as the twin writes one and applied
through the production path (services/building_identity.apply_result) — never by writing ``wsp_id`` from a request.

Everything else is driven through the API by the persons themselves (real RS256 tokens: the acting person is the
token ``sub``): the Owners register businesses and shops, publish catalogue items; customers buy (legacy settled
orders, the existing verified-purchase path) and review.
"""
from __future__ import annotations

import hashlib
import json

from PE.commerce.models.seller import Shop
from PE.commerce.services import building_identity as bi
from PE.commerce.services import reverse_geocode

from .governance_support import API, auth, business, idem
from .operations_support import create_item, ok

# SYNTHETIC canonical-form building identities (test only — no real building)
WSP_ONE = "wsp:building:01J0C11TEST0000000000000A1"
WSP_THREE = "wsp:building:01J0C11TEST0000000000000B3"
WSP_EIGHT = "wsp:building:01J0C11TEST0000000000000C8"
WSP_EMPTY = "wsp:building:01J0C11TEST0000000000000D0"      # a building no shop is linked to
WSP_REVIEW = "wsp:building:01J0C11TEST0000000000000E9"     # the building of a shop whose link is NOT 'linked'

# Points: Kilimani (inside the Kilimani rectangle only), Westlands, the CBD (services/reverse_geocode.py seeds)
KILIMANI = (-1.2900, 36.7850)
KILIMANI_2 = (-1.2950, 36.7900)
WESTLANDS = (-1.2600, 36.8050)
CBD = (-1.2860, 36.8250)
# a SYNTHETIC street centreline through both Kilimani points (west → east): KILIMANI on its first leg, KILIMANI_2 on its
# third (lng,lat;… as the contract takes it)
STREET_LINE = "36.7800,-1.2900;36.7870,-1.2900;36.7900,-1.2950;36.7950,-1.2950"

# Distinctive private values that must never reach a public response
LEGAL = "C11 Private Legal Holdings Ltd"
REGISTRATION = "REG-C11-PRIVATE-77"
ITEM_PRICE = 12345                    # two settled sales of it → revenue 24690 (a WeeStock figure)
REVENUE = 2 * ITEM_PRICE
STOCK = 7321                          # a distinctive stock quantity (never public)


def twin_result(entries) -> dict:
    """A ``pe-identity-reference-result/1`` as the twin writes it (twin/identity/references.py)."""
    results = [{"action": "link", "wsp_id": None, **e} for e in entries]
    for r in results:
        r.setdefault("source_state", "unmapped:0" if r["action"] == "unlink" else "mapped:0")
    doc = {"format": "pe-identity-reference-result/1", "bundle_sha256": "0" * 64, "source_id": "commerce.shop",
           "source_version": "UNKNOWN", "producer": "commerce", "dry_run": False, "replace": False,
           "references": len(results), "counts": {}, "changed": 0, "results": results}
    body = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    doc["result_sha256"] = hashlib.sha256(body).hexdigest()
    return doc


def link(db, links: dict, status: str = "linked") -> dict:
    """Apply a twin result for {shop_id: wsp_id} (``status`` as the twin answered)."""
    return bi.apply_result(db, twin_result(
        [{"external_id": sid, "status": status, "wsp_id": wsp if status in ("linked", "conflict") else None}
         for sid, wsp in links.items()]))


def new_shop(client, owner: str, name: str, business_id: str, *, at=KILIMANI, category=None, **extra) -> str:
    body = {"name": name, "display_name": f"storefront of {name}", "business_id": business_id,
            "description": f"published description of {name}", **extra}
    if at is not None:
        body.update(lat=at[0], lng=at[1])
    if category is not None:
        body["category"] = category
    r = client.post(f"{API}/shops", json=body, headers=auth(owner))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def build_market(client, db_session) -> dict:
    """Three businesses of two owners:

    * Kilimani Meats (owner c11-own-1, with a legal name and a registration reference): butcheries — one in WSP_ONE,
      two in WSP_THREE, three in WSP_EIGHT, a Westlands branch NOT linked to any building, and one with no point;
    * Kilimani Bakes (owner c11-own-1, a second business of the same person): a bakery in WSP_THREE, two bakeries in
      WSP_EIGHT;
    * CBD Pharma (owner c11-own-2): a pharmacy in WSP_EIGHT, a butchery in the CBD (not linked), and a shop whose
      twin answer was ``conflict`` for WSP_REVIEW (so it is in NO building).

    So WSP_ONE holds 1 shop, WSP_THREE 3 (two businesses), WSP_EIGHT 8 (three businesses, two owners), WSP_EMPTY 0.
    """
    reverse_geocode.ensure_seeded(db_session)
    w: dict = {"own1": "c11-own-1", "own2": "c11-own-2", "buyer": "c11-buyer", "buyer2": "c11-buyer-2",
               "visitor": "c11-visitor"}
    w["meats"] = business(client, w["own1"], "Kilimani Meats", legal_name=LEGAL,
                          registration_reference=REGISTRATION)["business_id"]
    w["bakes"] = business(client, w["own1"], "Kilimani Bakes")["business_id"]
    w["pharma"] = business(client, w["own2"], "CBD Pharma")["business_id"]
    s = {}
    s["m1"] = new_shop(client, w["own1"], "Meats One", w["meats"], at=KILIMANI, category="butchery")
    s["m3a"] = new_shop(client, w["own1"], "Meats Three A", w["meats"], at=KILIMANI_2, category="butchery",
                        floor="G", unit="1")
    s["m3b"] = new_shop(client, w["own1"], "Meats Three B", w["meats"], at=KILIMANI_2, category="butchery",
                        floor="1", unit="7")
    s["b3"] = new_shop(client, w["own1"], "Bakes Three", w["bakes"], at=KILIMANI_2, category="bakery")
    for i in range(3):
        s[f"m8{i}"] = new_shop(client, w["own1"], f"Meats Eight {i}", w["meats"], at=CBD, category="butchery",
                               floor=str(i), unit="A")
    for i in range(2):
        s[f"b8{i}"] = new_shop(client, w["own1"], f"Bakes Eight {i}", w["bakes"], at=CBD, category="bakery",
                               floor=str(i), unit="B")
    s["p8"] = new_shop(client, w["own2"], "Pharma Eight", w["pharma"], at=CBD, category="pharmacy")
    s["p8b"] = new_shop(client, w["own2"], "Pharma Eight Annex", w["pharma"], at=CBD, category="pharmacy",
                        floor="2", unit="C")
    s["mw"] = new_shop(client, w["own1"], "Meats Westlands", w["meats"], at=WESTLANDS, category="butchery")
    s["mnone"] = new_shop(client, w["own1"], "Meats Delivery Only", w["meats"], at=None, category="butchery")
    s["pcbd"] = new_shop(client, w["own2"], "CBD Butchery", w["pharma"], at=CBD, category="butchery")
    s["pconf"] = new_shop(client, w["own2"], "Pharma Disputed", w["pharma"], at=CBD, category="pharmacy")
    w["shops"] = s
    eight = [s[k] for k in ("m80", "m81", "m82", "b80", "b81", "p8", "p8b")]
    # one more shop of a THIRD party in WSP_EIGHT: the CBD Butchery's sister — so WSP_EIGHT holds 8
    s["p8c"] = new_shop(client, w["own2"], "Pharma Eight Kiosk", w["pharma"], at=CBD, category="pharmacy",
                        floor="3", unit="D")
    eight.append(s["p8c"])
    summary = link(db_session, {s["m1"]: WSP_ONE, s["m3a"]: WSP_THREE, s["m3b"]: WSP_THREE, s["b3"]: WSP_THREE,
                                **{sid: WSP_EIGHT for sid in eight}})
    assert summary["counts"] == {"linked": 12}, summary
    assert link(db_session, {s["pconf"]: WSP_REVIEW}, status="conflict")["counts"] == {"conflict": 1}
    w["eight"], w["three"], w["one"] = eight, [s["m3a"], s["m3b"], s["b3"]], [s["m1"]]
    w["seller1"] = db_session.query(Shop.seller_id).filter(Shop.id == s["m1"]).scalar()
    w["seller2"] = db_session.query(Shop.seller_id).filter(Shop.id == s["p8"]).scalar()
    db_session.rollback()

    # the catalogue (published items, product categories) — through the M9 catalogue routes
    w["steak"] = create_item(client, w["own1"], s["m1"], "Sirloin steak", price_cents=ITEM_PRICE, stock_qty=STOCK,
                             product_category="meat-fish", description="grass fed")["id"]
    w["mince"] = create_item(client, w["own1"], s["mw"], "Beef mince", price_cents=800, stock_qty=5,
                             product_category="meat-fish")["id"]
    w["bread"] = create_item(client, w["own1"], s["b3"], "Sourdough loaf", price_cents=450, stock_qty=9,
                             product_category="bakery-goods")["id"]
    w["draft"] = create_item(client, w["own1"], s["m1"], "Secret draft cut", price_cents=999, stock_qty=3,
                             product_category="meat-fish", publish=False)["id"]
    w["empty"] = create_item(client, w["own1"], s["m3a"], "Sold out ribs", price_cents=700, stock_qty=0,
                             product_category="meat-fish")["id"]
    w["pills"] = create_item(client, w["own2"], s["pcbd"], "Paracetamol", price_cents=200, stock_qty=40,
                             product_category="health")["id"]

    # verified purchases (the existing settled-order path, stub rail) and their reviews
    for n, buyer in enumerate((w["buyer"], w["buyer2"])):
        r = client.post(f"{API}/orders", json={"listing_id": w["steak"]}, headers={**auth(buyer), **idem(f"c11-o{n}")})
        assert r.status_code == 201, r.text
        oid = r.json()["id"]
        r = client.post(f"{API}/orders/{oid}/settle", headers={**auth(buyer), **idem(f"c11-s{n}")})
        assert r.status_code == 200 and r.json()["status"] == "SETTLED", r.text
        ok(client.post(f"{API}/orders/{oid}/review", json={"rating": 5 - n, "body": "genuine"}, headers=auth(buyer)),
           201)
    # a review by a documented SYNTHETIC demo buyer (scripts/seed_weesstock_credit.py prefix): never counted
    demo = "demo-weesstock-buyer-c11"
    r = client.post(f"{API}/orders", json={"listing_id": w["steak"]}, headers={**auth(demo), **idem("c11-demo")})
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    r = client.post(f"{API}/orders/{oid}/settle", headers={**auth(demo), **idem("c11-demo-s")})
    assert r.status_code == 200, r.text
    ok(client.post(f"{API}/orders/{oid}/review", json={"rating": 1, "body": "synthetic"}, headers=auth(demo)), 201)
    # the owner consents to the WeeStock market: its figures become public THERE (OD-25 pinned exception) — never in
    # discovery
    ok(client.post(f"{API}/weesstock/me/listing", json={"listed": True}, headers=auth(w["own1"])))
    return w


def get(client, path: str, who: str = "c11-visitor", **params):
    return client.get(f"{API}{path}", params=params or None, headers=auth(who))


def by_id(cards) -> dict:
    return {c["shop_id"]: c for c in cards}
