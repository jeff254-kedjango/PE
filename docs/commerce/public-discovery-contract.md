# Public discovery contract `pe-commerce-discovery/1` (M11 / WP-C11)

Status: engineering contract, implemented 2026-12-16, hardened in round 3 the same day, and again on 2026-12-17
(identity verification at the Twin registry, THE TWO-TAP RULE, synthetic provenance — §2a, §4a, §5; additive fields
and one additive query parameter, same format) — uncommitted; not an Owner acceptance. Producer: Commerce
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
  by its buyer), summarised per seller as everywhere else in Commerce. **Durable provenance is the source of truth**:
  a review is NOT counted when its review, its order, the reviewer's account, its listing or the listing's shop is
  recorded in `synthetic_provenance` (the development seeder's append-only table — commerce/models/development.py).
  The historical seeder prefix `demo-` stays excluded as an older second guard. **Fail safe:** when the provenance
  cannot be read (table absent / unreadable — e.g. a database the development schema never reached) the rating is
  published as UNAVAILABLE (`available: false`, `average: null`, `count: null`) — reviews of unknown provenance are
  never counted, and "no ratings yet" is never claimed. No review is deleted; no new review, moderation or ranking
  (OD-38).

## 2. Access

Every route is `GET`, declares the access class `discovery` (any signed-in person, NO shop context) and requires the
least-privilege scope **`read:feed`** (a Commerce token without it is 403; Commerce has no token-less reads). It runs
as the restricted runtime role `commerce_app` using only the public-read policies (`shops`, `listings` (non-draft),
`reviews`, `neighbourhoods`, `shop_settings`, `shop_opening_hours`, `shop_hours_exceptions`, live `offers`,
`listing_variants` of non-draft listings, `synthetic_provenance` and `dev_shop_placements` (SELECT, the seeder's
policies)) and the owner-owned view `public_business_names` (core/rls.py `VIEWS`: `business_id`, `trading_name` of
ACTIVE businesses; `SELECT DISTINCT` — not auto-updatable, so the runtime role cannot write through it).

**The Twin client never holds a Commerce token.** It presents its Weespas telemetry token to Weespas ONLY:
`GET /api/v1/insar/discovery/{neighbourhoods,shops,products,buildings,street,shops/{shop_id},compare/{shop_id},
dev/placements}` (`weespas/routers/insar_discovery.py`). Per request Weespas

1. decides the session NOW through its session authority (active account, current epoch, device session not
   revoked; a token without a device session `sid` is refused 401), then applies a per-user rate limit (Redis,
   `shops_on_map_rate_max` per `shops_on_map_rate_window_s`, key `rl:insar_discovery:<sub>`);
2. mints, with the EXISTING RS256 Commerce minter (`auth_service.create_commerce_token` — no new trust root), a token
   with exactly the claims `sub` (the caller), `role: "user"`, `scope: "commerce_trade"`, `scopes: ["read:feed"]`,
   `sid` (the caller's device session), `ae` (its account epoch), `iat`, `exp` = `iat` + `commerce_discovery_token_ttl_s`
   (default 60 s, clamped to 10 … 300 s); held in a local variable for ONE upstream request, never returned, logged,
   put in a URL or in client state;
3. calls Commerce once (connect ≤ 2 s, read ≤ `commerce_read_timeout_s` = 3 s; zero retries of any kind; redirects
   not followed). Commerce verifies the token offline (RS256 public key, audience, `exp`) and then asks the Weespas
   session authority (`POST /internal/auth/introspect`) whether `sid` / `ae` are still in force — a revoked or
   rotated session's token is refused there;
4. filters Commerce's document through its own copy of the allow-list (only the published keys of §4 with JSON scalar
   values; a card without `shop_id` / `business_id` / `name` is dropped) and, for buildings, keeps only asked
   identities with cards naming them.

A Commerce failure is explicit: list routes answer `{"format", "<list>": null, "partial": true, "status":
"unavailable", "reason": "commerce-timeout" | "commerce-unreachable" | "commerce-auth-refused" | "commerce-error" |
"commerce-malformed"}` — the list is `null`, never an empty list; `shops/{id}` and `compare` answer 503
`{"code": "discovery-unavailable", "reason": …}`. Commerce's own 404 / 409 / 422 are relayed with their code. A
successful answer carries `"partial": false, "status": "ok"`.

## 2a. THE TWO TAPS (2026-12-17) — environment-dependent, server-enforced

The tap is each service's EXISTING environment setting. There is no other mode authority and no client flag.

| Service | Setting | DEVELOPMENT tap | PRODUCTION tap |
|---|---|---|---|
| Commerce | `COMMERCE_ENV` | development-generated shops and products (recorded in `synthetic_provenance`) are served, each flagged `provenance.development_data: true`; an unreadable provenance is `null` (unknown) | they are EXCLUDED from every answer in the query itself (lists, one shop → 404, catalogue, buildings, street, comparison, product ids, the catalogue summary, the product-category filter); unreadable provenance → every route **503 `provenance-unavailable`**; `/dev/placements` 404 whatever the flag says |
| Twin API | `TWIN_ENV` | origin allowlist `satellite_derived`, `field_observation`, `external_reference`, **`simulated`**: DEVELOPMENT identities (origin `simulated`, or a non-`real_data` admission, or geometry resting on simulation) are eligible, flagged `development_data: true` | origin allowlist `satellite_derived`, `field_observation`, `external_reference`, admitted from a `real_data` run, geometry not resting on simulation — nothing else, whatever any flag says |
| Weespas | `APP_ENV` (`development` / `test` vs anything else) | passes the twin's development identities on (flagged) and every card with its provenance | refuses a development identity (`development-identity-refused`), refuses any answer of a development twin (`twin-environment-mismatch`), and drops every card / product whose `provenance.development_data` is not exactly `false` — true, unknown or absent (`withheld_development` counts them); `shops/{id}` and `compare` answer 404 for such a shop |

Switching taps = pointing the environment at real data and the production setting. Same code, same screens.

**The identity authority's verdict** — `GET /v1/assets/{wsp_id}` on the twin API carries, for every reader, the
read-only block `discovery_eligibility` (contract `pe-twin-discovery-eligibility/1`, `twin/api/discovery_eligibility.py`;
no migration — computed from the asset row, the identity ledger, `v_identity_admission` and the lineage):

```json
{"contract": "pe-twin-discovery-eligibility/1", "environment": "development", "eligible": true,
 "development_data": true, "origin_class": "simulated",
 "origin_allowlist": ["satellite_derived", "field_observation", "external_reference", "simulated"],
 "evidence_class": "artificial_test_fixture", "permanent": true, "valid_now": true, "current_identities": 1,
 "admission_present": true, "reasons": []}
```

`eligible` is true only when ALL hold: a canonical `wsp:building:<ULID>` of kind `building`; `status = active` and
permanent (issued by the identity ledger); validity current (`valid_from` null — an open start — or ≤ now, and
`valid_to` null or > now; a set but unreadable bound fails); EXACTLY ONE current identity, itself; the admission
record present; the origin on the environment's allowlist (and, in production, a `real_data` admission not resting on
simulation). `reasons` lists every failed condition: `not-canonical-building-identity`, `not-building`, `inactive`,
`not-permanent`, `validity-unknown`, `not-yet-valid`, `expired`, `no-current-identity`, `ambiguous-current-identity`,
`superseded`, `not-admitted`, `origin-not-allowlisted`, `development-identity-refused`, `evidence-not-real-data`,
`rests-on-simulation`.

