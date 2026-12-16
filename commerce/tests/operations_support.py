"""Shared helpers of the M9 / WP-C9 suites: one business with TWO branches, its people, and the operations driven
through the API exactly as a client drives them (real RS256 tokens — the acting person is the token ``sub``)."""
from __future__ import annotations

import os
import uuid

from .governance_support import API, auth, business, idem, member, shop

PG_MODE = os.environ.get("COMMERCE_TEST_DB", "sqlite").strip().lower() == "postgres"
LAT, LNG = -1.2920, 36.8219


def ops_client(db_session):
    """A TestClient on the test database with NO principal override — like governance_support.make_client, and, as
    in production, a request's UNCOMMITTED work ends with the request. In production every request has its own
    session, closed (rolled back) when it ends; the suite shares ONE session between all requests, so without this
    an attribution row left pending by a refused or invalid request would be flushed by the NEXT request — under
    another person's verified principal, which PostgreSQL rightly refuses."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    app.dependency_overrides.clear()

    def _override_db():
        try:
            yield db_session
        finally:
            db_session.rollback()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app, raise_server_exceptions=False)


def key() -> dict:
    """A fresh Idempotency-Key header."""
    return idem("k-" + uuid.uuid4().hex)


def ok(response, status: int = 200):
    assert response.status_code == status, f"{response.status_code}: {response.text}"
    return response.json() if response.content else None


def build_world(client, tag: str = "m9") -> dict:
    """One business with two branches (``a``, ``b``), an Owner, a business-wide Manager, a Manager of branch A only,
    a Manager of branch B only, a Staff member (stock assistant) of branch A, and two customers."""
    w = {"owner": f"{tag}-owner", "manager": f"{tag}-manager", "manager_a": f"{tag}-manager-a",
         "manager_b": f"{tag}-manager-b", "staff_a": f"{tag}-staff-a", "customer": f"{tag}-customer",
         "customer2": f"{tag}-customer2", "outsider": f"{tag}-outsider"}
    w["business_id"] = business(client, w["owner"], f"Business {tag}")["business_id"]
    w["a"] = shop(client, w["owner"], f"Branch A {tag}", w["business_id"], lat=LAT, lng=LNG)["id"]
    w["b"] = shop(client, w["owner"], f"Branch B {tag}", w["business_id"], lat=LAT - 0.01, lng=LNG)["id"]
    member(client, w["owner"], w["business_id"], w["manager"], "manager")
    member(client, w["owner"], w["business_id"], w["manager_a"], "manager", shop_id=w["a"])
    member(client, w["owner"], w["business_id"], w["manager_b"], "manager", shop_id=w["b"])
    member(client, w["owner"], w["business_id"], w["staff_a"], "staff", duty_profile="stock_assistant",
           shop_id=w["a"])
    return w


def create_item(client, who: str, shop_id: str, title: str, *, price_cents: int = 10000, stock_qty: int = 0,
                publish: bool = True, expect: int = 201, **extra) -> dict:
    r = client.post(f"{API}/shops/{shop_id}/catalogue/items", headers=auth(who),
                    json={"title": title, "price_cents": price_cents, "stock_qty": stock_qty, **extra})
    item = ok(r, expect)
    if expect == 201 and publish:
        item = ok(client.post(f"{API}/shops/{shop_id}/catalogue/items/{item['id']}/publish", headers=auth(who)))
    return item


def add_variant(client, who: str, shop_id: str, listing_id: str, name: str, *, price_cents: int, stock_qty: int = 0,
                expect: int = 201, **extra) -> dict:
    r = client.post(f"{API}/shops/{shop_id}/catalogue/items/{listing_id}/variants", headers=auth(who),
                    json={"name": name, "price_cents": price_cents, "stock_qty": stock_qty, **extra})
    return ok(r, expect)


def variant_ids(item: dict) -> dict:
    return {v["name"]: v["id"] for v in item["variants"]}


def basket_put(client, who: str, shop_id: str, listing_id: str, quantity: int, variant_id: str | None = None,
               expect: int = 200):
    r = client.put(f"{API}/shops/{shop_id}/basket/items", headers=auth(who),
                   json={"listing_id": listing_id, "variant_id": variant_id, "quantity": quantity})
    assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r.json()


def checkout(client, who: str, shop_id: str, *, method: str = "collection", headers: dict | None = None,
             expect: int | None = 201, note: str | None = None):
    body = {"fulfilment_method": method}
    if note is not None:
        body["customer_note"] = note
    r = client.post(f"{API}/shops/{shop_id}/basket/checkout", json=body, headers={**auth(who), **(headers or key())})
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def move(client, who: str, shop_id: str, order_id: str, to: str, expect: int = 200):
    r = client.post(f"{API}/shops/{shop_id}/shop-orders/{order_id}/fulfilment", json={"to": to}, headers=auth(who))
    assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r.json()


def adjust(client, who: str, shop_id: str, listing_id: str, *, expect: int | None = 201, headers: dict | None = None,
           **body):
    r = client.post(f"{API}/shops/{shop_id}/inventory/adjustments", json={"listing_id": listing_id, **body},
                    headers={**auth(who), **(headers or key())})
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def ledger(client, who: str, shop_id: str, **params) -> list[dict]:
    r = client.get(f"{API}/shops/{shop_id}/inventory/ledger", params={"limit": 200, **params}, headers=auth(who))
    return ok(r)["entries"]


def stock_of(client, who: str, shop_id: str) -> dict:
    """{(listing_id, variant_id): stock_qty} of the shop."""
    rows = ok(client.get(f"{API}/shops/{shop_id}/inventory", params={"limit": 200}, headers=auth(who)))["items"]
    return {(r["listing_id"], r["variant_id"]): r["stock_qty"] for r in rows}


def detail_code(response):
    detail = response.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else detail


# ----------------------------- every discovery route, swept -----------------------------
NEAR = {"lat": LAT, "lng": LNG}
SWEEP_BODIES = {"/api/v1/shops/by-building": {"wsp_ids": ["wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"]},
                "/api/v1/shops/by-property": {"property_uuids": ["bld-1"]}}


def sweep_queries(search: str, handle: str) -> dict:
    return {"/api/v1/feed": NEAR, "/api/v1/search": {"q": search, **NEAR}, "/api/v1/quick-buys": NEAR,
            "/api/v1/trending": NEAR, "/api/v1/flash-sales": NEAR,
            "/api/v1/shops/handle-available": {"handle": handle},
            # M11 / WP-C11: the public discovery contract's required queries
            "/api/v1/discovery/buildings": {"wsp_id": SWEEP_BODIES["/api/v1/shops/by-building"]["wsp_ids"][0]},
            "/api/v1/discovery/street": {"line": f"{LNG - 0.001},{LAT};{LNG + 0.001},{LAT}"},
            "/api/v1/discovery/dev/placements": {"bbox": f"{LNG - 0.01},{LAT - 0.01},{LNG + 0.01},{LAT + 0.01}"}}


def sweep_discovery(client, who: str, values: dict, queries: dict) -> dict:
    """{route template: response} of EVERY route that declares ``discovery`` (the framework's own iterator — a
    discovery route added later is swept, or the caller fails for a path parameter it has no value for)."""
    import re

    from PE.commerce.core import permissions as perms
    from PE.commerce.main import app
    import os
    out = {}
    discovery = [(m, t) for m, t, d in perms.route_declarations(app) if d.permission == perms.DISCOVERY]
    assert len(discovery) >= 22
    # WP-C11: the development-only placements route answers only when enabled (development configuration) — swept so
    previous = os.environ.get("COMMERCE_DISCOVERY_DEV_PLACEMENTS")
    os.environ["COMMERCE_DISCOVERY_DEV_PLACEMENTS"] = "1"
    try:
        return _sweep(client, who, values, queries, discovery, out)
    finally:
        if previous is None:
            os.environ.pop("COMMERCE_DISCOVERY_DEV_PLACEMENTS", None)
        else:
            os.environ["COMMERCE_DISCOVERY_DEV_PLACEMENTS"] = previous


def _sweep(client, who, values, queries, discovery, out):
    import re
    for method, template in discovery:
        params = re.findall(r"{(\w+)}", template)
        missing = [p for p in params if p not in values]
        assert not missing, f"{method} {template}: the sweep knows no value for {missing}"
        url = template
        for p in params:
            url = url.replace("{" + p + "}", values[p])
        kwargs = {"headers": auth(who), "params": queries.get(template)}
        if method == "POST":
            kwargs["json"] = SWEEP_BODIES.get(template, {})
        out[template] = client.request(method, url, **kwargs)
    return out


def json_keys(value) -> set:
    out = set()
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(k)
            out |= json_keys(v)
    elif isinstance(value, list):
        for v in value:
            out |= json_keys(v)
    return out
