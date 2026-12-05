"""The shop OWNER's account id is an owner identifier (2026-12-05).

Commerce answers GET /shops/{shop_id}/seller only to a token carrying the dedicated scope `resolve:shop-owner`
(commerce/routers/sellers.py). Weespas mints that scope in exactly one place — the server-side contact uplink lookup
(`commerce_read_client.seller_uuid_for_shop`), whose result is used to address the owner's own SSE channel and is never
returned to the buyer — and NEVER in the token a user receives from /api/v1/commerce/session-token. Before this change
the user's own token sufficed, so any signed-in user could map any shop to its owner's Weespas account id.
"""
from types import SimpleNamespace

import jwt

from PE.weespas.routers import commerce as commerce_router
from PE.weespas.services import commerce_read_client


def _claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def test_the_server_side_lookup_mints_only_the_dedicated_scope(monkeypatch):
    sent = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"shop_id": "s1", "seller_uuid": "owner-1"}

    def capture(url, headers=None, timeout=None):
        sent.append((url, headers["Authorization"][7:]))
        return Resp()

    monkeypatch.setattr(commerce_read_client.requests, "get", capture)
    assert commerce_read_client.seller_uuid_for_shop("buyer-1", "user", "s1/../../orders", sid="sid-1", epoch=0) == "owner-1"
    (url, token), = sent
    assert _claims(token)["scopes"] == [commerce_read_client.SHOP_OWNER_RESOLVE_SCOPE] == ["resolve:shop-owner"]
    assert _claims(token)["sub"] == "buyer-1" and _claims(token)["sid"] == "sid-1"     # still bound to the buyer's session
    assert url.endswith("/api/v1/shops/s1%2F..%2F..%2Forders/seller")                 # one path segment, never another route


def test_the_token_a_user_receives_never_carries_the_dedicated_scope():
    user = SimpleNamespace(id="u-42", role="user", name="Asha", auth_epoch=0, _auth_sid="sid-9")
    token = commerce_router.session_token(user=user).token
    scopes = _claims(token)["scopes"]
    assert commerce_read_client.SHOP_OWNER_RESOLVE_SCOPE not in scopes and set(scopes) == {"read:feed", "create:trades"}
