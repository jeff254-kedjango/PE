"""M9 / WP-C9 — the catalogue workflow draft → published → withdrawn (F-21). AC-C9-3: a draft product is invisible
in EVERY public response; publishing makes it visible.

"Every public response" is enumerated, not sampled: every route that declares ``discovery`` (the framework's own
route iterator — a discovery route added later is swept or the suite fails), plus every customer (``self``) route
that names or lists a listing. The draft is searched for by its id AND by a unique title, description and media name.
The same sweep is repeated for a WITHDRAWN item. Enforced by the server's queries on both engines, and for drafts
additionally by PostgreSQL row-level security (tests/test_operations_isolation_postgres.py).
"""
import pytest

from PE.commerce.main import app
from PE.commerce.models.listing import Listing

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    NEAR, add_variant, build_world, create_item, detail_code, ok, sweep_discovery, sweep_queries,
)

MARKER = "Kikoi-Zanzibari-M9"
DESCRIPTION = "handwoven-draft-description-M9"
MEDIA = "/uploads/draft-photo-m9.jpg"
HANDLE = "m9-publishing-shop"
# discovery routes that answer 404 for a listing that is not public (they name ONE listing)
NAMES_ONE_LISTING = {"/api/v1/listings/{listing_id}/comments", "/api/v1/catalogue/items/{listing_id}"}
# discovery routes where a published, in-stock item of the shop MUST appear
MUST_SHOW = {"/api/v1/feed", "/api/v1/search", "/api/v1/sellers/{seller_id}/storefront",
             "/api/v1/shops/@{handle}/storefront", "/api/v1/shops/{shop_id}/items",
             "/api/v1/catalogue/items/{listing_id}"}


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client, db_session):
    w = build_world(client, "pub")
    ok(client.patch(f"{API}/shops/{w['a']}/handle", json={"handle": HANDLE}, headers=auth(w["owner"])))
    ok(client.post(f"{API}/weesstock/me/listing", json={"listed": True}, headers=auth(w["owner"])))   # consents
    # a published neighbour, so that the public lanes are not empty for trivial reasons
    w["neighbour"] = create_item(client, w["manager"], w["a"], "Published neighbour", price_cents=5000,
                                 stock_qty=5)["id"]
    w["draft"] = create_item(client, w["manager_a"], w["a"], MARKER, price_cents=70000, stock_qty=4, publish=False,
                             description=DESCRIPTION, media_urls=[MEDIA], product_category="clothing")
    w["seller_id"] = db_session.query(Listing.seller_id).filter(Listing.id == w["draft"]["id"]).scalar()
    db_session.rollback()
    return w


def _sweep(client, who, w) -> dict:
    """{route template: response} of EVERY discovery route, aimed at the shop and the item under test."""
    values = {"shop_id": w["a"], "listing_id": w["draft"]["id"], "seller_id": w["seller_id"], "handle": HANDLE}
    # (the search term is a WORD of the title, not the marker itself: the search response echoes its query)
    return sweep_discovery(client, who, values, sweep_queries("zanzibari", HANDLE))


def _needles(w) -> list[str]:
    return [w["draft"]["id"], MARKER, DESCRIPTION, MEDIA.rsplit("/", 1)[1]]


