"""Inventory (M9 / WP-C9, F-22): balances, the append-only ledger, adjustments, transfers, suppliers.

THE STOCK POLICY (the contract: docs/commerce/shop-operations.md §7.1)

  * A STOCK-HOLDING UNIT is a listing without variants (``listings.stock_qty``) or one variant
    (``listing_variants.stock_qty``). A listing WITH variants holds no stock of its own: its ``stock_qty`` is the sum
    of its active variants — an aggregate this module keeps in the same transaction, so the feed's existing stock
    gate (``stock_qty > 0``) keeps meaning "something of it is in stock".
  * EVERY change of a unit is ``change_unit``: ONE conditional statement moves the balance (``… SET stock = stock + d
    WHERE stock + d >= 0`` — concurrent transactions serialise on the row; the one that would go below zero changes
    nothing and is refused) and one ``inventory_ledger`` row records it — delta, the resulting balance, the reason, the
    acting person, the reference — in the same transaction. Nothing else writes a balance.
  * The ledger is APPEND-ONLY (grants + a database trigger). A correction is a compensating row.
  * Lock order (no deadlocks): a transaction that moves several units moves them in ascending ``item_key`` order and
    only then touches the aggregates, in ascending listing id (``change_units``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.database import utcnow
from PE.commerce.models.listing import CATALOGUE_REMOVED, POST_KIND_PRODUCT, Listing
from PE.commerce.models.operations import (
    ACTOR_OWNER, InventoryLedger, ListingVariant, REASON_CORRECTION, REASON_DAMAGED, REASON_FOUND, REASON_LOST,
    REASON_RECEIVED, REASON_RETURNED, REASON_STOCK_TAKE, REASON_TRANSFER_IN, REASON_TRANSFER_OUT, REF_SUPPLIER,
    REF_TRANSFER, StockTransfer, Supplier, SupplierPrice, item_key,
)
from PE.commerce.models.seller import Shop
from PE.commerce.services import memberships, operations
from PE.commerce.services.operations import OperationError

# The reasons an adjustment may name, and the sign its delta must have (0 = either).
ADJUSTMENT_REASONS: dict[str, int] = {
    REASON_RECEIVED: 1, REASON_FOUND: 1, REASON_RETURNED: -1, REASON_DAMAGED: -1, REASON_LOST: -1,
    REASON_CORRECTION: 0, REASON_STOCK_TAKE: 0,
}
SET_TO_REASONS = (REASON_STOCK_TAKE, REASON_CORRECTION)
SUPPLIER_REASONS = (REASON_RECEIVED, REASON_RETURNED)


class InsufficientStock(OperationError):
    def __init__(self, listing_id: str, variant_id: Optional[str]) -> None:
        super().__init__(409, "insufficient-stock")
        self.listing_id, self.variant_id = listing_id, variant_id


@dataclass(frozen=True)
class Movement:
    """One change of one stock-holding unit, to be applied by ``change_units``."""
    business_id: str
    shop_id: str
    listing_id: str
    variant_id: Optional[str]
    delta: int
    reason: str
    actor_user_uuid: str
    actor_kind: str
    reference_type: Optional[str] = None
    reference_id: Optional[str] = None
    note: Optional[str] = None

    @property
    def key(self) -> str:
        return item_key(self.listing_id, self.variant_id)


def _move_balance(db: Session, listing_id: str, variant_id: Optional[str], delta: int) -> Optional[int]:
    """The conditional statement: the new balance, or None when the unit would go below zero (nothing changed)."""
    if variant_id is not None:
        table, where = ListingVariant, (ListingVariant.id == variant_id, ListingVariant.listing_id == listing_id)
    else:
        table, where = Listing, (Listing.id == listing_id,)
    values = {"stock_qty": table.stock_qty + delta}
    if variant_id is not None:
        values["updated_at"] = utcnow()
    res = db.execute(update(table).where(*where, table.stock_qty + delta >= 0).values(**values)
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        return None
    return db.execute(select(table.stock_qty).where(*where)).scalar_one()


def _append(db: Session, m: Movement, balance_after: int) -> InventoryLedger:
    row = InventoryLedger(
        business_id=m.business_id, shop_id=m.shop_id, listing_id=m.listing_id, variant_id=m.variant_id,
        delta=m.delta, balance_after=balance_after, reason=m.reason, actor_user_uuid=m.actor_user_uuid,
        actor_kind=m.actor_kind, reference_type=m.reference_type, reference_id=m.reference_id,
        note=(m.note or None), created_at=utcnow())
    db.add(row)
    db.flush()                       # the balance and its row, one after the other, under the unit's row lock
    return row


def change_units(db: Session, movements: Iterable[Movement]) -> list[InventoryLedger]:
    """Apply the movements in the caller's transaction — units in ascending key order, then the aggregates of
    listings with variants in ascending id order. Raises InsufficientStock (the caller rolls back: nothing of the
    transaction stays). Returns the ledger rows in the order of ``movements``. The caller commits."""
    movements = list(movements)
    rows: dict[int, InventoryLedger] = {}
    aggregates: dict[str, int] = {}
    for index, m in sorted(enumerate(movements), key=lambda pair: (pair[1].key, pair[0])):
        balance = _move_balance(db, m.listing_id, m.variant_id, m.delta)
        if balance is None:
            raise InsufficientStock(m.listing_id, m.variant_id)
        rows[index] = _append(db, m, balance)
        if m.variant_id is not None:
            aggregates[m.listing_id] = aggregates.get(m.listing_id, 0) + m.delta
    for listing_id in sorted(aggregates):
        if aggregates[listing_id]:
            db.execute(update(Listing).where(Listing.id == listing_id)
                       .values(stock_qty=Listing.stock_qty + aggregates[listing_id])
                       .execution_options(synchronize_session=False))
    db.expire_all()                  # balances were written by statements: nothing cached is trusted afterwards
    return [rows[i] for i in range(len(movements))]


def change_unit(db: Session, movement: Movement) -> InventoryLedger:
    return change_units(db, [movement])[0]


def record_opening(db: Session, *, business_id: str, shop_id: str, listing_id: str, variant_id: Optional[str],
                   quantity: int, actor_user_uuid: str, actor_kind: str) -> InventoryLedger:
    """The opening balance of a unit that was just created holding ``quantity`` (its row already carries it)."""
    from PE.commerce.models.operations import REASON_OPENING
    return _append(db, Movement(business_id, shop_id, listing_id, variant_id, quantity, REASON_OPENING,
                                actor_user_uuid, actor_kind), quantity)


def record_listing_set(db: Session, listing: Listing, new_qty: int, *, reason: str, actor_user_uuid: str,
                       actor_kind: str = ACTOR_OWNER, business_id: Optional[str] = None,
                       note: Optional[str] = None) -> Optional[InventoryLedger]:
    """Set the balance of a listing WITHOUT variants to ``new_qty`` (the legacy stock endpoints and the bulk CSV:
    an absolute count, the listing row locked by the caller) and write its ledger row. None when nothing changed."""
    delta = int(new_qty) - int(listing.stock_qty)
    if delta == 0:
        return None
    if business_id is None:
        business_id = db.query(Shop.business_id).filter(Shop.id == listing.shop_id).scalar()
    listing.stock_qty = int(new_qty)
    db.flush()
    return _append(db, Movement(str(business_id), str(listing.shop_id), str(listing.id), None, delta, reason,
                                actor_user_uuid, actor_kind, note=note), int(new_qty))


# ----------------------------- the unit a request names -----------------------------

def shop_listing(db: Session, shop_id: str, listing_id: str, *, for_update: bool = False) -> Listing:
    """A catalogue item (a product listing) of THIS shop, or 404 ``item-not-found``."""
    q = db.query(Listing).filter(Listing.id == listing_id, Listing.shop_id == shop_id,
                                 Listing.post_kind == POST_KIND_PRODUCT)
    if for_update:
        q = q.populate_existing().with_for_update()
    listing = q.one_or_none()
    if listing is None:
        raise OperationError(404, "item-not-found")
    return listing


def unit(db: Session, shop_id: str, listing_id: str, variant_id: Optional[str], *,
         for_update: bool = False) -> tuple[Listing, Optional[ListingVariant]]:
    """The stock-holding unit a request names in this shop: (listing, variant | None). 404 ``item-not-found`` /
    ``variant-not-found``; 409 ``variant-required`` when the item has variants and none was named."""
    listing = shop_listing(db, shop_id, listing_id, for_update=for_update and variant_id is None)
    if variant_id is None:
        if listing.has_variants:
            raise OperationError(409, "variant-required")
        return listing, None
    q = db.query(ListingVariant).filter(ListingVariant.id == variant_id, ListingVariant.listing_id == listing.id,
                                        ListingVariant.is_active.is_(True))
    if for_update:
        q = q.populate_existing().with_for_update()
    variant = q.one_or_none()
    if variant is None:
        raise OperationError(404, "variant-not-found")
    return listing, variant


# ----------------------------- reads -----------------------------

def _row(listing: Listing, variant: Optional[ListingVariant]) -> dict:
    qty = int(variant.stock_qty if variant is not None else listing.stock_qty)
    threshold = int(listing.low_stock_threshold or 0)
    return {"listing_id": str(listing.id), "variant_id": str(variant.id) if variant is not None else None,
            "title": listing.title, "variant_name": variant.name if variant is not None else None,
            "sku": variant.sku if variant is not None else None, "status": listing.catalogue_status,
            "stock_qty": qty, "low_stock_threshold": threshold, "is_out_of_stock": qty <= 0,
            "is_low_stock": 0 < qty <= threshold if threshold > 0 else False}


def balances(db: Session, shop_id: str, *, low: bool = False, limit: int = 100,
             cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    """One row per stock-holding unit of the shop (title order). ``low``: only low / out of stock."""
    q = db.query(Listing).filter(Listing.shop_id == shop_id, Listing.post_kind == POST_KIND_PRODUCT,
                                 Listing.catalogue_status != CATALOGUE_REMOVED)
    after = operations.decode_cursor(cursor, 2)
    if after is not None:
        q = q.filter(or_(func.lower(Listing.title) > after[0],
                         (func.lower(Listing.title) == after[0]) & (Listing.id > after[1])))
    listings = q.order_by(func.lower(Listing.title), Listing.id).limit(limit + 1).all()
    more, listings = len(listings) > limit, listings[:limit]
    variants: dict[str, list[ListingVariant]] = {}
    ids = [li.id for li in listings if li.has_variants]
    if ids:
        for v in db.query(ListingVariant).filter(ListingVariant.listing_id.in_(ids), ListingVariant.is_active.is_(
                True)).order_by(ListingVariant.position, ListingVariant.name).all():
            variants.setdefault(v.listing_id, []).append(v)
    out = []
    for li in listings:
        rows = [_row(li, v) for v in variants.get(li.id, [])] if li.has_variants else [_row(li, None)]
        out += [r for r in rows if not low or r["is_out_of_stock"] or r["is_low_stock"]]
    next_cursor = operations.encode_cursor(listings[-1].title.lower(), listings[-1].id) if more and listings else None
    return out, next_cursor


def entry_out(row: InventoryLedger) -> dict:
    return {"id": int(row.id), "shop_id": str(row.shop_id), "listing_id": str(row.listing_id),
            "variant_id": row.variant_id, "delta": int(row.delta), "balance_after": int(row.balance_after),
            "reason": row.reason, "actor_user_uuid": row.actor_user_uuid, "actor_kind": row.actor_kind,
            "reference_type": row.reference_type, "reference_id": row.reference_id, "note": row.note,
            "created_at": row.created_at}


def ledger(db: Session, shop_id: str, *, listing_id: Optional[str] = None, variant_id: Optional[str] = None,
           reason: Optional[str] = None, limit: int = 50, cursor: Optional[str] = None) -> tuple[list[dict],
                                                                                              Optional[str]]:
    q = db.query(InventoryLedger).filter(InventoryLedger.shop_id == shop_id)
    if listing_id:
        q = q.filter(InventoryLedger.listing_id == listing_id)
    if variant_id:
        q = q.filter(InventoryLedger.variant_id == variant_id)
    if reason:
        q = q.filter(InventoryLedger.reason == reason)
    before = operations.decode_cursor(cursor, 1)
    if before is not None:
        if not before[0].isdigit():
            raise OperationError(422, "cursor-invalid")
        q = q.filter(InventoryLedger.id < int(before[0]))
    rows = q.order_by(InventoryLedger.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    return [entry_out(r) for r in rows], (operations.encode_cursor(rows[-1].id) if more and rows else None)


def reconcile(db: Session, shop_id: str) -> list[str]:
    """What is inconsistent between the balances and the ledger of a shop (empty = consistent): for every unit with
    ledger rows, each row continues the previous one (``previous balance + delta = balance_after``) and the last
    ``balance_after`` is the unit's balance. Used by the tests and by an operator's audit."""
    problems: list[str] = []
    rows = db.query(InventoryLedger).filter(InventoryLedger.shop_id == shop_id).order_by(InventoryLedger.id).all()
    last: dict[str, int] = {}
    for r in rows:
        key = item_key(r.listing_id, r.variant_id)
        if key in last and last[key] + r.delta != r.balance_after:
            problems.append(f"ledger row {r.id} of {key}: {last[key]} + {r.delta} is not {r.balance_after}")
        last[key] = r.balance_after
    for key, balance in last.items():
        listing_id, _, variant_id = key.partition(":")
        if variant_id:
            actual = db.query(ListingVariant.stock_qty).filter(ListingVariant.id == variant_id).scalar()
        else:
            row = db.query(Listing.stock_qty, Listing.has_variants).filter(Listing.id == listing_id).first()
            if row is None or row.has_variants:
                continue                                 # an item converted to variants: its own balance ended at 0
            actual = row.stock_qty
        if actual != balance:
            problems.append(f"{key}: the balance is {actual}, the ledger ends at {balance}")
    for listing_id, total in db.query(ListingVariant.listing_id, func.coalesce(func.sum(ListingVariant.stock_qty), 0)
                                      ).filter(ListingVariant.shop_id == shop_id).group_by(ListingVariant.listing_id):
        shown = db.query(Listing.stock_qty).filter(Listing.id == listing_id).scalar()
        if shown != total:
            problems.append(f"{listing_id}: shows {shown}, its variants hold {total}")
    return problems


# ----------------------------- adjustments -----------------------------

def adjust(db: Session, authority, *, listing_id: str, variant_id: Optional[str], delta: Optional[int],
           set_to: Optional[int], reason: str, note: Optional[str], supplier_id: Optional[str],
           idem_key: str) -> tuple[dict, bool]:
    """POST /shops/{shop_id}/inventory/adjustments → ({entry, stock_qty, item}, replayed)."""
    shop_id = authority.shop_id
    scope = operations.scope("inventory-adjust", authority.user_uuid, shop_id)
    first = operations.replayed(db, scope, idem_key)
    if first is not None:
        return _adjustment_out(db, shop_id, int(first)), True
    if reason not in ADJUSTMENT_REASONS:
        raise OperationError(422, "reason-invalid")
    if (delta is None) == (set_to is None):
        raise OperationError(422, "delta-or-set-to")
    if set_to is not None and reason not in SET_TO_REASONS:
        raise OperationError(422, "reason-invalid")
    if delta is not None and (delta == 0 or ADJUSTMENT_REASONS[reason] * delta < 0):
        raise OperationError(422, "reason-sign-mismatch")
    reference = (None, None)
    if supplier_id is not None:
        if reason not in SUPPLIER_REASONS:
            raise OperationError(422, "supplier-not-applicable")
        if db.query(Supplier.id).filter(Supplier.id == supplier_id,
                                        Supplier.business_id == authority.business_id).first() is None:
            raise OperationError(404, "supplier-not-found")
        reference = (REF_SUPPLIER, supplier_id)
    listing, variant = unit(db, shop_id, listing_id, variant_id, for_update=True)
    if listing.catalogue_status == CATALOGUE_REMOVED:
        db.rollback()
        raise OperationError(409, "item-removed")
    if set_to is not None:
        delta = int(set_to) - int(variant.stock_qty if variant is not None else listing.stock_qty)
        if delta == 0:
            db.rollback()
            raise OperationError(409, "no-change")
    try:
        entry = change_unit(db, Movement(authority.business_id, shop_id, str(listing.id),
                                         str(variant.id) if variant is not None else None, int(delta), reason,
                                         authority.user_uuid, operations.actor_kind(authority),
                                         reference[0], reference[1], note))
    except InsufficientStock:
        db.rollback()
        raise
    entry_id = int(entry.id)
    operations.remember(db, scope, idem_key, str(entry_id), 201)
    first = operations.commit_or_replay(db, scope, idem_key)
    if first is not None:
        return _adjustment_out(db, shop_id, int(first)), True
    return _adjustment_out(db, shop_id, entry_id), False


def _adjustment_out(db: Session, shop_id: str, entry_id: int) -> dict:
    entry = db.query(InventoryLedger).filter(InventoryLedger.id == entry_id,
                                             InventoryLedger.shop_id == shop_id).one()
    listing = db.query(Listing).filter(Listing.id == entry.listing_id).one()
    variant = db.query(ListingVariant).filter(ListingVariant.id == entry.variant_id).one_or_none() \
        if entry.variant_id else None
    item = _row(listing, variant)
    return {"entry": entry_out(entry), "stock_qty": item["stock_qty"], "item": item}


# ----------------------------- transfers between branches of ONE business -----------------------------

def transfer_out(db: Session, transfer: StockTransfer, visible_shops: Optional[set] = None) -> dict:
    q = db.query(InventoryLedger).filter(InventoryLedger.reference_type == REF_TRANSFER,
                                         InventoryLedger.reference_id == str(transfer.id))
    entries = sorted(q.all(), key=lambda r: (r.reason != REASON_TRANSFER_OUT, r.id))
    if visible_shops is not None:
        entries = [e for e in entries if e.shop_id in visible_shops]
    return {"id": str(transfer.id), "business_id": str(transfer.business_id),
            "from_shop_id": str(transfer.from_shop_id), "to_shop_id": str(transfer.to_shop_id),
            "from": {"listing_id": transfer.from_listing_id, "variant_id": transfer.from_variant_id},
            "to": {"listing_id": transfer.to_listing_id, "variant_id": transfer.to_variant_id},
            "quantity": int(transfer.quantity), "actor_user_uuid": transfer.actor_user_uuid,
            "actor_kind": transfer.actor_kind, "note": transfer.note, "created_at": transfer.created_at,
            "entries": [entry_out(e) for e in entries]}


def transfer(db: Session, authority, *, from_listing_id: str, from_variant_id: Optional[str], to_shop_id: str,
             to_listing_id: str, to_variant_id: Optional[str], quantity: int, note: Optional[str],
             idem_key: str) -> tuple[dict, bool]:
    """POST /shops/{shop_id}/inventory/transfers — ``authority`` is the caller's in the SOURCE shop (the engine
    allowed inventory.transfer.manage there). ONE transaction: the source decreased (refused when it would go
    negative), the destination increased, the transfer row and two linked ledger rows written — or nothing."""
    source_shop = authority.shop_id
    scope = operations.scope("inventory-transfer", authority.user_uuid, source_shop)
    first = operations.replayed(db, scope, idem_key)
    if first is not None:
        return transfer_out(db, db.query(StockTransfer).filter(StockTransfer.id == first).one()), True
    if to_shop_id == source_shop:
        raise OperationError(409, "transfer-same-shop")
    # the caller's authority in the DESTINATION: resolved exactly as for a path shop (not the Owner and no
    # membership in force → the uniform 404), then the same permission
    destination = memberships.shop_authority(db, authority.user_uuid, to_shop_id)
    if destination is None:
        raise OperationError(404, "not-found")
    if destination.outcome("inventory.transfer.manage") != perms.ALLOWED:
        raise OperationError(403, "permission-denied", permission="inventory.transfer.manage")
    if destination.business_id != authority.business_id:
        raise OperationError(409, "transfer-cross-business")
    source, source_variant = unit(db, source_shop, from_listing_id, from_variant_id)
    target, target_variant = unit(db, to_shop_id, to_listing_id, to_variant_id)
    if CATALOGUE_REMOVED in (source.catalogue_status, target.catalogue_status):
        raise OperationError(409, "item-removed")
    row = StockTransfer(
        business_id=authority.business_id, from_shop_id=source_shop, to_shop_id=to_shop_id,
        from_listing_id=str(source.id), from_variant_id=str(source_variant.id) if source_variant else None,
        to_listing_id=str(target.id), to_variant_id=str(target_variant.id) if target_variant else None,
        quantity=int(quantity), actor_user_uuid=authority.user_uuid, actor_kind=operations.actor_kind(authority),
        note=(note or None), created_at=utcnow())
    db.add(row)
    db.flush()
    transfer_id = str(row.id)
    common = dict(actor_user_uuid=authority.user_uuid, actor_kind=operations.actor_kind(authority),
                  reference_type=REF_TRANSFER, reference_id=transfer_id, note=(note or None))
    try:
        change_units(db, [
            Movement(authority.business_id, source_shop, row.from_listing_id, row.from_variant_id, -int(quantity),
                     REASON_TRANSFER_OUT, **common),
            Movement(authority.business_id, to_shop_id, row.to_listing_id, row.to_variant_id, int(quantity),
                     REASON_TRANSFER_IN, **common)])
    except InsufficientStock:
        db.rollback()
        raise
    operations.remember(db, scope, idem_key, transfer_id, 201)
    first = operations.commit_or_replay(db, scope, idem_key)
    if first is not None:
        return transfer_out(db, db.query(StockTransfer).filter(StockTransfer.id == first).one()), True
    return transfer_out(db, db.query(StockTransfer).filter(StockTransfer.id == transfer_id).one()), False


def transfers(db: Session, authority, *, limit: int = 20, cursor: Optional[str] = None) -> tuple[list[dict],
                                                                                             Optional[str]]:
    shop_id = authority.shop_id
    q = db.query(StockTransfer).filter(or_(StockTransfer.from_shop_id == shop_id, StockTransfer.to_shop_id == shop_id))
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        q = q.filter(or_(StockTransfer.created_at < _dt(before[0]),
                         (StockTransfer.created_at == _dt(before[0])) & (StockTransfer.id < before[1])))
    rows = q.order_by(StockTransfer.created_at.desc(), StockTransfer.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    visible: set = set()
    for other in {r.from_shop_id for r in rows} | {r.to_shop_id for r in rows}:
        a = memberships.shop_authority(db, authority.user_uuid, other)
        if a is not None and a.outcome("inventory.stock.read") == perms.ALLOWED:
            visible.add(other)
    out = [transfer_out(db, r, visible) for r in rows]
    return out, (operations.encode_cursor(rows[-1].created_at.isoformat(), rows[-1].id) if more and rows else None)


def _dt(value: str):
    from datetime import datetime
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise OperationError(422, "cursor-invalid")


# ----------------------------- suppliers (business-level, private) -----------------------------

def require_business_wide(authority) -> None:
    """A supplier is the BUSINESS's record: the Owner, or a member whose membership is business-wide."""
    if authority.role != perms.OWNER and authority.membership_shop_id is not None:
        raise OperationError(403, "permission-denied", permission="inventory.supplier.manage",
                             reason="business-wide-membership-required")


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = " ".join(value.split())
    return value or None


