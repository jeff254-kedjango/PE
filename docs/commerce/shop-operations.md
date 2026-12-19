CONTRACT-READY

# Commerce core shop operations — HTTP contract and design (M9 / WP-C9)

> **Status (2026-12-07): contract published for the seller-console and customer screens; implementation and test
> evidence are recorded in [wp-c9-acceptance-record.md](wp-c9-acceptance-record.md).** Engineering work, not accepted
> by the Project Owner. Work package: `docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md` §7
> (features F-18 … F-25, criteria AC-C9-1 … AC-C9-6). Built on WP-C7 (business / shop identity) and WP-C8 (memberships,
> the permission engine, row-level security): nothing of them is rebuilt. **Policy in force: the WP-C8 safe minimum**
> (Owner and Manager operate; every Staff duty-profile bundle is EMPTY until the Owner approves OD-29, so **Staff are
> refused every route of §3 that carries a permission**). The permission-grid proposal is NOT POLICY.
> Changes made to this contract after the first `CONTRACT-READY` are listed at the end (§12).
> **Reconciliation 2026-12-15.** OD-29 and OD-30 were decided by the Project Owner on 8 December 2026 (register,
> update of 2026-12-15). For this contract nothing changes: the model of OD-29 is predefined, Owner-approved duty
> profiles with default deny, and **which operation each profile holds is not evidenced by an Owner-approved record**
> — so every bundle is still empty and Staff are still refused every permissioned route of §3. "Until the Owner
> approves OD-29" above now reads "until the Owner approves the content of the duty profiles". No route, request or
> response of this document changed on 2026-12-15 (the Staff-management routes are
> [shop-governance.md §8](shop-governance.md)); a shop order still carries `financial_state: "none"` here — money is
> M10 / WP-C10, in its own routes.

Contents: §1 conventions · §2 identities and the model in one page · §3 endpoint index · §4 branch profile, settings,
hours · §5 catalogue, variants, publishing · §6 offers and price computation · §7 inventory, suppliers, transfers ·
§8 baskets · §9 shop orders and fulfilment · §10 public vs private fields · §11 data model, policies, migration ·
§12 contract changes after CONTRACT-READY.

---

## 1. Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v1` (every path below is relative to it) |
| Authentication | `Authorization: Bearer <commerce token>` on every route (Commerce has no token-less route). The acting person is the verified token `sub`; no body field, header or query parameter names a person or a tenant |
| Shop context | the `shop_id` / `business_id` **in the path**, resolved on the server against `businesses.owner_user_uuid` and the caller's memberships in force (WP-C8). Not the Owner and no membership in force → the uniform `404 {"detail": {"code": "not-found"}}` (an unknown shop, another business's shop and an ended membership are indistinguishable) |
| Permission | each route declares one (§3). Outcome `denied` → `403 {"detail": {"code": "permission-denied", "permission": "<key>"}}`; `approval_required` → `403 {"detail": {"code": "approval-required", "permission": …, "approval_id": …}}` (no M9 route is approval-required under the safe minimum); repeat with `X-PE-Approval-Id` as in WP-C8 |
| Scope | member **write** routes also need the token scope `create:trades` (as every seller write since M7) → `403` (the existing scope error) without it |
| Error envelope | new routes: `{"detail": {"code": "<word>", …extra}}`. Body / query validation: FastAPI's `422` (`detail` is the list of field errors). The legacy routes keep their existing string `detail` |
| Money | integer minor units (`*_cents`), never a float; one `currency` (ISO-4217, `KES` today) per order. No tax, no delivery charge, no payment rule is computed in M9 |
| Time | ISO-8601 UTC (`2026-12-07T09:30:00Z`) unless a field is named `*_local` |
| Idempotency | `Idempotency-Key: <1–128 chars>` header — **required** on `POST …/basket/checkout`, `POST …/inventory/adjustments`, `POST …/inventory/transfers` (missing → `422 {"detail": {"code": "idempotency-key-required"}}`). A repeated key by the same person for the same shop returns the **first** result (same resource id, same status code) and changes nothing |
| Pagination | `?limit=` (1–100, default 20) and `?cursor=` (opaque, from `next_cursor`); lists are newest first unless stated |
| Who is "Owner / Manager / Staff" | the business Owner (never a building owner), a Manager whose membership covers the shop (business-wide, or that shop), a Staff member with a duty profile. Role in force for the caller: `GET /shops/{shop_id}/permissions/mine` (WP-C8) |

Common error codes of member routes: `not-found` (404), `permission-denied` (403), `approval-required` /
`approval-invalid` (403). They are not repeated per route below.

---

## 2. Identities and the model in one page