def _assert_invisible(client, w, state: str):
    """No public or customer response shows the item, to anybody outside the shop."""
    for who in (w["customer"], w["outsider"], w["manager_b"]):               # (B's Manager is nobody in branch A)
        for template, response in _sweep(client, who, w).items():
            where = f"{state}: {who} {template} -> {response.status_code}"
            if template in NAMES_ONE_LISTING:
                assert response.status_code == 404, where
            else:
                assert response.status_code == 200, f"{where} {response.text[:200]}"
            leaked = [n for n in _needles(w) if n in response.text]
            assert not leaked, f"{where}: carries {leaked}"
    listing_id, c = w["draft"]["id"], w["customer"]
    # customer actions that name the listing: it does not exist for them
    assert client.post(f"{API}/listings/{listing_id}/save", headers=auth(c)).status_code == 404
    assert client.post(f"{API}/listings/{listing_id}/inquiries", json={"message": "available?"},
                       headers=auth(c)).status_code == 404
    assert client.post(f"{API}/listings/{listing_id}/comments", json={"body": "nice"},
                       headers=auth(c)).status_code == 404
    r = client.post(f"{API}/orders", json={"listing_id": listing_id}, headers={**auth(c), **idem(f"pub-{state}")})
    assert r.status_code == 404
    r = client.put(f"{API}/shops/{w['a']}/basket/items", json={"listing_id": listing_id, "quantity": 1},
                   headers=auth(c))
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
    for path in ("/me/saves", "/me/baskets", "/me/shop-orders", "/me/orders"):
        r = client.get(f"{API}{path}", headers=auth(c))
        assert r.status_code == 200 and not [n for n in _needles(w) if n in r.text], path


def test_ac_c9_3_a_draft_is_invisible_in_every_public_response_and_publishing_makes_it_visible(client, world):
    w = world
    draft = w["draft"]
    assert draft["status"] == "draft" and draft["is_public"] is False
    assert [h["event"] for h in draft["history"]] == ["created"]

    # 1. DRAFT: in no public response, for nobody outside the shop — even when the Owner boosts it
    r = client.post(f"{API}/boosts", json={"target_type": "listing", "target_id": draft["id"], "tier": "mtaa"},
                    headers=auth(w["owner"]))
    assert r.status_code in (200, 201), r.text
    _assert_invisible(client, w, "draft")

    # 2. the shop's people see their own draft, by permission
    listed = ok(client.get(f"{API}/shops/{w['a']}/catalogue", params={"status": "draft"},
                           headers=auth(w["manager_a"])))["items"]
    assert [i["id"] for i in listed] == [draft["id"]] and listed[0]["stock_qty"] == 4
    assert ok(client.get(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}",
                         headers=auth(w["owner"])))["status"] == "draft"
    mine = ok(client.get(f"{API}/shops/mine", headers=auth(w["owner"])))
    row = next(li for s in mine["shops"] for li in s["listings"] if li["id"] == draft["id"])
    assert row["catalogue_status"] == "draft" and row["is_active"] is False
    r = client.get(f"{API}/shops/{w['a']}/catalogue", headers=auth(w["staff_a"]))       # Staff: bundle empty
    assert r.status_code == 403 and detail_code(r) == "permission-denied"
    r = client.get(f"{API}/shops/{w['a']}/catalogue", headers=auth(w["customer"]))
    assert r.status_code == 404 and detail_code(r) == "not-found"

    # 3. PUBLISH: now it is in the public lanes that list a shop's in-stock items
    published = ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}/publish",
                               json={"note": "ready"}, headers=auth(w["manager_a"])))
    assert published["status"] == "published" and published["is_public"] is True
    assert [(h["event"], h["from_status"], h["to_status"]) for h in published["history"]] == [
        ("created", None, "draft"), ("published", "draft", "published")]
    assert published["history"][1]["actor_user_uuid"] == w["manager_a"] and published["history"][1]["note"] == "ready"
    sweep = _sweep(client, w["customer"], w)
    for template in sorted(MUST_SHOW):
        assert sweep[template].status_code == 200, (template, sweep[template].text[:200])
        assert MARKER in sweep[template].text, f"{template}: the published item is not there"
    assert sweep["/api/v1/listings/{listing_id}/comments"].status_code == 200
    item = sweep["/api/v1/catalogue/items/{listing_id}"].json()
    assert item["in_stock"] is True and item["price_cents"] == 70000 and item["product_category"] == "clothing"
    assert client.post(f"{API}/listings/{draft['id']}/save", headers=auth(w["customer"])).status_code == 200
    assert MARKER in client.get(f"{API}/me/saves", headers=auth(w["customer"])).text
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}/publish", headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "already-published"

    # 4. WITHDRAW: gone again from every public response — the history is kept, nothing is deleted
    withdrawn = ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}/withdraw",
                               json={"reason": "seasonal"}, headers=auth(w["owner"])))
    assert withdrawn["status"] == "withdrawn" and withdrawn["is_public"] is False
    assert [h["event"] for h in withdrawn["history"]] == ["created", "published", "withdrawn"]
    assert withdrawn["history"][2]["actor_user_uuid"] == w["owner"] and withdrawn["history"][2]["note"] == "seasonal"
    _assert_invisible(client, w, "withdrawn")
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}/withdraw", headers=auth(w["owner"]))
    assert r.status_code == 409 and detail_code(r) == "not-published"

    # 5. … and published again
    again = ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{draft['id']}/publish", headers=auth(w["owner"])))
    assert [h["event"] for h in again["history"]] == ["created", "published", "withdrawn", "published"]
    assert MARKER in client.get(f"{API}/feed", params=NEAR, headers=auth(w["customer"])).text


