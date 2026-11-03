"""Order integrity — inventory and self-dealing (marketplace trust, §7/§8).

A settled order mints a receipt; receipts gate reviews and feed the WeesStock credit score's
"verified revenue". So the order path must not let a seller trade with themselves, must not
sell what isn't in stock, and must not sell a social post. Real RS256 tokens, same harness as
test_settlement.py.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.models.listing import Listing
from PE.commerce.models.receipt import Receipt
from PE.commerce.services import payment_rail, settlement

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"
_PRIVATE = (_KEYS / "insar_jwt_private.pem").read_text()
_SELLER = ("read:feed", "create:trades")
_BUYER = ("read:feed",)
_LAT, _LNG = -1.2920, 36.8219


def _auth(sub, scopes=_BUYER):
    tok = jwt.encode(
        {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": list(scopes),
         "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        _PRIVATE, algorithm="RS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def _idem(key):
    return {"Idempotency-Key": key}


@pytest.fixture
def client(db_session):
    app.dependency_overrides.clear()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _seed_listing(client, seller_sub, *, price=10000, stock=5, kind="product"):
    shop = client.post(
        "/api/v1/shops",
        json={"name": "Shop", "lat": _LAT, "lng": _LNG, "display_name": "S"},
        headers=_auth(seller_sub, _SELLER),
    ).json()
    body = {"title": "Thing", "price_cents": price, "stock_qty": stock, "pricing_mode": "fixed"}
    if kind != "product":
        body["post_kind"] = kind
    r = client.post(f"/api/v1/shops/{shop['id']}/listings", json=body,
                    headers=_auth(seller_sub, _SELLER))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _stock(db_session, lid):
    db_session.expire_all()
    return db_session.get(Listing, lid).stock_qty


def _open(client, sub, lid, key):
    return client.post("/api/v1/orders", json={"listing_id": lid},
                       headers={**_auth(sub), **_idem(key)})


def _settle(client, sub, oid, key):
    return client.post(f"/api/v1/orders/{oid}/settle", headers={**_auth(sub), **_idem(key)})


# ----------------------------- self-dealing -----------------------------

def test_seller_cannot_order_from_own_shop(client, db_session):
    lid = _seed_listing(client, "seller-self")
    r = _open(client, "seller-self", lid, "self-1")
    assert r.status_code == 403, r.text
    assert db_session.query(Receipt).count() == 0


# ----------------------------- inventory -----------------------------

def test_settle_takes_one_unit_of_stock(client, db_session):
    lid = _seed_listing(client, "seller-inv", stock=2)
    oid = _open(client, "buyer-inv", lid, "o1").json()["id"]
    assert _settle(client, "buyer-inv", oid, "s1").json()["status"] == "SETTLED"
    assert _stock(db_session, lid) == 1


def test_last_unit_cannot_be_sold_twice(client, db_session):
    """Two buyers lock the last unit (both opened while stock was 1); only the first settle
    may succeed — the second is a 409 and leaves no receipt and no negative stock."""
    lid = _seed_listing(client, "seller-last", stock=1)
    a = _open(client, "buyer-a", lid, "oa").json()["id"]
    b = _open(client, "buyer-b", lid, "ob").json()["id"]

    assert _settle(client, "buyer-a", a, "sa").json()["status"] == "SETTLED"
    r = _settle(client, "buyer-b", b, "sb")
    assert r.status_code == 409, r.text
    assert "out of stock" in r.json()["detail"].lower()

    assert _stock(db_session, lid) == 0
    assert db_session.query(Receipt).count() == 1
    detail = client.get(f"/api/v1/orders/{b}", headers=_auth("buyer-b")).json()
    assert detail["order"]["status"] == "PRICE_LOCKED"   # untouched, not half-settled


def test_out_of_stock_listing_cannot_be_ordered(client, db_session):
    lid = _seed_listing(client, "seller-oos", stock=0)
    r = _open(client, "buyer-oos", lid, "o1")
    assert r.status_code == 409, r.text


def test_social_post_cannot_be_ordered(client, db_session):
    lid = _seed_listing(client, "seller-post", price=0, stock=0, kind="post")
    r = _open(client, "buyer-post", lid, "o1")
    assert r.status_code == 422, r.text
    assert db_session.query(Receipt).count() == 0


def test_failed_rail_returns_the_unit(client, db_session, monkeypatch):
    lid = _seed_listing(client, "seller-rail", stock=3)
    oid = _open(client, "buyer-rail", lid, "o1").json()["id"]

    class FailingRail:
        def record_obligation(self, **kw):
            return payment_rail.RailResult(ok=False, ref=None)

        def collect_commission(self, **kw):
            return payment_rail.RailResult(ok=False, ref=None)

    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: FailingRail())
    r = _settle(client, "buyer-rail", oid, "s1")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "SETTLEMENT_FAILED"
    assert _stock(db_session, lid) == 3
    assert db_session.query(Receipt).count() == 0
