"""Shared helpers of the WP-C8 suites: real RS256 Commerce tokens (no principal override — the acting person is the
token ``sub`` and nothing else), and the governance journey driven through the API exactly as a client drives it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"
API = "/api/v1"


def auth(sub: str, *, role: str = "user", sid: str | None = None) -> dict:
    claims = {"sub": sub, "role": role, "scope": "commerce_trade", "scopes": ["read:feed", "create:trades"],
              "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}
    if sid:
        claims["sid"] = sid
    token = jwt.encode(claims, (_KEYS / "insar_jwt_private.pem").read_text(), algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def make_client(db_session):
    """A TestClient on the test database with NO principal override."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    app.dependency_overrides.clear()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app, raise_server_exceptions=False)


def business(client, owner: str, name: str | None = None, **body) -> dict:
    r = client.post(f"{API}/businesses", json={"trading_name": name or f"{owner} trading", **body},
                    headers=auth(owner))
    assert r.status_code == 201, r.text
    return r.json()


def shop(client, owner: str, name: str, business_id: str, *, lat: float = -1.29, lng: float = 36.82) -> dict:
    r = client.post(f"{API}/shops", json={"name": name, "display_name": f"storefront {owner}", "lat": lat,
                                          "lng": lng, "business_id": business_id}, headers=auth(owner))
    assert r.status_code == 201, r.text
    return r.json()


def invite(client, owner: str, business_id: str, invitee: str, role: str, *, duty_profile: str | None = None,
           shop_id: str | None = None, expect: int = 201, **extra) -> dict:
    body = {"invitee_user_uuid": invitee, "role": role, **extra}
    if duty_profile is not None:
        body["duty_profile"] = duty_profile
    if shop_id is not None:
        body["shop_id"] = shop_id
    r = client.post(f"{API}/businesses/{business_id}/invitations", json=body, headers=auth(owner))
    assert r.status_code == expect, r.text
    return r.json()


def accept(client, invitee: str, invitation_id: str, *, expect: int = 201) -> dict:
    r = client.post(f"{API}/me/invitations/{invitation_id}/accept", headers=auth(invitee))
    assert r.status_code == expect, r.text
    return r.json()


def member(client, owner: str, business_id: str, person: str, role: str, *, duty_profile: str | None = None,
           shop_id: str | None = None, **extra) -> dict:
    """Invite ``person`` and have that person accept: the membership (MemberOut)."""
    invitation = invite(client, owner, business_id, person, role, duty_profile=duty_profile, shop_id=shop_id, **extra)
    return accept(client, person, invitation["invitation_id"])


def code(response) -> str | None:
    detail = response.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else detail


# ----------------------------- two businesses with private records (AC-C8-1, AC-C8-3) -----------------------------
LAT, LNG = -1.2920, 36.8219
PRIVATE_INQUIRY = "c8-private-inquiry-text"
REGISTRATION = "REG-C8-PRIVATE"
LEGAL_NAME = "Private Legal Name C8 Ltd"


def idem(key: str) -> dict:
    return {"Idempotency-Key": key}


