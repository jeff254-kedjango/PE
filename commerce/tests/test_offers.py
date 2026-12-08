"""M9 / WP-C9 — offers and the price computation (F-20).

Contract: docs/commerce/shop-operations.md §6 (and §5.8 for the public item, §8 / §9.1 for the basket and order line).

  A. The rule itself (commerce/services/pricing.py) — pure, with stand-in objects: integer arithmetic, the lowest
     candidate wins, at most ONE reduction per line, the tie-breaks, the window, the flash price as a competitor.
  B. The offers of a shop through the API: creation, validation, listing, editing, ending; what a customer sees and
     pays; the price snapshot of an order; branch independence; who may manage offers; the legacy flash sale and
     promo window working alongside.

Runs on SQLite and — with COMMERCE_TEST_DB=postgres — on PostgreSQL as the restricted runtime role under the
production row-level security.
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from PE.commerce.main import app
from PE.commerce.services import pricing

from .governance_support import API, auth, make_client
from .operations_support import (
    add_variant, basket_put, build_world, checkout, create_item, detail_code, ok, variant_ids,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)          # the explicit instant of every pure test
PUBLIC_OFFER_KEYS = {"kind", "name", "percent_off", "amount_off_cents", "ends_at"}


# ============================= A. pure pricing =============================

def _listing(price=10000, *, id="item-1", shop_id="shop-a", flash=None, flash_from=None, flash_until=None):
    return SimpleNamespace(id=id, shop_id=shop_id, price_cents=price, flash_price_cents=flash,
                           flash_started_at=(flash_from or NOW - timedelta(minutes=5)) if flash is not None else None,
                           flash_expires_at=(flash_until or NOW + timedelta(minutes=30)) if flash is not None else None)


def _variant(price, id="variant-1"):
    return SimpleNamespace(id=id, price_cents=price)


def _offer(id="offer-1", *, percent=None, amount=None, shop_id="shop-a", listing_id=None, variant_id=None,
           starts_at=None, ends_at=None, ended_at=None, created_at=None, name=None):
    return SimpleNamespace(
        id=id, shop_id=shop_id, listing_id=listing_id, variant_id=variant_id,
        kind="percent" if percent is not None else "amount", percent_off=percent, amount_off_cents=amount,
        starts_at=starts_at or NOW - timedelta(days=1), ends_at=ends_at or NOW + timedelta(days=1),
        ended_at=ended_at, ended_by="someone" if ended_at is not None else None,
        created_at=created_at or NOW - timedelta(days=2), name=name or f"Offer {id}")


def _price(listing, offers, variant=None, now=NOW) -> pricing.Price:
    return pricing.price_for(listing, variant, offers, now)


def test_no_offer_is_the_list_price():
    p = _price(_listing(9999), [])
    assert (p.list_price_cents, p.unit_price_cents, p.discount_cents) == (9999, 9999, 0)
    assert p.kind is None and p.offer_id is None and p.public_offer() is None
    # the list price of a variant is the VARIANT's price, not the item's
    v = _price(_listing(9999), [], _variant(12345))
    assert (v.list_price_cents, v.unit_price_cents) == (12345, 12345)


def test_percent_offer_takes_the_floor_of_the_reduction():
    # 9999 × 15 / 100 = 1499.85 → 1499 off (the customer never gets a fraction of a cent more)
    assert pricing.discounted(_offer(percent=15), 9999) == 9999 - 1499 == 8500
    assert pricing.discounted(_offer(percent=33), 999) == 999 - 329
    assert pricing.discounted(_offer(percent=10), 10000) == 9000
    assert pricing.discounted(_offer(percent=95), 100) == 5
    assert pricing.discounted(_offer(percent=95), 2) == 1                 # floor(1.9) = 1 off
    # a reduction that rounds down to nothing is not a reduction
    assert pricing.discounted(_offer(percent=50), 1) is None
    assert pricing.discounted(_offer(percent=1), 99) is None
    offer = _offer("o-pct", percent=15, name="Fifteen")
    p = _price(_listing(9999), [offer])
    assert (p.list_price_cents, p.unit_price_cents, p.discount_cents) == (9999, 8500, 1499)
    assert (p.kind, p.offer_id, p.name, p.percent_off, p.amount_off_cents) == ("offer", "o-pct", "Fifteen", 15, None)
    assert p.ends_at == offer.ends_at
    assert all(isinstance(x, int) for x in (p.list_price_cents, p.unit_price_cents, p.discount_cents))


def test_amount_offer_and_an_amount_that_would_leave_less_than_one_cent_is_not_applicable():
    assert pricing.discounted(_offer(amount=2500), 10000) == 7500
    assert pricing.discounted(_offer(amount=9999), 10000) == 1            # 1 cent is still a price
    assert pricing.discounted(_offer(amount=10000), 10000) is None        # amount == price
    assert pricing.discounted(_offer(amount=25000), 10000) is None        # amount > price
    p = _price(_listing(10000), [_offer("o-amt", amount=2500, name="Less 25")])
    assert (p.unit_price_cents, p.kind, p.offer_id, p.percent_off, p.amount_off_cents) == (
        7500, "offer", "o-amt", None, 2500)
    # not applicable → the line is at its list price, with NO offer attached
    too_big = _price(_listing(10000), [_offer(amount=10000)])
    assert (too_big.unit_price_cents, too_big.kind, too_big.public_offer()) == (10000, None, None)
    # … and it does not shadow a smaller offer that is applicable
    p = _price(_listing(10000), [_offer("big", amount=10000), _offer("small", percent=5)])
    assert (p.unit_price_cents, p.offer_id) == (9500, "small")
    # the same shop-wide amount applies to an expensive variant and not to a cheap one
    wide = [_offer("wide", amount=5000)]
    assert _price(_listing(10000), wide, _variant(20000, "big")).unit_price_cents == 15000
    assert _price(_listing(10000), wide, _variant(4000, "small")).unit_price_cents == 4000


def test_the_lowest_candidate_wins_and_offers_never_stack():
    ten, two_thousand, five = _offer("ten", percent=10), _offer("amt", amount=2000), _offer("five", percent=5)
    for order in ([ten, two_thousand, five], [five, ten, two_thousand], [two_thousand, five, ten]):
        p = _price(_listing(10000), order)
        assert (p.unit_price_cents, p.offer_id) == (8000, "amt")          # not 7000, 7200 or 6650: ONE reduction
    assert _price(_listing(10000), [ten, five]).unit_price_cents == 9000  # not 8550
    # which offer is the lower one depends on the price it applies to
    assert _price(_listing(50000), [ten, two_thousand]).offer_id == "ten"  # 45000 < 48000


def test_a_tie_goes_to_the_more_specific_scope_then_the_earliest_then_the_smaller_id():
    listing, variant = _listing(10000), _variant(10000)
    shop = _offer("a-shop", percent=10)
    item = _offer("m-item", amount=1000, listing_id="item-1")
    var = _offer("z-variant", percent=10, listing_id="item-1", variant_id="variant-1")
    # all three bring 10000 to 9000 — the variant offer wins although its id sorts last and it is the newest
    var.created_at = NOW - timedelta(hours=1)
    for order in ([shop, item, var], [var, item, shop], [item, shop, var]):
        assert _price(listing, order, variant).offer_id == "z-variant"
        assert _price(listing, order).offer_id == "m-item"                # the item itself: item, then shop
    assert _price(listing, [shop], variant).offer_id == "a-shop"
    # a LOWER price beats a more specific scope
    assert _price(listing, [_offer("deep-shop", percent=20), var], variant).offer_id == "deep-shop"
    # same scope: the offer created first
    older = _offer("zz-older", percent=10, created_at=NOW - timedelta(days=9))
    newer = _offer("aa-newer", percent=10, created_at=NOW - timedelta(days=3))
    assert _price(listing, [newer, older]).offer_id == "zz-older"
    assert _price(listing, [older, newer]).offer_id == "zz-older"
    # same scope, same creation instant: the smaller id
    same = NOW - timedelta(days=4)
    b, a = _offer("offer-b", percent=10, created_at=same), _offer("offer-a", amount=1000, created_at=same)
    assert _price(listing, [b, a]).offer_id == "offer-a"
    assert _price(listing, [a, b]).offer_id == "offer-a"


def test_an_offer_applies_only_to_its_scope():
    listing, other = _listing(10000, id="item-1"), _listing(10000, id="item-2")
    on_item = _offer("on-item", percent=10, listing_id="item-1")
    on_variant = _offer("on-variant", percent=20, listing_id="item-1", variant_id="variant-1")
    assert _price(listing, [on_item]).unit_price_cents == 9000
    assert _price(other, [on_item]).unit_price_cents == 10000             # another item of the shop
    # an item offer covers every variant of the item
    assert _price(listing, [on_item], _variant(20000, "variant-2")).unit_price_cents == 18000
    # a variant offer covers that variant only — not its siblings, not the item itself, not another item
    assert _price(listing, [on_variant], _variant(20000, "variant-1")).unit_price_cents == 16000
    assert _price(listing, [on_variant], _variant(20000, "variant-2")).unit_price_cents == 20000
    assert _price(listing, [on_variant]).unit_price_cents == 10000
    assert _price(other, [on_variant], _variant(20000, "variant-1")).unit_price_cents == 20000


def test_an_offer_outside_its_window_or_ended_is_ignored():
    listing = _listing(10000)
    future = _offer("future", percent=50, starts_at=NOW + timedelta(seconds=1), ends_at=NOW + timedelta(days=3))
    past = _offer("past", percent=50, starts_at=NOW - timedelta(days=3), ends_at=NOW - timedelta(seconds=1))
    ends_now = _offer("ends-now", percent=50, starts_at=NOW - timedelta(days=3), ends_at=NOW)
    ended = _offer("ended", percent=50, ended_at=NOW - timedelta(minutes=1))
    live = _offer("live", percent=10)
    for dead in (future, past, ends_now, ended):
        assert not pricing.is_live(dead, NOW)
        assert _price(listing, [dead]).unit_price_cents == 10000, dead.id
        assert _price(listing, [dead, live]).offer_id == "live", dead.id
    # starts_at ≤ now < ends_at: the first instant is inside, the last is not
    starts_now = _offer("starts-now", percent=50, starts_at=NOW, ends_at=NOW + timedelta(days=1))
    assert pricing.is_live(starts_now, NOW) and _price(listing, [starts_now]).unit_price_cents == 5000
    assert _price(listing, [future], now=NOW + timedelta(seconds=1)).unit_price_cents == 5000
    assert _price(listing, [live], now=live.ends_at).unit_price_cents == 10000
    # naive timestamps (as SQLite hands them back) are UTC
    naive = _offer("naive", percent=50, starts_at=(NOW - timedelta(hours=1)).replace(tzinfo=None),
                   ends_at=(NOW + timedelta(hours=1)).replace(tzinfo=None),
                   created_at=(NOW - timedelta(days=1)).replace(tzinfo=None))
    assert _price(listing, [naive]).unit_price_cents == 5000
    assert _price(listing, [naive], now=NOW + timedelta(hours=1)).unit_price_cents == 10000
    assert [pricing.offer_state(o, NOW) for o in (future, past, ends_now, ended, live, starts_now)] == [
        "scheduled", "expired", "expired", "ended", "active", "active"]


def test_an_offer_of_another_shop_is_ignored():
    listing = _listing(10000, shop_id="shop-a")
    foreign = _offer("foreign", percent=90, shop_id="shop-b")
    assert _price(listing, [foreign]).unit_price_cents == 10000
    # even when it names this very item / variant
    foreign_item = _offer("foreign-item", percent=90, shop_id="shop-b", listing_id="item-1", variant_id="variant-1")
    assert _price(listing, [foreign_item], _variant(10000)).unit_price_cents == 10000
    p = _price(listing, [foreign, _offer("own", percent=5)])
    assert (p.unit_price_cents, p.offer_id) == (9500, "own")


def test_the_flash_price_competes_with_the_offers_and_never_stacks():
    twenty = _offer("twenty", percent=20)                                  # 10000 → 8000
    forty = _offer("forty", percent=40)                                    # 10000 → 6000
    flash = _listing(10000, flash=7000)
    p = _price(flash, [])
    assert (p.unit_price_cents, p.kind, p.offer_id, p.name) == (7000, "flash_sale", None, "Flash sale")
    assert p.public_offer() == {"kind": "flash_sale", "name": "Flash sale", "percent_off": None,
                                "amount_off_cents": None, "ends_at": flash.flash_expires_at}
    # flash lower than the offer → the flash price, and the offer is NOT applied on top of it (not 5600)
    p = _price(flash, [twenty])
    assert (p.unit_price_cents, p.kind, p.offer_id, p.percent_off) == (7000, "flash_sale", None, None)
    # offer lower than the flash price → the offer, computed on the LIST price (not 4200)
    p = _price(flash, [forty, twenty])
    assert (p.unit_price_cents, p.kind, p.offer_id) == (6000, "offer", "forty")
    # a tie → the flash sale
    p = _price(_listing(10000, flash=8000), [twenty])
    assert (p.unit_price_cents, p.kind) == (8000, "flash_sale")
    # a flash sale is the ITEM's: a variant line never takes it
    v = _price(flash, [twenty], _variant(10000))
    assert (v.unit_price_cents, v.kind, v.offer_id) == (8000, "offer", "twenty")
    assert _price(flash, [], _variant(10000)).unit_price_cents == 10000
    # a closed or not-yet-open flash window is no candidate
    over = _listing(10000, flash=7000, flash_from=NOW - timedelta(hours=2), flash_until=NOW - timedelta(hours=1))
    ahead = _listing(10000, flash=7000, flash_from=NOW + timedelta(hours=1), flash_until=NOW + timedelta(hours=2))
    for closed in (over, ahead):
        assert (_price(closed, []).unit_price_cents, _price(closed, []).kind) == (10000, None)
        assert _price(closed, [twenty]).offer_id == "twenty"
    # a flash "price" that is not below the list price is no reduction
    assert _price(_listing(10000, flash=10000), []).kind is None
    assert _price(_listing(10000, flash=12000), [twenty]).offer_id == "twenty"


def test_the_published_terms_of_a_reduction_carry_no_authorship():
    offer = _offer("o-1", percent=15, name="December 15%")
    offer.created_by = "the-author"
    public = _price(_listing(9999), [offer]).public_offer()
    assert set(public) == PUBLIC_OFFER_KEYS
    assert public == {"kind": "offer", "name": "December 15%", "percent_off": 15, "amount_off_cents": None,
                      "ends_at": offer.ends_at}


# ============================= B. through the API =============================

@pytest.fixture
def client(db_session):
    """The API on the test database. In production every request has its OWN session, closed when the request
    ends (core/database.py get_db) — whatever a refused request left pending in it (the permission engine's
    "allowed" decision row, added before the body / the service refused the write) is discarded with it. The tests
    share ONE session across requests, so the end of a refused request is modelled here: a response ≥ 400 rolls
    the session back. Without it that pending row is flushed by the NEXT request, under another principal."""
    c = make_client(db_session)
    send = c.request

    def request(*args, **kwargs):
        response = send(*args, **kwargs)
        if response.status_code >= 400:
            db_session.rollback()
        return response

    c.request = request
    yield c
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "of")
    w["rice"] = create_item(client, w["manager"], w["a"], "Rice 2kg", price_cents=9999, stock_qty=20)["id"]
    shirt = create_item(client, w["manager"], w["a"], "T-shirt", price_cents=120000, publish=False)
    for name, price, stock in (("S", 110000, 3), ("M", 120000, 4)):
        shirt = add_variant(client, w["manager"], w["a"], shirt["id"], name, price_cents=price, stock_qty=stock)
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/publish", headers=auth(w["manager"])))
    w["shirt"], w["variants"] = shirt["id"], variant_ids(shirt)
    w["bread"] = create_item(client, w["manager"], w["b"], "Bread", price_cents=20000, stock_qty=5)["id"]
    return w


def now() -> datetime:
    return datetime.now(UTC)


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def post_offer(client, who, branch_id, /, **body):
    body.setdefault("name", "Offer")
    body.setdefault("ends_at", now() + timedelta(days=30))
    body = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in body.items()}
    return client.post(f"{API}/shops/{branch_id}/offers", json=body, headers=auth(who))


def make_offer(client, who, branch_id, /, **body) -> dict:
    return ok(post_offer(client, who, branch_id, **body), 201)


def list_offers(client, who, shop_id, **params) -> list[dict]:
    return ok(client.get(f"{API}/shops/{shop_id}/offers", params=params, headers=auth(who)))["offers"]


def patch_offer(client, who, shop_id, offer_id, body):
    body = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in body.items()}
    return client.patch(f"{API}/shops/{shop_id}/offers/{offer_id}", json=body, headers=auth(who))


def end_offer(client, who, shop_id, offer_id):
    return client.post(f"{API}/shops/{shop_id}/offers/{offer_id}/end", headers=auth(who))


def public_item(client, who, listing_id) -> dict:
    return ok(client.get(f"{API}/catalogue/items/{listing_id}", headers=auth(who)))


def shop_items(client, who, shop_id) -> dict:
    page = ok(client.get(f"{API}/shops/{shop_id}/items", headers=auth(who)))
    assert page["shop_id"] == shop_id
    return {item["id"]: item for item in page["items"]}


def prices(item: dict):
    return item["price_cents"], item["effective_price_cents"]


def test_create_offers_of_each_kind_and_scope(client, world):
    w = world
    assert list_offers(client, w["owner"], w["a"]) == []
    ends = now() + timedelta(days=30)
    shop_wide = make_offer(client, w["owner"], w["a"], name="  December   10%  ", kind="percent", percent_off=10,
                           ends_at=ends)
    assert set(shop_wide) == {"id", "shop_id", "name", "kind", "percent_off", "amount_off_cents", "scope",
                              "listing_id", "variant_id", "starts_at", "ends_at", "state", "created_by", "created_at",
                              "ended_by", "ended_at"}
    assert (shop_wide["shop_id"], shop_wide["name"], shop_wide["kind"]) == (w["a"], "December 10%", "percent")
    assert (shop_wide["percent_off"], shop_wide["amount_off_cents"]) == (10, None)
    assert (shop_wide["scope"], shop_wide["listing_id"], shop_wide["variant_id"]) == ("shop", None, None)
    assert shop_wide["state"] == "active" and shop_wide["created_by"] == w["owner"]
    assert shop_wide["ended_by"] is None and shop_wide["ended_at"] is None
    assert instant(shop_wide["ends_at"]) == ends
    assert abs(instant(shop_wide["starts_at"]) - now()) < timedelta(minutes=5)           # default: now
    on_item = make_offer(client, w["manager"], w["a"], name="Rice less 999", kind="amount", amount_off_cents=999,
                         listing_id=w["rice"])
    assert (on_item["kind"], on_item["percent_off"], on_item["amount_off_cents"]) == ("amount", None, 999)
    assert (on_item["scope"], on_item["listing_id"], on_item["variant_id"]) == ("listing", w["rice"], None)
    assert on_item["state"] == "active" and on_item["created_by"] == w["manager"]
    # a variant offer, scheduled: the longest window allowed is 366 days
    starts = now() + timedelta(hours=2)
    on_variant = make_offer(client, w["manager_a"], w["a"], name="M next", kind="percent", percent_off=95,
                            listing_id=w["shirt"], variant_id=w["variants"]["M"], starts_at=starts,
                            ends_at=starts + timedelta(days=366))
    assert (on_variant["scope"], on_variant["listing_id"], on_variant["variant_id"]) == (
        "variant", w["shirt"], w["variants"]["M"])
    assert on_variant["state"] == "scheduled" and instant(on_variant["starts_at"]) == starts
    assert on_variant["created_by"] == w["manager_a"]
    assert len({shop_wide["id"], on_item["id"], on_variant["id"]}) == 3
    # the list: newest first, with a state filter; the offers of branch A are not branch B's
    assert [o["id"] for o in list_offers(client, w["owner"], w["a"])] == [
        on_variant["id"], on_item["id"], shop_wide["id"]]
    assert [o["id"] for o in list_offers(client, w["manager"], w["a"], state="active")] == [
        on_item["id"], shop_wide["id"]]
    assert list_offers(client, w["manager"], w["a"], state="scheduled") == [on_variant]
    assert list_offers(client, w["manager"], w["a"], state="ended") == []
    assert list_offers(client, w["manager"], w["a"], state="expired") == []
    assert list_offers(client, w["owner"], w["b"]) == []
    ended = ok(end_offer(client, w["manager"], w["a"], on_item["id"]))
    assert list_offers(client, w["manager"], w["a"], state="ended") == [ended]
    assert [o["id"] for o in list_offers(client, w["manager"], w["a"], state="active")] == [shop_wide["id"]]


def test_offer_validation(client, world):
    w = world
    who, a = w["manager"], w["a"]

    def refused(**body):
        r = post_offer(client, who, a, **body)
        return r.status_code, detail_code(r)

    # exactly the one value of the kind
    for body in ({"kind": "percent", "amount_off_cents": 500},
                 {"kind": "percent"},
                 {"kind": "percent", "percent_off": 10, "amount_off_cents": 500},
                 {"kind": "amount", "percent_off": 10},
                 {"kind": "amount"},
                 {"kind": "amount", "percent_off": 10, "amount_off_cents": 500}):
        assert refused(**body) == (422, "offer-value-invalid"), body
    # out of range / malformed requests never reach the service
    for body in ({"kind": "percent", "percent_off": 0}, {"kind": "percent", "percent_off": 96},
                 {"kind": "percent", "percent_off": 12.5}, {"kind": "amount", "amount_off_cents": 0},
                 {"kind": "amount", "amount_off_cents": -5}, {"kind": "bogof", "percent_off": 10},
                 {"kind": "percent", "percent_off": 10, "name": ""},
                 {"kind": "percent", "percent_off": 10, "name": "n" * 81},
                 {"kind": "percent", "percent_off": 10, "ends_at": "soon"},
                 {"kind": "percent", "percent_off": 10, "shop_id": w["b"]},
                 {"kind": "percent", "percent_off": 10, "created_by": w["owner"]},
                 {"kind": "percent", "percent_off": 10, "state": "active"}):
        assert refused(**body)[0] == 422, body
    r = client.post(f"{API}/shops/{a}/offers", json={"name": "No end", "kind": "percent", "percent_off": 10},
                    headers=auth(who))
    assert r.status_code == 422                                                          # ends_at is required
    # the window
    t = now()
    for window in ({"starts_at": t + timedelta(days=2), "ends_at": t + timedelta(days=1)},     # ends before it starts
                   {"starts_at": t + timedelta(days=2), "ends_at": t + timedelta(days=2)},     # empty
                   {"ends_at": t - timedelta(days=1)},                                         # in the past
                   {"starts_at": t - timedelta(days=3), "ends_at": t - timedelta(days=1)},     # wholly in the past
                   {"ends_at": t + timedelta(days=367)},                                       # longer than 366 days
                   {"starts_at": t + timedelta(days=10), "ends_at": t + timedelta(days=377)}):
        assert refused(kind="percent", percent_off=10, **window) == (422, "offer-window-invalid"), window
    # the scope: an item / a variant of THIS shop
    assert refused(kind="percent", percent_off=10, listing_id=w["bread"]) == (404, "item-not-found")
    assert refused(kind="percent", percent_off=10, listing_id=uuid.uuid4().hex) == (404, "item-not-found")
    assert refused(kind="percent", percent_off=10, listing_id=w["rice"], variant_id=uuid.uuid4().hex) == (
        404, "variant-not-found")
    assert refused(kind="percent", percent_off=10, listing_id=w["rice"], variant_id=w["variants"]["M"]) == (
        404, "variant-not-found")                                                        # a variant of another item
    assert refused(kind="percent", percent_off=10, variant_id=w["variants"]["M"])[0] == 422   # a variant needs its item
    # nothing was created, and no price moved
    assert list_offers(client, w["owner"], a) == []
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 9999)


def test_edit_and_end_an_offer(client, world):
    w = world
    a = w["a"]
    offer = make_offer(client, w["owner"], a, name="Rice week", kind="percent", percent_off=15, listing_id=w["rice"])
    renamed = ok(patch_offer(client, w["manager"], a, offer["id"], {"name": "  Rice   fortnight "}))
    assert renamed["name"] == "Rice fortnight"
    assert {k: v for k, v in renamed.items() if k != "name"} == {k: v for k, v in offer.items() if k != "name"}
    longer = now() + timedelta(days=60)
    extended = ok(patch_offer(client, w["manager_a"], a, offer["id"], {"ends_at": longer}))
    assert instant(extended["ends_at"]) == longer and extended["state"] == "active"
    assert extended["starts_at"] == offer["starts_at"] and extended["name"] == "Rice fortnight"
    assert extended["created_by"] == w["owner"]                                          # authorship is the creator's
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 8500)
    # moving the start into the future makes it scheduled: it stops applying
    later = now() + timedelta(days=1)
    scheduled = ok(patch_offer(client, w["manager"], a, offer["id"], {"starts_at": later}))
    assert scheduled["state"] == "scheduled" and instant(scheduled["starts_at"]) == later
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 9999)
    back = ok(patch_offer(client, w["manager"], a, offer["id"], {"starts_at": now() - timedelta(minutes=1)}))
    assert back["state"] == "active"
    # the value and the scope are immutable; unknown fields and an empty body are refused
    for body in ({"percent_off": 50}, {"amount_off_cents": 100}, {"kind": "amount"}, {"listing_id": w["shirt"]},
                 {"variant_id": w["variants"]["M"]}, {"name": "x", "percent_off": 50}, {"state": "ended"},
                 {"shop_id": w["b"]}, {}, {"name": ""}):
        assert patch_offer(client, w["manager"], a, offer["id"], body).status_code == 422, body
    for window in ({"ends_at": now() - timedelta(days=2)},                              # before its start
                   {"starts_at": now() + timedelta(days=90)},                           # after its end
                   {"ends_at": now() + timedelta(days=400)}):                           # longer than 366 days
        r = patch_offer(client, w["manager"], a, offer["id"], window)
        assert (r.status_code, detail_code(r)) == (422, "offer-window-invalid"), window
    current = list_offers(client, w["owner"], a)
    assert len(current) == 1 and current[0] == back and current[0]["percent_off"] == 15
    # an offer is addressed through its own shop
    r = patch_offer(client, w["owner"], w["b"], offer["id"], {"name": "From B"})
    assert (r.status_code, detail_code(r)) == (404, "offer-not-found")
    r = end_offer(client, w["owner"], w["b"], offer["id"])
    assert (r.status_code, detail_code(r)) == (404, "offer-not-found")
    r = patch_offer(client, w["owner"], a, uuid.uuid4().hex, {"name": "Nothing"})
    assert (r.status_code, detail_code(r)) == (404, "offer-not-found")
    r = end_offer(client, w["owner"], a, uuid.uuid4().hex)
    assert (r.status_code, detail_code(r)) == (404, "offer-not-found")
    # ending it
    ended = ok(end_offer(client, w["manager_a"], a, offer["id"]))
    assert ended["state"] == "ended" and ended["ended_by"] == w["manager_a"]
    assert abs(instant(ended["ended_at"]) - now()) < timedelta(minutes=5)
    assert ended["created_by"] == w["owner"] and ended["name"] == "Rice fortnight"
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 9999)
    r = end_offer(client, w["owner"], a, offer["id"])
    assert (r.status_code, detail_code(r)) == (409, "offer-ended")
    for body in ({"name": "Again"}, {"ends_at": now() + timedelta(days=90)}):
        r = patch_offer(client, w["owner"], a, offer["id"], body)
        assert (r.status_code, detail_code(r)) == (409, "offer-ended"), body
    assert list_offers(client, w["owner"], a) == [ended]


def test_the_public_item_shows_the_price_a_customer_pays(client, world):
    w = world
    who = w["customer"]
    s, m = w["variants"]["S"], w["variants"]["M"]
    rice = public_item(client, who, w["rice"])
    assert prices(rice) == (9999, 9999) and rice["offer"] is None
    wide = make_offer(client, w["manager"], w["a"], name="December 15%", kind="percent", percent_off=15)
    rice = public_item(client, who, w["rice"])
    assert prices(rice) == (9999, 8500)                                    # 9999 − floor(1499.85)
    assert set(rice["offer"]) == PUBLIC_OFFER_KEYS                         # no id, no created_by, no scope
    assert {k: v for k, v in rice["offer"].items() if k != "ends_at"} == {
        "kind": "offer", "name": "December 15%", "percent_off": 15, "amount_off_cents": None}
    assert instant(rice["offer"]["ends_at"]) == instant(wide["ends_at"])
    assert w["owner"] not in str(rice) and w["manager"] not in str(rice) and wide["id"] not in str(rice)
    # every variant at its own price
    shirt = public_item(client, who, w["shirt"])
    by_id = {v["id"]: v for v in shirt["variants"]}
    assert prices(shirt) == (120000, 102000)
    assert prices(by_id[s]) == (110000, 93500) and prices(by_id[m]) == (120000, 102000)
    assert by_id[s]["offer"] == by_id[m]["offer"] == rice["offer"]
    # the shop's public list says the same
    listed = shop_items(client, who, w["a"])
    assert listed[w["rice"]] == rice and listed[w["shirt"]] == shirt
    # a shop-wide offer of branch A is not branch B's
    bread = public_item(client, who, w["bread"])
    assert prices(bread) == (20000, 20000) and bread["offer"] is None
    assert shop_items(client, who, w["b"])[w["bread"]] == bread
    # a variant offer that is lower replaces the shop-wide one on THAT variant only — they do not stack
    on_m = make_offer(client, w["manager"], w["a"], name="M less 300", kind="amount", amount_off_cents=30000,
                      listing_id=w["shirt"], variant_id=m)
    by_id = {v["id"]: v for v in public_item(client, who, w["shirt"])["variants"]}
    assert prices(by_id[m]) == (120000, 90000)                             # not 72000 (stacked), not 76500
    assert {k: v for k, v in by_id[m]["offer"].items() if k != "ends_at"} == {
        "kind": "offer", "name": "M less 300", "percent_off": None, "amount_off_cents": 30000}
    assert prices(by_id[s]) == (110000, 93500) and by_id[s]["offer"]["name"] == "December 15%"
    assert prices(public_item(client, who, w["shirt"])) == (120000, 102000)       # the item itself: shop-wide only
    # a scheduled offer, however deep, does not apply yet
    scheduled = make_offer(client, w["manager"], w["a"], name="Half price soon", kind="percent", percent_off=50,
                           listing_id=w["rice"], starts_at=now() + timedelta(days=1),
                           ends_at=now() + timedelta(days=8))
    assert scheduled["state"] == "scheduled"
    assert public_item(client, who, w["rice"]) == rice
    # an amount offer at least as large as the price is not applicable to that line (and hides nothing)
    make_offer(client, w["manager"], w["a"], name="Too much", kind="amount", amount_off_cents=9999,
               listing_id=w["rice"])
    assert public_item(client, who, w["rice"]) == rice
    # ending the shop-wide offer: list prices again, except where another live offer applies
    ok(end_offer(client, w["manager"], w["a"], wide["id"]))
    rice = public_item(client, who, w["rice"])
    assert prices(rice) == (9999, 9999) and rice["offer"] is None
    by_id = {v["id"]: v for v in public_item(client, who, w["shirt"])["variants"]}
    assert prices(by_id[s]) == (110000, 110000) and by_id[s]["offer"] is None
    assert prices(by_id[m]) == (120000, 90000) and by_id[m]["offer"]["name"] == on_m["name"]
    assert shop_items(client, who, w["a"])[w["rice"]] == rice


def test_basket_and_order_lines_carry_the_discounted_price_and_the_order_keeps_it(client, world):
    w = world
    who = w["customer"]
    m = w["variants"]["M"]
    wide = make_offer(client, w["manager"], w["a"], name="Shop 10%", kind="percent", percent_off=10)
    # on the rice both offers give 9000 (9999 − 999): the tie goes to the more specific one, the item's
    on_rice = make_offer(client, w["manager"], w["a"], name="Rice less 999", kind="amount", amount_off_cents=999,
                         listing_id=w["rice"])
    basket_put(client, who, w["a"], w["rice"], 2)
    basket = basket_put(client, who, w["a"], w["shirt"], 1, m)
    lines = {(ln["listing_id"], ln["variant_id"]): ln for ln in basket["lines"]}
    rice, shirt = lines[(w["rice"], None)], lines[(w["shirt"], m)]
    assert (rice["list_price_cents"], rice["unit_price_cents"], rice["line_total_cents"]) == (9999, 9000, 18000)
    assert set(rice["offer"]) == PUBLIC_OFFER_KEYS
    assert (rice["offer"]["kind"], rice["offer"]["name"], rice["offer"]["amount_off_cents"]) == (
        "offer", "Rice less 999", 999)
    assert (shirt["list_price_cents"], shirt["unit_price_cents"], shirt["line_total_cents"]) == (
        120000, 108000, 108000)
    assert (shirt["offer"]["name"], shirt["offer"]["percent_off"]) == ("Shop 10%", 10)
    assert (basket["subtotal_cents"], basket["discount_cents"], basket["total_cents"]) == (
        2 * 9999 + 120000, 2 * 999 + 12000, 18000 + 108000)
    # the branch B basket of the same customer is priced without branch A's shop-wide offer
    in_b = basket_put(client, who, w["b"], w["bread"], 1)
    assert (in_b["lines"][0]["unit_price_cents"], in_b["lines"][0]["offer"], in_b["discount_cents"]) == (
        20000, None, 0)
    order = checkout(client, who, w["a"]).json()
    lines = {(ln["listing_id"], ln["variant_id"]): ln for ln in order["lines"]}
    rice, shirt = lines[(w["rice"], None)], lines[(w["shirt"], m)]
    assert (rice["quantity"], rice["list_price_cents"], rice["unit_price_cents"], rice["discount_cents"],
            rice["line_total_cents"]) == (2, 9999, 9000, 999, 18000)
    assert rice["offer"] == {"kind": "offer", "id": on_rice["id"], "name": "Rice less 999"}
    assert (shirt["quantity"], shirt["list_price_cents"], shirt["unit_price_cents"], shirt["discount_cents"],
            shirt["line_total_cents"]) == (1, 120000, 108000, 12000, 108000)
    assert shirt["offer"] == {"kind": "offer", "id": wide["id"], "name": "Shop 10%"}
    assert (order["subtotal_cents"], order["discount_cents"], order["total_cents"]) == (139998, 13998, 126000)
    # both offers are ended and one is renamed-by-replacement: the order is exactly what it was
    ok(end_offer(client, w["manager"], w["a"], wide["id"]))
    ok(end_offer(client, w["manager"], w["a"], on_rice["id"]))
    make_offer(client, w["manager"], w["a"], name="Rice 50%", kind="percent", percent_off=50, listing_id=w["rice"])
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(who))) == order
    seen_by_shop = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{order['id']}", headers=auth(w["manager"])))
    assert seen_by_shop["lines"] == order["lines"] and seen_by_shop["total_cents"] == 126000
    # a NEW basket is priced by what applies now
    again = basket_put(client, who, w["a"], w["rice"], 1)
    assert (again["lines"][0]["list_price_cents"], again["lines"][0]["unit_price_cents"]) == (9999, 5000)
    assert again["lines"][0]["offer"]["name"] == "Rice 50%"
    shirt_now = basket_put(client, who, w["a"], w["shirt"], 1, m)
    line = next(ln for ln in shirt_now["lines"] if ln["variant_id"] == m)
    assert (line["unit_price_cents"], line["offer"]) == (120000, None)


def test_who_may_manage_offers(client, world):
    w = world
    a = w["a"]
    offer = make_offer(client, w["owner"], a, name="Owner's", kind="percent", percent_off=10)

    def attempts(who):
        return [post_offer(client, who, a, kind="percent", percent_off=90),
                patch_offer(client, who, a, offer["id"], {"name": "Taken over"}),
                end_offer(client, who, a, offer["id"])]

    # Staff of the shop: every Staff bundle is empty under the production safe minimum
    assert [(r.status_code, detail_code(r)) for r in attempts(w["staff_a"])] == [(403, "permission-denied")] * 3
    # not a member of the shop: the uniform 404 — a stranger, a customer, the Manager of ANOTHER branch
    for who in (w["outsider"], w["customer"], w["manager_b"]):
        assert [(r.status_code, detail_code(r)) for r in attempts(who)] == [(404, "not-found")] * 3, who
        r = client.get(f"{API}/shops/{a}/offers", headers=auth(who))
        assert (r.status_code, detail_code(r)) == (404, "not-found"), who
    assert post_offer(client, w["owner"], "no-such-shop", kind="percent", percent_off=10).status_code == 404
    assert client.post(f"{API}/shops/{a}/offers", json={"name": "x", "kind": "percent", "percent_off": 10,
                                                        "ends_at": (now() + timedelta(days=1)).isoformat()}
                       ).status_code == 401
    # nothing changed
    assert list_offers(client, w["owner"], a) == [offer]
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 9000)
    # the Manager of branch B manages B's offers — and only B's
    in_b = make_offer(client, w["manager_b"], w["b"], name="B's", kind="amount", amount_off_cents=5000)
    assert in_b["shop_id"] == w["b"] and in_b["created_by"] == w["manager_b"]
    assert prices(public_item(client, w["customer"], w["bread"])) == (20000, 15000)
    assert prices(public_item(client, w["customer"], w["rice"])) == (9999, 9000)         # A is not touched by B
    r = post_offer(client, w["manager_b"], w["b"], kind="percent", percent_off=10, listing_id=w["rice"])
    assert (r.status_code, detail_code(r)) == (404, "item-not-found")                    # an item of branch A
    r = patch_offer(client, w["manager_a"], w["b"], in_b["id"], {"name": "Not mine"})
    assert (r.status_code, detail_code(r)) == (404, "not-found")
    # the Manager of branch A, the business-wide Manager and the Owner manage A
    assert ok(patch_offer(client, w["manager_a"], a, offer["id"], {"name": "Renamed by A"}))["name"] == "Renamed by A"
    assert make_offer(client, w["manager"], a, kind="percent", percent_off=5)["created_by"] == w["manager"]
    assert ok(end_offer(client, w["manager_a"], a, offer["id"]))["ended_by"] == w["manager_a"]


def test_legacy_flash_sale_and_promo_work_alongside_offers(client, world):
    w = world
    who = w["customer"]
    # a listing created through the LEGACY seller route by the Owner, with a flash sale launched through the legacy
    # route (no comparable supply here, so the reference is the listing's own price: 7000 is a real discount)
    legacy = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                            json={"title": "Legacy kettle", "price_cents": 10000, "stock_qty": 6}), 201)
    kettle = legacy["id"]
    assert prices(public_item(client, who, kettle)) == (10000, 10000)
    flashed = ok(client.post(f"{API}/listings/{kettle}/flash-sale", headers=auth(w["owner"]),
                             json={"flash_price_cents": 7000, "duration_seconds": 3600}))
    assert flashed["price_cents"] == 10000                                 # the normal price is left untouched
    item = public_item(client, who, kettle)
    assert prices(item) == (10000, 7000)
    assert set(item["offer"]) == PUBLIC_OFFER_KEYS
    assert (item["offer"]["kind"], item["offer"]["percent_off"], item["offer"]["amount_off_cents"]) == (
        "flash_sale", None, None)
    assert timedelta(minutes=50) < instant(item["offer"]["ends_at"]) - now() <= timedelta(hours=1)
    assert shop_items(client, who, w["a"])[kettle] == item
    # an offer that is not as low as the flash price: the flash price applies — and only it (not 5600)
    twenty = make_offer(client, w["manager"], w["a"], name="Kettle 20%", kind="percent", percent_off=20,
                        listing_id=kettle)
    item = public_item(client, who, kettle)
    assert prices(item) == (10000, 7000) and item["offer"]["kind"] == "flash_sale"
    line = basket_put(client, who, w["a"], kettle, 1)["lines"][0]
    assert (line["list_price_cents"], line["unit_price_cents"], line["offer"]["kind"]) == (10000, 7000, "flash_sale")
    # a lower offer: the offer applies, on the LIST price — and only it (not 4200)
    forty = make_offer(client, w["manager"], w["a"], name="Kettle 40%", kind="percent", percent_off=40,
                       listing_id=kettle)
    item = public_item(client, who, kettle)
    assert prices(item) == (10000, 6000)
    assert (item["offer"]["kind"], item["offer"]["name"], item["offer"]["percent_off"]) == ("offer", "Kettle 40%", 40)
    line = basket_put(client, who, w["a"], kettle, 2)["lines"][0]
    assert (line["unit_price_cents"], line["line_total_cents"], line["offer"]["kind"]) == (6000, 12000, "offer")
    # the flash sale is unchanged by all this: it is still on the nationwide flash slate at its own price
    slate = ok(client.get(f"{API}/flash-sales", headers=auth(who)))["items"]
    assert [(i["id"], i["flash_price_cents"]) for i in slate] == [(kettle, 7000)]
    # the order line snapshots whichever reduction applied
    ok(end_offer(client, w["manager"], w["a"], forty["id"]))
    order = checkout(client, who, w["a"]).json()
    line = order["lines"][0]
    assert (line["list_price_cents"], line["unit_price_cents"], line["discount_cents"], line["line_total_cents"]) == (
        10000, 7000, 3000, 14000)
    assert line["offer"]["kind"] == "flash_sale"
    # the flash sale is cleared through the legacy route: the remaining offer applies, the order keeps its price
    ok(client.delete(f"{API}/listings/{kettle}/flash-sale", headers=auth(w["owner"])))
    item = public_item(client, who, kettle)
    assert prices(item) == (10000, 8000) and item["offer"]["name"] == twenty["name"]
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(who))) == order
    # a promo ("selling now") window changes reach, never the price
    promoted = ok(client.post(f"{API}/listings/{kettle}/promote", headers=auth(w["owner"]),
                              json={"mode": "evergreen", "duration_seconds": 3600}))
    assert promoted["promo_mode"] == "evergreen" and promoted["price_cents"] == 10000
    assert public_item(client, who, kettle) == item
    # an item with variants never takes a flash price; a legacy listing of the catalogue item kind takes offers
    assert prices(public_item(client, who, w["rice"])) == (9999, 9999)