def supplier_out(db: Session, supplier: Supplier, *, with_prices: bool) -> dict:
    prices = None
    if with_prices:
        rows = db.query(SupplierPrice).filter(SupplierPrice.supplier_id == supplier.id).order_by(
            SupplierPrice.item_key).all()
        prices = [{"id": str(p.id), "listing_id": p.listing_id, "variant_id": p.variant_id,
                   "cost_cents": int(p.cost_cents), "currency": p.currency, "note": p.note,
                   "updated_at": p.updated_at} for p in rows]
    return {"id": str(supplier.id), "business_id": str(supplier.business_id), "name": supplier.name,
            "contact_name": supplier.contact_name, "phone": supplier.phone, "email": supplier.email,
            "notes": supplier.notes, "is_active": bool(supplier.is_active), "created_at": supplier.created_at,
            "updated_at": supplier.updated_at, "prices": prices}


def suppliers(db: Session, authority, include_inactive: bool = False) -> list[dict]:
    require_business_wide(authority)
    q = db.query(Supplier).filter(Supplier.business_id == authority.business_id)
    if not include_inactive:
        q = q.filter(Supplier.is_active.is_(True))
    return [supplier_out(db, s, with_prices=False) for s in q.order_by(Supplier.name_key, Supplier.id).all()]


