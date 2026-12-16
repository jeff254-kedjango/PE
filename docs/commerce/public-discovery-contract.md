# Public discovery contract `pe-commerce-discovery/1` (M11 / WP-C11)

Status: engineering contract, implemented 2026-12-16 (uncommitted; not an Owner acceptance). Producer: Commerce
(`commerce/routers/discovery.py`, `commerce/services/discovery.py`). Allow-list: the response models in
`commerce/schemas/discovery.py`. Integration contract IC-4 of plan 15 §13.2.

## 1. Scope

- **PE's own Commerce businesses, shop locations and products only** (OD-39 option A). No third-party places — those
  are M14's (DS-COM-001). M14 may consume this contract; neither takes the other's records.
- **Published fields only** (plan 15 §14.2). **Never** in any response: stock quantities, supplier data and prices,
  sales and finance figures, the WeeStock credit profile / limits / status / balances / exposure (OD-25,
  PRIV-SHOP-04), staff and membership data, customer records, conversations, presence entries, registration
  references, legal name, owner identity, seller id, contact, handle, property stitch key.
- **Reads only.** No route creates a basket, an order, a payment, a settlement or a receipt. A card leads to the
  existing shop page and its existing routes (`GET /api/v1/shops/{shop_id}/items`, the basket
  `PUT /api/v1/shops/{shop_id}/basket/items`, `POST /api/v1/shops/{shop_id}/basket/checkout`), which keep their own
  permissions and workflow. No financial authority is involved in discovery.
- **Ratings:** the EXISTING verified-purchase mechanism only (`services/reviews.py`: one review per SETTLED order,
  by its buyer), summarised per seller as everywhere else in Commerce. Reviews written by the documented synthetic
  demo seeders (reviewer id prefix `demo-`: `scripts/seed_weesstock_credit.py`, the trending / viewer demos) are not
  counted (OD-38). No new review, moderation or ranking.

## 2. Access

Every route is `GET`, declares the access class `discovery` (any signed-in person, NO shop context; a request without
a valid Commerce token is refused — Commerce has no token-less reads) and runs as the restricted runtime role
`commerce_app` using only the public-read policies (`shops`, `listings` (non-draft), `reviews`, `neighbourhoods`,
`shop_settings`, `shop_opening_hours`, `shop_hours_exceptions`, live `offers`, `listing_variants` of non-draft
listings) and the owner-owned view `public_business_names` (core/rls.py `VIEWS`: `business_id`, `trading_name` of
ACTIVE businesses; `SELECT DISTINCT` — not auto-updatable, so the runtime role cannot write through it).

The Twin client (Weespas telemetry token, no Commerce token) reaches the building, street, shop and comparison routes
through Weespas: `GET /api/v1/insar/discovery/{buildings,street,shops/{shop_id},compare/{shop_id}}`
(`weespas/routers/insar_discovery.py`), which passes Commerce's document back unchanged after checking `format`, and
answers `partial: true` with no cards when Commerce cannot answer (incomplete — never "no shops").

## 3. Routes

| Route | Query | Answer |
|---|---|---|
| `GET /api/v1/discovery/contract` | — | machine-readable summary (routes, identity and building rules, limits, never-public list) |
| `GET /api/v1/discovery/neighbourhoods` | — | the neighbourhood filter values; `wards: {available: false, reason}` |
| `GET /api/v1/discovery/shops` | `shop_category`, `product_category`, `neighbourhood`, `ward`, `q`, `bbox`, `limit` (≤ 50), `cursor` | `ShopsPage` |
| `GET /api/v1/discovery/shops/{shop_id}` | — | `{format, shop: ShopDetail}`; 404 unless discoverable |
| `GET /api/v1/discovery/products` | `product_category`, `shop_category`, `neighbourhood`, `ward`, `q`, `bbox`, `limit`, `cursor` | `ProductsPage` |
| `GET /api/v1/discovery/buildings` | `wsp_id` × 1 … 50 (canonical) | `Buildings` |
| `GET /api/v1/discovery/street` | `line=lng,lat;lng,lat…` (2 … 20 vertices, ≤ 5 km), `width_m` (1 … 200, default 40), `shop_category`, `product_category` | `Street` |
| `GET /api/v1/discovery/compare/{shop_id}` | `with` × 0 … 3 | `{format, shops: [ComparedShop]}`; 404 if any shop is not discoverable |

Refusals (`{"detail": {"code": …}}`): 422 `shop-category-unknown`, `product-category-unknown`, `neighbourhood-unknown`,
`bbox-invalid`, `bbox-too-large` (> 0.5° a side), `q-too-long`, `wsp-id-count`, `wsp-id-not-canonical`,
`line-required`, `line-invalid`, `line-too-long`, `width-invalid`, `compare-count`, `cursor-invalid`; 404 `not-found`;
409 `ward-boundaries-unavailable`.

**Discoverable shop:** a shop of an ACTIVE business (a shop of a suspended business is in no answer).
**Discoverable product:** a published, active, in-stock product item (`stock_qty > 0`) of a discoverable shop — the
buyer-visibility rule of the existing public catalogue.

