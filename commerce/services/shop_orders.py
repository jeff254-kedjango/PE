"""Shop orders (M9 / WP-C9, F-23): a basket becomes ONE multi-line order with a FULFILMENT state machine.

LEGACY ORDERS AND SHOP ORDERS (the contract: docs/commerce/shop-operations.md §9.6). The legacy ``orders`` aggregate
(models/order.py, services/settlement.py) is one listing, a price negotiation and the 3 % settlement: it is
unchanged. A SHOP ORDER is what a basket becomes: many lines, each with its price snapshot, moving through
fulfilment states. It is NOT money: no payment, receipt, commission, settlement or financial record is created
here, and ``delivered`` / ``collected`` do not mean paid (WP-C10 attaches payment to a shop order).

CHECKOUT — one transaction, all or nothing:
  1. the basket row is locked (a second checkout of the same basket waits, then finds it checked out);
  2. every line is priced by the server (services/pricing.py) — the client sends no price;
  3. the order and its lines (the price snapshot) are written;
  4. the stock of every line is DECREMENTED (services/inventory.py ``change_units``: one conditional statement per
     unit in a fixed lock order; a unit that would go below zero refuses the whole checkout — no overselling under
     concurrency) and one ``sale`` ledger row per line is written;
  5. the first history row (``placed``), the idempotency row and the basket's ``checked_out`` state.
A retry with the same ``Idempotency-Key`` returns the first order and changes nothing.

THE FULFILMENT MACHINE (the server's; the database guard of core/rls_operations.py repeats it):

    placed → accepted → prepared → ready → collected                 (collection)
                                         → dispatched → delivered    (delivery)
    placed | accepted | prepared | ready → cancelled   (reason and responsible person mandatory; the stock of every
                                                        line is returned with a compensating ledger row)
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.database import utcnow
from PE.commerce.models.operations import (
    ACTOR_CUSTOMER, BASKET_ACTIVE, BASKET_CHECKED_OUT, Basket, FULFILMENT_COLLECTION, FULFILMENT_DELIVERY,
    FULFILMENT_METHODS, ORDER_ACCEPTED, ORDER_CANCELLABLE, ORDER_CANCELLED, ORDER_COLLECTED, ORDER_DELIVERED,
    ORDER_DISPATCHED, ORDER_EVENT_NOTE, ORDER_PLACED, ORDER_PREPARED, ORDER_READY, ORDER_STATES, ORDER_TERMINAL,
    REASON_ORDER_CANCELLED, REASON_SALE, REF_SHOP_ORDER, ShopOrder, ShopOrderEvent, ShopOrderLine,
)
from PE.commerce.models.seller import Shop
from PE.commerce.services import baskets, branches, inventory, operations
from PE.commerce.services.operations import OperationError

ROLE_CUSTOMER, ROLE_SHOP = "customer", "shop"
FINANCIAL_STATE_NONE = "none"          # no financial record yet (WP-C10 owns payment and financial records)


def transitions_from(status: str, method: str) -> tuple[str, ...]:
    """The states a shop order may move to from ``status`` (cancellation included where it is allowed)."""
    if status == ORDER_PLACED:
        return (ORDER_ACCEPTED, ORDER_CANCELLED)
    if status == ORDER_ACCEPTED:
        return (ORDER_PREPARED, ORDER_CANCELLED)
    if status == ORDER_PREPARED:
        return (ORDER_READY, ORDER_CANCELLED)
    if status == ORDER_READY:
        return ((ORDER_COLLECTED,) if method == FULFILMENT_COLLECTION else (ORDER_DISPATCHED,)) + (ORDER_CANCELLED,)
    if status == ORDER_DISPATCHED:
        return (ORDER_DELIVERED,)
    return ()


# ----------------------------- shapes -----------------------------

def _events(db: Session, order_id: str) -> list[ShopOrderEvent]:
    return db.query(ShopOrderEvent).filter(ShopOrderEvent.order_id == order_id).order_by(ShopOrderEvent.seq).all()


def financial_state_of(db: Session, shop_order_id: str) -> str:
    """The financial state WORD of a shop order as its last financial record left it (``none``: no record) — WP-C10
    stays the source of truth; nothing here writes or copies a financial record. PostgreSQL: through the
    owner-owned view ``commerce_shop_order_financial_states`` (core/rls_financial.py), which answers only for the
    order's customer and the shop's people — so a member who may not read financial records still sees "paid".
    SQLite (tests / development): the last record's state."""
    from sqlalchemy import text
    if db.get_bind().dialect.name == "postgresql":
        state = db.execute(text("SELECT financial_state FROM commerce_shop_order_financial_states "
                                "WHERE shop_order_id = :o"), {"o": str(shop_order_id)}).scalar()
        return state or FINANCIAL_STATE_NONE
    from PE.commerce.models.finance import FinancialRecord
    state = db.query(FinancialRecord.state_after).filter(FinancialRecord.shop_order_id == str(shop_order_id)).order_by(
        FinancialRecord.seq.desc()).limit(1).scalar()
    return state or FINANCIAL_STATE_NONE