def _supplier(db: Session, authority, supplier_id: str) -> Supplier:
    require_business_wide(authority)
    row = db.query(Supplier).filter(Supplier.id == supplier_id,
                                    Supplier.business_id == authority.business_id).one_or_none()
    if row is None:
        raise OperationError(404, "supplier-not-found")
    return row


def get_supplier(db: Session, authority, supplier_id: str) -> dict:
    return supplier_out(db, _supplier(db, authority, supplier_id), with_prices=True)


def create_supplier(db: Session, authority, values: dict) -> dict:
    require_business_wide(authority)
    name = _clean(values.get("name"))
    if not name:
        raise OperationError(422, "name-required")
    row = Supplier(business_id=authority.business_id, name=name, name_key=name.lower(),
                   contact_name=_clean(values.get("contact_name")), phone=_clean(values.get("phone")),
                   email=_clean(values.get("email")), notes=(values.get("notes") or "").strip() or None,
                   created_by=authority.user_uuid)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "supplier-name-taken")
    db.refresh(row)
    return supplier_out(db, row, with_prices=True)


def update_supplier(db: Session, authority, supplier_id: str, values: dict) -> dict:
    row = _supplier(db, authority, supplier_id)
    if "name" in values:
        name = _clean(values["name"])
        if not name:
            raise OperationError(422, "name-required")
        row.name, row.name_key = name, name.lower()
    for field in ("contact_name", "phone", "email"):
        if field in values:
            setattr(row, field, _clean(values[field]))
    if "notes" in values:
        row.notes = (values["notes"] or "").strip() or None
    if "is_active" in values and values["is_active"] is not None:
        row.is_active = bool(values["is_active"])
    row.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "supplier-name-taken")
    db.refresh(row)
    return supplier_out(db, row, with_prices=True)


