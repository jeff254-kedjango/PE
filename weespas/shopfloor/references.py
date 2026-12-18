"""Orders and receipts inside a conversation — BY REFERENCE (plan §10: "WP-C10 orders and receipts (in-conversation)").

A message of kind ``reference`` stores two things: the kind (``shop_order`` | ``shop_receipt``) and the id. Nothing
else — no amount, no line, no status, no customer detail is copied into the shop-floor store, and nothing here can
create, change or settle a financial record: Commerce (WP-C10) stays the only source of truth.

When a party looks at the message, the card is resolved NOW through Commerce's existing authorised routes, as THAT
viewer (a short-lived Commerce token for the viewer, server to server — the discovery pattern):

    customer   GET /me/shop-orders/{id}                   GET /me/shop-receipts/{id}
    member     GET /shops/{shop_id}/shop-orders/{id}      GET /shops/{shop_id}/shop-receipts/{id}
               (sales.order.read)                         (records.receipt.read — the Owner / a financial delegate)

So a viewer sees exactly what Commerce lets THEM see: a member without the receipt permission gets "not available
to you", a reference to another shop's order resolves to nothing. The answer is filtered to a small summary and is
never stored. A reference is accepted into a conversation only if its sender can resolve it and it belongs to the
conversation's shop.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote

import requests

from PE.weespas.core.config import settings
from PE.weespas.services.auth_service import create_commerce_token, current_sid
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor.authority import _http

_ORDER_KEYS = ("id", "shop_id", "shop_name", "fulfilment_method", "fulfilment_status", "currency", "total_cents",
               "line_count", "created_at")
_RECEIPT_KEYS = ("id", "receipt_number", "shop_id", "shop_name", "shop_order_id", "issued_at", "currency",
                 "total_cents", "kind", "status")


def _path(side: str, shop_id: str, kind: str, ref_id: str) -> str:
    rid = quote(str(ref_id), safe="")
    noun = "shop-orders" if kind == m.REF_SHOP_ORDER else "shop-receipts"
    if side == m.CUSTOMER:
        return f"/api/v1/me/{noun}/{rid}"
    return f"/api/v1/shops/{quote(str(shop_id), safe='')}/{noun}/{rid}"


def resolve(user, side: str, shop_id: str, kind: str, ref_id: str) -> Optional[dict]:
    """The summary of the referenced record AS THIS VIEWER MAY SEE IT, or None (not found / not theirs / not
    permitted / Commerce unavailable). Never raises; never stores."""
    if kind not in m.REFERENCE_KINDS:
        return None
    sid = current_sid(user)
    if not sid:
        return None
    token = create_commerce_token(str(user.id), "user", scopes=["read:feed"], epoch=int(user.auth_epoch or 0),
                                  sid=sid, ttl_seconds=30)
    timeout = float(settings.commerce_read_timeout_s)
    try:
        resp = _http.get(f"{settings.commerce_public_url}{_path(side, shop_id, kind, ref_id)}",
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                         timeout=(min(timeout, 2.0), timeout), allow_redirects=False)
    except requests.RequestException:
        return None
    finally:
        del token
    if resp.status_code != 200:
        return None
    try:
        doc = resp.json()
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    if doc.get("shop_id") is not None and str(doc.get("shop_id")) != str(shop_id):
        return None                                         # another shop's record is not part of this conversation
    keys = _ORDER_KEYS if kind == m.REF_SHOP_ORDER else _RECEIPT_KEYS
    summary = {k: doc[k] for k in keys if isinstance(doc.get(k), (str, int, float, bool))}
    if "id" not in summary:
        return None
    return {"kind": kind, "id": str(ref_id), "summary": summary,
            "link": (f"/trade/orders/{ref_id}" if kind == m.REF_SHOP_ORDER else f"/trade/receipts/{ref_id}")}