* `business_id` — the business. `shop_id` — one shop location / branch of it. `wsp_id` — the building (the twin's).
  A business has many shops; a building may hold shops of different businesses. A building association is not
  ownership, and **no route of this package writes `wsp_id`, `lat` or `lng`** — the point and the building stay with
  the existing Owner route `PATCH /shops/{shop_id}/location` (WP-C7).
* **Branch-level** (keyed by `shop_id`, never shared between branches): profile, settings, opening hours and
  exceptions, fulfilment settings, catalogue items and variants, stock and its ledger, offers, baskets, shop orders,
  staff scope (a membership names the business and optionally ONE shop).
* **Business-level** (keyed by `business_id`): suppliers and supplier prices; a stock transfer (it joins two branches
  of the same business).
* **A catalogue item is the existing listing** (`listings` row, `listing_id`). A listing without variants behaves
  exactly as before M9. Variants are child rows (`variant_id`) each with their own price and stock; once a listing
  has variants its `stock_qty` is the **sum of its active variants** (kept by the server) and stock moves per variant.
* **Catalogue status** of an item: `draft` → `published` ⇄ `withdrawn` (plus `removed`, the legacy
  `DELETE /listings/{id}`). Only `published` is ever in a public response. Every listing that existed before M9 is
  `published` (or `removed` when it had been deleted).
* **Two order kinds, side by side** (§9.6): the **legacy order** (`/orders…`, one listing, negotiation + the 3 %
  settlement — unchanged) and the **shop order** (`shop-orders`, created from a basket, many lines, fulfilment
  states, **no money**: M10 attaches payment to it).

---

## 3. Endpoint index

`Auth` — **member**: Owner / Manager / Staff of the shop through the permission engine (permission in the next
column; scope `shop` = `{shop_id}`, `business` = `{business_id}`); **self**: the signed-in person on their own
records; **discovery**: any signed-in person, published fields only.

| # | Method · Path | Auth | Permission | Section |
|---|---|---|---|---|
| 1 | `GET /shops/{shop_id}/branch` | member | `shop_profile.storefront.read` | §4.1 |
| 2 | `PATCH /shops/{shop_id}/branch/profile` | member | `shop_profile.profile.update` | §4.2 |
| 3 | `PATCH /shops/{shop_id}/branch/location` | member | `shop_profile.location.update` | §4.3 |
| 4 | `PATCH /shops/{shop_id}/settings` | member | `shop_profile.settings.manage` | §4.4 |
| 5 | `PUT /shops/{shop_id}/hours` | member | `shop_profile.hours.manage` | §4.5 |
| 6 | `PUT /shops/{shop_id}/hours/exceptions/{on_date}` | member | `shop_profile.hours.manage` | §4.6 |
| 7 | `DELETE /shops/{shop_id}/hours/exceptions/{on_date}` | member | `shop_profile.hours.manage` | §4.6 |
| 8 | `GET /shops/{shop_id}/hours` | discovery | — | §4.7 |
| 9 | `GET /catalogue/categories` | discovery | — | §5.1 |
| 10 | `GET /shops/{shop_id}/catalogue` | member | `shop_profile.storefront.read` | §5.3 |
| 11 | `POST /shops/{shop_id}/catalogue/items` | member | `catalogue.listing.create` | §5.4 |
| 12 | `GET /shops/{shop_id}/catalogue/items/{listing_id}` | member | `shop_profile.storefront.read` | §5.3 |
| 13 | `PATCH /shops/{shop_id}/catalogue/items/{listing_id}` | member | `catalogue.listing.update` | §5.5 |
| 14 | `POST /shops/{shop_id}/catalogue/items/{listing_id}/publish` | member | `catalogue.publish` | §5.6 |
| 15 | `POST /shops/{shop_id}/catalogue/items/{listing_id}/withdraw` | member | `catalogue.publish` | §5.6 |
| 16 | `POST /shops/{shop_id}/catalogue/items/{listing_id}/variants` | member | `catalogue.variant.manage` | §5.7 |
| 17 | `PATCH /shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}` | member | `catalogue.variant.manage` | §5.7 |
| 18 | `DELETE /shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}` | member | `catalogue.variant.manage` | §5.7 |
| 19 | `GET /shops/{shop_id}/items` | discovery | — | §5.8 |
| 20 | `GET /catalogue/items/{listing_id}` | discovery | — | §5.8 |
| 21 | `GET /shops/{shop_id}/offers` | member | `shop_profile.storefront.read` | §6.2 |
| 22 | `POST /shops/{shop_id}/offers` | member | `catalogue.discount.manage` | §6.2 |
| 23 | `PATCH /shops/{shop_id}/offers/{offer_id}` | member | `catalogue.discount.manage` | §6.2 |
| 24 | `POST /shops/{shop_id}/offers/{offer_id}/end` | member | `catalogue.discount.manage` | §6.2 |
| 25 | `GET /shops/{shop_id}/inventory` | member | `inventory.stock.read` | §7.2 |
| 26 | `GET /shops/{shop_id}/inventory/ledger` | member | `inventory.stock.read` | §7.3 |
| 27 | `POST /shops/{shop_id}/inventory/adjustments` | member | `inventory.stock.adjust` | §7.4 |
| 28 | `GET /shops/{shop_id}/inventory/transfers` | member | `inventory.stock.read` | §7.5 |
| 29 | `POST /shops/{shop_id}/inventory/transfers` | member | `inventory.transfer.manage` | §7.5 |
| 30 | `GET /businesses/{business_id}/suppliers` | member (business) | `inventory.supplier.manage` | §7.6 |
| 31 | `POST /businesses/{business_id}/suppliers` | member (business) | `inventory.supplier.manage` | §7.6 |
| 32 | `GET /businesses/{business_id}/suppliers/{supplier_id}` | member (business) | `inventory.supplier.manage` | §7.6 |
| 33 | `PATCH /businesses/{business_id}/suppliers/{supplier_id}` | member (business) | `inventory.supplier.manage` | §7.6 |
| 34 | `PUT /businesses/{business_id}/suppliers/{supplier_id}/prices` | member (business) | `inventory.supplier.manage` | §7.6 |
| 35 | `DELETE /businesses/{business_id}/suppliers/{supplier_id}/prices/{price_id}` | member (business) | `inventory.supplier.manage` | §7.6 |
| 36 | `GET /shops/{shop_id}/basket` | self | — | §8.2 |
| 37 | `PUT /shops/{shop_id}/basket/items` | self | — | §8.3 |
| 38 | `DELETE /shops/{shop_id}/basket` | self | — | §8.4 |
| 39 | `POST /shops/{shop_id}/basket/checkout` | self | — | §8.5 |
| 40 | `GET /me/baskets` | self | — | §8.2 |
| 41 | `GET /shops/{shop_id}/baskets` | member | `sales.basket.manage` | §8.6 |
| 42 | `GET /shops/{shop_id}/baskets/{basket_id}` | member | `sales.basket.manage` | §8.6 |
| 43 | `PUT /shops/{shop_id}/baskets/{basket_id}/items` | member | `sales.basket.manage` | §8.6 |
| 44 | `GET /me/shop-orders` | self | — | §9.2 |
| 45 | `GET /me/shop-orders/{shop_order_id}` | self | — | §9.2 |
| 46 | `POST /me/shop-orders/{shop_order_id}/cancel` | self | — | §9.4 |
| 47 | `POST /me/shop-orders/{shop_order_id}/notes` | self | — | §9.5 |
| 48 | `GET /shops/{shop_id}/shop-orders` | member | `sales.order.read` | §9.2 |
| 49 | `GET /shops/{shop_id}/shop-orders/{shop_order_id}` | member | `sales.order.read` | §9.2 |
| 50 | `POST /shops/{shop_id}/shop-orders/{shop_order_id}/fulfilment` | member | `sales.fulfilment.update` | §9.3 |
| 51 | `POST /shops/{shop_id}/shop-orders/{shop_order_id}/cancel` | member | `sales.order.cancel` | §9.4 |
| 52 | `POST /shops/{shop_id}/shop-orders/{shop_order_id}/notes` | member | `sales.fulfilment.update` | §9.5 |

**Changed existing routes** (same paths, additive; nothing removed from a request):

| Route | Change |
|---|---|
| `PATCH /listings/{listing_id}/stock`, `POST /sellers/me/stock/bulk-csv` | unchanged request / response; every change now writes an inventory-ledger row (reason `manual_adjustment` / `bulk_update`). A listing **with variants** is refused: `409 "listing-has-variants"` (stock moves per variant, §7.4); in the CSV such a row is a `422` naming the line |
| `POST /shops/{shop_id}/listings`, `POST /posts` | unchanged; the listing is created `published` (as before) and an opening-balance ledger row is written |
| `DELETE /listings/{listing_id}` | unchanged; additionally sets `catalogue_status = "removed"` |
| `POST /orders` (legacy) | a listing with variants is refused `409 "This listing has variants: order it from the shop basket"`; a draft / withdrawn listing is `404` exactly like an inactive one today |
| `POST /orders/{id}/settle` (legacy) | unchanged; the unit taken (or returned on a failed rail) now also writes a ledger row (`sale` / `sale_reversal`, reference `order`) |
| `GET /me/saves` | **privacy fix (AC-C9-6):** `listing` no longer carries `stock_qty`, `low_stock_threshold`, `is_low_stock`, `intent_weight` (another seller's stock levels were exposed to any buyer). `is_out_of_stock` (availability) stays; `product_category` and `has_variants` are added. No frontend code read the removed fields. A saved item its shop **withdrew** is not listed until it is published again |
| `ListingOut` (seller-console responses: `/shops/mine`, `POST/PATCH /listings…`, low-stock) | three **added** fields: `catalogue_status`, `product_category`, `has_variants` |
| `GET /shops/mine` | still lists every listing of the Owner, now including drafts and withdrawn items (they carry `catalogue_status`); `removed` ones are listed as before with `is_active: false` |

---

## 4. Branch profile, settings and opening hours (F-18, F-24)

One branch's profile, settings, hours and fulfilment configuration are rows keyed by its own `shop_id`. No route here
takes another shop's id, so a change to one branch cannot alter another.

### 4.1 `GET /shops/{shop_id}/branch` — the branch as its members see it

`200`:

```json
{
  "shop_id": "…", "business_id": "…", "role": "manager",
  "profile": {"name": "Mama Mboga — Westlands", "description": "…", "contact": "0700 000000",
              "avatar_url": "/uploads/…", "banner_url": null,
              "hero_media": [{"kind": "image", "url": "/uploads/trade/images/…", "alt": "Fresh greens"},
                             {"kind": "video", "url": "/uploads/trade/videos/…", "alt": null}],
              "category": "greengrocer", "handle": "mama-mboga"},
  "location": {"floor": "1", "unit": "B4", "shop_number": null, "entrance": "North gate", "wayfinding": "…",
               "location_status": "mapped", "wsp_id": "wsp:building:…", "building_identity_status": "linked"},
  "settings": {"timezone": "Africa/Nairobi", "collection_offered": true, "delivery_offered": false,
               "preparation_minutes": 20, "updated_at": "2026-12-07T08:00:00Z"},
  "hours": {"weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00", "overnight": false}],
            "exceptions": [{"date": "2026-12-25", "closed": true, "opens": null, "closes": null, "note": "Christmas"}]},
  "status": {"state": "open", "open_now": true, "next_change_at": "2026-12-07T15:00:00Z",
             "next_change_local": "2026-12-07T18:00:00+03:00", "evaluated_at": "2026-12-07T09:30:00Z",
             "timezone": "Africa/Nairobi"}
}
```

`role` is `owner` | `manager` | `staff`. `location.wsp_id` / `building_identity_status` are read-only (the twin's).

### 4.2 `PATCH /shops/{shop_id}/branch/profile`

Body — any subset (at least one field): `name` (1–160), `description` (≤ 200 words / 4000 chars; `""` or `null`
clears), `contact` (≤ 255; clears likewise), `avatar_url`, `banner_url` (Weespas media URLs under the existing media
policy: a relative `/uploads/…` path or an allowed media origin; `null` clears), `category` (a shop-category slug of
`core/categories.py`; `null` clears). `200` → the §4.1 object. Errors: `422` (validation, unknown category, disallowed
media URL, empty body). **Never changes** `wsp_id`, the point, the handle, the business or the seller.

`hero_media` (2026-12-19) — the storefront hero slides, the whole ordered list REPLACED: at most 6 items, each
`{"kind": "image" | "video", "url": <media URL>, "alt": <≤ 140 chars, optional>}` (unknown keys refused). Every `url`
passes the same media policy as `avatar_url` / `banner_url` — a video gets no looser rule; `[]` clears, `null` is a
`422`. Stored on `shops.hero_media` (JSON text, NULL = none); also returned on the public `GET /shops/{shop_id}/profile`.
Same permission (`shop_profile.profile.update`) and attribution row as the other profile fields; independent of
`banner_url`.

### 4.3 `PATCH /shops/{shop_id}/branch/location`

Body — any subset of `floor` (≤ 40), `unit` (≤ 40), `shop_number` (≤ 40), `entrance` (≤ 120), `wayfinding` (≤ 500);
`null` / `""` clears. `200` → the §4.1 object. `409 shop-location-duplicate` when another shop of the SAME business
already has that floor / unit in the same linked building. The point (`lat` / `lng`) and the building are not
accepted here (unknown fields are a `422`): moving a shop stays the Owner route `PATCH /shops/{shop_id}/location`.

### 4.4 `PATCH /shops/{shop_id}/settings`

Body — any subset: `timezone` (an IANA name, e.g. `Africa/Nairobi`; `422 timezone-invalid`), `collection_offered`
(bool), `delivery_offered` (bool), `preparation_minutes` (0–10080, or `null`). At least one of collection / delivery
must stay offered (`409 fulfilment-method-required`). `200` → the §4.1 object. Defaults for a shop that never set
them: `Africa/Nairobi`, collection offered, delivery not offered, no preparation time. No delivery charge exists.

### 4.5 `PUT /shops/{shop_id}/hours` — replace the weekly schedule

```json
{"weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00"},
            {"weekday": 4, "opens": "20:00", "closes": "02:00"}]}
```

* `weekday`: `0` = Monday … `6` = Sunday. `opens` / `closes`: `HH:MM` (24 h), in the shop's timezone.
* `closes` later than `opens` → same-day interval. `closes` earlier than or equal to `opens` → an **overnight**
  interval that ends at `closes` on the NEXT day (`opens == closes` = 24 hours). The response marks it
  `"overnight": true`.
* 0–3 intervals per weekday; two intervals that start on the same weekday must not overlap (`422 hours-overlap`). A
  weekday without an interval is a closed day. `{"weekly": []}` removes the schedule.
* `200` → the §4.1 object.

### 4.6 `PUT` / `DELETE /shops/{shop_id}/hours/exceptions/{on_date}`

`on_date` = `YYYY-MM-DD` (a local date of the shop). `PUT` body: `{"closed": true, "note": "Public holiday"}` or
`{"closed": false, "opens": "10:00", "closes": "14:00", "note": null}` (one interval; overnight allowed as above;
`422 exception-interval-required` when `closed` is false and a time is missing; `note` ≤ 200). An exception
**replaces** the weekly schedule of that date. `PUT` → `200` §4.1 object (upsert). `DELETE` → `204` (`404
exception-not-found`).

### 4.7 `GET /shops/{shop_id}/hours` — public opening hours and "open now"

Any signed-in person. `404 {"detail": {"code": "not-found"}}` for an unknown shop. `200`:

```json
{
  "shop_id": "…", "timezone": "Africa/Nairobi",
  "weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00", "overnight": false}],
  "exceptions": [{"date": "2026-12-25", "closed": true, "opens": null, "closes": null, "note": "Christmas"}],
  "status": {"state": "closed", "open_now": false, "next_change_at": "2026-12-08T05:00:00Z",
             "next_change_local": "2026-12-08T08:00:00+03:00", "evaluated_at": "2026-12-07T19:00:00Z",
             "timezone": "Africa/Nairobi"},
  "fulfilment": {"collection_offered": true, "delivery_offered": false, "preparation_minutes": 20}
}
```

`exceptions`: today (shop-local) onwards, at most 60. Optional `?at=<ISO-8601 instant>` evaluates the status at
another moment (default: now).

**Evaluation rules** (server-side, `commerce/core/opening_hours.py`):

1. The instant is converted to the shop's timezone (default `Africa/Nairobi`; DST-aware through the IANA database).
2. An interval belongs to the local date it **starts** on. The intervals of a date are its exception when one
   exists (closed → none; otherwise the exception's one interval), else the weekly intervals of its weekday.
3. The shop is open at an instant when an interval of that date contains it **or** an overnight interval of the
   previous date still runs.
4. `state`: `open`, `closed`, or `unknown` when the shop has neither a weekly schedule nor any exception
   (`open_now` is then `null` and `next_change_at` is `null`) — an unconfigured shop is not reported closed.
5. `next_change_at`: the next instant at which `open_now` flips, searched 14 days ahead (adjacent and overlapping
   intervals are merged); `null` when it does not flip in that window.

---

## 5. Catalogue: items, categories, variants, publishing (F-19, F-21)

### 5.1 `GET /catalogue/categories`

`200` `{"categories": [{"slug": "fresh-produce", "name": "Fresh produce", "kind": "product"}, …]}` — the product /
service taxonomy (`kind`: `product` | `service`), a fixed allow-list in `commerce/core/categories.py`
(`PRODUCT_CATEGORIES`), beside the existing **shop** category. An item's `product_category` is one of these slugs or
`null`.

### 5.2 The item (private, seller-console shape)

```json
{
  "id": "<listing_id>", "shop_id": "…", "business_id": "…",
  "title": "T-shirt", "description": "…", "media_urls": ["/uploads/a.jpg"],
  "item_kind": "product", "product_category": "clothing",
  "price_cents": 120000, "currency": "KES", "pricing_mode": "fixed",
  "status": "draft", "is_public": false,
  "has_variants": true, "stock_qty": 9, "low_stock_threshold": 2, "is_out_of_stock": false, "is_low_stock": false,
  "variants": [
    {"id": "<variant_id>", "name": "M / Blue", "attributes": {"size": "M", "colour": "Blue"}, "sku": "TS-M-BLU",
     "price_cents": 120000, "stock_qty": 4, "is_active": true, "position": 0}
  ],
  "created_at": "…",
  "history": [{"event": "created", "from_status": null, "to_status": "draft", "actor_user_uuid": "…",
               "actor_role": "manager", "note": null, "at": "…"}]
}
```

* `status`: `draft` | `published` | `withdrawn` | `removed`. `is_public` = published and active (what public queries
  test). `history` is filled on the single-item reads and on the write responses, and is `null` in lists.
* `stock_qty` of an item with variants is the sum of its **active** variants; archived variants
  (`is_active: false`) hold no stock.
* `item_kind`: `product` | `service` (a classification; a service is stocked like a product — its stock is its
  available capacity).

### 5.3 `GET /shops/{shop_id}/catalogue` and `GET /shops/{shop_id}/catalogue/items/{listing_id}`

List: `?status=draft|published|withdrawn|removed` (default: all but `removed`), `?limit`, `?cursor` →
`{"items": [<item>…], "next_cursor": null}` (newest first; plain social posts — `post_kind: "post"` — are not
catalogue items and are not listed). Single: `200` item with `history`; `404 item-not-found` when the listing is not
of this shop.

### 5.4 `POST /shops/{shop_id}/catalogue/items` — create a **draft**

Body: `title` (1–200, required), `description` (≤ 2000), `media_urls` (≤ 21 Weespas media URLs), `item_kind`
(default `product`), `product_category` (slug | null), `price_cents` (≥ 1, required), `currency` (default `KES`),
`pricing_mode` (`fixed` default | `bargain`), `stock_qty` (≥ 0, default 0), `low_stock_threshold` (≥ 0, default 0).
`201` → item with `status: "draft"`. A draft is in no public response. Errors: `409 shop-location-unmapped` (the
shop has no point yet — as for a legacy listing), `422 category-unknown`, `422` validation.
An initial `stock_qty` > 0 is recorded as the item's opening-balance ledger row.

### 5.5 `PATCH /shops/{shop_id}/catalogue/items/{listing_id}`

Any subset of `title`, `description`, `media_urls`, `item_kind`, `product_category`, `price_cents`, `pricing_mode`,
`low_stock_threshold`. Stock is never edited here (§7.4). `200` → item. `404 item-not-found`; `409 item-removed`
(a removed listing is not edited); `409 pricing-mode-with-variants` (an item with variants is fixed-price).

### 5.6 Publishing — `POST …/items/{listing_id}/publish` and `…/withdraw`

State machine (the server's; a client names an action, never a state):

```
draft ──publish──▶ published ──withdraw──▶ withdrawn ──publish──▶ published
(removed: terminal, set by the legacy DELETE /listings/{id}; not publishable)
```

* `publish` — body `{}` (optional `{"note": "…"}` ≤ 200). Allowed from `draft` and `withdrawn`. `200` → item.
  `409 already-published`; `409 item-removed`; `409 not-publishable` with `"reason"`: `price-required`
  (price < 1) or `variant-required` (the item has variants but no active one).
* `withdraw` — body `{"reason": "…"}` (optional, ≤ 200). Allowed from `published`. `200` → item.
  `409 not-published`.
* Every transition appends a history row (who, role, when, note) — withdrawal never deletes anything; orders that
  reference the item keep working.
* **Visibility:** a `draft` or `withdrawn` item is absent from **every** public / discovery / customer response:
  feed, search, trending, flash sales, quick-buys, sponsored lane, public storefronts (seller id and handle),
  `GET /shops/{shop_id}/items`, `GET /catalogue/items/{listing_id}` (404), comments (404), inquiries (404), saves
  toggle (404), legacy `POST /orders` (404), baskets (`404 item-not-found`; a line already in a basket becomes
  `problem: "unavailable"` and blocks checkout). Enforced in the server's queries, and for drafts additionally by
  PostgreSQL row-level security (a draft row is invisible to anybody but the business Owner and the shop's members).

### 5.7 Variants

`POST …/items/{listing_id}/variants` — body: `name` (1–80, unique within the item, required), `attributes`
(object of ≤ 6 short string pairs, e.g. `{"size": "M", "colour": "Blue", "pack": "6"}`; optional), `sku` (≤ 64,
optional), `price_cents` (≥ 1, required), `stock_qty` (≥ 0, default 0 — the variant's opening balance). `201` →
item. Errors: `409 variant-name-taken`; `409 item-not-variantable` (a bargain-priced item or a social post);
`409 item-removed`; `409 variant-limit` (50 per item).
**First variant of an item that already holds stock:** the item-level stock is written off the item with a ledger
row `variant_conversion` (delta = −stock) in the same transaction; from then on stock lives on the variants.

`PATCH …/variants/{variant_id}` — any subset of `name`, `attributes`, `sku`, `price_cents`, `position` (0–999).
`200` → item. `404 variant-not-found`; `409 variant-name-taken`; `409 variant-archived`.

`DELETE …/variants/{variant_id}` — archives the variant (`is_active: false`; history and past order lines keep
it). `200` → item. `409 variant-has-stock` (adjust its stock to 0 first); `404 variant-not-found`.

### 5.8 Public catalogue — `GET /shops/{shop_id}/items` and `GET /catalogue/items/{listing_id}`

Any signed-in person. Only `published`, active, sellable items (`post_kind: "product"`) that are **in stock** (the
existing buyer-visibility rule: an out-of-stock product is hidden; an item with variants is in stock while any active
variant is). List: `?category=<product_category slug>`, `?limit`, `?cursor` → `{"shop_id", "items": [<public
item>…], "next_cursor"}`; `404 not-found` for an unknown shop. Single: `404 item-not-found` unless published and
active (an out-of-stock published item IS returned by the single read, with `in_stock: false`).

```json
{
  "id": "<listing_id>", "shop_id": "…", "business_id": "…", "title": "T-shirt", "description": "…",
  "media_urls": ["/uploads/a.jpg"], "item_kind": "product", "product_category": "clothing",
  "currency": "KES", "pricing_mode": "fixed",
  "price_cents": 120000, "effective_price_cents": 108000,
  "offer": {"kind": "offer", "name": "December 10%", "percent_off": 10, "amount_off_cents": null,
            "ends_at": "2026-12-31T20:59:59Z"},
  "in_stock": true, "has_variants": true,
  "variants": [{"id": "<variant_id>", "name": "M / Blue", "attributes": {"size": "M", "colour": "Blue"},
                "price_cents": 120000, "effective_price_cents": 108000, "offer": {"kind": "offer", "…": "…"},
                "in_stock": true}]
}
```

Never present: stock quantities, thresholds, SKU, supplier data, archived variants, drafts. `offer` is `null` when no
price reduction applies (§6); `kind` is `offer` or `flash_sale`.

---

## 6. Offers and price computation (F-20)

Promo ("selling now"), flash sales and Boosts are **unchanged** (their routes, windows and ranking effects). M9 adds
one general rule: the **offer**.

### 6.1 The rule

* An offer belongs to ONE shop and is `percent` (`percent_off` 1–95) or `amount` (`amount_off_cents` ≥ 1).
* Scope: the whole shop (`listing_id` and `variant_id` null), one item (`listing_id`), or one variant (`listing_id`
  + `variant_id`).
* Window `starts_at` (default: now) → `ends_at` (required, after `starts_at`, at most 366 days). An offer applies
  only while `starts_at ≤ now < ends_at` and it has not been ended.
* **Server-side, deterministic, integer arithmetic.** For one line (item or variant) at instant `now`:
  1. `list_price` = the variant's `price_cents`, else the item's `price_cents`.
  2. Candidates: every applicable offer → `list_price − floor(list_price × percent_off / 100)` (percent) or
     `list_price − amount_off_cents` (amount; an amount offer that would bring the price below 1 is **not
     applicable** to that line); and, for an item **without variants** on an active flash sale, its
     `flash_price_cents` (candidate kind `flash_sale`).
  3. The **lowest** candidate wins; ties between offers → the more specific scope (variant, then item, then shop),
     then the offer created first, then the smaller offer id; a flash price equal to the best offer price → the
     flash sale is what applies. **At most one** reduction applies to a line — offers never stack, and
     never stack on a flash price.
  4. `unit_price` = the winner (or `list_price` when there is none); `line_total` = `unit_price × quantity`.
* No coupon codes, no tax, no delivery charge, no payment rule.
* **Snapshot:** a shop-order line stores `list_price_cents`, `unit_price_cents`, the applied reduction
  (`offer.kind`, `offer.id`, `offer.name`), `discount_cents` (per unit) and `line_total_cents` as computed at
  checkout. Ending or editing an offer, or changing a price, never changes an existing order.
* Legacy single-listing orders ignore offers (they lock the list / flash price exactly as before).

### 6.2 Routes

Offer object:

```json
{"id": "…", "shop_id": "…", "name": "December 10%", "kind": "percent", "percent_off": 10, "amount_off_cents": null,
 "scope": "listing", "listing_id": "…", "variant_id": null,
 "starts_at": "…", "ends_at": "…", "state": "active",
 "created_by": "<user_uuid>", "created_at": "…", "ended_by": null, "ended_at": null}
```

`state`: `scheduled` (not started) | `active` | `expired` (window passed) | `ended` (ended by a member).

* `GET /shops/{shop_id}/offers` — `?state=` filter; `{"offers": […]}` newest first (≤ 200).
* `POST /shops/{shop_id}/offers` — body `name` (1–80), `kind`, `percent_off` | `amount_off_cents` (exactly the one
  of the kind: `422 offer-value-invalid`), `listing_id?`, `variant_id?`, `starts_at?`, `ends_at`. `201` → offer.
  `404 item-not-found` / `variant-not-found` (not of this shop), `422 offer-window-invalid` (also an `ends_at` in
  the past), `422 offer-scope-invalid` (a `variant_id` without its `listing_id`), `409 offer-limit` (50 offers not
  yet over per shop).
* `PATCH /shops/{shop_id}/offers/{offer_id}` — `name`, `starts_at`, `ends_at` only (the value and scope of an
  offer are immutable: end it and create another). `200`. `404 offer-not-found`; `409 offer-ended`;
  `422 offer-window-invalid` (also a new `ends_at` in the past — to stop an offer now, use `…/end`).
* `POST /shops/{shop_id}/offers/{offer_id}/end` — ends it now (`ended_by`, `ended_at`). `200`. `409 offer-ended`.

---

## 7. Inventory: ledger, adjustments, suppliers, transfers (F-22)

### 7.1 Stock policy (binding for every route that moves stock)

* **Balances.** The balance of an item without variants is `listings.stock_qty`; of a variant,
  `listing_variants.stock_qty`. An item with variants shows the sum of its active variants.
* **Every change is a ledger row** (`inventory_ledger`): signed `delta`, the resulting `balance_after`, a `reason`
  from the fixed vocabulary below, the acting person (`actor_user_uuid`, `actor_kind`), the time, and an optional
  reference (`order`, `shop_order`, `transfer`, `supplier`). The balance and its ledger row are written in ONE
  transaction, under the row lock of the balance.
* **Append-only.** No runtime role may UPDATE or DELETE a ledger row (no grant, and a database trigger refuses it
  for every role). A mistake is corrected by a **compensating entry** (`correction`), never by an edit.
* **Never negative, never oversold.** A decrease is one conditional statement (`… SET stock = stock − n WHERE
  stock ≥ n`): concurrent transactions serialise on the row; the loser is refused (`409 insufficient-stock`). The
  database also holds `CHECK (stock_qty >= 0)` on variants and on listings.
* **Existing stock** was not reset: each listing that existed before M9 got one `opening_balance` ledger row
  equal to its quantity at upgrade (actor `migration`).
* **Shop orders** (§8.5): stock is **decremented when the order is placed** (checkout), all lines in one
  transaction, in a fixed lock order; nothing is reserved while an item merely sits in a basket. A cancellation
  returns each line's quantity with a compensating `order_cancelled` row.

Reason vocabulary (`reason`):

| Reason | Sign | Written by |
|---|---|---|
| `opening_balance` | ≥ 0 | the M9 upgrade; item / variant creation |
| `received` | + | adjustment (goods in; may name a `supplier_id`) |
| `returned_to_supplier`, `damaged`, `lost` | − | adjustment |
| `found` | + | adjustment |
| `correction`, `stock_take` | ± | adjustment (`stock_take` with `set_to`) |
| `manual_adjustment`, `bulk_update` | ± | the legacy `PATCH /listings/{id}/stock` and bulk CSV |
| `variant_conversion` | − | first variant added to a stocked item (§5.7) |
| `transfer_out` / `transfer_in` | − / + | a transfer (two linked rows) |
| `sale` | − | checkout of a shop order; settle of a legacy order |
| `sale_reversal` | + | a legacy settle whose rail failed |
| `order_cancelled` | + | cancellation of a shop order |

### 7.2 `GET /shops/{shop_id}/inventory`

`?low=true` (only low / out of stock), `?limit`, `?cursor`. `200`:

```json
{"shop_id": "…", "items": [
  {"listing_id": "…", "variant_id": null, "title": "Sukuma", "variant_name": null, "sku": null,
   "status": "published", "stock_qty": 12, "low_stock_threshold": 5, "is_out_of_stock": false, "is_low_stock": false},
  {"listing_id": "…", "variant_id": "…", "title": "T-shirt", "variant_name": "M / Blue", "sku": "TS-M-BLU",
   "status": "draft", "stock_qty": 4, "low_stock_threshold": 2, "is_out_of_stock": false, "is_low_stock": false}],
 "next_cursor": null}
```

One row per stock-holding unit (an item without variants, or each active variant).

### 7.3 `GET /shops/{shop_id}/inventory/ledger`

`?listing_id=`, `?variant_id=`, `?reason=`, `?limit` (≤ 200), `?cursor`. Newest first. `200`:

```json
{"entries": [{"id": 4812, "shop_id": "…", "listing_id": "…", "variant_id": null, "delta": -2, "balance_after": 10,
              "reason": "sale", "actor_user_uuid": "…", "actor_kind": "customer", "reference_type": "shop_order",
              "reference_id": "…", "note": null, "created_at": "…"}], "next_cursor": null}
```

`actor_kind`: `owner` | `manager` | `staff` | `customer` | `system` | `migration`.

### 7.4 `POST /shops/{shop_id}/inventory/adjustments` — `Idempotency-Key` required

Body: `listing_id` (required), `variant_id` (required when the item has variants: `409 variant-required`), exactly
one of `delta` (non-zero integer) or `set_to` (≥ 0), `reason` (one of `received`, `returned_to_supplier`,
`damaged`, `lost`, `found`, `correction`, `stock_take`; `422 reason-invalid`; the sign of `delta` must match the
reason: `422 reason-sign-mismatch`; `set_to` only with `stock_take` or `correction`), `note` (≤ 300), `supplier_id`
(optional, with `received` / `returned_to_supplier` only — else `422 supplier-not-applicable`; a supplier of this
business **that the caller may read** — the Owner or a business-wide member, §7.6 — else `404 supplier-not-found`).

`201` (first time) / `200` (replay) → `{"entry": <ledger entry>, "stock_qty": 10, "item": <inventory row>}`.
`409 insufficient-stock` (the decrease would go below 0 — nothing is written); `404 item-not-found` /
`variant-not-found`; `409 no-change` (a `set_to` equal to the balance); `409 item-removed`.

### 7.5 Transfers between branches of ONE business

`POST /shops/{shop_id}/inventory/transfers` — `{shop_id}` is the **source** branch. `Idempotency-Key` required.

```json
{"from": {"listing_id": "…", "variant_id": null},
 "to": {"shop_id": "<destination shop>", "listing_id": "…", "variant_id": null},
 "quantity": 5, "note": "restock Westlands"}
```

* The caller needs `inventory.transfer.manage` in the source shop **and** in the destination shop. A destination
  the caller has no authority in (unknown, another business's, an ended membership) → `404 not-found`;
  authority there without the permission → `403 permission-denied`.
* Source and destination must belong to the **same business** — a person with authority in two businesses is still
  refused: `409 transfer-cross-business`. Same shop → `409 transfer-same-shop`.
* The destination item is named explicitly (a branch has its own catalogue rows); each side must be a stock-holding
  unit of its shop (`404 item-not-found` / `variant-not-found`, `409 variant-required`).
* One atomic transaction: the source is decreased conditionally (`409 insufficient-stock` — nothing is written), the
  destination increased, one `stock_transfers` row and **two linked ledger rows** written (`transfer_out` in the
  source, `transfer_in` in the destination), both carrying `reference_type: "transfer"`, the same
  `reference_id` (the transfer id) and the same acting person.
* Idempotent: the same `Idempotency-Key` from the same person for the same source shop returns the same transfer
  (`200`) and moves nothing again.

`201` / `200` (replay):

```json
{"id": "<transfer_id>", "business_id": "…", "from_shop_id": "…", "to_shop_id": "…",
 "from": {"listing_id": "…", "variant_id": null}, "to": {"listing_id": "…", "variant_id": null},
 "quantity": 5, "actor_user_uuid": "…", "actor_kind": "manager", "note": "restock Westlands", "created_at": "…",
 "entries": [{"…": "transfer_out ledger entry"}, {"…": "transfer_in ledger entry"}]}
```

`GET /shops/{shop_id}/inventory/transfers` — transfers out of or into this shop, newest first (`?limit`,
`?cursor`) → `{"transfers": […], "next_cursor"}`; `entries` holds only the ledger row(s) of shops the caller may read.

### 7.6 Suppliers (per business, private)

Business-level records: the caller must be the **Owner or a member whose membership is business-wide** (a
membership limited to one shop → `403 {"code": "permission-denied", "reason": "business-wide-membership-required"}`).
Supplier names, contacts and prices never appear in a public or customer response.

Supplier object:

```json
{"id": "…", "business_id": "…", "name": "Fresh Farms Ltd", "contact_name": "W. Kamau", "phone": "…", "email": "…",
 "notes": "delivers Tuesdays", "is_active": true, "created_at": "…", "updated_at": "…",
 "prices": [{"id": "…", "listing_id": "…", "variant_id": null, "cost_cents": 3500, "currency": "KES",
             "note": "per crate", "updated_at": "…"}]}
```

* `GET /businesses/{business_id}/suppliers` — `?include_inactive=true`; `{"suppliers": […]}` (`prices` omitted:
  `null`).
* `POST /businesses/{business_id}/suppliers` — `name` (1–160, required; unique per business, case-insensitive:
  `409 supplier-name-taken`), `contact_name`, `phone` (≤ 40), `email` (≤ 255), `notes` (≤ 1000). `201`.
* `GET /businesses/{business_id}/suppliers/{supplier_id}` — with `prices`. `404 supplier-not-found`.
* `PATCH …/suppliers/{supplier_id}` — any subset of the fields above and `is_active`. `200`.
* `PUT …/suppliers/{supplier_id}/prices` — upsert the supplier's price of one item / variant: `listing_id`
  (an item of a shop of this business: `404 item-not-found`), `variant_id?`, `cost_cents` (≥ 0), `currency`
  (default `KES`), `note` (≤ 200). `200` → supplier with `prices`.
* `DELETE …/suppliers/{supplier_id}/prices/{price_id}` — `204`. `404 price-not-found`.

---

## 8. Baskets (F-23, F-25)

### 8.1 Rules

* **One active basket per customer per shop** (a database unique index). It is created by the first
  `PUT …/basket/items` and ends when it is checked out (`checked_out`) or cleared (`abandoned`).
* A line is (item, optional variant, quantity 1–999); ≤ 50 lines. The same item / variant is one line.
* Prices are **never** taken from the client: every basket response is computed by the server at that moment
  (§6.1). The order's prices are computed again, and frozen, at checkout.
* A basket holds no stock. `available` / `problem` tell the customer what would stop a checkout.
* The basket is visible to its customer and to members of that shop who hold `sales.basket.manage` — nobody else.
* The business Owner cannot basket in a shop of their own business (`403 own-shop`), as with legacy orders.

Basket object:

```json
{"basket_id": "…", "shop_id": "…", "status": "active", "currency": "KES",
 "lines": [{"line_id": "…", "listing_id": "…", "variant_id": "…", "title": "T-shirt", "variant_name": "M / Blue",
            "media_url": "/uploads/a.jpg", "quantity": 2, "list_price_cents": 120000, "unit_price_cents": 108000,
            "offer": {"kind": "offer", "name": "December 10%", "percent_off": 10, "amount_off_cents": null,
                      "ends_at": "…"},
            "line_total_cents": 216000, "available": true, "problem": null, "assisted": false}],
 "line_count": 1, "subtotal_cents": 240000, "discount_cents": 24000, "total_cents": 216000,
 "fulfilment": {"collection_offered": true, "delivery_offered": false, "preparation_minutes": 20},
 "updated_at": "…"}
```

`subtotal_cents` = Σ list price × quantity; `discount_cents` = subtotal − total; `problem`: `null` |
`"unavailable"` (the item is no longer published / the variant was archived) | `"insufficient-stock"` (fewer in
stock than the quantity — the number in stock is not disclosed). `assisted`: the line was last set by a shop member.
The member view (§8.6) adds `"customer_name"` (the display name the customer's token carried) — no account id.

### 8.2 `GET /shops/{shop_id}/basket`, `GET /me/baskets`

`GET /shops/{shop_id}/basket` → the caller's active basket in that shop; when there is none: the same object with
`basket_id: null`, `status: "none"`, `lines: []`, zero totals (`200`). `404 not-found` for an unknown shop.
`GET /me/baskets` → `{"baskets": [<basket>…]}` — the caller's active baskets, most recently updated first.

### 8.3 `PUT /shops/{shop_id}/basket/items` — set the quantity of one item

Body `{"listing_id": "…", "variant_id": "…" | null, "quantity": 2}`. `quantity` 0 removes the line; otherwise the
line is created or its quantity replaced. `200` → basket. Errors: `404 not-found` (shop), `404 item-not-found`
(not a published, active item of THIS shop), `404 variant-not-found`, `409 variant-required` (the item has variants),
`409 item-not-basketable` (a social post, a bargain-priced item, or price < 1), `403 own-shop`, `409 basket-full`.

### 8.4 `DELETE /shops/{shop_id}/basket`

Abandons the active basket (`204`, also when there is none).

### 8.5 `POST /shops/{shop_id}/basket/checkout` — basket → ONE shop order. `Idempotency-Key` required

Body `{"fulfilment_method": "collection" | "delivery", "customer_note": "…"}` (`customer_note` ≤ 500, optional;
`fulfilment_method` required).

One transaction: lock the basket; recompute every line's price (§6.1); **decrement the stock of every line**
(conditional, items in a fixed order — two customers racing for the last unit cannot both succeed); write the order,
its lines (price snapshot), its first history row (`placed`) and one `sale` ledger row per line; mark the basket
`checked_out`. Either all of it happens or none.

* `201` → the shop order (§9.1) with `fulfilment_status: "placed"`. A replay of the same `Idempotency-Key` returns
  the same order with `200` and creates nothing.
* `409 basket-empty`; `409 fulfilment-method-not-offered`; `409 basket-mixed-currency`; `409 basket-unavailable` with
  `"lines": [{"line_id", "listing_id", "variant_id", "problem"}]` (an item was withdrawn / archived / is no longer
  basketable); `409 insufficient-stock` with the same `lines` shape (nothing was decremented); `403 own-shop`;
  `403` / `503` from the settlement denylist check, exactly as `POST /orders`.
* The order's totals are the server's. A client total is not accepted (unknown fields: `422`).

### 8.6 Assisted baskets (F-25) — members with `sales.basket.manage`

* `GET /shops/{shop_id}/baskets` → `{"baskets": [<basket + customer_name>…]}` — the shop's active baskets, most
  recently updated first (≤ 100).
* `GET /shops/{shop_id}/baskets/{basket_id}` → basket (`404 basket-not-found` — also for a basket of another shop).
* `PUT /shops/{shop_id}/baskets/{basket_id}/items` — same body and errors as §8.3 (no `own-shop`); the line is
  marked `assisted: true` and the acting member is recorded. `409 basket-not-active`.

A member cannot check a customer's basket out and cannot create a basket for somebody: placing the order stays the
customer's own act. (Conversation, presence and voice are M12 — not here.)

---

## 9. Shop orders and fulfilment (F-23)

### 9.1 The shop order

```json
{"id": "<shop_order_id>", "shop_id": "…", "business_id": "…", "shop_name": "Mama Mboga — Westlands",
 "fulfilment_method": "collection", "fulfilment_status": "placed",
 "currency": "KES", "subtotal_cents": 240000, "discount_cents": 24000, "total_cents": 216000, "line_count": 3,
 "customer_note": "after 5 pm",
 "lines": [{"line_id": "…", "listing_id": "…", "variant_id": "…", "title": "T-shirt", "variant_name": "M / Blue",
            "quantity": 2, "list_price_cents": 120000, "unit_price_cents": 108000,
            "offer": {"kind": "offer", "id": "…", "name": "December 10%"}, "discount_cents": 12000,
            "line_total_cents": 216000}],
 "allowed_transitions": ["accepted", "cancelled"],
 "cancellation": null,
 "history": [{"seq": 0, "event": "placed", "from_status": null, "to_status": "placed", "actor_role": "customer",
              "actor_user_uuid": "…", "note": null, "at": "…"}],
 "financial_state": "none",
 "created_at": "…", "updated_at": "…"}
```

* `financial_state` is always `"none"` in M9: **a shop order is not money** — no payment, receipt, commission,
  settlement or financial record exists for it, and `delivered` / `collected` do not mean paid. (M10 / WP-C10.)
* `allowed_transitions` — what the **viewer** may do next (empty for a terminal order; a customer sees
  `["cancelled"]` only while the order is `placed`).
* `cancellation` — `{"reason": "…", "by_role": "customer" | "owner" | "manager" | "staff", "by_user_uuid": "…",
  "at": "…"}` once cancelled.
* **Member view** adds `"buyer_uuid"` and `"buyer_name"`. **Customer view**: history rows written by the shop
  carry `actor_role: "shop"` and `actor_user_uuid: null` (and `cancellation.by_role: "shop"`,
  `by_user_uuid: null`) — staff identities are not shown to customers.
* `discount_cents` of a line is per unit (`list_price_cents − unit_price_cents`).

### 9.2 Reading

* `GET /me/shop-orders` — `?status=`, `?limit`, `?cursor` → `{"items": [<order without lines/history>…],
  "next_cursor"}` (list rows carry `lines: null`, `history: null`). `GET /me/shop-orders/{shop_order_id}` → full
  order; `404 order-not-found` (also another person's order).
* `GET /shops/{shop_id}/shop-orders` — `?status=`, `?limit`, `?cursor`; `GET
  /shops/{shop_id}/shop-orders/{shop_order_id}` → full order; `404 order-not-found` (also an order of another shop).

### 9.3 Fulfilment — `POST /shops/{shop_id}/shop-orders/{shop_order_id}/fulfilment`

Body `{"to": "<state>", "note": "…"}` (`note` ≤ 300, optional). The server checks the move against the machine:

```
placed ──▶ accepted ──▶ prepared ──▶ ready ──▶ collected            (fulfilment_method = collection)
                                        └────▶ dispatched ──▶ delivered   (fulfilment_method = delivery)
placed | accepted | prepared | ready ──▶ cancelled   (§9.4 — its own route, with a reason)
terminal: collected, delivered, cancelled
```

* `200` → order. `409 invalid-transition` with `"from"`, `"to"`, `"allowed"` for anything else — skipping a state,
  going back, `dispatched` / `delivered` on a collection order, `collected` on a delivery order, any move of a
  terminal order. `422 state-unknown` for a word that is not a state. `to: "cancelled"` here is refused
  (`409 use-cancel-route`): a cancellation needs its reason.
* Concurrent moves of one order serialise on a version check: the loser gets `409 order-changed` and re-reads.
* Every move appends a history row (state, the acting member, role, time, note).

### 9.4 Cancellation

* Shop: `POST /shops/{shop_id}/shop-orders/{shop_order_id}/cancel` (`sales.order.cancel`) — from `placed`,
  `accepted`, `prepared` or `ready`.
* Customer: `POST /me/shop-orders/{shop_order_id}/cancel` — only while `placed` (afterwards the shop cancels).
* Body `{"reason": "…"}` — **mandatory**, 3–300 characters after trimming (`422`).
* `200` → order with `fulfilment_status: "cancelled"` and `cancellation` (reason, the responsible person, role,
  time). In the same transaction every line's quantity is **returned to stock** with a compensating
  `order_cancelled` ledger row (to the variant / item it was taken from, even if that item was withdrawn meanwhile).
* `409 invalid-transition` (not cancellable in that state — e.g. dispatched, or the customer after acceptance);
  `409 order-changed` (a concurrent move won — re-read the order).

### 9.5 Notes (F-25)

`POST /me/shop-orders/{shop_order_id}/notes` and `POST /shops/{shop_id}/shop-orders/{shop_order_id}/notes` — body
`{"note": "…"}` (1–500). Appends a history row `event: "note"` (no state change) visible to the customer and the
shop. `200` → order. `409 order-closed` on a terminal order; `409 order-changed` when another write of the same
order happened at the same instant (re-read and repeat). This is the M9 "operational assistance" on an order; it
is not a conversation system (M12).

### 9.6 Legacy orders vs shop orders

| | Legacy order (`/orders…`, since increment 4) | Shop order (`shop-orders`, M9) |
|---|---|---|
| Created by | `POST /orders` on ONE listing | `POST /shops/{shop_id}/basket/checkout` from a basket (1–50 lines) |
| Table | `orders`, `order_events` (hash chain) | `shop_orders`, `shop_order_lines`, `shop_order_events` |
| Price | list / flash price, or a bargain (≤ 3 rounds) | server-computed per line with at most one offer (§6); no bargaining |
| Variants | not supported (a listing with variants is refused) | per line |
| State machine | `REQUESTED → OFFERED ⇄ COUNTERED → PRICE_LOCKED → SETTLING → SETTLED / SETTLEMENT_FAILED / EXPIRED / CANCELLED` — a **price and settlement** machine | `placed → accepted → prepared → ready → dispatched → delivered / collected / cancelled` — a **fulfilment** machine |
| Stock | one unit taken at `settle` | every line decremented at checkout; returned on cancellation |
| Money | 3 % commission recorded at settle (stub rail), receipt issued — **unchanged** | none in M9 (`financial_state: "none"`); M10 attaches payment, receipts and financial records |
| Who acts for the shop | the Owner (owner-account binding, unchanged) | Owner / Manager / permitted Staff through the permission engine |
| Reviews, credit score, ranking, WeesStock | read legacy settled orders — **unchanged**; shop orders feed none of them | — |

Nothing of the legacy flow changed except the two guards listed in §3 (variants, drafts) and the ledger rows.

---

## 10. Public vs private fields

**Public / discovery responses of M9** (`GET /shops/{shop_id}/hours`, `GET /catalogue/categories`,
`GET /shops/{shop_id}/items`, `GET /catalogue/items/{listing_id}`) carry only: shop id and business id, the item's
published name, description, media, kind, category, list and effective price, the applied offer's public terms,
availability as a boolean, variant names / attributes / prices / availability, opening hours and their status, the
fulfilment methods offered and the preparation time.

**Customer (self) responses** (basket, shop order) additionally carry the customer's own quantities, totals, notes
and order history — with the shop's staff shown as `"shop"`.

**Never in a public or customer response:** stock quantities and thresholds, SKU, the inventory ledger, transfers,
supplier names / contacts / prices, sales figures or counts, draft / withdrawn / removed items, archived variants,
offer authorship, member identities (`actor_user_uuid` of the shop's people), other customers' baskets and orders.

**Private (member) responses** are those under `/shops/{shop_id}/…` and `/businesses/{business_id}/…` with a
permission in §3; they are reachable only with authority in that shop / business, and PostgreSQL row-level security
repeats the boundary on every table (§11.3).

Known, pre-existing public fields outside plan §14.2 (the WP-C8 finding, AC-C8-3) are unchanged by M9 except the
`GET /me/saves` fix of §3; the list is in the acceptance record.

---

## 11. Data model, policies, migration

### 11.1 Tables (all new tables: `commerce/models/operations.py`)

| Table | Key columns | Constraints / indexes | Notes |
|---|---|---|---|
| `listings` (existing) | + `catalogue_status` (`'published'` default), `product_category`, `item_kind` (`'product'` default), `has_variants` (false default) | `ck_listings_stock_nonnegative` (`stock_qty >= 0`, NOT VALID on upgrade), `ix_listings_shop_status` | additive columns; existing rows keep their values |
| `shop_settings` | `shop_id` PK → shops, `business_id`, `timezone`, `collection_offered`, `delivery_offered`, `preparation_minutes`, `updated_by`, `updated_at` | CHECK at least one method | no row = defaults |
| `shop_opening_hours` | `id`, `shop_id`, `business_id`, `weekday` 0–6, `opens_minute` 0–1439, `closes_minute` 0–1439 | UNIQUE (`shop_id`, `weekday`, `opens_minute`) | `closes ≤ opens` = overnight |
| `shop_hours_exceptions` | `id`, `shop_id`, `business_id`, `on_date`, `is_closed`, `opens_minute`, `closes_minute`, `note`, `updated_by` | UNIQUE (`shop_id`, `on_date`) | |
| `listing_variants` | `id`, `listing_id`, `shop_id`, `business_id`, `name`, `attributes` (JSON text), `sku`, `price_cents`, `stock_qty`, `position`, `is_active` | UNIQUE (`listing_id`, `name`); CHECK `stock_qty >= 0`, `price_cents >= 1` | |
| `catalogue_events` | `id`, `listing_id`, `shop_id`, `business_id`, `event`, `from_status`, `to_status`, `actor_user_uuid`, `actor_role`, `note`, `created_at` | append-only | publication history |
| `offers` | `id`, `business_id`, `shop_id`, `listing_id?`, `variant_id?`, `name`, `kind`, `percent_off`, `amount_off_cents`, `starts_at`, `ends_at`, `created_by`, `ended_by`, `ended_at` | CHECKs on kind / value / window | |
| `inventory_ledger` | `id` (bigint), `business_id`, `shop_id`, `listing_id`, `variant_id?`, `delta`, `balance_after`, `reason`, `actor_user_uuid`, `actor_kind`, `reference_type?`, `reference_id?`, `note`, `created_at` | CHECK `balance_after >= 0`, reason vocabulary; index (`shop_id`, `id`), (`listing_id`, `variant_id`, `id`), (`reference_type`, `reference_id`) | **append-only** |
| `suppliers` | `id`, `business_id`, `name`, `name_key`, `contact_name`, `phone`, `email`, `notes`, `is_active`, `created_by` | UNIQUE (`business_id`, `name_key`) | private |
| `supplier_prices` | `id`, `supplier_id`, `business_id`, `listing_id`, `variant_id?`, `item_key`, `cost_cents`, `currency`, `note`, `updated_by` | UNIQUE (`supplier_id`, `item_key`) | private |
| `stock_transfers` | `id`, `business_id`, `from_shop_id`, `to_shop_id`, `from_listing_id`, `from_variant_id?`, `to_listing_id`, `to_variant_id?`, `quantity`, `actor_user_uuid`, `actor_kind`, `note`, `created_at` | CHECK `quantity > 0`, shops differ | **append-only**; guard: both shops of `business_id` |
| `baskets` | `id`, `shop_id`, `business_id`, `customer_uuid`, `customer_name`, `status`, `shop_order_id?`, timestamps | partial UNIQUE (`customer_uuid`, `shop_id`) WHERE `status = 'active'` | |
| `basket_lines` | `id`, `basket_id`, `listing_id`, `variant_id?`, `item_key`, `quantity`, `set_by`, `assisted` | UNIQUE (`basket_id`, `item_key`); CHECK quantity 1–999 | |
| `shop_orders` | `id`, `shop_id`, `business_id`, `buyer_uuid`, `buyer_name`, `basket_id`, `fulfilment_method`, `fulfilment_status`, `currency`, `subtotal_cents`, `discount_cents`, `total_cents`, `line_count`, `customer_note`, `cancel_reason`, `cancelled_by`, `cancelled_role`, `cancelled_at`, `version` | CHECK states / method; UNIQUE (`basket_id`) | guard: legal transitions only, snapshot columns immutable, never deleted |
| `shop_order_lines` | `id`, `order_id`, `shop_id`, `listing_id`, `variant_id?`, `title`, `variant_name`, `quantity`, `list_price_cents`, `unit_price_cents`, `offer_kind`, `offer_id`, `offer_name`, `discount_cents`, `line_total_cents` | CHECK `line_total_cents = unit_price_cents * quantity` | **append-only** (the price snapshot) |
| `shop_order_events` | `id` (bigint), `order_id`, `shop_id`, `seq`, `event`, `from_status`, `to_status`, `actor_user_uuid`, `actor_role`, `note`, `created_at` | UNIQUE (`order_id`, `seq`) | **append-only** (fulfilment history) |

### 11.2 Applying it to an existing database

`python -m PE.commerce.scripts.db_migrate apply` (the existing path, as the owner role) — additive and idempotent:
new tables by `create_all`; new `listings` columns with server defaults (`catalogue_status = 'published'`, so every
existing listing stays published; a listing that had been deleted — `is_active = false` — becomes `removed`); one
`opening_balance` ledger row per existing product listing equal to its current `stock_qty` (inserted once: only
where the listing has no ledger row); policies, guards and grants. No quantity is changed. SQLite (development):
the same upgrade in `create_tables()`.

### 11.3 Row-level security (PostgreSQL; `commerce/core/rls_operations.py`)

ENABLE + FORCE on every new table. The principal is the database-verified assertion (`commerce_principal()`); a
shop's **operators** are the Owner of its business and the persons with a membership in force that covers the shop
(derived per statement, as in WP-C8). `commerce_app` only; no purpose role reaches a new table.

| Table | Read | Write |
|---|---|---|
| `shop_settings`, `shop_opening_hours`, `shop_hours_exceptions` | everybody (published) | operators of the shop |
| `listing_variants` | when its listing is visible | operators; a customer placing / cancelling its own shop order may change `stock_qty` only (guard) |
| `listings` (changed) | published / withdrawn / removed: everybody (as before); **draft: operators only** | + operators (insert, update); + the customer's stock movement of its own shop order (guard) |
| `shops` (changed) | unchanged | + operators may update profile and location-detail columns only (guard) |
| `offers` | operators; everybody while the offer is live | operators |
| `catalogue_events` | operators | operators, as themselves; append-only |
| `inventory_ledger` | operators | operators as themselves; a customer for the `sale` / `order_cancelled` rows of its own order; append-only; guard: consistent shop / item, `balance_after` equals the balance |
| `suppliers`, `supplier_prices` | Owner and business-wide members | the same |
| `stock_transfers` | operators of the source or the destination | an operator of BOTH, as itself; append-only; guard: one business |
| `baskets`, `basket_lines` | the customer; operators of the shop | the customer (own basket); operators (assist) |
| `shop_orders` | the buyer; operators | insert: the buyer, `placed`; update: operators and the buyer through the transition guard |
| `shop_order_lines`, `shop_order_events` | when the order is visible | lines: the buyer at placement; events: a party, as itself; append-only |

The database enforces the **tenant** boundary (which shop / business / person); **which role or duty profile** may
run an operation is the permission engine's (the API) — the database cannot know an unapproved grid.

---

## 12. Contract changes after CONTRACT-READY

All of 2026-12-07, found while the implementation was tested. None removes a route or a response field that §3 – §9
promised except item 1.

| # | Where | Change |
|---|---|---|
| 1 | §5.2 item | the private item has **no `updated_at`** (a listing never had one); `created_at` and `history[].at` are the timestamps |
| 2 | §7.4 adjustments | `supplier_id` may be named only by a caller who may read the business's suppliers (the Owner or a business-wide member); a branch-only Manager gets `404 supplier-not-found`. New codes: `422 supplier-not-applicable` (a supplier with a reason other than `received` / `returned_to_supplier`), `409 item-removed` |
| 3 | §6.2 offers | new code `422 offer-scope-invalid` (`variant_id` without `listing_id`); `PATCH` refuses an `ends_at` in the past with `422 offer-window-invalid` (stop an offer with `…/end`) |
| 4 | §6.1 rule 3 | tie between a flash price and an offer price: the flash sale applies |
| 5 | §9.4 / §9.5 | `409 order-changed` is also the answer when a cancellation or a note races another write of the same order |
| 6 | §8.5 checkout | new code `409 basket-mixed-currency` (lines of different currencies cannot be one order; all listings are `KES` today) |
| 7 | §3 `GET /me/saves` | also adds `product_category`, `has_variants` to the saved listing; a withdrawn item is not listed while withdrawn |
| 8 | §4.5 / §4.6 hours | further `422` codes of an invalid schedule: `time-invalid`, `hours-too-many-intervals`, `weekday-invalid` |
| 9 | §5 / §7 lists | `422 status-unknown` (an unknown `?status=`), `422 cursor-invalid`, `422 attributes-invalid` (variant attributes), `409 item-removed` (a transfer side or an adjustment on a removed item) |