def order_out(db: Session, order: ShopOrder, *, viewer: str, authority=None, full: bool = True) -> dict:
    """``viewer``: 'customer' (the buyer: the shop's people are shown as "shop") or 'member' (``authority``: what
    this member may do next)."""
    member = viewer == "member"
    lines = history = None
    if full:
        rows = db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order.id).order_by(
            ShopOrderLine.position, ShopOrderLine.id).all()
        lines = [{"line_id": str(r.id), "listing_id": str(r.listing_id), "variant_id": r.variant_id,
                  "title": r.title, "variant_name": r.variant_name, "quantity": int(r.quantity),
                  "list_price_cents": int(r.list_price_cents), "unit_price_cents": int(r.unit_price_cents),
                  "offer": {"kind": r.offer_kind, "id": r.offer_id, "name": r.offer_name} if r.offer_kind else None,
                  "discount_cents": int(r.discount_cents), "line_total_cents": int(r.line_total_cents)}
                 for r in rows]
        history = []
        for e in _events(db, str(order.id)):
            by_customer = e.actor_role == ROLE_CUSTOMER
            history.append({"seq": int(e.seq), "event": e.event, "from_status": e.from_status,
                            "to_status": e.to_status,
                            "actor_role": e.actor_role if (member or by_customer) else ROLE_SHOP,
                            "actor_user_uuid": e.actor_user_uuid if (member or by_customer) else None,
                            "note": e.note, "at": e.created_at})
    allowed = list(transitions_from(order.fulfilment_status, order.fulfilment_method))
    if member:
        permitted = []
        for state in allowed:
            key = "sales.order.cancel" if state == ORDER_CANCELLED else "sales.fulfilment.update"
            if authority is not None and authority.outcome(key) == perms.ALLOWED:
                permitted.append(state)
        allowed = permitted
    else:
        allowed = [ORDER_CANCELLED] if order.fulfilment_status == ORDER_PLACED else []
    cancellation = None
    if order.fulfilment_status == ORDER_CANCELLED:
        by_customer = order.cancelled_role == ROLE_CUSTOMER
        cancellation = {"reason": order.cancel_reason,
                        "by_role": order.cancelled_role if (member or by_customer) else ROLE_SHOP,
                        "by_user_uuid": order.cancelled_by if (member or by_customer) else None,
                        "at": order.cancelled_at}
    shop_name = db.query(Shop.name).filter(Shop.id == order.shop_id).scalar()
    return {"id": str(order.id), "shop_id": str(order.shop_id), "business_id": str(order.business_id),
            "shop_name": shop_name, "fulfilment_method": order.fulfilment_method,
            "fulfilment_status": order.fulfilment_status, "currency": order.currency,
            "subtotal_cents": int(order.subtotal_cents), "discount_cents": int(order.discount_cents),
            "total_cents": int(order.total_cents), "line_count": int(order.line_count),
            "customer_note": order.customer_note, "lines": lines, "allowed_transitions": allowed,
            "cancellation": cancellation, "history": history, "financial_state": financial_state_of(db, order.id),
            "created_at": order.created_at, "updated_at": order.updated_at,
            "buyer_uuid": order.buyer_uuid if member else None, "buyer_name": order.buyer_name if member else None}


# ----------------------------- checkout -----------------------------

def _append_event(db: Session, order: ShopOrder, event: str, *, actor_user_uuid: str, actor_role: str,
                  from_status: Optional[str] = None, to_status: Optional[str] = None,
                  note: Optional[str] = None) -> None:
    last = db.query(ShopOrderEvent.seq).filter(ShopOrderEvent.order_id == order.id).order_by(
        ShopOrderEvent.seq.desc()).first()
    db.add(ShopOrderEvent(order_id=str(order.id), shop_id=str(order.shop_id), seq=(last[0] + 1) if last else 0,
                          event=event, from_status=from_status, to_status=to_status,
                          actor_user_uuid=actor_user_uuid, actor_role=actor_role,
                          note=(note or None), created_at=utcnow()))
    db.flush()