def test_what_cannot_be_published(client, world):
    w = world
    item = create_item(client, w["manager"], w["a"], "With variants", price_cents=1000, publish=False)
    item = add_variant(client, w["manager"], w["a"], item["id"], "One", price_cents=1000, stock_qty=0)
    (variant,) = item["variants"]
    ok(client.delete(f"{API}/shops/{w['a']}/catalogue/items/{item['id']}/variants/{variant['id']}",
                     headers=auth(w["manager"])))
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{item['id']}/publish", headers=auth(w["manager"]))
    assert r.status_code == 409 and r.json()["detail"] == {"code": "not-publishable", "reason": "variant-required"}
    # an item of another shop / an unknown item
    r = client.post(f"{API}/shops/{w['b']}/catalogue/items/{item['id']}/publish", headers=auth(w["manager"]))
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
    # a listing removed with the legacy DELETE is not publishable again
    legacy = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                            json={"title": "Legacy", "price_cents": 100, "stock_qty": 1}), 201)
    assert client.delete(f"{API}/listings/{legacy['id']}", headers=auth(w["owner"])).status_code == 204
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{legacy['id']}/publish", headers=auth(w["owner"]))
    assert r.status_code == 409 and detail_code(r) == "item-removed"
    removed = ok(client.get(f"{API}/shops/{w['a']}/catalogue/items/{legacy['id']}", headers=auth(w["owner"])))
    assert removed["status"] == "removed" and [h["event"] for h in removed["history"]] == ["created", "removed"]
    listed = ok(client.get(f"{API}/shops/{w['a']}/catalogue", headers=auth(w["owner"])))["items"]
    assert legacy["id"] not in [i["id"] for i in listed]                    # removed items are not listed by default


def test_existing_listings_stay_published_and_behave_as_before(client, world):
    """The legacy route still creates a listing that is published at once (no draft step was imposed on it), and it
    is a catalogue item like any other."""
    w = world
    legacy = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                            json={"title": "Legacy sukuma", "price_cents": 3000, "stock_qty": 2}), 201)
    assert legacy["catalogue_status"] == "published" and legacy["is_active"] is True
    assert legacy["has_variants"] is False and legacy["product_category"] is None
    assert "Legacy sukuma" in client.get(f"{API}/feed", params=NEAR, headers=auth(w["customer"])).text
    item = ok(client.get(f"{API}/shops/{w['a']}/catalogue/items/{legacy['id']}", headers=auth(w["manager_a"])))
    assert item["status"] == "published" and item["is_public"] is True and item["stock_qty"] == 2
    assert [h["event"] for h in item["history"]] == ["created"]
    # a social post is not a catalogue item
    post = ok(client.post(f"{API}/posts", json={"body": "hello neighbours", **NEAR}, headers=auth(w["owner"])), 201)
    r = client.get(f"{API}/shops/{w['a']}/catalogue/items/{post['id']}", headers=auth(w["owner"]))
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
