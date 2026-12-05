"""Business and shop-location identity (M7 / WP-C7) — request and response shapes.

Two audiences, kept apart on purpose:

  * the business OWNER (every route in routers/businesses.py is owner-only in M7) sees the private
    record: legal name, registration reference, the owner's own ``user_uuid``;
  * everybody else sees a business only as the ``business_id`` on a shop (schemas/catalog.py ShopOut,
    ShopByBuildingOut). No shape reachable by another caller has a field for the registration
    reference, the legal name or the owner — a private value cannot leak through a field that does
    not exist.

``business_id`` = ``businesses.id``; ``shop_id`` = ``shops.id``; ``wsp_id`` is the twin's building
identity, present only while the twin's last applied result LINKED the shop.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from PE.commerce.models.business import LEGAL_NAME_MAX, REGISTRATION_REFERENCE_MAX, TRADING_NAME_MAX
from PE.commerce.models.seller import ENTRANCE_MAX, FLOOR_MAX, SHOP_NUMBER_MAX, UNIT_MAX, WAYFINDING_MAX
from PE.commerce.services import building_identity


class BusinessCreate(BaseModel):
    """POST /businesses. The owner is the caller (the token ``sub``) — there is no owner field."""
    trading_name: str = Field(min_length=1, max_length=TRADING_NAME_MAX)
    legal_name: str | None = Field(default=None, max_length=LEGAL_NAME_MAX)
    registration_reference: str | None = Field(default=None, max_length=REGISTRATION_REFERENCE_MAX)


class BusinessOut(BaseModel):
    """The OWNER's view of a business (never returned to anybody else)."""
    business_id: str
    trading_name: str
    legal_name: str | None = None
    registration_reference: str | None = None
    owner_user_uuid: str
    status: str
    shop_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class BusinessListOut(BaseModel):
    businesses: list[BusinessOut] = Field(default_factory=list)


class ShopLocationUpdate(BaseModel):
    """PATCH /shops/{shop_id}/location — only the fields present are changed. A detail sent as null or
    blank is cleared. ``lat`` + ``lng`` (together) place or move the point; ``unmapped: true`` removes
    it (never together with a point)."""
    floor: str | None = Field(default=None, max_length=FLOOR_MAX)
    unit: str | None = Field(default=None, max_length=UNIT_MAX)
    shop_number: str | None = Field(default=None, max_length=SHOP_NUMBER_MAX)
    entrance: str | None = Field(default=None, max_length=ENTRANCE_MAX)
    wayfinding: str | None = Field(default=None, max_length=WAYFINDING_MAX)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    unmapped: bool | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "ShopLocationUpdate":
        given = self.model_fields_set
        if not given:
            raise ValueError("nothing to change")
        if ("lat" in given) != ("lng" in given) or (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng are given together")
        if "lat" in given and self.lat is None:
            raise ValueError("to remove the point send unmapped: true")
        if self.unmapped and "lat" in given:
            raise ValueError("a point and unmapped: true exclude each other")
        if "unmapped" in given and self.unmapped is not True:
            raise ValueError("unmapped can only be true (place the shop by sending lat and lng)")
        return self


class ShopLocationOut(BaseModel):
    """The OWNER's view of one shop location: its three identifiers and where it is."""
    shop_id: str
    business_id: str
    name: str
    location_status: str
    lat: float | None = None
    lng: float | None = None
    floor: str | None = None
    unit: str | None = None
    shop_number: str | None = None
    entrance: str | None = None
    wayfinding: str | None = None
    # The building, only while the twin LINKED the shop; the status says why not otherwise
    # ("unchecked": no twin result applied since the shop was created or its point last changed).
    wsp_id: str | None = None
    building_identity_status: str


class BusinessShopsOut(BaseModel):
    business_id: str
    shops: list[ShopLocationOut] = Field(default_factory=list)


def to_business_out(business, *, shop_count: int = 0) -> BusinessOut:
    return BusinessOut(
        business_id=str(business.id),
        trading_name=business.trading_name,
        legal_name=business.legal_name,
        registration_reference=business.registration_reference,
        owner_user_uuid=business.owner_user_uuid,
        status=business.status,
        shop_count=shop_count,
        created_at=business.created_at,
        updated_at=business.updated_at,
    )


def to_shop_location_out(shop) -> ShopLocationOut:
    return ShopLocationOut(
        shop_id=str(shop.id),
        business_id=str(shop.business_id),
        name=shop.name,
        location_status=shop.location_status,
        lat=shop.lat,
        lng=shop.lng,
        floor=shop.floor,
        unit=shop.unit,
        shop_number=shop.shop_number,
        entrance=shop.entrance,
        wayfinding=shop.wayfinding,
        wsp_id=building_identity.linked_wsp_id(shop),
        building_identity_status=shop.building_identity_status or building_identity.UNCHECKED,
    )
