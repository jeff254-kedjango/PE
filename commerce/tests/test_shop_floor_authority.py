"""The shop-floor AUTHORITY door (M12 / WP-C12; routers/shop_floor.py): the routes Weespas asks — per action —
whether the signed-in person may act for a shop on its digital shop floor.

  * the six routes are MEMBERSHIP-bound, each declares exactly one catalogue permission, none is a discovery route;
  * the Owner and a Manager covering the shop are allowed; Staff are DENIED under the safe minimum (the duty-profile
    bundles are empty until the Owner approves a grid — OD-29); a non-member, another business's Owner and an unknown
    shop are the uniform 404;
  * the door's own scope: a browser's Commerce session token (read:feed, create:trades) is refused; only the token
    Weespas mints for this door (``shop-floor:authority``) passes — and that token opens no other scoped route;
  * a sensitive authority (reply, prompt, call) leaves an attribution row — who, which shop, which permission — and
    never any content; a read authority leaves none;
  * the answer is a closed document: the shop's published identity, the caller's role and title, the permission.
    No customer, no presence entry, no message can be in it — Commerce is never given one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import jwt

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.governance import PermissionDecision

from .governance_support import _KEYS, API, auth, business, make_client, member, shop

OWNER, MANAGER, STAFF, STRANGER, X_OWNER = "sf-owner", "sf-manager", "sf-staff", "sf-stranger", "sf-other-owner"
ROUTES = {"presence": ("GET", "customers.presence.read"), "profile": ("GET", "customers.profile.read"),
          "conversations": ("GET", "customers.conversation.read"), "reply": ("POST", "customers.conversation.reply"),
          "prompt": ("POST", "customers.prompt.send"), "call": ("POST", "customers.call.answer")}
SENSITIVE = {"reply", "prompt", "call"}


def door(sub: str, *, scopes=("shop-floor:authority",)) -> dict:
    """The token Weespas mints for the door (weespas/shopfloor/authority.py): the person, ONE scope."""
    claims = {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": list(scopes),
              "exp": datetime.now(timezone.utc) + timedelta(seconds=30)}
    token = jwt.encode(claims, (_KEYS / "insar_jwt_private.pem").read_text(), algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    a = business(client, OWNER, "Shop Floor Traders")
    s1 = shop(client, OWNER, "Floor One", a["business_id"])["id"]
    member(client, OWNER, a["business_id"], MANAGER, "manager", shop_id=s1)
    member(client, OWNER, a["business_id"], STAFF, "staff", duty_profile="customer_assistant", shop_id=s1)
    x = business(client, X_OWNER, "Another Business")
    sx = shop(client, X_OWNER, "Other Floor", x["business_id"], lat=-1.31)["id"]
    return {"shop": s1, "other_shop": sx, "business_id": a["business_id"]}


def _ask(client, who: str, shop_id: str, capability: str, **kw):
    method, _permission = ROUTES[capability]
    return client.request(method, f"{API}/shops/{shop_id}/shop-floor/authority/{capability}",
                          headers=kw.pop("headers", None) or door(who), **kw)


def test_the_door_is_six_membership_bound_routes_each_declaring_one_catalogue_permission():
    declared = {template: (method, d) for method, template, d in perms.route_declarations(app)
                if "/shop-floor/" in template}
    assert len(declared) == 6
    for capability, (method, permission) in ROUTES.items():
        got_method, d = declared[f"{API}/shops/{{shop_id}}/shop-floor/authority/{capability}"]
        assert (got_method, d.permission, d.binding, d.scope) == (method, permission, perms.MEMBERSHIP, perms.SCOPE_SHOP)
        entry = perms.PERMISSIONS[permission]
        assert entry.kind == perms.OPERATION and not entry.planned and entry.area == "customers"
        assert entry.sensitive is (capability in SENSITIVE)
    # none of them is a discovery / public route
    assert not [t for _m, t, d in perms.route_declarations(app)
                if "/shop-floor/" in t and d.permission in (perms.DISCOVERY, perms.PUBLIC)]


def test_owner_and_manager_are_allowed_and_the_answer_is_a_closed_document(client, world):
    for who, role, title in ((OWNER, "owner", "Owner"), (MANAGER, "manager", "Manager")):
        for capability, (_method, permission) in ROUTES.items():
            r = _ask(client, who, world["shop"], capability)
            assert r.status_code == 200, (who, capability, r.text)
            doc = r.json()
            assert set(doc) == {"format", "shop", "permission", "outcome", "role", "role_title", "duty_profile",
                                "membership_id"}
            assert doc["format"] == "pe-commerce-shop-floor-authority/1"
            assert (doc["permission"], doc["outcome"], doc["role"], doc["role_title"]) == (permission, "allowed", role, title)
            assert set(doc["shop"]) == {"shop_id", "name", "avatar_url", "development_data"}
            assert doc["shop"]["shop_id"] == world["shop"] and doc["shop"]["name"] == "Floor One"
            # a shop created through the API by a test account is not recorded as development-generated
            assert doc["shop"]["development_data"] in (False, None)


def test_staff_are_denied_under_the_safe_minimum_whatever_their_duty_profile(client, world):
    assert perms.grid_in_force() is None                                  # no Owner-approved grid: empty bundles
    for capability in ROUTES:
        r = _ask(client, STAFF, world["shop"], capability)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "permission-denied", (capability, r.text)


def test_a_non_member_another_businesss_owner_and_an_unknown_shop_are_the_uniform_404(client, world):
    for who, shop_id in ((STRANGER, world["shop"]), (X_OWNER, world["shop"]), (OWNER, world["other_shop"]),
                         (MANAGER, world["other_shop"]), (OWNER, "no-such-shop")):
        for capability in ROUTES:
            r = _ask(client, who, shop_id, capability)
            assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}, (who, shop_id, capability)
    assert client.get(f"{API}/shops/{world['shop']}/shop-floor/authority/presence").status_code == 401


def test_the_door_has_its_own_scope(client, world):
    # the token a BROWSER holds for Commerce does not open the door, even for the Owner
    for capability in ROUTES:
        r = _ask(client, OWNER, world["shop"], capability, headers=auth(OWNER))
        assert r.status_code == 403 and r.json()["detail"] == "Insufficient scope", capability
    # … and the door's token opens no route that requires another granular scope
    assert client.get(f"{API}/discovery/shops", headers=door(OWNER)).status_code == 403
    assert client.post(f"{API}/businesses", json={"trading_name": "x"}, headers=door(OWNER)).status_code == 403


def test_a_sensitive_authority_is_attributed_without_content_and_a_read_is_not(client, world, db_session):
    def rows():
        db_session.expire_all()
        return db_session.query(PermissionDecision).filter(
            PermissionDecision.permission.in_([p for _m, p in ROUTES.values()])).all()

    assert rows() == []
    for capability in ("presence", "profile", "conversations"):
        assert _ask(client, OWNER, world["shop"], capability).status_code == 200
    assert rows() == []                                                    # reads leave no attribution row
    for capability in ("reply", "prompt", "call"):
        assert _ask(client, MANAGER, world["shop"], capability).status_code == 200
    got = rows()
    assert sorted(r.permission for r in got) == ["customers.call.answer", "customers.conversation.reply",
                                                 "customers.prompt.send"]
    for r in got:
        assert (r.actor_user_uuid, r.shop_id, r.outcome) == (MANAGER, world["shop"], "allowed")
        assert not r.detail                                                # who / where / what — never any content
    # a refusal is recorded too (the engine's)
    assert _ask(client, STAFF, world["shop"], "prompt").status_code == 403
    refused = [r for r in rows() if r.actor_user_uuid == STAFF]
    assert len(refused) == 1 and refused[0].outcome == "denied"
    # a request body is not accepted into the record: the door takes none
    r = _ask(client, MANAGER, world["shop"], "prompt", json={"body": "SHOULD-NOT-BE-STORED", "customer": "x"})
    assert r.status_code == 200
    db_session.expire_all()
    assert "SHOULD-NOT-BE-STORED" not in " ".join(str(x.detail) for x in db_session.query(PermissionDecision).all())