## 4. Shapes (exact JSON)

Shop card (`ShopCard`) — every shop location is its own card:

```json
{
  "shop_id": "3f0c…", "business_id": "9a1d…", "trading_name": "Kilimani Meats", "name": "Meats One",
  "shop_category": "butchery", "description": "published description",
  "media": {"avatar_url": null, "banner_url": null},
  "location": {"status": "mapped", "lat": -1.29, "lng": 36.785, "basis": "shop_published_point"},
  "building": {"wsp_id": "wsp:building:01J0…", "floor": "G", "unit": "1", "shop_number": null,
               "entrance": null, "wayfinding": null},
  "neighbourhood": {"slug": "kilimani", "name": "Kilimani"},
  "rating": {"average": 4.5, "count": 2, "basis": "verified_purchase", "scope": "seller"}
}
```

- `building` is present ONLY when the twin LINKED the shop's reference to that canonical `wsp_id`
  (`shops.building_identity_status = 'linked'`, set by applying a `pe-identity-reference-result/1`) and the shop has a
  point; otherwise `null` (unlinked, unresolved, ambiguous, conflict, review, never checked, no point).
- `location` is the shop's OWN published point (owner-set); `status: "unmapped"` with null coordinates when it has
  none.
- `neighbourhood` is the Commerce neighbourhood rectangle containing the point (highest priority — the reverse-geocode
  rule), or `null`.
- `rating.average` is `null` and `count` 0 when the seller has no genuine verified review — never a zero score.

`ShopDetail` = card + `"hours": {"state", "open_now", "next_change_at"}` + `"fulfilment": {"collection_offered",
"delivery_offered"}`. `ComparedShop` = `ShopDetail` + `"catalogue": {"published_items": 1, "product_categories":
["meat-fish"], "price_range_cents": {"min": 12345, "max": 12345}, "currency": "KES"}` (of the PUBLIC catalogue only).

```json
{"format": "pe-commerce-discovery/1", "shops": [ShopCard…], "next_cursor": null, "neighbourhood_basis": null}
{"format": "pe-commerce-discovery/1", "products": [ProductCard…], "next_cursor": null, "neighbourhood_basis": null}
{"format": "pe-commerce-discovery/1", "buildings": [{"wsp_id": "wsp:building:…", "shops": [ShopCard…]}],
 "truncated": false, "building_rule": "linked_by_twin_reference_only"}
{"format": "pe-commerce-discovery/1", "shops": [ShopCard + {"street": {"along_m": 556.1, "offset_m": 278.0}}…],
 "truncated": false,
 "street": {"length_m": 1668.0, "width_m": 400.0, "points": 2, "basis": "client_supplied_centreline"}}
{"format": "pe-commerce-discovery/1", "neighbourhoods": [{"slug": "kilimani", "name": "Kilimani"}…],
 "neighbourhood_basis": "commerce neighbourhood rectangle (…) — not an official ward or administrative boundary",
 "wards": {"available": false, "reason": "official ward boundaries are not available …; unavailable is not zero"}}
```

Product card (`ProductCard`): `id, shop_id, business_id, title, description, media_urls, item_kind, product_category,
currency, pricing_mode, price_cents, effective_price_cents, offer, in_stock, has_variants, variants` (the existing
`PublicItemOut` fields; `in_stock` a boolean, never a quantity) + `shop: ShopCard`.

## 5. Identity and building rules (binding)

- `wsp_id` ≠ `business_id` ≠ `shop_id`. One building may hold many shops of many businesses (each its own card);
  one business may have shops in many buildings.
- A shop appears under a building only through an explicit twin link to a canonical `wsp_id` — never by proximity,
  never by a candidate footprint, never by a `wsp_id` Commerce derives. The street and bbox searches use the shop's
  own point and never place a shop in a building.
- **The web client draws a building marker only after the twin confirms the identity NOW** (`GET /v1/assets/{wsp_id}`
  on the twin API: `kind = building`, `status = active`, `origin_class ≠ simulated`, the identity is its own current
  one; in the twin a non-simulated building identity exists only through an admission — migration 0007). An
  unconfirmed identity gets no marker; its shops remain discoverable through the ordinary routes (with their own
  point only) and the map says how many buildings were withheld. Commerce receives no twin data beyond `wsp_id`.
- Unlinked shops are never in a building answer and never under an invented marker.

## 6. Areas

- **Neighbourhood** filter: the existing Commerce `neighbourhoods` rectangles (development / reverse-geocode areas,
  approximate). Labelled as such in every answer that uses them; never presented as wards.
- **Official ward** filter: UNAVAILABLE. Wards come only from genuine admitted boundaries (M11 Core); none is admitted
  (standing twin: `admin_boundary_version` 0). `ward=…` is answered 409 `ward-boundaries-unavailable` (unavailable is
  not zero shops).

## 7. Versioning

The `format` value names the contract. A field is added only by a reviewed change of `schemas/discovery.py` together
with `tests/test_discovery_public_fields.py` and `tests/test_public_discovery_fields.py` (both pin the field set); a
removal or a change of meaning is a new format (`pe-commerce-discovery/2`).