def checkout(db: Session, user_uuid: str, user_name: str, shop_id: str, *, fulfilment_method: str,
             customer_note: Optional[str], idem_key: str) -> tuple[dict, bool]:
    """POST /shops/{shop_id}/basket/checkout → (order, replayed)."""
    scope = operations.scope("shop-order", user_uuid, shop_id)
    first = operations.replayed(db, scope, idem_key)
    if first is not None:
        return _mine(db, user_uuid, first), True
    shop = operations.shop_or_404(db, shop_id)
    baskets.refuse_own_shop(db, user_uuid, shop)
    if fulfilment_method not in FULFILMENT_METHODS:
        raise OperationError(422, "fulfilment-method-unknown")
    offered = branches.fulfilment_of(db, shop_id)
    if not offered["collection_offered" if fulfilment_method == FULFILMENT_COLLECTION else "delivery_offered"]:
        raise OperationError(409, "fulfilment-method-not-offered")
    basket = baskets.active_basket(db, user_uuid, shop_id, for_update=True)
    now = utcnow()
    priced = baskets.priced_lines(db, basket, now) if basket is not None else []
    if not priced:
        db.rollback()
        # a concurrent request with the same key may have just checked this basket out
        first = operations.replayed(db, scope, idem_key)
        if first is not None:
            return _mine(db, user_uuid, first), True
        raise OperationError(409, "basket-empty")
    broken = [p for p in priced if p["problem"] == baskets.PROBLEM_UNAVAILABLE]
    if broken:
        db.rollback()
        raise OperationError(409, "basket-unavailable", lines=[_problem(p) for p in broken])
    currencies = {p["listing"].currency for p in priced}
    if len(currencies) != 1:
        db.rollback()
        raise OperationError(409, "basket-mixed-currency")
    subtotal = sum(p["price"].list_price_cents * int(p["line"].quantity) for p in priced)
    total = sum(p["price"].unit_price_cents * int(p["line"].quantity) for p in priced)
    order = ShopOrder(
        shop_id=str(shop.id), business_id=str(shop.business_id), buyer_uuid=user_uuid,
        buyer_name=(user_name or "").strip()[:255] or basket.customer_name, basket_id=str(basket.id),
        fulfilment_method=fulfilment_method, fulfilment_status=ORDER_PLACED, currency=currencies.pop(),
        subtotal_cents=subtotal, discount_cents=subtotal - total, total_cents=total, line_count=len(priced),
        customer_note=(customer_note or "").strip() or None, created_at=now, updated_at=now)
    db.add(order)
    db.flush()
    order_id = str(order.id)
    movements = []
    for position, p in enumerate(priced):
        line, listing, variant, price = p["line"], p["listing"], p["variant"], p["price"]
        db.add(ShopOrderLine(
            order_id=order_id, shop_id=str(shop.id), listing_id=str(listing.id),
            variant_id=str(variant.id) if variant is not None else None, position=position, title=listing.title,
            variant_name=variant.name if variant is not None else None, quantity=int(line.quantity),
            list_price_cents=price.list_price_cents, unit_price_cents=price.unit_price_cents,
            offer_kind=price.kind, offer_id=price.offer_id, offer_name=price.name,
            discount_cents=price.discount_cents, line_total_cents=price.unit_price_cents * int(line.quantity)))
        movements.append(inventory.Movement(
            str(shop.business_id), str(shop.id), str(listing.id), str(variant.id) if variant is not None else None,
            -int(line.quantity), REASON_SALE, user_uuid, ACTOR_CUSTOMER, REF_SHOP_ORDER, order_id))
    db.flush()                                           # the order and its lines exist before any stock moves
    line_keys = {m.key: p for m, p in zip(movements, priced)}
    try:
        inventory.change_units(db, movements)
    except inventory.InsufficientStock as exc:
        db.rollback()                                    # nothing of this checkout stays: no order, no stock moved
        from PE.commerce.models.operations import item_key
        short = line_keys[item_key(exc.listing_id, exc.variant_id)]
        raise OperationError(409, "insufficient-stock", lines=[_problem(short, baskets.PROBLEM_STOCK)])
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id).one()
    _append_event(db, order, ORDER_PLACED, actor_user_uuid=user_uuid, actor_role=ROLE_CUSTOMER,
                  to_status=ORDER_PLACED)
    db.execute(update(Basket).where(Basket.id == order.basket_id, Basket.status == BASKET_ACTIVE)
               .values(status=BASKET_CHECKED_OUT, shop_order_id=order_id, updated_at=now)
               .execution_options(synchronize_session=False))
    operations.remember(db, scope, idem_key, order_id, 201)
    first = operations.commit_or_replay(db, scope, idem_key)
    if first is not None:
        return _mine(db, user_uuid, first), True
    return _mine(db, user_uuid, order_id), False