**Weespas verifies server-side** (`weespas/services/twin_identity_client.py`; setting `TWIN_API_URL`, empty ⇒ nothing
can be verified ⇒ everything building-linked is withheld). For each identity it asks the twin once — a telemetry-scoped
token minted for the caller (`sub`, `role: "user"`, `sid`, `ae`, lifetime `twin_identity_token_ttl_s` = 60 s, clamped
10 … 300 s; never returned, logged or put in a URL), connect ≤ 2 s, read ≤ `twin_read_timeout_s` = 3 s, at most 8 in
parallel under one deadline (4 s for the marker route; 2 s for the buildings named by the cards of a list answer — a
list never waits long: what is not confirmed in time is withheld as unverified and asked again by the next request), zero retries, no redirect followed — and re-checks the whole answer itself
(canonical id asked, `kind`, `status`, `identity.permanent`, `identity.valid_from` / `valid_to`,
`identity.current == [wsp_id]`, `admission_record.present`, the `discovery_eligibility` block well-formed, consistent
and `eligible`, the origin on its allowlist, then Weespas' own tap). Verdict `eligible` | `ineligible` (a decided no:
`inactive`, `expired`, `not-permanent`, `ambiguous-current-identity`, `not-admitted`, `unresolved` (404),
`not-canonical`, `twin-refused`, `development-identity-refused`, …) | `unverified` (`twin-timeout`,
`twin-unreachable`, `twin-error`, `twin-auth-refused`, `twin-malformed`, `twin-not-configured`,
`session-not-bound`). Neither `ineligible` nor `unverified` ever yields a shop under a building.

