"""Request / response schemas of the core shop operations (M9 / WP-C9) — the contract of
docs/commerce/shop-operations.md.

Two families, kept apart on purpose (AC-C9-6):

  * PUBLIC / CUSTOMER models (``Public…``, ``Basket…``, ``ShopOrderOut`` in its customer view): published fields
    only. They carry NO stock quantity, threshold, SKU, supplier field, ledger field or sales figure — availability
    is a boolean. tests/test_api_disclosure.py walks the OpenAPI schema of every public route for those names.
  * PRIVATE (member) models: the seller-console shapes, returned only by membership-bound routes.

Requests refuse unknown fields (``extra="forbid"``): a client cannot send a price, a total, a state or a tenant the
server did not ask for.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from PE.commerce.core.categories import is_valid_category
from PE.commerce.schemas.catalog import (
    DESCRIPTION_MAX_LEN, MAX_MEDIA_URLS, SHOP_CONTACT_MAX_LEN, SHOP_DESCRIPTION_MAX_CHARS,
    SHOP_DESCRIPTION_MAX_WORDS, HeroMediaList, HeroMediaOut, MediaUrl, OptionalMediaUrl,
)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def provided(self) -> dict:
        """Only the fields the request actually set (a PATCH changes nothing else)."""
        return self.model_dump(include=set(self.model_fields_set))


def _at_least_one(model: "_Request") -> "_Request":
    if not model.model_fields_set:
        raise ValueError("provide at least one field")
    return model


# ============================= branch profile, settings, hours =============================

def _shop_category(value: Optional[str]) -> Optional[str]:
    if value is not None and not is_valid_category(value):
        raise ValueError("unknown shop category")
    return value


def _shop_description(value: Optional[str]) -> Optional[str]:
    if value is not None and len(value.split()) > SHOP_DESCRIPTION_MAX_WORDS:
        raise ValueError(f"description must be at most {SHOP_DESCRIPTION_MAX_WORDS} words")
    return value


class BranchProfileUpdate(_Request):
    name: Optional[str] = Field(default=None, min_length=1, max_length=160)
    description: Annotated[Optional[str], AfterValidator(_shop_description)] = Field(
        default=None, max_length=SHOP_DESCRIPTION_MAX_CHARS)
    contact: Optional[str] = Field(default=None, max_length=SHOP_CONTACT_MAX_LEN)
    avatar_url: OptionalMediaUrl = Field(default=None, max_length=512)
    banner_url: OptionalMediaUrl = Field(default=None, max_length=512)
    category: Annotated[Optional[str], AfterValidator(_shop_category)] = None
    # The storefront hero slides, in order, REPLACED as a whole (≤ 6; each {kind: image|video, url, alt?}; every
    # url under the media policy). [] clears; null is refused (send [] to clear).
    hero_media: Optional[HeroMediaList] = None

    @model_validator(mode="after")
    def _check(self):
        _at_least_one(self)
        if "name" in self.model_fields_set and (self.name is None or not self.name.strip()):
            raise ValueError("name may not be empty")
        if "hero_media" in self.model_fields_set and self.hero_media is None:
            raise ValueError("hero_media may not be null (send [] to clear)")
        return self


class BranchLocationUpdate(_Request):
    floor: Optional[str] = Field(default=None, max_length=40)
    unit: Optional[str] = Field(default=None, max_length=40)
    shop_number: Optional[str] = Field(default=None, max_length=40)
    entrance: Optional[str] = Field(default=None, max_length=120)
    wayfinding: Optional[str] = Field(default=None, max_length=500)

    _check = model_validator(mode="after")(_at_least_one)


class SettingsUpdate(_Request):
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=64)
    collection_offered: Optional[bool] = None
    delivery_offered: Optional[bool] = None
    preparation_minutes: Optional[int] = Field(default=None, ge=0, le=10080)

    @model_validator(mode="after")
    def _check(self):
        _at_least_one(self)
        for name in ("timezone", "collection_offered", "delivery_offered"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        return self


class WeeklyInterval(_Request):
    weekday: int = Field(ge=0, le=6)
    opens: str = Field(pattern=r"^\d{2}:\d{2}$")
    closes: str = Field(pattern=r"^\d{2}:\d{2}$")


class WeeklyHoursPut(_Request):
    weekly: list[WeeklyInterval] = Field(max_length=21)


class HoursExceptionPut(_Request):
    closed: bool
    opens: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    closes: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    note: Optional[str] = Field(default=None, max_length=200)


class WeeklyIntervalOut(BaseModel):
    weekday: int
    opens: str
    closes: str
    overnight: bool


class HoursExceptionOut(BaseModel):
    date: date
    closed: bool
    opens: Optional[str] = None
    closes: Optional[str] = None
    note: Optional[str] = None


class OpenStatusOut(BaseModel):
    state: Literal["open", "closed", "unknown"]
    open_now: Optional[bool] = None
    next_change_at: Optional[datetime] = None
    next_change_local: Optional[datetime] = None
    evaluated_at: datetime
    timezone: str


class FulfilmentOut(BaseModel):
    collection_offered: bool
    delivery_offered: bool
    preparation_minutes: Optional[int] = None


class PublicHoursOut(BaseModel):
    """GET /shops/{shop_id}/hours — published."""
    shop_id: str
    timezone: str
    weekly: list[WeeklyIntervalOut]
    exceptions: list[HoursExceptionOut]
    status: OpenStatusOut
    fulfilment: FulfilmentOut


class BranchProfileOut(BaseModel):
    name: str
    description: Optional[str] = None
    contact: Optional[str] = None
    avatar_url: Optional[str] = None
    banner_url: Optional[str] = None
    hero_media: list[HeroMediaOut] = Field(default_factory=list)
    category: Optional[str] = None
    handle: Optional[str] = None


class BranchLocationOut(BaseModel):
    floor: Optional[str] = None
    unit: Optional[str] = None
    shop_number: Optional[str] = None
    entrance: Optional[str] = None
    wayfinding: Optional[str] = None
    location_status: str
    wsp_id: Optional[str] = None
    building_identity_status: Optional[str] = None


class BranchSettingsOut(FulfilmentOut):
    timezone: str
    updated_at: Optional[datetime] = None


class BranchHoursOut(BaseModel):
    weekly: list[WeeklyIntervalOut]
    exceptions: list[HoursExceptionOut]


class BranchOut(BaseModel):
    """GET /shops/{shop_id}/branch — the branch as its members see it (private)."""
    shop_id: str
    business_id: str
    role: str
    profile: BranchProfileOut
    location: BranchLocationOut
    settings: BranchSettingsOut
    hours: BranchHoursOut
    status: OpenStatusOut


# ============================= catalogue =============================

class ProductCategoryOut(BaseModel):
    slug: str
    name: str
    kind: Literal["product", "service"]


class ProductCategoriesOut(BaseModel):
    categories: list[ProductCategoryOut]


ItemKind = Literal["product", "service"]
PricingMode = Literal["fixed", "bargain"]


class ItemCreate(_Request):
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=DESCRIPTION_MAX_LEN)
    media_urls: Optional[list[MediaUrl]] = Field(default=None, max_length=MAX_MEDIA_URLS)
    item_kind: ItemKind = "product"
    product_category: Optional[str] = Field(default=None, max_length=40)
    price_cents: int = Field(ge=1, le=2_000_000_000)
    currency: str = Field(default="KES", min_length=3, max_length=3)
    pricing_mode: PricingMode = "fixed"
    stock_qty: int = Field(default=0, ge=0, le=1_000_000)
    low_stock_threshold: int = Field(default=0, ge=0, le=1_000_000)


class ItemUpdate(_Request):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=DESCRIPTION_MAX_LEN)
    media_urls: Optional[list[MediaUrl]] = Field(default=None, max_length=MAX_MEDIA_URLS)
    item_kind: Optional[ItemKind] = None
    product_category: Optional[str] = Field(default=None, max_length=40)
    price_cents: Optional[int] = Field(default=None, ge=1, le=2_000_000_000)
    pricing_mode: Optional[PricingMode] = None
    low_stock_threshold: Optional[int] = Field(default=None, ge=0, le=1_000_000)

    @model_validator(mode="after")
    def _check(self):
        _at_least_one(self)
        for name in ("title", "item_kind", "price_cents", "pricing_mode", "low_stock_threshold"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        return self


class PublishBody(_Request):
    note: Optional[str] = Field(default=None, max_length=200)


class WithdrawBody(_Request):
    reason: Optional[str] = Field(default=None, max_length=200)


class VariantCreate(_Request):
    name: str = Field(min_length=1, max_length=80)
    attributes: Optional[dict[str, str]] = None
    sku: Optional[str] = Field(default=None, max_length=64)
    price_cents: int = Field(ge=1, le=2_000_000_000)
    stock_qty: int = Field(default=0, ge=0, le=1_000_000)


class VariantUpdate(_Request):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    attributes: Optional[dict[str, str]] = None
    sku: Optional[str] = Field(default=None, max_length=64)
    price_cents: Optional[int] = Field(default=None, ge=1, le=2_000_000_000)
    position: Optional[int] = Field(default=None, ge=0, le=999)

    _check = model_validator(mode="after")(_at_least_one)


class VariantOut(BaseModel):
    """Private: a variant with its stock."""
    id: str
    name: str
    attributes: dict[str, str]
    sku: Optional[str] = None
    price_cents: int
    stock_qty: int
    is_active: bool
    position: int


class ItemHistoryOut(BaseModel):
    event: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    actor_user_uuid: str
    actor_role: str
    note: Optional[str] = None
    at: datetime


class ItemOut(BaseModel):
    """Private (seller console): an item in any status, with stock."""
    id: str
    shop_id: str
    business_id: str
    title: str
    description: Optional[str] = None
    media_urls: list[str]
    item_kind: str
    product_category: Optional[str] = None
    price_cents: int
    currency: str
    pricing_mode: str
    status: Literal["draft", "published", "withdrawn", "removed"]
    is_public: bool
    has_variants: bool
    stock_qty: int
    low_stock_threshold: int
    is_out_of_stock: bool
    is_low_stock: bool
    variants: list[VariantOut]
    created_at: Optional[datetime] = None
    history: Optional[list[ItemHistoryOut]] = None


class ItemPage(BaseModel):
    items: list[ItemOut]
    next_cursor: Optional[str] = None


class PublicOfferOut(BaseModel):
    """The published terms of the price reduction applied to a line (no authorship)."""
    kind: Literal["offer", "flash_sale"]
    name: Optional[str] = None
    percent_off: Optional[int] = None
    amount_off_cents: Optional[int] = None
    ends_at: Optional[datetime] = None


class PublicVariantOut(BaseModel):
    id: str
    name: str
    attributes: dict[str, str]
    price_cents: int
    effective_price_cents: int
    offer: Optional[PublicOfferOut] = None
    in_stock: bool


class PublicItemOut(BaseModel):
    """Public: a PUBLISHED item — availability as a boolean, never a quantity."""
    id: str
    shop_id: str
    business_id: str
    title: str
    description: Optional[str] = None
    media_urls: list[str]
    item_kind: str
    product_category: Optional[str] = None
    currency: str
    pricing_mode: str
    price_cents: int
    effective_price_cents: int
    offer: Optional[PublicOfferOut] = None
    in_stock: bool
    has_variants: bool
    variants: list[PublicVariantOut]


class PublicItemPage(BaseModel):
    shop_id: str
    items: list[PublicItemOut]
    next_cursor: Optional[str] = None


# ============================= offers =============================

class OfferCreate(_Request):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["percent", "amount"]
    percent_off: Optional[int] = Field(default=None, ge=1, le=95)
    amount_off_cents: Optional[int] = Field(default=None, ge=1, le=2_000_000_000)
    listing_id: Optional[str] = Field(default=None, max_length=64)
    variant_id: Optional[str] = Field(default=None, max_length=64)
    starts_at: Optional[datetime] = None
    ends_at: datetime


class OfferUpdate(_Request):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None

    _check = model_validator(mode="after")(_at_least_one)


class OfferOut(BaseModel):
    """Private: an offer with its authorship."""
    id: str
    shop_id: str
    name: str
    kind: str
    percent_off: Optional[int] = None
    amount_off_cents: Optional[int] = None
    scope: Literal["shop", "listing", "variant"]
    listing_id: Optional[str] = None
    variant_id: Optional[str] = None
    starts_at: datetime
    ends_at: datetime
    state: Literal["scheduled", "active", "expired", "ended"]
    created_by: str
    created_at: datetime
    ended_by: Optional[str] = None
    ended_at: Optional[datetime] = None


class OffersOut(BaseModel):
    offers: list[OfferOut]


# ============================= inventory =============================

class InventoryRowOut(BaseModel):
    listing_id: str
    variant_id: Optional[str] = None
    title: str
    variant_name: Optional[str] = None
    sku: Optional[str] = None
    status: str
    stock_qty: int
    low_stock_threshold: int
    is_out_of_stock: bool
    is_low_stock: bool


class InventoryOut(BaseModel):
    shop_id: str
    items: list[InventoryRowOut]
    next_cursor: Optional[str] = None


class LedgerEntryOut(BaseModel):
    id: int
    shop_id: str
    listing_id: str
    variant_id: Optional[str] = None
    delta: int
    balance_after: int
    reason: str
    actor_user_uuid: str
    actor_kind: str
    reference_type: Optional[str] = None
    reference_id: Optional[str] = None
    note: Optional[str] = None
    created_at: datetime


class LedgerOut(BaseModel):
    entries: list[LedgerEntryOut]
    next_cursor: Optional[str] = None


class AdjustmentCreate(_Request):
    listing_id: str = Field(min_length=1, max_length=64)
    variant_id: Optional[str] = Field(default=None, max_length=64)
    delta: Optional[int] = Field(default=None, ge=-1_000_000, le=1_000_000)
    set_to: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    reason: str = Field(min_length=1, max_length=24)
    note: Optional[str] = Field(default=None, max_length=300)
    supplier_id: Optional[str] = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _one(self):
        if (self.delta is None) == (self.set_to is None):
            raise ValueError("provide exactly one of 'delta' or 'set_to'")
        return self


class AdjustmentOut(BaseModel):
    entry: LedgerEntryOut
    stock_qty: int
    item: InventoryRowOut


class TransferItem(_Request):
    listing_id: str = Field(min_length=1, max_length=64)
    variant_id: Optional[str] = Field(default=None, max_length=64)


class TransferDestination(TransferItem):
    shop_id: str = Field(min_length=1, max_length=64)


class TransferCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: TransferItem = Field(alias="from")
    to: TransferDestination
    quantity: int = Field(ge=1, le=1_000_000)
    note: Optional[str] = Field(default=None, max_length=300)


class TransferSideOut(BaseModel):
    listing_id: str
    variant_id: Optional[str] = None


class TransferOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    business_id: str
    from_shop_id: str
    to_shop_id: str
    source: TransferSideOut = Field(alias="from")
    to: TransferSideOut
    quantity: int
    actor_user_uuid: str
    actor_kind: str
    note: Optional[str] = None
    created_at: datetime
    entries: list[LedgerEntryOut]


class TransfersOut(BaseModel):
    transfers: list[TransferOut]
    next_cursor: Optional[str] = None


class SupplierCreate(_Request):
    name: str = Field(min_length=1, max_length=160)
    contact_name: Optional[str] = Field(default=None, max_length=160)
    phone: Optional[str] = Field(default=None, max_length=40)
    email: Optional[str] = Field(default=None, max_length=255)
    notes: Optional[str] = Field(default=None, max_length=1000)


class SupplierUpdate(_Request):
    name: Optional[str] = Field(default=None, min_length=1, max_length=160)
    contact_name: Optional[str] = Field(default=None, max_length=160)
    phone: Optional[str] = Field(default=None, max_length=40)
    email: Optional[str] = Field(default=None, max_length=255)
    notes: Optional[str] = Field(default=None, max_length=1000)
    is_active: Optional[bool] = None

    _check = model_validator(mode="after")(_at_least_one)


class SupplierPricePut(_Request):
    listing_id: str = Field(min_length=1, max_length=64)
    variant_id: Optional[str] = Field(default=None, max_length=64)
    cost_cents: int = Field(ge=0, le=2_000_000_000)
    currency: str = Field(default="KES", min_length=3, max_length=3)
    note: Optional[str] = Field(default=None, max_length=200)


class SupplierPriceOut(BaseModel):
    id: str
    listing_id: str
    variant_id: Optional[str] = None
    cost_cents: int
    currency: str
    note: Optional[str] = None
    updated_at: datetime


class SupplierOut(BaseModel):
    """Private to the business: never referenced by a public or customer model."""
    id: str
    business_id: str
    name: str
    contact_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    notes: Optional[str] = None
    is_active: bool
    created_at: datetime
    updated_at: datetime
    prices: Optional[list[SupplierPriceOut]] = None


class SuppliersOut(BaseModel):
    suppliers: list[SupplierOut]


# ============================= baskets =============================

class BasketItemPut(_Request):
    listing_id: str = Field(min_length=1, max_length=64)
    variant_id: Optional[str] = Field(default=None, max_length=64)
    quantity: int = Field(ge=0, le=999)


class BasketLineOut(BaseModel):
    line_id: str
    listing_id: str
    variant_id: Optional[str] = None
    title: str
    variant_name: Optional[str] = None
    media_url: Optional[str] = None
    quantity: int
    list_price_cents: int
    unit_price_cents: int
    offer: Optional[PublicOfferOut] = None
    line_total_cents: int
    available: bool
    problem: Optional[Literal["unavailable", "insufficient-stock"]] = None
    assisted: bool


class BasketOut(BaseModel):
    """The customer's basket (and, with ``customer_name``, a member's view of it). No stock quantity."""
    basket_id: Optional[str] = None
    shop_id: str
    status: Literal["none", "active", "checked_out", "abandoned"]
    currency: str
    lines: list[BasketLineOut]
    line_count: int
    subtotal_cents: int
    discount_cents: int
    total_cents: int
    fulfilment: FulfilmentOut
    updated_at: Optional[datetime] = None
    customer_name: Optional[str] = None


class BasketsOut(BaseModel):
    baskets: list[BasketOut]


class CheckoutBody(_Request):
    fulfilment_method: Literal["collection", "delivery"]
    customer_note: Optional[str] = Field(default=None, max_length=500)


# ============================= shop orders =============================

class OrderLineOfferOut(BaseModel):
    kind: str
    id: Optional[str] = None
    name: Optional[str] = None


class ShopOrderLineOut(BaseModel):
    line_id: str
    listing_id: str
    variant_id: Optional[str] = None
    title: str
    variant_name: Optional[str] = None
    quantity: int
    list_price_cents: int
    unit_price_cents: int
    offer: Optional[OrderLineOfferOut] = None
    discount_cents: int
    line_total_cents: int


class ShopOrderHistoryOut(BaseModel):
    seq: int
    event: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    actor_role: str
    actor_user_uuid: Optional[str] = None
    note: Optional[str] = None
    at: datetime


class ShopOrderCancellationOut(BaseModel):
    reason: str
    by_role: str
    by_user_uuid: Optional[str] = None
    at: datetime


class ShopOrderOut(BaseModel):
    """A shop order. ``financial_state`` is the state word of its WP-C10 financial chain ("none": no payment
    recorded); the order itself is still not money — payments, records and receipts are WP-C10's."""
    id: str
    shop_id: str
    business_id: str
    shop_name: Optional[str] = None
    fulfilment_method: Literal["collection", "delivery"]
    fulfilment_status: Literal["placed", "accepted", "prepared", "ready", "dispatched", "delivered", "collected",
                               "cancelled"]
    currency: str
    subtotal_cents: int
    discount_cents: int
    total_cents: int
    line_count: int
    customer_note: Optional[str] = None
    lines: Optional[list[ShopOrderLineOut]] = None
    allowed_transitions: list[str]
    cancellation: Optional[ShopOrderCancellationOut] = None
    history: Optional[list[ShopOrderHistoryOut]] = None
    # the state word of the order's WP-C10 financial chain — read-only here; the records live in WP-C10
    financial_state: Literal["none", "paid", "settled", "partially_refunded", "refunded", "reversed"] = "none"
    created_at: datetime
    updated_at: datetime
    buyer_uuid: Optional[str] = None            # member view only
    buyer_name: Optional[str] = None            # member view only


class ShopOrderPage(BaseModel):
    items: list[ShopOrderOut]
    next_cursor: Optional[str] = None


class FulfilmentMove(_Request):
    to: str = Field(min_length=1, max_length=12)
    note: Optional[str] = Field(default=None, max_length=300)


class CancelBody(_Request):
    reason: str = Field(min_length=3, max_length=300)


class NoteBody(_Request):
    note: str = Field(min_length=1, max_length=500)