def _problem(priced: dict, problem: Optional[str] = None) -> dict:
    view = priced["view"]
    return {"line_id": view["line_id"], "listing_id": view["listing_id"], "variant_id": view["variant_id"],
            "problem": problem or priced["problem"]}


# ----------------------------- reads -----------------------------

def _mine(db: Session, user_uuid: str, order_id: str) -> dict:
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order_out(db, order, viewer="customer")


def mine(db: Session, user_uuid: str, order_id: str) -> dict:
    return _mine(db, user_uuid, order_id)


def _page(q, limit: int, cursor: Optional[str]):
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        when = inventory._dt(before[0])
        q = q.filter(or_(ShopOrder.created_at < when, (ShopOrder.created_at == when) & (ShopOrder.id < before[1])))
    rows = q.order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    return rows, (operations.encode_cursor(rows[-1].created_at.isoformat(), rows[-1].id) if more and rows else None)


def _status_filter(q, status: Optional[str]):
    if status is None:
        return q
    if status not in ORDER_STATES:
        raise OperationError(422, "state-unknown")
    return q.filter(ShopOrder.fulfilment_status == status)


def my_orders(db: Session, user_uuid: str, *, status: Optional[str] = None, limit: int = 20,
              cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    q = _status_filter(db.query(ShopOrder).filter(ShopOrder.buyer_uuid == user_uuid), status)
    rows, next_cursor = _page(q, limit, cursor)
    return [order_out(db, r, viewer="customer", full=False) for r in rows], next_cursor


def shop_orders(db: Session, authority, *, status: Optional[str] = None, limit: int = 20,
                cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    q = _status_filter(db.query(ShopOrder).filter(ShopOrder.shop_id == authority.shop_id), status)
    rows, next_cursor = _page(q, limit, cursor)
    return [order_out(db, r, viewer="member", authority=authority, full=False) for r in rows], next_cursor


def _shop_order(db: Session, authority, order_id: str) -> ShopOrder:
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id,
                                       ShopOrder.shop_id == authority.shop_id).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order


def shop_order(db: Session, authority, order_id: str) -> dict:
    return order_out(db, _shop_order(db, authority, order_id), viewer="member", authority=authority)


# ----------------------------- transitions -----------------------------

def _cas(db: Session, order: ShopOrder, changes: dict) -> None:
    """Move the order under a version check: of two concurrent moves, one wins and the other is told to re-read."""
    res = db.execute(update(ShopOrder).where(ShopOrder.id == order.id, ShopOrder.version == order.version,
                                             ShopOrder.fulfilment_status == order.fulfilment_status)
                     .values(version=ShopOrder.version + 1, updated_at=utcnow(), **changes)
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        raise OperationError(409, "order-changed")


def advance(db: Session, authority, order_id: str, to: str, note: Optional[str] = None) -> dict:
    """POST …/shop-orders/{id}/fulfilment — a member moves the order ONE legal step. The state is validated against
    the machine here (and again by the database guard); a client cannot set an arbitrary state."""
    if to not in ORDER_STATES:
        raise OperationError(422, "state-unknown")
    if to == ORDER_CANCELLED:
        raise OperationError(409, "use-cancel-route")
    order = _shop_order(db, authority, order_id)
    current, allowed = order.fulfilment_status, transitions_from(order.fulfilment_status, order.fulfilment_method)
    if to not in allowed:
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": current, "to": to,
                                                           "allowed": [s for s in allowed if s != ORDER_CANCELLED]})
    _cas(db, order, {"fulfilment_status": to})
    _append_event(db, order, to, actor_user_uuid=authority.user_uuid, actor_role=authority.role,
                  from_status=current, to_status=to, note=" ".join((note or "").split()) or None)
    db.commit()
    return shop_order(db, authority, order_id)