What the Weespas door adds to its answers (the Twin client reads these; Commerce's own documents are unchanged):

- `GET /insar/discovery/buildings` — each passed building: `"identity": {"state": "eligible", "development_data":
  bool, "origin_class": str}`; every other building that had shops: `"withheld": [{"wsp_id", "state": "ineligible" |
  "unverified", "reason", "shops": n}]` — WITHOUT its cards; plus `"environment": "development" | "production"`,
  `"identity_check": "pe-twin-discovery-eligibility/1"`, `"withheld_development": n`. Asked afresh on every request.
- every card of every route (`shops`, a product's `shop`, `street`, `shops/{id}`, `compare`, and the cards inside
  `buildings`): when Commerce named a building, either `"building_identity": {"state": "eligible",
  "development_data": bool}` (the `building` object is kept) or `"building": null` with `"building_identity":
  {"state": "ineligible" | "unverified", "reason"}` (the shop stays discoverable by its own point; the association is
  withheld). A card naming no building has no `building_identity`. Verdicts for these list routes are cached per
  SESSION (`sub` + `sid` + `ae` + tap) for 30 s; only decided verdicts are cached, never an unverified one.
- every card and product: `"provenance": {"development_data": true | false | null, "basis": "synthetic_provenance"}`
  — passed through the allow-list, never stripped; an absent indicator leaves as `null` (unknown).
- `GET /api/v1/trade/discovery/identities?wsp_id=…` (× 1 … 50 canonical building identities; an ordinary Weespas
  session with a device session; the same rate limit) for the Weespas trade app, which reads Commerce directly:
  `{"format": "pe-twin-identity-verdicts/1", "environment", "identity_check", "identities": [{"wsp_id", "state",
  "reason", "development_data": bool | null}]}`. `/trade/discover` says a shop is in a building only for `eligible`.

## 3. Routes

| Route | Query | Answer |
|---|---|---|
| `GET /api/v1/discovery/contract` | — | machine-readable summary (routes, identity and building rules, limits, never-public list) |
| `GET /api/v1/discovery/neighbourhoods` | — | the neighbourhood filter values; `wards: {available: false, reason}` |
| `GET /api/v1/discovery/shops` | `shop_category`, `product_category`, `neighbourhood`, `ward`, `q`, `bbox`, `limit` (≤ 50), `cursor` | `ShopsPage` |
| `GET /api/v1/discovery/shops/{shop_id}` | — | `{format, shop: ShopDetail}`; 404 unless discoverable |
| `GET /api/v1/discovery/products` | `product_category`, `shop_category`, `neighbourhood`, `ward`, `q`, `bbox`, `shop_id` (one shop's public catalogue), **`id` × 1 … 50** (2026-12-17: exactly those products that are discoverable — a side-by-side product comparison asks 2 … 4; an undiscoverable id is simply absent), `limit`, `cursor` | `ProductsPage` |
| `GET /api/v1/discovery/buildings` | `wsp_id` × 1 … 50 (canonical) | `Buildings` |
| `GET /api/v1/discovery/street` | `line=lng,lat;lng,lat…` (2 … 20 vertices, ≤ 5 km), `width_m` (1 … 200, default 40), `shop_category`, `product_category` | `Street` |
| `GET /api/v1/discovery/compare/{shop_id}` | `with` × 0 … 3 | `{format, shops: [ComparedShop]}`; 404 if any shop is not discoverable |
| `GET /api/v1/discovery/dev/placements` | `bbox` (required) | DEVELOPMENT ONLY — `{format, simulated: true, label: "simulated_development_placement", statement, placements: [{shop_id, name, lat, lng, county_code, label}], truncated}`; **404 in production whatever the flag says, and unless `COMMERCE_DISCOVERY_DEV_PLACEMENTS=1`**; 409 `dev-placements-unavailable` when the development table cannot be read; 422 `bbox-required`. Never a building link, never a building marker; the M4 candidate id, tile and run ids are not published. Not part of the public contract surface for M14. |

Refusals (`{"detail": {"code": …}}`): 422 `shop-category-unknown`, `product-category-unknown`, `neighbourhood-unknown`,
`bbox-invalid`, `bbox-too-large` (> 0.5° a side), `q-too-long`, `wsp-id-count`, `wsp-id-not-canonical`,
`line-required`, `line-invalid`, `line-too-long`, `width-invalid`, `compare-count`, `product-id-count`,
`cursor-invalid`; 404 `not-found`; 409 `ward-boundaries-unavailable`; 503 `provenance-unavailable` (production tap
only: the synthetic provenance cannot be read — fail closed).

The route set is unchanged (9 routes). `GET /discovery/contract` additionally answers `provenance` (the field, its
basis, the environment in force, what each tap does) and `limits.product_ids_max`.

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
  "rating": {"average": 4.5, "count": 2, "available": true, "basis": "verified_purchase", "scope": "seller"},
  "provenance": {"development_data": false, "basis": "synthetic_provenance"}
}
```

- `provenance.development_data` (2026-12-17): `true` — the shop, or its business, is recorded as development-generated
  in `synthetic_provenance`; `false` — neither is; `null` — the provenance could not be read (UNKNOWN: clients label
  it "Provenance unavailable", never as genuine). A production answer never carries `true`.

- `building` is present ONLY when the twin LINKED the shop's reference to that canonical `wsp_id`
  (`shops.building_identity_status = 'linked'`, set by applying a `pe-identity-reference-result/1`) and the shop has a
  point; otherwise `null` (unlinked, unresolved, ambiguous, conflict, review, never checked, no point).
- `location` is the shop's OWN published point (owner-set); `status: "unmapped"` with null coordinates when it has
  none.
- `neighbourhood` is the Commerce neighbourhood rectangle containing the point (highest priority — the reverse-geocode
  rule), or `null`.
- `rating.average` is `null` and `count` 0 when the seller has no genuine verified review — never a zero score;
  `available: false` with `average` and `count` null when the provenance that excludes development-generated reviews
  cannot be read (unavailable — not "none").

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
`PublicItemOut` fields; `in_stock` a boolean, never a quantity) + `shop: ShopCard` + `provenance: {"development_data":
true | false | null, "basis": "synthetic_provenance"}` — `true` when the product's listing is recorded as
development-generated, or its shop (or the shop's business) is.

## 4a. Synthetic provenance end to end

Commerce (`provenance` on every card and product, from `synthetic_provenance`) → Weespas (the allow-list KEEPS
`provenance.development_data` and `basis`, nothing else of it; the production tap excludes, never relabels) → the
clients (`InSAR-Final-main/frontend/src/lib/workspace/commerceDiscovery.ts`, `weespas-frontend/src/api/discovery.ts`:
normalised to true / false / null; a product in a development shop is development data) → every surface: shop cards,
product cards, building popups, standalone shop points, building markers (a "Dev" badge on a development identity),
shop profiles, catalogue items, the shop comparison and the product comparison (a "Data" row). Labels: **"Development
data"** (true) and **"Provenance unavailable"** (null). Synthetic reviews, orders and accounts never count in the
verified rating (§1); no discovery document carries an order, sale or customer count; simulated sales stay in
`dev_simulated_sales` and are read by no discovery route. The simulated placement of a shop the twin has LINKED to a
building is superseded — `/dev/placements` no longer serves it (the shop is shown under its building).

## 5. Identity and building rules (binding)

- `wsp_id` ≠ `business_id` ≠ `shop_id`. One building may hold many shops of many businesses (each its own card);
  one business may have shops in many buildings.
- A shop appears under a building only through an explicit twin link to a canonical `wsp_id` — never by proximity,
  never by a candidate footprint, never by a `wsp_id` Commerce derives. The street and bbox searches use the shop's
  own point and never place a shop in a building.
- **A shop is shown as belonging to a building only after the Twin registry confirmed the identity, FAIL CLOSED —
  three times** (2026-12-17): (1) the twin's own server-side verdict `discovery_eligibility` for its environment
  (§2a); (2) the Weespas door, server-side, for the answer it passes on (§2a); (3) the Twin client itself, for a
  marker (`GET /v1/assets/{wsp_id}` on the twin API, bounded by a 6 s timeout): the answer is an object for exactly
  that canonical identity; `kind = building`; `status = active`; `origin_class` present and known;
  `admission_record.present === true`; `identity.wsp_id` = the identity, `identity.status = active`,
  `identity.permanent === true`, `identity.valid_from` (null = open start) ≤ now < `identity.valid_to` where set,
  `identity.current` = exactly `[wsp_id]` (zero or several → withheld); `discovery_eligibility` well-formed,
  consistent (`current_identities` 1, `permanent`, `valid_now`), `eligible: true`, the origin on its
  `origin_allowlist`; a `simulated` origin or `development_data` only from a twin whose `environment` is
  `development` (then the marker, popup and cards are labelled "Development data"). Appearing in a current-identity
  response is not enough. Any missing, malformed or unexpected field, a provisional, retired, expired, ambiguous or
  unresolved (404) identity, a candidate id, a timeout / outage → no marker and no association (a missing field is
  never read as "active"). A card that names a building WITHOUT the door's verdict is withheld by the client too. Verdicts and Commerce cards are cached per session (`sub:sid:ae` of the telemetry token; any change of
  session / epoch / token empties the cache), live ≤ 60 s, eligible identities in view are revalidated every 30 s and
  a failed revalidation is "unverified" (no marker). A marker is built only for identities of the tile features drawn
  NOW whose anchor lies inside the current view; one marker per canonical building; a popup with one card per shop.
  Commerce receives no twin data beyond `wsp_id`.
- Shops with no CONFIRMED building (unlinked, or their link withheld / unverified) and a valid published point are
  drawn as STANDALONE shop points (never building markers); a point of a development or unknown-provenance shop says so.
  Development builds that ask for it (`VITE_DISCOVERY_DEV_PLACEMENTS=1`, never a production build) may show simulated
  development placements, labelled "Simulated development placement" — never a building marker, never in a building
  popup, never accepted as a link.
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