def build_business(client, db_session, tag: str, owner: str, manager: str, staff: str, invited: str, buyer: str) -> dict:
    """One business with everything private a shop holds today: a shop with a handle, two listings, a settled order
    with its receipt, an open bargain, a customer inquiry and comment, a Boost, a sponsored-cap application, a
    Manager, a Staff member, a pending invitation and an approval request."""
    from datetime import timedelta as _td

    from PE.commerce.core.database import utcnow
    from PE.commerce.models.governance import PermissionApproval
    from PE.commerce.models.seller import Shop

    w = {"owner": owner, "manager": manager, "staff": staff, "invited": invited, "buyer": buyer}
    w["business_id"] = business(client, owner, f"Business {tag}", legal_name=f"{LEGAL_NAME} {tag}",
                                registration_reference=f"{REGISTRATION}-{tag}")["business_id"]
    s = shop(client, owner, f"Shop {tag}", w["business_id"], lat=LAT, lng=LNG)
    w["shop_id"], w["seller_id"] = s["id"], db_session.query(Shop.seller_id).filter(Shop.id == s["id"]).scalar()
    w["handle"] = f"c8-{tag.lower()}-shop"
    r = client.patch(f"{API}/shops/{w['shop_id']}/handle", json={"handle": w["handle"]}, headers=auth(owner))
    assert r.status_code == 200, r.text
    for key, mode in (("listing_id", "fixed"), ("bargain_listing_id", "bargain")):
        r = client.post(f"{API}/shops/{w['shop_id']}/listings", headers=auth(owner),
                        json={"title": f"Item {tag} {mode}", "price_cents": 10000, "stock_qty": 5,
                              "pricing_mode": mode, "description": f"published description {tag}"})
        assert r.status_code == 201, r.text
        w[key] = r.json()["id"]
    r = client.post(f"{API}/orders", json={"listing_id": w["listing_id"]},
                    headers={**auth(buyer), **idem(f"open-{tag}")})
    assert r.status_code == 201, r.text
    w["settled_order_id"] = r.json()["id"]
    r = client.post(f"{API}/orders/{w['settled_order_id']}/settle", headers={**auth(buyer), **idem(f"settle-{tag}")})
    assert r.status_code == 200 and r.json()["status"] == "SETTLED", r.text
    w["receipt_id"] = client.get(f"{API}/orders/{w['settled_order_id']}/receipt", headers=auth(buyer)).json()["id"]
    r = client.post(f"{API}/orders", json={"listing_id": w["bargain_listing_id"], "offer_cents": 9000},
                    headers={**auth(buyer), **idem(f"bargain-{tag}")})
    assert r.status_code == 201, r.text
    w["open_order_id"] = r.json()["id"]
    r = client.post(f"{API}/listings/{w['listing_id']}/inquiries", json={"message": f"{PRIVATE_INQUIRY} {tag}"},
                    headers=auth(buyer))
    assert r.status_code == 201, r.text
    w["inquiry_id"] = r.json()["id"]
    r = client.post(f"{API}/listings/{w['listing_id']}/comments", json={"body": f"public comment {tag}"},
                    headers=auth(buyer))
    assert r.status_code == 201, r.text
    w["comment_id"] = r.json()["id"]
    r = client.post(f"{API}/boosts", json={"target_type": "listing", "target_id": w["listing_id"], "tier": "mtaa"},
                    headers=auth(owner))
    assert r.status_code in (200, 201), r.text
    w["grant_id"] = r.json()["id"]
    r = client.post(f"{API}/shops/{w['shop_id']}/sponsored-cap", json={"requested_cap": 3}, headers=auth(owner))
    assert r.status_code in (200, 201), r.text
    w["override_id"] = r.json()["id"]
    w["manager_membership_id"] = member(client, owner, w["business_id"], manager, "manager")["membership_id"]
    w["membership_id"] = member(client, owner, w["business_id"], staff, "staff", duty_profile="cashier",
                                shop_id=w["shop_id"])["membership_id"]
    w["invitation_id"] = invite(client, owner, w["business_id"], invited, "staff", duty_profile="stock_assistant",
                                shop_id=w["shop_id"])["invitation_id"]
    # an approval request of the Staff member (no production route is approval-required under the safe minimum, so
    # the row is written as the engine writes it — services/authorisation.py — by the test)
    now = utcnow()
    approval = PermissionApproval(
        business_id=w["business_id"], shop_id=w["shop_id"], permission="catalogue.listing.update",
        operation_ref=f"POST /c8/{tag}", operation_digest=(tag.encode().hex() * 32)[:64],
        operation_detail='{"private": "approval detail ' + tag + '"}', requested_by=staff,
        requested_membership_id=w["membership_id"], requested_at=now, expires_at=now + _td(hours=1))
    db_session.add(approval)
    db_session.commit()
    w["approval_id"] = str(approval.id)
    _operations_records(client, w, tag)
    return w


C9_SUPPLIER, C9_SUPPLIER_CONTACT = "c9-private-supplier", "c9-private-supplier-contact"
C9_COST_CENTS = 7654321


def _operations_records(client, w: dict, tag: str) -> None:
    """M9 / WP-C9: the private operations records a business holds — a supplier with a cost price, a ledger, an
    hours exception, an ended offer, a customer's basket and a shop order. No listing is added (the public
    storefront of the WP-C8 suites stays what it was)."""
    owner, buyer, shop_id, listing_id = w["owner"], w["buyer"], w["shop_id"], w["listing_id"]
    r = client.post(f"{API}/businesses/{w['business_id']}/suppliers", headers=auth(owner),
                    json={"name": f"{C9_SUPPLIER} {tag}", "contact_name": f"{C9_SUPPLIER_CONTACT} {tag}"})
    assert r.status_code == 201, r.text
    w["supplier_id"] = r.json()["id"]
    r = client.put(f"{API}/businesses/{w['business_id']}/suppliers/{w['supplier_id']}/prices", headers=auth(owner),
                   json={"listing_id": listing_id, "cost_cents": C9_COST_CENTS})
    assert r.status_code == 200, r.text
    w["price_id"] = r.json()["prices"][0]["id"]
    w["on_date"] = "2026-12-25"
    r = client.put(f"{API}/shops/{shop_id}/hours/exceptions/{w['on_date']}", json={"closed": True},
                   headers=auth(owner))
    assert r.status_code == 200, r.text
    ends = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    r = client.post(f"{API}/shops/{shop_id}/offers", headers=auth(owner),
                    json={"name": f"c9 ended offer {tag}", "kind": "percent", "percent_off": 5, "ends_at": ends})
    assert r.status_code == 201, r.text
    w["offer_id"] = r.json()["id"]
    assert client.post(f"{API}/shops/{shop_id}/offers/{w['offer_id']}/end", headers=auth(owner)).status_code == 200
    body = {"listing_id": listing_id, "quantity": 1}
    assert client.put(f"{API}/shops/{shop_id}/basket/items", json=body, headers=auth(buyer)).status_code == 200
    r = client.post(f"{API}/shops/{shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                    headers={**auth(buyer), **idem(f"c9-checkout-{tag}")})
    assert r.status_code == 201, r.text
    w["shop_order_id"] = r.json()["id"]
    r = client.put(f"{API}/shops/{shop_id}/basket/items", json=body, headers=auth(buyer))    # … and a new basket
    assert r.status_code == 200, r.text
    w["basket_id"] = r.json()["basket_id"]
    w["variant_id"] = "c9-no-such-variant"                # (no listing of these suites has variants)