def put_supplier_price(db: Session, authority, supplier_id: str, *, listing_id: str, variant_id: Optional[str],
                       cost_cents: int, currency: str, note: Optional[str]) -> dict:
    supplier = _supplier(db, authority, supplier_id)
    # the item is an item of a shop OF THIS BUSINESS (any branch)
    listing = db.query(Listing).join(Shop, Shop.id == Listing.shop_id).filter(
        Listing.id == listing_id, Shop.business_id == authority.business_id,
        Listing.post_kind == POST_KIND_PRODUCT).one_or_none()
    if listing is None:
        raise OperationError(404, "item-not-found")
    if variant_id is not None and db.query(ListingVariant.id).filter(
            ListingVariant.id == variant_id, ListingVariant.listing_id == listing.id).first() is None:
        raise OperationError(404, "variant-not-found")
    key = item_key(str(listing.id), variant_id)
    row = db.query(SupplierPrice).filter(SupplierPrice.supplier_id == supplier.id,
                                         SupplierPrice.item_key == key).one_or_none()
    if row is None:
        row = SupplierPrice(supplier_id=str(supplier.id), business_id=authority.business_id,
                            listing_id=str(listing.id), variant_id=variant_id, item_key=key,
                            cost_cents=int(cost_cents), currency=currency, note=_clean(note),
                            updated_by=authority.user_uuid)
        db.add(row)
    else:
        row.cost_cents, row.currency, row.note = int(cost_cents), currency, _clean(note)
        row.updated_by, row.updated_at = authority.user_uuid, utcnow()
    try:
        db.commit()
    except IntegrityError:                                # a concurrent first price of the same item: retry once
        db.rollback()
        return put_supplier_price(db, authority, supplier_id, listing_id=listing_id, variant_id=variant_id,
                                  cost_cents=cost_cents, currency=currency, note=note)
    return supplier_out(db, db.query(Supplier).filter(Supplier.id == supplier_id).one(), with_prices=True)


def delete_supplier_price(db: Session, authority, supplier_id: str, price_id: str) -> None:
    supplier = _supplier(db, authority, supplier_id)
    row = db.query(SupplierPrice).filter(SupplierPrice.id == price_id,
                                         SupplierPrice.supplier_id == supplier.id).one_or_none()
    if row is None:
        raise OperationError(404, "price-not-found")
    db.delete(row)
    db.commit()