def _clean_reason(reason: Optional[str]) -> str:
    reason = " ".join((reason or "").split())
    if len(reason) < 3:
        raise OperationError(422, "reason-required")
    return reason[:300]


def _cancel(db: Session, order: ShopOrder, *, user_uuid: str, role: str, actor_kind: str, reason: str) -> None:
    """Cancel in ONE transaction: return every line's quantity to the unit it was taken from (a compensating
    ``order_cancelled`` ledger row each), then move the order — recording the reason and the responsible person."""
    current = order.fulfilment_status
    order_id, shop_id, business_id = str(order.id), str(order.shop_id), str(order.business_id)
    lines = db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order_id).all()
    movements = [inventory.Movement(business_id, shop_id, str(ln.listing_id), ln.variant_id, int(ln.quantity),
                                    REASON_ORDER_CANCELLED, user_uuid, actor_kind, REF_SHOP_ORDER, order_id)
                 for ln in lines]
    version = order.version
    try:
        inventory.change_units(db, movements)             # (an increase is never refused by the balance …)
    except inventory.InsufficientStock:
        # … but the DATABASE refuses a customer's stock return once the order is no longer `placed` (a concurrent
        # acceptance won the race: core/rls_operations.py): the order changed under this request
        db.rollback()
        raise OperationError(409, "order-changed")
    res = db.execute(update(ShopOrder).where(ShopOrder.id == order_id, ShopOrder.version == version,
                                             ShopOrder.fulfilment_status == current)
                     .values(version=ShopOrder.version + 1, updated_at=utcnow(), fulfilment_status=ORDER_CANCELLED,
                             cancel_reason=reason, cancelled_by=user_uuid, cancelled_role=role,
                             cancelled_at=utcnow())
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()                                    # a concurrent move won: the stock return is undone with it
        raise OperationError(409, "order-changed")
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id).one()
    _append_event(db, order, ORDER_CANCELLED, actor_user_uuid=user_uuid, actor_role=role, from_status=current,
                  to_status=ORDER_CANCELLED, note=reason)
    db.commit()


def cancel_by_shop(db: Session, authority, order_id: str, reason: Optional[str]) -> dict:
    reason = _clean_reason(reason)
    order = _shop_order(db, authority, order_id)
    if order.fulfilment_status not in ORDER_CANCELLABLE:
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": order.fulfilment_status, "to": ORDER_CANCELLED,
                                                           "allowed": []})
    _cancel(db, order, user_uuid=authority.user_uuid, role=authority.role,
            actor_kind=operations.actor_kind(authority), reason=reason)
    return shop_order(db, authority, order_id)


def cancel_by_customer(db: Session, user_uuid: str, order_id: str, reason: Optional[str]) -> dict:
    reason = _clean_reason(reason)
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    if order.fulfilment_status != ORDER_PLACED:           # once accepted, the shop cancels
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": order.fulfilment_status, "to": ORDER_CANCELLED,
                                                           "allowed": []})
    _cancel(db, order, user_uuid=user_uuid, role=ROLE_CUSTOMER, actor_kind=ACTOR_CUSTOMER, reason=reason)
    return _mine(db, user_uuid, order_id)


# ----------------------------- notes (F-25: operational assistance on an order) -----------------------------

def _note(db: Session, order: ShopOrder, *, user_uuid: str, role: str, note: Optional[str]) -> None:
    note = " ".join((note or "").split())
    if not note:
        raise OperationError(422, "note-required")
    if order.fulfilment_status in ORDER_TERMINAL:
        db.rollback()
        raise OperationError(409, "order-closed")
    _cas(db, order, {})                                  # serialises concurrent writers of the history (the version)
    _append_event(db, order, ORDER_EVENT_NOTE, actor_user_uuid=user_uuid, actor_role=role, note=note[:500])
    db.commit()


def note_by_shop(db: Session, authority, order_id: str, note: Optional[str]) -> dict:
    _note(db, _shop_order(db, authority, order_id), user_uuid=authority.user_uuid, role=authority.role, note=note)
    return shop_order(db, authority, order_id)


def note_by_customer(db: Session, user_uuid: str, order_id: str, note: Optional[str]) -> dict:
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    _note(db, order, user_uuid=user_uuid, role=ROLE_CUSTOMER, note=note)
    return _mine(db, user_uuid, order_id)
