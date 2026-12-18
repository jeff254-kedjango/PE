# 15 — Commerce development plan: the Commerce workstream of Milestones 7 – 13

> **Status (2026-12-04): PLANNED — nothing in this document is implemented by it.** The Project Owner directed on
> 2026-12-04 that Commerce become a first-class development workstream **distributed across M7, M8, M9, M10, M11, M12
> and M13**, developed together with each milestone's existing work. This document is that distribution: one Commerce
> work package per milestone (WP-C7 … WP-C13), with its features, prerequisites, interfaces, acceptance criteria, tests,
> open decisions and exclusions. The milestone objectives in [07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)
> are unchanged; each M7 – M13 row there now points to its work package here.
>
> **Canonical location.** This file is the one Commerce delivery plan. The roadmap ([07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)),
> the decision record ([ADR-0015](decisions/ADR-0015-commerce-workstream-m7-m13.md)), the open decisions
> ([owner-decision register, OD-27 … OD-39](m5-2/owner-decision-register.md#update--commerce-workstream-m7--m13-2026-12-04)),
> the acceptance register ([§11](engineering-acceptance-register.md#11-commerce-workstream-m7--m13--planned-acceptance))
> and [`commerce/README.md`](../../commerce/README.md) link here; none of them repeats the plan.
>
> **Update 2026-12-04 (later the same day) — WP-C7 is implemented; WP-C8 … WP-C13 are not.** The status line above
> described this document when it was written and is kept. The M7 work package (Commerce identity foundation) has
> since been built and tested: [§5.1](#51-wp-c7--implementation-record-2026-12-04) records what was built, where the
> implementation corrected this plan, and the result of each acceptance criterion; the full record is
> [`docs/commerce/wp-c7-acceptance-record.md`](../commerce/wp-c7-acceptance-record.md). Two statements of this plan
> were wrong and are corrected in place, dated: F-02 was **PARTIAL**, not IMPLEMENTED, at the baseline
> ([§3](#3-what-exists-today-evidence-of-2026-12-04), [§12](#12-feature-traceability-matrix)); and OD-27 / OD-28 are
> **not decided** by WP-C7 — it delivers the evidence, the decision stays the owner's
> ([§5](#5-wp-c7--m7-commerce-identity-foundation) AC-C7-8, [§16](#16-open-owner-decisions)). The allocation M7 – M13
> and every exclusion are unchanged.
>
> **Reconciliation 2026-12-07 (documentation only; M8 follow-up hardening).** Statements in this plan dated
> 2026-12-04 that OD-27 / OD-28 are "open", "not decided" or "still open", that database isolation is "MISSING" /
> "no RLS", and that WP-C8 is "not" implemented are the record of that date. The current state, kept in four
> separate kinds: **implemented** — database tenant isolation (M7) and WP-C8's memberships, permission engine,
> approvals, decision log and purpose records (M8, backend and database), under the safe minimum; **tested by
> engineering, not accepted by the Owner** — [§6.1](#61-wp-c8--status-record-2026-12-07); **proposed, not in force**
> — the permission-grid proposal for OD-29; **unresolved Owner decisions** — OD-29, the details of OD-30, OD-31 …
> OD-39. The *direction* of OD-27 / OD-28 is Owner-approved (§16, reconciliation of 2026-12-06) and is not reopened.

> **Note 2026-12-17 (documentation only) — WP-C12 begun; Commerce continues after WP-C13 in M18 – M23.**
> (1) *WP-C12.* The M12 work package (§10) is being implemented under the Owner's assignment of 2026-12-17
> ([requirements](m12/assignment-2026-12-17.md)). Its status is **not** restated here: the per-criterion record is
> [`docs/commerce/wp-c12-acceptance-record.md`](../commerce/wp-c12-acceptance-record.md) and the live gate is
> [`milestones/STATUS.md`](milestones/STATUS.md). §10 is kept as the plan; AC-C12-1 … 8 are unchanged. The DPIA of
> AC-C12-8 is drafted, not approved:
> [`docs/privacy/dpia-m12-building-condition-and-shop-floor.md`](../privacy/dpia-m12-building-condition-and-shop-floor.md).
> (2) *After WP-C13.* This plan ends at M13 by design and is not extended. At the Owner's instruction of 2026-12-17
> the product vision is integrated as milestones M13 – M23 in
> [`docs/product/roadmap-m13-m23.md`](../product/roadmap-m13-m23.md): Commerce continues there — the supplier
> network and structured stock receiving and WeesStock Intelligence (M19), country-aware invoicing and WeesStock
> Funding (M20), delivery through Mobility and Relay (M21, M22), supervised assistants (M23), on the Mobile / Desktop
> experiences and control plane of M18. Those are **new milestones, not new Commerce work packages of M7 – M13**; the
> allocation, features F-01 … F-55 and acceptance criteria of this plan are unchanged. Which existing Commerce
> capability has a user surface and which is still backend-only is recorded in the
> [Product Capability Register](../product/capability-register.md).

Contents: [0](#0-authority-sources-and-how-to-read-this-plan) authority and sources ·
[1](#1-product-vision-and-principles-agreed) principles · [2](#2-domain-identity-and-relationships) domain identity ·
[3](#3-what-exists-today-evidence-of-2026-12-04) what exists · [4](#4-the-sequence-m7--m13) the sequence ·
[5 – 11](#5-wp-c7--m7-commerce-identity-foundation) the work packages · [12](#12-feature-traceability-matrix) traceability ·
[13](#13-architecture-and-integration) architecture and integration ·
[14](#14-privacy-tenant-isolation-and-financial-integrity) privacy, isolation, finance ·
[15](#15-acceptance-and-verification-strategy) acceptance strategy · [16](#16-open-owner-decisions) open decisions ·
[17](#17-what-does-not-change-and-relation-to-m14-and-m16) what does not change.

---

## 0. Authority, sources and how to read this plan

### 0.1 Three kinds of statement — kept apart throughout

| Kind | Meaning | Marked as |
|---|---|---|
| **Agreed direction** | product behaviour and principles the Project Owner has accepted (the Commerce agreement) | **A** — not re-asked; built as stated |
| **Recommended design** | a technical approach proposed here or in the agreement; it must be reconciled with the actual architecture before it is final | **R** — a milestone may only build it after the reconciliation step its work package names |
| **Open specification / owner decision** | a rule the agreement leaves open or reserves for a separate decision | **O** + the OD number ([§16](#16-open-owner-decisions)) — the work package names the latest safe point for it and what proceeds meanwhile |

The **milestone allocation itself is not open**: the owner directed it (2026-12-04). The individual placements and the
reasons for any departure from the owner's planning hypothesis are stated in [§4.2](#42-departures-from-the-planning-hypothesis-and-why).

### 0.2 Sources

| Source | What it is | Status in this repository |
|---|---|---|
| *PE / WEESPAS — Commerce Product & Architecture Agreement* | the owner-agreed product direction | **NOT IN THE REPOSITORY.** It was named as attached to the assignment of 2026-12-04 but was not present in the assignment, the working tree, the git history (91 revisions searched) or the home directory. This plan therefore uses the owner's **restatement of the agreement in that assignment** (its §10 – §14: entities, roles, isolation, operations, finance, delegation, receipts, shop floor, Social and Twin City Commerce, cross-platform responsibilities, the twelve open matters). References "agreement §11.x" below are to that restatement. **Owner action:** add the agreement itself (e.g. `docs/commerce/commerce-product-and-architecture-agreement.md`) so that this plan can be checked against it; until then any difference between the two is resolved in favour of the agreement. |
| [`commerce/`](../../commerce/README.md), `weespas/`, `twin/`, `InSAR-Final-main/frontend` | the implementation | inspected 2026-12-04 at `4a6a926` ([§3](#3-what-exists-today-evidence-of-2026-12-04)) |
| [`weespas_trade_architecture.md`](../../weespas_trade_architecture.md) §10 – §12, [`commercial_model.md`](../../commercial_model.md) §9 | the trading layer's earlier locked decisions and sequencing | still in force where not superseded by the agreement; no locked decision of §11 there is changed by this plan |
| [privacy policy](../privacy/README.md), [traceability](../privacy/privacy-traceability.md) PRIV-SHOP-01 … 07, [retention schedule](../privacy/retention-schedule.md) R-06 … R-08 | the privacy requirements of shops | the work packages implement the Commerce requirements there in the milestone that builds the function ([engineering standard](../engineering-collaboration-standard.md): privacy belongs to the milestone that builds the feature) |
| [owner-decision register](m5-2/owner-decision-register.md) OD-22, OD-23, OD-24, OD-25, OD-26 b | decisions already open that touch Commerce | referenced, not re-decided |

### 0.3 How a future milestone uses this plan

Start at the milestone's work package ([§5 – §11](#5-wp-c7--m7-commerce-identity-foundation)). Each is self-contained:
objective, scope, user-visible result, domain and API changes, prerequisites, rules, tests, measurable acceptance
criteria, expected evidence, open decisions and exclusions. A work package is accepted together with its milestone
(same evidence conventions: [engineering acceptance register](engineering-acceptance-register.md) §11); a milestone is
not "fully accepted" while its Commerce work package has an unresolved acceptance criterion, exactly as for its other
work ([07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping), standard §acceptance).

---

## 1. Product vision and principles (agreed)

Commerce lets a business run its shops on Weespas and lets customers find and buy from them — in a social feed, in a
shop's own catalogue, and in place, on the 3D Twin City. The principles below are the agreement's (**A**):

1. **Three entities, three identities.** A building (`wsp_id`), a business (`business_id`) and a shop location
   (`shop_id`) are different things. A building may hold many independent shops of many businesses; a business may run
   many shops in many buildings. Being in a building says nothing about owning it.
2. **A shop is a tenant.** Its catalogue, staff, customers, conversations and money are its own; sharing an application
   or a building gives no other shop access to them. Private by default.
3. **People, not shared accounts.** Owner, Manager and Staff are individual people; every sensitive action is
   attributable to the person who did it.
4. **Money records are evidence.** A completed sale produces a durable, uniquely identified record that no shop user or
   ordinary runtime role can change or delete; corrections are new, linked records.
5. **Bounded trust.** A Manager may lend a bounded, expiring piece of financial authority to a Staff member; it ends
   when it expires or is revoked, whatever the session.
6. **The customer is told without anyone having to remember.** A receipt lands in the customer's Weespas account with
   a notification, by the customer's channels, without a staff member sending it.
7. **The shop floor is digital, and consensual.** Staff can see who is browsing their shop and offer help; customers
   control visibility and contact; an unopened prompt disappears after 10 seconds.
8. **Discovery is social and spatial.** Shops and products are browsable like a social feed and findable in place on
   the 3D city, building by building, without exposing anything private.
9. **Each platform keeps its job** ([§13.1](#131-platform-responsibilities-agreed)): no second identity authority, no
   parallel building identity, no second financial source of truth.

---

## 2. Domain identity and relationships

### 2.1 Entities (A, identifiers R)

| Entity | Identity | Meaning | Today ([§3](#3-what-exists-today-evidence-of-2026-12-04)) |
|---|---|---|---|
| Building | canonical `wsp_id` (Weespas / twin, M5) | the physical building | exists; Commerce stores a reference `shops.wsp_id` (not unique) |
| Business | `business_id` (**proposed** identifier, R) | the commercial / legal operating entity | **missing** — the closest is `sellers` (one per account, `user_uuid`) |
| Shop location / outlet | `shop_id` (**proposed**: the existing `shops.id`, R) | one operating shop or branch | exists as `shops` (one seller → many shops) |

*Update 2026-12-04 (after WP-C7).* The "Today" column is the baseline. Implemented since: `business_id` =
`businesses.id` (no longer a proposal), `shop_id` = `shops.id`, and every shop carries `business_id NOT NULL` and an
optional `wsp_id` — [§5.1](#51-wp-c7--implementation-record-2026-12-04).

```mermaid
erDiagram
  BUILDING ||--o{ SHOP_LOCATION : "houses (0..n, independent)"
  BUSINESS ||--o{ SHOP_LOCATION : "operates (1..n)"
  BUSINESS ||--o{ MEMBERSHIP : "has"
  SHOP_LOCATION ||--o{ MEMBERSHIP : "scopes"
  PERSON ||--o{ MEMBERSHIP : "holds (Owner | Manager | Staff)"
  SHOP_LOCATION ||--o{ CATALOGUE_ITEM : "sells"
  SHOP_LOCATION ||--o{ ORDER : "receives"
  ORDER ||--o{ FINANCIAL_RECORD : "produces (append-only)"
  FINANCIAL_RECORD ||--o{ FINANCIAL_RECORD : "corrected by (linked, never edited)"
```

### 2.2 Rules (A)

| # | Rule | Enforced by (from) |
|---|---|---|
| D-R1 | a building holds zero, one or many shop locations, of one or many businesses | schema: no uniqueness on `shops.wsp_id` (exists) — WP-C7 tests |
| D-R2 | a business operates one or many shop locations, in one or many buildings | `shop.business_id` FK — WP-C7 |
| D-R3 | a shop location belongs to exactly one business; it is associated with a building where applicable | `NOT NULL business_id`; nullable `wsp_id` — WP-C7 |
| D-R4 | a business can exist before any shop location is mapped or verified | business row without shops; a shop location may exist without a verified building — WP-C7 (today `shops.lat/lng` are mandatory: relaxed for an unmapped location, R) |
| D-R5 | a shop location may carry floor, unit, shop number, entrance and wayfinding text | columns on the shop location — WP-C7 |
| D-R6 | an association with a building is not ownership of it; building ownership and business ownership are separate records | no building-ownership field in Commerce; Owner is the business's owner only — WP-C7, WP-C8 |
| D-R7 | a change of building identity (merge, split, retirement in the registry) never merges or moves businesses or shops | the WS2 reference-apply path re-points `wsp_id` only and reports conflicts for review (exists for shops; extended to the new fields) — WP-C7 |
| D-R8 | duplicates are prevented by the entity's own identity (a business by its registration / owner; a shop location by business + location), never by the shared building | uniqueness on the business and on (`business_id`, location key) — WP-C7 |

---

## 3. What exists today (evidence of 2026-12-04)

Inspected on `main` at `4a6a926` (read only). Status words: **IMPLEMENTED** (code and executed tests exist),
**PARTIAL** (part of the capability exists), **MISSING** (searched, not found), **NOT VERIFIED** (code exists, behaviour
not confirmed by a test that was found). A schema or UI component alone is never counted as IMPLEMENTED.

| Area | Status | Evidence | What is missing |
|---|---|---|---|
| Building identity on shops | IMPLEMENTED | `commerce/models/seller.py:86-98` (`shops.wsp_id`, `building_identity_status`); `commerce/services/building_identity.py`; `POST /api/v1/shops/by-building`, `GET /shops/{id}/building`; `test_building_identity.py`; cross-service WS2 run 92/92 (acceptance register CI-01 … 03) | the link has only been run on synthetic buildings |
| Business entity (`business_id`) | MISSING | no business / company / tenant / outlet / branch entity; `sellers` is one per account | the entity, its owner, its shops |
| One building → many shops | ~~IMPLEMENTED~~ **PARTIAL** *(corrected 2026-12-04)* | `wsp_id` not unique; WS2 "several shops in one building" | *Correction 2026-12-04:* the evidence cited shows several **shop rows** sharing a `wsp_id` — in the WS2 run, two shops of **one** seller. That is not evidence of several independent **businesses** in one building: there was no business entity to tell them apart, and no test with shops of different owners in one building. Missing at this baseline: the business entity, `business_id` on each shop, and that test. Delivered by WP-C7 ([§5.1](#51-wp-c7--implementation-record-2026-12-04)) |
| Floor / unit / entrance | MISSING | — | all |
| Roles Owner / Manager / Staff, duty profiles, approvals, permission catalogue | MISSING | only the owner chain shop → seller → `user_uuid` (`services/catalog.py:51-70`); `commerce/README.md`: "Not implemented: financial delegates and shop managers"; PRIV-SHOP-05 **FUTURE** | all except owner checks |
| Tenant isolation, application level | IMPLEMENTED (owner scope) | party-only reads with uniform 404 (`routers/orders.py`, `receipts.py`); scope from the token's `sub`; `test_settlement.py::test_non_party_cannot_view_order`, `test_receipts.py::test_non_party_cannot_view_receipt`; acceptance register PRIV-08 **PASS (application level)** | membership-based scope (there are no memberships yet) |
| Tenant isolation, database level | MISSING | `ops/db/privileges.py:194-206`: one runtime role `commerce_app` with DML on every table; **no RLS** — `test_privilege_separation_postgres.py:341-360` asserts `relrowsecurity` = 0 and no policy; PRIV-SHOP-06 **AWAITING APPROVAL** (OD-22) | the mechanism ([OD-27](#16-open-owner-decisions)) |
| Shop profile, multiple shops | PARTIAL | `POST /shops`, profile / storefront / handle routes; `test_shop_profile.py` | profile update, branch concept, opening hours (MISSING) |
| Products, media, categories, variants | PARTIAL | `listings` (title, description, `media_urls`); media through Weespas `POST /media/trade`; shop-level category only (`core/categories.py`); `test_catalog_write.py` | product categories, variants (MISSING) |
| Prices, promotions, offers | PARTIAL | `price_cents`, bargain mode, promo, flash sale, boosts; `test_promotion.py`, `test_flash_sales.py`, `test_boost.py` | discount codes / general offers model |
| Catalogue publishing | PARTIAL | `is_active`, soft delete | draft → published workflow |
| Stock / inventory | PARTIAL | `stock_qty`, bulk CSV, low-stock; `test_feed_stock.py`, `test_order_integrity.py` | adjustment ledger with reasons, transfers, suppliers |
| Orders, baskets, fulfilment | PARTIAL | single-listing order + negotiation state machine (`models/order.py`), settlement; `test_settlement.py`, `test_bargain_machine.py`; payment rail is a stub (`services/payment_rail.py`) | basket (multi-line), fulfilment states, live payment rail |
| Receipts | IMPLEMENTED | `receipts` (`models/receipt.py:44-84`): UUID, one per order, hash, chain tip; issued inside settle; `GET /orders/{id}/receipt`, `/me/receipts`; `test_receipts.py` | in the Weespas account; notification |
| Immutability of financial records | PARTIAL | `order_events`, `receipts` append-only **by grants** (`privileges.py:203`, UPDATE / DELETE / TRUNCATE revoked from `commerce_app`); hash chain on `order_events`; prohibited-operation matrix in `test_privilege_separation_postgres.py:140-183` | a database trigger (Weespas and the twin have them; `models/order.py:108-110` calls it "a documented follow-up"); `orders` is mutable |
| Refunds / reversals as linked records | MISSING | — | all |
| WeeStock ("WeesStock" in the code) | PARTIAL | `routers/weesstock.py` — "DISCOVERY/ANALYTICS ONLY … Nothing here transacts"; `services/credit_score.py` sums verified revenue **from `Receipt`** ("VERIFIED means settled"); consent-gated (`sellers.weesstock_listed`); tests `test_weesstock_*.py`, `test_credit_score.py`. There is no separate WeeStock service or schema | a written, versioned contract of what it consumes and what is protected (OD-32) |
| Temporary financial delegation | MISSING | PRIV-SHOP-05 FUTURE | all |
| Receipt in Weespas account + notification; FCM; WhatsApp | MISSING | Weespas notification kinds are only `listing_verification`, `property_document` (`weespas/models/notification.py:29-33`) | all |
| SMS | PARTIAL | `weespas/services/sms_service.py` (Africa's Talking, OTP only) | Commerce use, fallback rules |
| Outbox / retries / delivery status | MISSING in Commerce | Weespas `revocation_outbox` (pattern exists); Commerce `idempotency_keys` | a notification outbox |
| KRA eTIMS | MISSING | no match anywhere | the distinction and the integration path (OD-34) |
| Shop-scoped presence | PARTIAL | `shop_view_events`, `POST /shops/{id}/heartbeat`, `/live-count`, `/live-viewers` (`services/live_viewers.py`); `test_live_viewers.py`, `test_shop_views_endpoint.py` | two-way shop floor; customer visibility controls |
| Prompts, chat, images, location, voice notes, live calls | MISSING | no chat / conversation / voice / call code; "Post Audio" lane unbuilt (`commerce/e2e/composer_lanes.fe.e2e.js:56-59`) | all |
| Attachment malware scanning | MISSING | — | all |
| Rate limits | PARTIAL | global admission control (`core/admission.py`) | per-user / per-shop limits |
| Social Commerce browsing | IMPLEMENTED (no basket) | `GET /feed`, `/search`, `/trending`, `/quick-buys`, `/flash-sales`, storefronts, comments, likes, saves, follow; `weespas-frontend/src/components/trade/*`, `TradePage.tsx`, `ShopPage.tsx`; README "Implemented and verified" | basket, product categories, offers |
| Twin City: building → shops | PARTIAL | Weespas `GET /insar/shops/by-building` (`weespas/routers/insar.py:485`) lists every shop of a building; shop pins on the 2D InSAR map (`useShopsOnMap.ts`) | 3D basket marker, multi-shop popup cards (the 3D view of M6 has none: MISSING) |
| Discovery filters | PARTIAL | shop category, text search, radius; neighbourhood rectangles used only to label viewers | product category, "category in area", street exploration, comparison |
| Ratings and reviews | PARTIAL | `reviews`, one per settled order (= verified only), 1 – 5; `test_reviews.py` | unverified content, replies, moderation, disputes |
| Public-field-only exposure | PARTIAL | uniform 404s; `wsp_id` shown only when linked; PRIV-SHOP-04 (listed seller's credit profile) **AWAITING APPROVAL** (OD-25) | a written public-field list for discovery |
| Authentication | IMPLEMENTED | Weespas RS256 tokens verified with the public key (`commerce/core/auth.py:69-91`), scope `commerce_trade`; every request introspected at the Weespas session authority (`services/session_authority.py`), fails closed; `test_session_authority.py`, `test_authority_coverage.py`; cross-service revocation 61/61 | shop-scoped membership on top of it |

Suites today: `ci/test-backend.sh commerce` — SQLite pass and the whole suite on PostgreSQL as `commerce_app`; floors
1 121 / 1 118 (`ci/baselines/test-floors.json`); last recorded full run 2026-12-02: 1 121 / 1 121 and 1 118 / 1 118
(acceptance register §9.2). The 25 live-stack scripts in `commerce/e2e/` are not in CI (TEST_INVENTORY gap G7).
Commerce has no Alembic: schema = `create_tables()` + additive DDL (`python -m PE.commerce.scripts.db_migrate`).

**Update 2026-12-04 (after WP-C7).** The table above is the baseline at `4a6a926` and is kept as written (one row
corrected, marked). After WP-C7 these rows read: *Business entity* — **IMPLEMENTED**; *One building → many shops* —
**IMPLEMENTED** (now with independent businesses, tested); *Floor / unit / entrance* — **IMPLEMENTED**; *Building
identity on shops* — unchanged, and a building merge, split or retirement is now reported for review instead of
re-pointing a shop; *Tenant isolation, database level* — still **MISSING** (measured, not built:
[`docs/commerce/isolation-options.md`](../commerce/isolation-options.md)); *Roles Owner / Manager / Staff* — still
**MISSING** except the business owner; *Twin City: building → shops* — the Weespas route now returns each shop's
`business_id` (the route is `GET /insar/shops/by-building?wsp_id=…`, a query parameter — this plan's
`/by-building/{wsp_id}` spelling in AC-C7-3 was never the route's). Evidence: §5.1.

**Reconciliation 2026-12-07.** Two rows of the paragraph above are no longer the current state (it stays as the
record of 2026-12-04): *Tenant isolation, database level* — **IMPLEMENTED** since M7 (2026-12-05 / 06) on the
Owner-approved direction: row-level security ENABLED and FORCED on every Commerce table, a database-verified
principal, five purpose roles ([`tenant-isolation.md`](../commerce/tenant-isolation.md)); the test that asserted the
absence of row security was replaced by tests of its presence. *Roles Owner / Manager / Staff, duty profiles,
approvals, permission catalogue* — **PARTIAL**: memberships, the engine, approvals and the catalogue are built and
tested (M8, [`shop-governance.md`](../commerce/shop-governance.md)) under the **safe minimum** — every Staff
duty-profile bundle is empty and no operation is approval-required until the Owner approves a grid (OD-29); members
do not yet operate the M7 seller routes (WP-C9 / WP-C10).

---

## 4. The sequence M7 – M13

### 4.1 Summary

| Milestone | Original objective (07 §2, unchanged) | Commerce work package | Key features | Depends on | Acceptance outcome |
|---|---|---|---|---|---|
| **M7** | InSAR Ground Movement and Deformation Intelligence | **WP-C7 — Commerce identity foundation**: business, shop location, building association | business entity; shop location with floor / unit / entrance; many shops per building, many branches per business; duplicate rules; Owner as the business owner; building-identity changes never merge businesses; isolation mechanism decided (OD-27) | M5 (`wsp_id`), WS2 references (exists) | the four agreement tests (§11.1) pass on SQLite and PostgreSQL; OD-27 decided |
| **M8** | Flooding and Water-Related Hazard Intelligence | **WP-C8 — Shop governance, permissions and tenant isolation** | memberships Owner / Manager / Staff; duty profiles; allowed / denied / approval-required; permission catalogue; per-person attribution; database-level isolation (mechanism of OD-27); service identities; revocation at the server and database | WP-C7; OD-27 – OD-30 | a member of shop A cannot read or write shop B through the API **or** the runtime database role; missing context denies |
| **M9** | Landslide and Slope Instability Intelligence | **WP-C9 — Core shop operations** | profiles and branches, opening hours; catalogue (categories, variants, media, publishing); prices, promotions, offers; inventory ledger, transfers, suppliers; baskets, multi-line orders, fulfilment | WP-C8 (permissions + isolation) | a branch runs its own staff, stock, hours and orders end to end under its permissions |
| **M10** | Critical Infrastructure Intelligence | **WP-C10 — Orders to money: financial integrity, delegation, receipts, notifications, WeeStock, eTIMS path** | payments and cash; append-only financial records with database guards; refunds / reversals as linked records; temporary delegation; receipt in the Weespas account + in-app notification; FCM, SMS fallback, WhatsApp opt-in adapter; outbox; WeeStock contract; eTIMS distinction | WP-C9; OD-31 – OD-34 | no runtime role can alter a financial record; an expired delegation is refused mid-session; exactly one receipt per sale whatever the retries |
| **M11** | Urban Planning and Living-Conditions Intelligence | **WP-C11 — Social Commerce and Twin City Commerce discovery** | public discovery contract; Social feed → shop → basket → order; 3D basket marker per building with discoverable shops; multi-shop popup cards; filters by shop / product category, area ("butchers in Kilimani"), street; comparison; verified ratings on cards | WP-C9, WP-C10; M6 (3D twin), M11 ward / area indicators | every eligible shop of a multi-shop building is listed separately; no private field reaches a public response |
| **M12** | Building Condition and Property Intelligence | **WP-C12 — Digital shop floor and communication** | shop-scoped presence; 10-second prompts; chat (text, emoji, images, location), voice notes, live voice calls; floating chat window; customer controls; attachment scanning; retention; rate limits | WP-C8, WP-C10; OD-35 – OD-37; DPIA (shared with M12's DPIA) | an unopened prompt's body is gone after 10 s; a shop sees only its own customers and conversations; consent indicators always shown |
| **M13** | Field Intelligence and Professional Verification | **WP-C13 — Reputation, verification, cross-platform integration and Commerce acceptance** | reviews: verified vs unverified, replies, moderation, disputes; attachment quarantine unified with M13's evidence / ADC workflow; cross-service end-to-end suites; security and privacy hardening; overall Commerce acceptance | WP-C7 … C12; OD-38 | every agreed feature (§12) is PASS end to end across Weespas, Commerce, twin, WeeStock, notifications |

```mermaid
flowchart LR
  C7[WP-C7 identity: building / business / shop] --> C8[WP-C8 governance, permissions, isolation]
  C8 --> C9[WP-C9 core shop operations]
  C9 --> C10[WP-C10 money: records, delegation, receipts, notifications, WeeStock]
  C9 --> C11[WP-C11 Social + Twin City discovery]
  C10 --> C11
  C8 --> C12[WP-C12 digital shop floor + communication]
  C10 --> C12
  C10 --> C13[WP-C13 reputation, verification, integration, acceptance]
  C11 --> C13
  C12 --> C13
  M6[M6 3D twin] --> C11
  M5[M5 wsp_id] --> C7
```

### 4.2 Departures from the planning hypothesis, and why

The owner's planning hypothesis placed the digital shop floor in M11 and Social / Twin City Commerce in M12. This plan
keeps every feature and every earlier package as hypothesised (M7 identity, M8 governance and isolation, M9 operations,
M10 money, M13 integration and acceptance) and **swaps M11 and M12**:

| Placement | Reason from the actual roadmap |
|---|---|
| Social / Twin City discovery in **M11** | M11 is the first M7 – M13 milestone that depends on **M6** (07 §2: prerequisites M5, M6), and the floating basket marker needs the 3D city; M11 produces **ward indicators** — the areas the "butchers in Kilimani" filter needs. By M11 the catalogue (M9) and orders (M10) exist, so a shop card can open a real catalogue and a basket can become an order. |
| Digital shop floor in **M12** | the shop floor processes personal data in real time (presence, conversations, voice); M12 carries a **DPIA gate** (07 §2: "Provenance 100%; DPIA") — the shop-floor DPIA is done with it rather than as a second, earlier one. M12 also follows M10, so a conversation can carry an order and a receipt. |
| Reviews moderation and disputes in **M13** | M13 is the verification and evidence milestone (credentials, evidence workflow, audit log; open question Q-06 "Dispute SLA and adjudicator" is M13's) — verified-versus-unverified content and disputes belong with it. Verified ratings (which exist) are shown from M11 on. |
| Attachment scanning first in **M12**, unified in **M13** | chat attachments in M12 need scanning **before** they are released, so M12 builds the scanning gate; M13's adaptive-data-contribution quarantine (ADC, proposed extension of M13, OD-21) then uses one scanning path for both. |

Nothing difficult is deferred to M13: identity (M7), isolation (M8) and financial integrity (M10) come first, because
every later package builds on them.

*Correction 2026-12-04 to the M7 row of §4.1.* "isolation mechanism decided (OD-27)" and "OD-27 decided" describe an
owner decision, which a work package cannot deliver. WP-C7's deliverable is the **spike and its evidence**; OD-27 and
OD-28 remain open owner decisions (latest safe point unchanged: before WP-C8 builds database isolation in M8). The
sequence and the placements above are unchanged.
*(State of 2026-12-04. The direction of OD-27 / OD-28 has since been approved by the Owner and implemented in M7,
ahead of WP-C8 — §16, reconciliation of 2026-12-06.)*

---

## 5. WP-C7 — M7: Commerce identity foundation

1. **Milestone's original objective** (07 §2, unchanged): *InSAR Ground Movement and Deformation Intelligence* —
   "County-wide frame stacks, real (not synthetic) generations, building summaries keyed by `wsp_id`; README/provenance
   corrections"; verification "05 §6.6; per-ward measured-pixel fraction; 'not observed' never shown as stable".
2. **Commerce objective.** Make building, business and shop location three distinct, correctly related identities —
   the foundation every later Commerce feature scopes by — and settle the tenant-isolation mechanism before M8 builds it.
3. **Assigned features** (agreement §11.1, §11.2 Owner, §11.3 decision): F-01 … F-08, and the OD-27 / OD-28 decisions
   ([§12](#12-feature-traceability-matrix)).
4. **Existing implementation to reuse.** `shops` (`commerce/models/seller.py`), `shops.wsp_id` and the WS2 building
   reference path (`commerce/services/building_identity.py`, `commerce/scripts/building_references.py`,
   `twin/identity/references.py`, twin migrations 0013 / 0014), `POST /shops/by-building`, Weespas
   `GET /insar/shops/by-building`; `test_building_identity.py`, `test_shops_by_property.py`, `dev/e2e/ws2_identity_e2e.py`.
5. **New work.**
   - `businesses` table (`business_id` UUID, legal / trading name, optional registration reference, owner `user_uuid`,
     status, timestamps); every existing seller's shops attached to one business per seller (an **additive**
     migration that creates one business per existing seller and sets `shops.business_id`; nothing renamed or dropped).
   - `shops` (= shop locations): `business_id NOT NULL`, optional `floor`, `unit`, `shop_number`, `entrance`,
     `wayfinding` (bounded text); a shop location without a mapped point allowed (R: `lat/lng` nullable with a
     `location_status`), discovery excludes it until mapped.
   - Uniqueness: business by (owner, normalised registration reference when present); shop location by
     (`business_id`, `wsp_id`, `floor`, `unit`) when a building is linked, never by `wsp_id` alone.
   - The WS2 reference-apply path extended to report — never apply — a building merge / split that would change which
     building a shop location points at, for review (D-R7).
   - `GET /api/v1/businesses/{id}`, `POST /api/v1/businesses`, `GET /api/v1/businesses/{id}/shops`,
     `PATCH /api/v1/shops/{id}/location` (owner only in M7; roles arrive in M8).
   - **Isolation design spike** (evidence for OD-27 / OD-28): measure the actual Commerce deployment (connection pool,
     session handling, worker processes, PostGIS queries), prototype RLS with `SET LOCAL` shop context on PostgreSQL 14
     and an application-scoped repository layer, both against the existing suite; report cost and risks.
6. **Dependencies.** M5 identity (`wsp_id`, done); WS2 reference flow (done); nothing from M7's InSAR work.
7. **Architecture / interfaces.** Commerce owns business and shop identity; the twin owns `wsp_id` and its lifecycle;
   the association is a Commerce-side reference applied through the existing WS2 bundle (`pe-identity-reference-bundle/1`)
   — no HTTP call into the twin (doc 13 §9.1). **Legitimate integration with M7's own work:** M7's building summaries
   and Commerce shop locations share the same `wsp_id` key; WP-C7 adds a test that a shop's building reference
   resolves to the same registry building M7 keys its summaries by. No InSAR data is exposed to Commerce.
8. **Privacy / security / financial requirements.** Business registration references and owner identity are private
   to the business (PRIV-SHOP-01); floor / unit are public only once the shop is published; no building-ownership
   claim is created or implied.
9. **Deliverables.** Additive migration + `db_migrate` steps; models and schemas; the endpoints above; WS2 extension;
   the isolation spike report (`docs/commerce/isolation-options.md`, R); updated `commerce/README.md`.
10. **Acceptance criteria.**
    - AC-C7-1 One building holds ≥ 3 independent shop locations of ≥ 2 businesses; each keeps its own catalogue,
      staff placeholder, customers and finances (no row shared, no query of one returns another's private rows).
    - AC-C7-2 One business operates ≥ 2 shop locations in ≥ 2 different buildings.
    - AC-C7-3 `GET /insar/shops/by-building/{wsp_id}` and the new business listing return every eligible shop of a
      multi-shop building as a separate item with its own `business_id` / `shop_id`.
    - AC-C7-4 A business with no shop location, and a shop location with no building, can be created; discovery
      excludes an unmapped location.
    - AC-C7-5 A duplicate business or shop location is refused by its own key; two shops in one building are never
      treated as duplicates.
    - AC-C7-6 A building merge or split in the registry changes no `business_id` and moves no shop silently: the
      apply step reports it for review (0 silent changes in the WS2 cross-service run).
    - AC-C7-7 Migration: every existing shop has a business; row counts and every existing Commerce test unchanged
      (floors 1 121 / 1 118 not lowered).
    - AC-C7-8 OD-27 and OD-28 decided by the owner, with the spike's evidence.
      *Corrected 2026-12-04:* a decision of the owner is not something the work package can pass or fail.
      **AC-C7-8 is: the isolation spike and the evidence the owner needs for OD-27 / OD-28 are delivered** (measured
      options, a recommendation, the exact decisions requested). OD-27 and OD-28 stay open until the owner decides.
      *(2026-12-07: the Owner has since approved their direction — §16. Item 12 below is likewise the state of
      2026-12-04.)*
11. **Verification.** `commerce/tests/test_business_identity.py` (AC-C7-1 … 5), `test_shop_location.py`,
    `test_business_migration.py` (AC-C7-7, SQLite and PostgreSQL), `dev/e2e/ws2_identity_e2e.py` extended (AC-C7-6),
    `ci/test-backend.sh commerce` both passes.
12. **Unresolved decisions.** OD-27 (isolation mechanism) and OD-28 (`commerce_app` grants and service identities) —
    **latest safe point: end of M7** (M8 implements them). Proceeds meanwhile: everything above.
13. **Carry-forward.** `business_id`, `shop_id` and the shop-location record are the scope keys of WP-C8 …
    WP-C13; the public shop-location fields feed WP-C11's discovery contract.
- **Evidence expected.** Suite reports, the WS2 cross-service report, the migration's before / after counts, the
  isolation spike report. **Exclusions.** No roles beyond the business owner; no RLS yet; no change to InSAR scope.

### 5.1 WP-C7 — implementation record (2026-12-04)

Built and tested on 2026-12-04, starting from `5310772`. Full record, commands and evidence:
[`docs/commerce/wp-c7-acceptance-record.md`](../commerce/wp-c7-acceptance-record.md). Only WP-C7 was built — no
membership, role, permission engine, RLS, catalogue, order, payment, discovery-filter or shop-floor work.

**What exists now.** `businesses` (`business_id`, owner `user_uuid`, trading name, optional legal name and registration
reference, status, timestamps); `shops.business_id NOT NULL`; `shops.floor / unit / shop_number / entrance /
wayfinding`; `shops.location_status` with nullable `lat` / `lng`; the append-only attribution log
`business_identity_events`; the review queue `shop_building_reviews`; `POST /businesses`, `GET /businesses`,
`GET /businesses/{id}`, `GET /businesses/{id}/shops`, `PATCH /shops/{id}/location`; `business_id` and the location
details on `POST /shops/by-building` and on Weespas `GET /insar/shops/by-building`; the WS2 apply path reporting
building changes for review; the isolation spike.

**Where the implementation corrected this plan** (item 5 above), and why:

| Plan | Implemented | Why |
|---|---|---|
| business has a "legal / trading name" | `trading_name` required (public), `legal_name` optional (private) | the migration knows only a seller's storefront name; it becomes the trading name and no legal name is invented |
| one business per existing seller | as planned, plus `businesses.origin_seller_id` (unique) | makes the migration idempotent and safe when several workers start at once; a shop created without naming a business joins the seller's initial business by the same rule, so every existing writer of shops keeps working |
| shop-location uniqueness (`business_id`, `wsp_id`, `floor`, `unit`) "when a building is linked" | the same key, enforced only when the shop is linked **and** states a floor or a unit | existing data has several shops of one seller in one building with no floor or unit (the WS2 run itself); they must migrate unchanged and are not duplicates |
| `lat/lng` nullable with a `location_status` | as planned, with a CHECK tying the two; a shop without a point cannot hold listings | a listing carries its shop's position (`listings.lat/lng NOT NULL`, the proximity feed) |
| additive migration through the additive DDL | PostgreSQL: additive statements, one of them a relaxation (`lat` / `lng DROP NOT NULL`). SQLite: the table is rebuilt in place by SQLite's documented procedure (same name, same rows) | SQLite cannot add a NOT NULL column without a default or relax a NOT NULL by `ALTER TABLE`; SQLite had no upgrade path at all before (tests only) |
| "the WS2 reference-apply path re-points `wsp_id` only and reports conflicts" (D-R7) | a result that would point a shop with an established building at **another** building is **not applied**: status `review`, a `shop_building_reviews` row, and a named person's `accept`. A building that ended leaves the shop explicitly not linked (as before) and is reported | re-pointing is the silent shop movement the agreement forbids |
| routes `GET/POST /businesses…`, `PATCH /shops/{id}/location` | those, plus `GET /businesses` (the caller's own) | the owner of a migrated business has no other way to learn its `business_id` |
| AC-C7-3 names `GET /insar/shops/by-building/{wsp_id}` | the existing route `GET /insar/shops/by-building?wsp_id=…` was extended; no second route | the path-parameter spelling never existed |
| floor / unit "public only once the shop is published" | public only in building discovery, which lists linked shops; the public shop card and storefront do not carry them | commerce has no "published" state for a shop |
| spike report at `docs/commerce/isolation-options.md` (R) | as planned | — |

**Acceptance (each proven by an executed test; statuses PASS / FAIL / NOT VERIFIED).**

| Criterion | Status | Proven by |
|---|---|---|
| AC-C7-1 one building, ≥ 3 shop locations of ≥ 2 businesses, records separate | **PASS** | `commerce/tests/test_business_identity.py::test_ac_c7_1_…` (two tests); `dev/e2e/ws2_identity_e2e.py` |
| AC-C7-2 one business, ≥ 2 shop locations in ≥ 2 buildings | **PASS** | `test_business_identity.py::test_ac_c7_2_…`; the e2e |
| AC-C7-3 discovery returns every eligible shop separately with `business_id` / `shop_id` | **PASS** | `test_business_identity.py::test_ac_c7_3_…`; `weespas/tests/test_shops_by_building.py::test_m7_…`; the e2e |
| AC-C7-4 business without shop; shop without building; unmapped excluded from discovery | **PASS** | `test_business_identity.py::test_ac_c7_4_…`; `test_shop_location.py`; the e2e |
| AC-C7-5 duplicates refused by own key; two shops in one building are not duplicates | **PASS** | `test_business_identity.py::test_ac_c7_5_…` (five tests) |
| AC-C7-6 building merge / split changes no business and moves no shop silently; reported for review | **PASS** | `commerce/tests/test_building_reviews.py`; the e2e (a real merge and a real retirement in the registry; a split is covered by the registry's documented outcomes in `test_building_reviews.py`, not driven in the e2e) |
| AC-C7-7 existing shops get businesses additively; counts and data preserved | **PASS** | `commerce/tests/test_business_migration.py` (SQLite and PostgreSQL); `test_schema_postgis.py`; `test_privilege_separation_postgres.py` |
| AC-C7-8 (as corrected) spike and owner-decision evidence delivered | **PASS** | `dev/bench/commerce_isolation_spike.py`; [`isolation-options.md`](../commerce/isolation-options.md) |

Runs of 2026-12-04: `ci/test-backend.sh commerce` — 1 192 / 1 192 on SQLite and 1 189 / 1 189 on PostgreSQL as
`commerce_app`, 0 skipped (floors 1 121 / 1 118, +71 each); the WS2 cross-service check 124 / 124; the isolation
spike 31 / 31. `ci/test-cross-service.sh release` as a whole was not run by this workstream (NOT VERIFIED; its WS2
and concurrent-start-up parts were run directly). Commands, counts and evidence paths: the record. The work is
uncommitted and has not been accepted by the owner.

**Known limits of WP-C7** (carried forward): one owner's several businesses share one seller account, so
seller-scoped views (storefront, orders, credit profile) span them — scoping by business / shop is WP-C8 … C10; a
business registered without a registration reference has no duplicate key; registration references are not verified;
who may accept a building review is the operator running the tool, named — whether the business owner should
confirm is a detail for WP-C8; the web client is not verified against a shop without coordinates.

*Hardening 2026-12-05 (WP-C7, engineering — not an owner acceptance).* Two corrections to what the paragraphs above
describe. (1) **A twin result is bound to the shop state it was exported for.** Before, `apply` accepted any entry of a
document whose hash verified: an `unlink` answer cleared a mapped, linked shop, an old result applied after the owner
had moved the shop, and `action` was never compared with `status`. Now each reference carries `source_state`
(`mapped:<n>` / `unmapped:<n>`; `n` = `shops.location_revision`, raised by a database trigger on every change of the
point), the twin echoes it with the `action`, an inconsistent document is refused whole before any write, and a stale
entry is refused for its shop (reported as `skipped_stale`) under a row lock. (2) **"a named person accepts" names a
label, not an authenticated person.** `--actor` is free text. The audit event now records separately what the system
verified — the database login and the operating-system account of the tool (`detail.recorded_by`) — and marks the
label unverified. No operator role, second-person rule or per-operator credential was introduced: who may accept a
building review and how that person is authenticated remains open (OD-30, with the WP-C8 roles). The result file is
not signed; nothing here authenticates the twin as the author of a result.

*Engineering 2026-12-05 (not an owner acceptance; uncommitted).* On the Owner-approved directions of 2026-12-05:
(1) **OD-27 / OD-28 — database tenant isolation is built ahead of WP-C8**: row-level security ENABLED and FORCED on
every Commerce table, a transaction-local principal context set at every transaction begin from the verified token,
the scoped repository layer, owner-owned aggregate views for public counts, and five purpose roles (`commerce_sweeper`,
`commerce_references`, `commerce_staff`, `commerce_ranking`, `commerce_weesstock`) — [tenant-isolation.md](../commerce/tenant-isolation.md).
The assertion of the ABSENCE of row security in `test_privilege_separation_postgres.py` was replaced by assertions of
its presence (the change §6 item 5 foresaw). Memberships, Manager / Staff, the permission catalogue and financial
delegation remain WP-C8 and later. (2) **OD-30 — building-review authority**: a review is accepted only by a reviewer
the Project Owner designated (append-only, migration-only `building_reviewer_designations`), identified by the
subject Weespas verified; nobody is designated by default. The WP-C7 contract defines no "reject". (3) **Release
outcome**: `building_references apply` reports `status: partial` and exits 3 when a stale entry was not applied.

## 6. WP-C8 — M8: Shop governance, permissions and tenant isolation

1. **Original objective** (07 §2): *Flooding and Water-Related Hazard Intelligence* — "Hazard layers with scenario
   labels; coastal inundation Mombasa; event observations"; verification "05 §6.7 CSI; coverage states where no model
   exists".
2. **Commerce objective.** Give each shop its people and their authority, and make the shop a tenant that neither the
   API nor the database lets another shop into.
3. **Assigned features** (§11.2, §11.3): F-08 … F-17.
4. **Reuse.** Weespas session authority and token verification (`commerce/core/auth.py`,
   `services/session_authority.py`); the owner chain checks (`services/catalog.py`); `idempotency_keys`; the
   privilege model in `ops/db/privileges.py`; `test_privilege_separation_postgres.py`; `test_authority_coverage.py`.
5. **New work.**
   - `memberships` (person `user_uuid`, `business_id`, optional `shop_id`, role Owner | Manager | Staff, duty profile,
     granted by, granted at, ends at, revoked by / at / reason); invitations (accept by the invited person only).
   - Duty profiles (A): sales assistant, cashier, stock assistant, catalogue assistant, customer assistant,
     fulfilment assistant — a profile is a named bundle of permissions; the person stays Staff.
   - Permission engine: every Commerce route declares its permission; the outcome is **allowed**, **denied** or
     **approval required** (a Manager's approval — PIN or in-app confirmation, R — recorded with both persons).
   - Permission catalogue covering all nine areas of §11.2 (profile / hours / settings; catalogue / media / variants /
     prices / discounts / promotions; inventory / adjustments / transfers / suppliers; baskets / sales / orders /
     cancellations / fulfilment; payments / cash / refunds / reversals / settlements; receipts / invoices / reports /
     statements; customer profile fields / presence / conversations; staff invitations / assignments / permission
     changes / delegation; reviews / replies / reputation) — **the detailed grid is OD-29**; the engine and the
     catalogue's structure are built regardless.
   - Attribution: every sensitive action records the acting person, the shop, the permission used and, when approval
     was required, the approver.
   - **Database isolation** by the mechanism decided in OD-27 (R: RLS policies keyed by a transaction-local shop
     context, set by the server from the membership — never from client input; deny when no context; separate
     least-privilege roles for cross-shop platform services per OD-28). The existing test that asserts the
     **absence** of RLS (`test_privilege_separation_postgres.py:341-360`) is **replaced** by tests of its presence —
     the one deliberate change of an existing assertion in this plan, made in the same change that adds the policies.
   - Revocation: membership end / revocation checked on every request at the server and, where OD-27 chooses RLS,
     reflected in the policy (no access with an ended membership even inside a live session).
6. **Dependencies.** WP-C7 (business, shop location); OD-27, OD-28 decided (end of M7); OD-29, OD-30 (start of M8).
7. **Architecture / interfaces.** Identity stays Weespas's: a membership references a Weespas `user_uuid`; Commerce
   never stores credentials. Shop context travels as the path parameter `shop_id`, resolved against memberships at
   the server; a request without a resolvable shop context for a shop-scoped route is refused (deny by default).
   **Legitimate integration with M8:** none functional; WP-C8 runs in parallel with M8's hazard work and shares only
   the milestone's acceptance gate. (A hazard flag on shop locations is *not* agreed and is not planned.)
8. **Privacy / security / financial.** PRIV-SHOP-01 / 02 (finance isolation, cross-owner denial) extended from owners
   to members; PRIV-SHOP-06 implemented per OD-27; staff see customer data only through permissions; Owner's
   financial access is read-only (A); a Manager cannot rewrite financial history (A); every permission change audited.
9. **Deliverables.** Memberships, invitations, duty profiles, permission engine and catalogue, approval flow, audit
   entries; database policies / roles per OD-27 / OD-28; connection-pool context handling; seller console screens for
   staff and roles (`weespas-frontend`); updated privacy traceability rows.
10. **Acceptance criteria.**
    - AC-C8-1 Through the API, a member of shop A gets 404 / 403 for every private record of shop B (orders, receipts,
      customers, staff, conversations, finances): 0 cross-shop reads or writes over the full route inventory
      (`tests/route_inventory.py`).
    - AC-C8-2 Directly under the runtime database role, with shop A's context, no private row of shop B is readable or
      writable; with no context, no shop-scoped row is (deny by default) — per the mechanism of OD-27.
    - AC-C8-3 Public discovery routes return only the published field list (§14.2) and work without shop context.
    - AC-C8-4 Connection pooling: 1 000 interleaved requests for two shops on a shared pool never observe the other
      shop's context (0 leaks).
    - AC-C8-5 A membership revoked or ended mid-session is refused on the next request (≤ 1 request), while the
      Weespas session stays valid.
    - AC-C8-6 Every route has a declared permission; an undeclared route fails a test (like `test_authority_coverage`).
    - AC-C8-7 An approval-required action without approval is refused; with approval both persons are recorded.
    - AC-C8-8 A cross-shop service operation runs only under its own role / identity and records its purpose.
11. **Verification.** `test_memberships.py`, `test_permission_engine.py`, `test_permission_coverage.py`,
    `test_tenant_isolation_api.py`, `postgres/test_tenant_isolation_db.py` (direct SQL as `commerce_app`),
    `test_pool_context_isolation.py`, `test_revocation_midsession.py`; cross-service revocation suite extended;
    `ci/test-backend.sh commerce` (both passes).
12. **Unresolved decisions.** OD-27, OD-28 (end of M7); OD-29 permission grid and OD-30 Manager appointment /
    removal / grant rules (**latest safe point: start of M8**; meanwhile the engine is built with a minimal catalogue:
    Owner = all governance, Manager = operations, Staff = by profile, nothing financial delegable).
13. **Carry-forward.** Every later package authorises through this engine and is isolated by this mechanism; WP-C10
    delegation is a time-bounded membership-scoped grant on top of it.
- **Evidence.** Suite reports including the database-level isolation tests; the permission catalogue as a generated
  document; privacy traceability updated. **Exclusions.** No financial delegation (WP-C10); no customer-facing change.

### 6.1 WP-C8 — status record (2026-12-07)

Engineering record, not an acceptance by the Project Owner. The full record, with the evidence log of every row, is
[`docs/commerce/wp-c8-acceptance-record.md`](../commerce/wp-c8-acceptance-record.md) (tests executed 2026-12-06 on
`7b1ace5` + the then-uncommitted work, committed as `6934d44`; not re-run for this note). §6 above is the plan as
written on 2026-12-04 and is unchanged.

| Criterion | Recorded status | Tests (all in `commerce/tests/`; each file and function exists at `6934d44`) |
|---|---|---|
| AC-C8-1 | PASS | `test_tenant_isolation_api.py` (4) |
| AC-C8-2 | PASS | `test_governance_isolation_postgres.py::test_ac_c8_2_…`; M7 tables: `test_tenant_isolation_postgres.py` |
| AC-C8-3 | **NOT VERIFIED as written**; PASS for what is tested | `test_public_discovery_fields.py` (4). Fields that were public before WP-C8 and are not in §14.2's list remain; removing them is a customer-facing change and the Owner's decision |
| AC-C8-4 | PASS | `test_governance_isolation_postgres.py::test_ac_c8_4_one_thousand_interleaved_requests_of_two_shops_on_a_shared_pool_leak_nothing` |
| AC-C8-5 | PASS | `test_revocation_midsession.py` (3); `test_governance_isolation_postgres.py::test_ac_c8_5_…` (2) |
| AC-C8-6 | PASS | `test_permission_coverage.py` (7); the application refuses to import with an undeclared route |
| AC-C8-7 | PASS for the **mechanism only** | `test_permission_engine.py::test_ac_c8_7_…` (7) — on a probe route under a test-only grid: no production route is approval-required under the safe minimum |
| AC-C8-8 | PASS | `test_governance_isolation_postgres.py::test_ac_c8_8_…` (3) |

**Item 11 of §6 names test files as planned; three were built under other names.** `postgres/test_tenant_isolation_db.py`
→ `test_tenant_isolation_postgres.py` and `test_governance_isolation_postgres.py`; `test_pool_context_isolation.py` →
the pool tests inside those two files; the others exist as named. "Cross-service revocation suite extended" and the
seller-console screens (item 9) are **not** covered by the WP-C8 acceptance record: it records `ci/test-cross-service.sh`
and the browser suites as NOT RUN by that workstream.

**Policy and decisions.** In force: the **safe minimum** of item 12 (Owner: governance; Manager: operations within the
scope of the membership; Staff: by duty profile, every bundle empty; nothing financial delegable) — an engineering
default, not an approved policy. **Proposed, awaiting the Owner:** the generated permission-grid proposal
([`permission-grid-proposal.md`](../commerce/permission-grid-proposal.md)) — marked NOT POLICY and refused by the
loader; it is a proposal for OD-29, not the grid. **Unresolved:** OD-29; the details of OD-30 (the safe-minimum choice
made for each: [`shop-governance.md` §6](../commerce/shop-governance.md)); whether the public fields outside §14.2
stay public. **Settled, not re-asked:** the direction of OD-27 / OD-28; the business Owner may appoint or replace the
Manager and reads financial records read-only. **Open defect carried from M7:** the heartbeat 500 of the acceptance
record §4 no. 2.

*Reconciliation 2026-12-15 (WP-C8; the record above is kept as written).* OD-29 and OD-30 were decided by the
Project Owner on 8 December 2026 (§16). The "safe minimum … an engineering default, not an approved policy" and
"Unresolved: OD-29; the details of OD-30" above are the state of 2026-12-07. In force now: default deny with
predefined duty profiles (their per-operation content still awaits the Owner — bundles empty), and Manager governance
as decided, built with the M9 completion work ([`shop-governance.md` §8](../commerce/shop-governance.md),
[WP-C8 record §7](../commerce/wp-c8-acceptance-record.md)).

## 7. WP-C9 — M9: Core shop operations

1. **Original objective** (07 §2): *Landslide and Slope Instability Intelligence* — "Susceptibility for 3 counties
   (Nakuru escarpments priority)"; verification "05 §6.7 AUC; labelled regional where 30 m".
2. **Commerce objective.** Let a business run each branch day to day: profile and hours, catalogue, prices and offers,
   stock, baskets, orders and fulfilment — each under the permissions of WP-C8.
3. **Assigned features** (§11.4): F-18 … F-25.
4. **Reuse.** `listings` (products and posts, media URLs, price, promo, flash sale), `POST /shops/{id}/listings`,
   stock endpoints and bulk CSV, order state machine and settlement (`models/order.py`), `idempotency_keys`,
   storefronts; Weespas media upload; `test_catalog_write.py`, `test_feed_stock.py`, `test_order_integrity.py`,
   `test_settlement.py`. Nothing implemented is rebuilt.
5. **New work.** Shop profile update; per-branch opening hours (weekly + exceptions) and location details; product /
   service categories (catalogue taxonomy, R) beside the existing shop category; variants (size / colour / pack, each
   with its own price and stock); catalogue draft → published workflow; general offers and discount rules (R) beside
   promo / flash; inventory ledger (every change a row with reason and person), transfers between branches of one
   business, suppliers (per business, private); baskets (multi-line, per customer per shop) → multi-line orders;
   fulfilment states (accepted → prepared → ready / dispatched → delivered / collected, cancellations with reason);
   branch-level staff, stock, hours and fulfilment settings.
6. **Dependencies.** WP-C8 (every operation is permission-checked and isolated); WP-C7 (branches of one business).
7. **Architecture / interfaces.** All in Commerce; media stays in Weespas (`POST /media/trade`). Orders remain the
   unit that WP-C10 turns into money. **Legitimate integration with M9:** none functional; parallel workstream.
8. **Privacy / security / financial.** Supplier prices, stock levels and sales figures are private to the business
   (never in public responses); every stock and price change attributed; no financial record is created here (that is
   WP-C10) — an order is not money.
9. **Deliverables.** Models, migrations, endpoints, seller-console screens (catalogue, stock, orders, hours, branches),
   customer basket and order screens; permission catalogue entries for each operation.
10. **Acceptance criteria.**
    - AC-C9-1 Two branches of one business keep separate staff, stock, hours and fulfilment; a transfer moves stock
      between them with two ledger rows and the person recorded.
    - AC-C9-2 A product with ≥ 3 variants is priced and stocked per variant; a sold variant decrements its own stock
      only; overselling refused (as `test_order_integrity` today).
    - AC-C9-3 A draft product is invisible in every public response; publishing makes it visible.
    - AC-C9-4 A basket with ≥ 3 lines becomes one order; the order moves through each fulfilment state, and a
      cancellation records reason and person.
    - AC-C9-5 Each operation is refused for a Staff member without the permission and allowed with it (permission
      matrix test over all operations of this package).
    - AC-C9-6 No public response carries stock levels, supplier data or sales figures (schema-level test).
11. **Verification.** `test_branches.py`, `test_opening_hours.py`, `test_catalogue_variants.py`,
    `test_catalogue_publishing.py`, `test_inventory_ledger.py`, `test_basket_orders.py`, `test_fulfilment.py`,
    `test_operation_permissions.py`; seller-console browser journeys added to `ci/test-e2e-pr` style suites (headless).
12. **Unresolved decisions.** None gating; OD-29 entries for the new operations are added to the same grid.
13. **Carry-forward.** Orders and baskets → WP-C10 (payment, receipts); catalogue and published fields → WP-C11
    (discovery); shop context of a basket → WP-C12 (assistance in the shop).
- **Evidence.** Suite reports; journeys. **Exclusions.** No payment capture or financial record; no live rail change.

### 7.1 WP-C9 — status record (2026-12-07)

Engineering record, not an acceptance by the Project Owner. The full record, with the evidence log of every row, is
[`docs/commerce/wp-c9-acceptance-record.md`](../commerce/wp-c9-acceptance-record.md); the HTTP contract and the
design are [`docs/commerce/shop-operations.md`](../commerce/shop-operations.md). Built on `fa1fc89`, uncommitted at
the time of this note. §7 above is the plan as written on 2026-12-04 and is unchanged.

| Criterion | Recorded status | Tests (all in `commerce/tests/`) |
|---|---|---|
| AC-C9-1 | PASS | `test_branches.py::test_ac_c9_1_…` (2); database: `test_operations_isolation_postgres.py` |
| AC-C9-2 | PASS | `test_catalogue_variants.py::test_ac_c9_2_…` (3); under real concurrency: `test_operations_concurrency_postgres.py` |
| AC-C9-3 | PASS | `test_catalogue_publishing.py::test_ac_c9_3_…` — every `discovery` route and every customer route that names a listing, swept; drafts also hidden by row-level security |
| AC-C9-4 | PASS | `test_basket_orders.py::test_ac_c9_4_…`, `test_fulfilment.py::test_ac_c9_4_…` (2) |
| AC-C9-5 | PASS for the **production safe minimum** (Staff refused every M9 operation) and for the **engine** (each operation allowed under a test-only grid) | `test_operation_permissions.py` (5). "Allowed with the permission" is proven under a synthetic grid only: no Staff member can run an M9 operation in production until OD-29 is approved |
| AC-C9-6 | PASS for the M9 responses and for `GET /me/saves` (a pre-existing leak, closed); the pre-existing public fields outside §14.2 are unchanged (AC-C8-3 stays NOT VERIFIED as written) | `test_api_disclosure.py` (6) |

**Item 11 of §7** names eight test files; all exist as named, plus `test_offers.py`, `test_api_disclosure.py` and the
two PostgreSQL suites. The seller-console browser journeys and the customer screens of item 9 are the frontend
workstream's and are not covered by this record.

**What was decided in engineering (open to review).** A catalogue item is the existing listing; variants are child
rows. A basket order is a new aggregate (`shop_orders`) beside the legacy single-listing `orders`, which is unchanged
— WP-C10 attaches payment to it. Stock is decremented when the order is placed and returned on cancellation. One
permission key was added (`shop_profile.profile.update`); the nine planned WP-C9 keys are in use.

**Policy and decisions.** In force: the WP-C8 **safe minimum**. **Proposed, awaiting the Owner:** the regenerated
permission-grid proposal now carries cells for the M9 operations — still NOT POLICY, still refused by the loader.
**Unresolved:** OD-29 (until then Staff cannot operate any M9 route); the details of OD-30; whether the public
fields outside §14.2 — including the new M9 ones listed in the acceptance record §5 — stay public.

*Reconciliation 2026-12-15 (WP-C9; the record above is kept as written).* OD-30 is built (a Manager manages the
Staff of its own scope: API, engine, database policies; deactivation as a reversible suspension). AC-C9-1 … 4:
PASS. AC-C9-5 and AC-C9-6: PASS WITH LIMITATIONS (no Owner-approved duty-profile content, so "allowed with the
permission" is shown only under a test grid; the pre-existing public fields outside §14.2 are unchanged). The
seller-console browser journeys remain NOT RUN. An M9 shop order still carries `financial_state = "none"`: money is
WP-C10. Record: [`wp-c9-acceptance-record.md` §7](../commerce/wp-c9-acceptance-record.md) — engineering, not an
Owner acceptance.

## 8. WP-C10 — M10: Orders to money — financial integrity, delegation, receipts, notifications, WeeStock, eTIMS path

1. **Original objective** (07 §2): *Critical Infrastructure Intelligence* — "Roads, bridges, dams, utilities,
   facilities with sensitivity classes"; verification "05 §6.8; 100% sensitivity class".
2. **Commerce objective.** Turn completed sales into evidence-grade financial records, let Managers lend bounded
   authority, deliver every customer receipt durably, and give WeeStock a controlled contract.
3. **Assigned features** (§11.5 – §11.7): F-26 … F-39.
4. **Reuse.** `receipts` (unique, hashed, one per order), `order_events` (hash chain, append-only by grants),
   settlement transaction, `idempotency_keys`; Weespas notifications inbox (`weespas/models/notification.py`),
   Weespas SMS provider (`sms_service.py`, Africa's Talking), Weespas `revocation_outbox` pattern and `event_bus`;
   WeesStock credit score reading from `Receipt`; Weespas append-only guard triggers (`payment_ledger`,
   `notification_audit`) as the pattern for database guards.
5. **New work.**
   - Payments and cash records (capture, cash received, settlement); `financial_records` (or the existing
     `order_events` + `receipts` extended, R) **append-only by database trigger** as well as grants, for every role
     but the migrator.
   - Corrections as new linked records: refund, reversal, correction, chargeback, adjustment — each referencing the
     original, with actor, shop, event, timestamp, amount, currency, reason, order / payment and correlation id.
   - Temporary financial delegation: grant (shop, staff member, Manager, exact actions, start, expiry, reason / duty),
     early revocation (who, when, why), every use linked to its resulting record; refused after expiry or revocation
     **even within a live session**; never beyond the Manager's own authority; no onward delegation. Caps, limits,
     shifts, extra approvals: mechanism in place, **values per OD-31**.
   - Receipt delivery: on completion, a durable receipt in the customer's Weespas account and an in-app notification
     (always); then per channel precedence (OD-33; agreement's recommended order: in-app → FCM push where enabled →
     SMS fallback or chosen → WhatsApp Business opt-in) through a **transactional outbox** (written in the same
     transaction as the receipt), idempotent delivery with bounded retries, per-channel delivery status and failure
     log; customer channel preferences and consent; previews without amounts or items (A: no unnecessary disclosure).
   - WeeStock contract `pe-commerce-financial-record/1` (R name): what is published, which fields are immutable, how
     corrections appear, versioning — **its protected fields per OD-32**, after reading WeeStock's own authoritative
     records (today only `routers/weesstock.py`, `services/credit_score.py`; there is no separate WeeStock schema).
   - eTIMS: the receipt is labelled as **not** a tax invoice; an adapter interface and a link field for a statutory
     invoice reference; **whether, when and how eTIMS applies is OD-34** (legal and technical advice) — no legal rule
     is encoded before it.
6. **Dependencies.** WP-C9 (orders, baskets); WP-C8 (permissions, isolation, approvals); Weespas notification service;
   OD-31 – OD-34 (start of M10).
7. **Architecture / interfaces.** Commerce owns financial records and writes the outbox; Weespas owns the customer's
   account, inbox and delivery adapters (FCM, SMS, WhatsApp) — R: a Weespas `commerce.receipt.issued` consumer, so
   that channel credentials live in one place; WeeStock reads only the versioned contract. **Legitimate integration
   with M10:** M10 introduces *sensitivity classes* (06 §2 C4); financial records and delegation grants are classified
   with the same scheme (confidential) and their access tests reuse M10's per-class test pattern.
8. **Privacy / security / financial.** Append-only at the database; Owner read-only; Manager cannot delete or rewrite;
   delegation bounded and audited; message previews minimal; retention per R-06 (7 years, recommended — OD-24);
   PRIV-SHOP-05 implemented; exceptional access to finances only per OD-23.
9. **Deliverables.** Financial records with triggers; correction flows; delegation grants and their UI; outbox and
   Weespas consumer; channel adapters (FCM, SMS, WhatsApp behind a feature flag until procurement); preferences UI;
   WeeStock contract document and its consumer tests; eTIMS adapter interface (no live connection before OD-34).
10. **Acceptance criteria.**
    - AC-C10-1 As `commerce_app` (and every non-migrator role), UPDATE / DELETE / TRUNCATE of a financial record fails
      at the database (trigger and grant), tested per role.
    - AC-C10-2 A refund of a settled sale creates a new linked record; the original and its hash chain are unchanged;
      totals reconcile (original − refund).
    - AC-C10-3 A delegation used 1 s after its expiry, or after revocation, is refused while the staff session is
      live; every use within the window links to its record; a grant wider than the granting Manager's authority, or
      an onward grant, is refused.
    - AC-C10-4 Exactly one receipt and one inbox notification per completed sale under 100 injected delivery failures
      and retries (idempotency); every channel attempt has a status.
    - AC-C10-5 No message preview carries amount, items or payment details (test on every template).
    - AC-C10-6 WeeStock consumes only contract-listed fields; a contract change without a version change fails a test.
    - AC-C10-7 A receipt states that it is not a tax invoice; with eTIMS disabled no eTIMS call is made.
11. **Verification.** `postgres/test_financial_records_append_only.py`, `test_refunds_linked.py`,
    `test_financial_delegation.py`, `test_receipt_outbox.py`, `test_notification_channels.py` (provider fakes),
    `test_preview_disclosure.py`, `test_weesstock_contract.py`; Weespas consumer tests; cross-service suite
    (Weespas + Commerce) extended.
12. **Unresolved decisions.** OD-31 delegation limits, OD-32 WeeStock protected records, OD-33 channel precedence and
    retry, OD-34 eTIMS — **latest safe point: start of M10** (OD-34 may follow later for go-live; the adapter
    interface does not wait). Vendor prices are re-checked before procurement (the agreement's figures are snapshots).
13. **Carry-forward.** Orders with receipts → WP-C11 (verified ratings), WP-C12 (orders in conversations), WP-C13
    (end-to-end acceptance).
- **Evidence.** Per-role prohibited-operation matrix; outbox fault-injection report; contract document. **Exclusions.**
  No live eTIMS submission before OD-34; no WhatsApp in production before procurement and consent design.

### 8.1 WP-C10 — status record (2026-12-15)

Engineering record, not an acceptance by the Project Owner; M10 is not complete. The full record is
[`docs/commerce/wp-c10-acceptance-record.md`](../commerce/wp-c10-acceptance-record.md); design and HTTP contract:
[`financial-records.md`](../commerce/financial-records.md); the WeeStock contract:
[`weestock-financial-record-contract.md`](../commerce/weestock-financial-record-contract.md). Built on `10b4fa9`,
uncommitted at the time of this note (published since as `e2b7e038`; a second engineering pass — financial authority enforced at the database, shop-order commission not assessed, integrated receipts — is recorded in the WP-C10 record §8). §8 above is the plan as written on 2026-12-04 and is unchanged. All evidence
is SQLite or disposable PostgreSQL with fake providers; no live rail, no external message, no real account.

| Criterion | Recorded status | Note |
|---|---|---|
| AC-C10-1 | PASS | seven financial tables; every non-migrator role refused UPDATE / DELETE / TRUNCATE by grant and by trigger, per role |
| AC-C10-2 | PASS | refund as a new linked record; original and hash chain unchanged; totals reconcile; the database verifies the chain |
| AC-C10-3 | PASS for the **engine**, under test-only financial authorities | in production no delegation can be granted: the Manager's financial authority is not established (below) |
| AC-C10-4 | PASS WITH LIMITATIONS | exactly one receipt and one inbox notification under 100 injected failures; the Commerce outbox and the Weespas consumer were tested separately, not against each other as running services *(2026-12-17: the "tested separately" limit was closed by the running-services run of 2026-12-16 — WP-C10 record §10, evidence `~/.local/share/pe-evidence/2026-12-16-r3/c10/xs-netns-2/`; the status stays **PASS WITH LIMITATIONS** on the limits that section states — not the production role split, no browser journey, no real provider. Current result: STATUS.md#M10)* |
| AC-C10-5 | PASS | every template of every channel |
| AC-C10-6 | PASS for the consumable field set | the "protected" set is an engineering proposal (OD-32 option b), awaiting the Owner |
| AC-C10-7 | PASS | every receipt says NOT A TAX INVOICE; with eTIMS disabled no request is made; enabling it refuses the start |

**Item 11 of §8** names test files as planned; `postgres/test_financial_records_append_only.py` was built as
`tests/test_financial_records_append_only_postgres.py` (the repository's convention). The cross-service suite was
not extended. No frontend was built (delegation, preferences, a receipt page).

**Policy and decisions.** In force: every financial write denied — which financial writes a Manager holds, and which
it may lend, is not established by the plan or the register and was not decided by engineering (the mechanism is an
Owner-approved financial authority document; a proposal or unapproved file refuses the start). **Open:** OD-31 …
OD-34, each on its safe default (register, Update — 2026-12-15); whether the 3 % commission applies to shop-order
sales; whether a Manager reads financial records; whether shop-order sales enter WeeStock figures. **Schema:**
additive, proven on disposable PostgreSQL including an upgrade from the baseline; not applied to the standing
`commerce` database — the Owner's step, without which Commerce of this code refuses to start against it.

## 9. WP-C11 — M11: Social Commerce and Twin City Commerce discovery

1. **Original objective** (07 §2): *Urban Planning and Living-Conditions Intelligence* — "Sunlight/shadow/separation
   as geometric measures; ward indicators"; verification "Geometric-vs-legal labelling review; height σ gating".
2. **Commerce objective.** Make shops and products discoverable as a social experience and in place on the 3D Twin
   City, every shop of a building separately, nothing private exposed — and let discovery lead into the shop, the
   basket and the order.
3. **Assigned features** (§11.9, §11.10): F-48 … F-52, F-54; F-53 (verified ratings on cards).
4. **Reuse.** Feed, search, trending, quick buys, flash sales, storefronts, follow (Commerce + `weespas-frontend`
   trade components); Weespas `GET /insar/shops/by-building`; the M6 3D view (`InSAR-Final-main/frontend/src/components/twin3d`,
   building selection by `wsp_id`, 3D Tiles over terrain); `reviews` (verified, one per settled order).
5. **New work.**
   - **Public discovery contract** `pe-commerce-discovery/1` (R): shops by building (`wsp_id`), by area, by shop
     category and product category, by bounding box; each item a separate `shop_id` / `business_id` card with the
     published field list (§14.2) only.
   - Social Commerce: product and shop profiles with media, categories and offers; "enter shop" from any card; ask
     (inquiry → conversation once WP-C12 lands), add to basket, order.
   - Twin City Commerce: a floating basket marker on every building with ≥ 1 discoverable shop (both renderer paths of
     M6 — MapLibre + deck.gl and CesiumJS — R: a marker layer fed by the discovery contract); selecting it opens a
     popup list of all eligible shop cards of that building; a card opens the shop's profile / catalogue.
   - Filters: shop category, product category, both combined, named area / neighbourhood (from M11's ward / area
     indicators and the existing `neighbourhoods`, R), e.g. "butchers in Kilimani"; street exploration (shops along a
     street in physical context); comparison of shops.
   - Verified ratings on cards (existing reviews); unverified content arrives only with WP-C13's rules.
6. **Dependencies.** WP-C9 (catalogue, published fields, baskets), WP-C10 (orders → receipts → verified ratings);
   M6 (3D city, `wsp_id` selection); M11 ward indicators (areas); WP-C7 shop locations with buildings.
7. **Architecture / interfaces.** Commerce serves the public discovery contract; the twin API is not given Commerce
   data and Commerce is not given twin data beyond `wsp_id` (existing separation); the web client combines them.
   **Legitimate integration with M11:** areas from M11's ward indicators drive the area filter; M11's 3D work and the
   basket markers share the M6 scene.
8. **Privacy / security / financial.** Only published fields (§14.2); no stock, sales, supplier prices, staff or
   customer records in any public response; PRIV-SHOP-04 (credit profile) per OD-25 — not part of discovery until
   decided; licence of third-party place data stays M14's (§17).
9. **Deliverables.** Discovery API and contract document; Social Commerce screens; marker and popup layers in both 3D
   renderer paths; filters and comparison; performance budget for marker layers within M6's P-07 / P-08 path.
10. **Acceptance criteria.**
    - AC-C11-1 A building with N eligible shops shows one marker and a popup with exactly N separate cards (tested with
      N = 1, 3, 8, including two businesses); a building with none shows no marker.
    - AC-C11-2 A card opens that shop's profile / catalogue; a product can be put in a basket and ordered from it.
    - AC-C11-3 "Butchers in Kilimani" (shop category × area) returns exactly the fixture's matching shops; product-category
      and combined filters likewise.
    - AC-C11-4 0 private fields in any discovery response (schema allow-list test over every route).
    - AC-C11-5 Markers in both renderer paths; the 3D view's P-07 / P-08 measurements repeated with markers on, under
      the same thresholds (no threshold changed).
    - *Reconciled 2026-12-16 (Owner directions, register "Update — 2026-12-16"):* the production renderer is
      MapLibre + deck.gl; "both renderer paths" in §5, deliverable 9 and AC-C11-5 is read as **the production renderer
      (MapLibre + deck.gl)** — CesiumJS is a benchmark path, not an acceptance target. OD-39 (a) is adopted: WP-C11
      owns PE's own shops; M14 third-party places. PRIV-SHOP-04 is excluded from discovery (OD-25, M11 scope);
      ratings are existing verified ones only (OD-38, M11 scope). Areas: official wards only from genuine admitted
      boundaries (M11 Core); the existing `neighbourhoods` may serve as a *neighbourhood* filter, never labelled as
      wards. Record: [`wp-c11-acceptance-record.md`](../commerce/wp-c11-acceptance-record.md).
11. **Verification.** `test_discovery_contract.py`, `test_discovery_public_fields.py`, `test_area_filters.py`;
    `twin/e2e/twin3d.e2e.cjs` + a new `commerce-discovery.e2e.cjs` (headless) for markers, popups, card → catalogue →
    basket; `dev/bench/twin/m6` campaign with markers.
12. **Unresolved decisions.** OD-25 (PRIV-SHOP-04) if credit figures are wanted on cards; OD-39 (relation to M14)
    before M11 starts.
13. **Carry-forward.** Discovery is where WP-C12's shop floor is entered from; WP-C13 adds unverified reviews and
    moderation to the same cards.
- **Evidence.** Contract document; e2e reports; benchmark results. **Exclusions.** No third-party places (M14).

## 10. WP-C12 — M12: Digital shop floor and communication

1. **Original objective** (07 §2): *Building Condition and Property Intelligence* — "Condition attributes as
   assertions; BIM ingest (IFC)"; verification "Provenance 100%; DPIA".
2. **Commerce objective.** A customer browsing a shop can be seen — by that shop only — and helped, by short prompts and
   a full conversation (text, images, location, voice notes, live voice), under the customer's control.
3. **Assigned features** (§11.8): F-40 … F-47.
4. **Reuse.** `shop_view_events` and heartbeat / live viewers (presence foundation); Weespas media upload; WP-C8
   permissions (customer data, presence, conversations); WP-C10 orders and receipts (in-conversation).
5. **New work.**
   - Shop-scoped presence (only within the shop / browsing context; not location tracking); visible to authorised
     members of that shop only; customer visibility settings outside an active shop relationship.
   - Quick prompts: an unopened prompt is shown for 10 seconds, then expires and **its body is deleted**; opening it
     turns it into a persistent chat; queueing, offline recipients and the minimal audit record without content per
     OD-35.
   - Chat: text and emoji, images, location sharing (consent + visible indicator), voice notes (record, send, play
     later), live voice calls between a customer and authorised shop personnel (call set-up and media relay, R:
     WebRTC with a TURN service); a floating chat window that expands, minimises and reopens while browsing; every
     shop-originated message shows sender name, shop title / role and profile photo.
   - Customer controls: accept, mute, block, report, end; permission checks before a shop member sees customer details
     or initiates contact (OD-36); location and microphone consent and indicators.
   - Attachments: secure storage, malware scanning before release, retention / deletion for chat, images, audio and
     call metadata (OD-35, OD-37); rate limits and anti-spam per shop member and per customer.
   - **DPIA** for the shop floor, done with M12's DPIA (06: "DPIA required before … M12").
6. **Dependencies.** WP-C8 (permissions, isolation), WP-C10 (orders / receipts in conversations), WP-C11 (entry from
   discovery); communication / media infrastructure (new: realtime service, TURN, scanning); OD-35 – OD-37 (start of
   M12); OD-24 retention.
7. **Architecture / interfaces.** R: a separate realtime service (presence, prompts, chat, signalling) with its own
   store, isolated from financial persistence (A: "separate chat / presence workloads from financial persistence");
   identity from the Weespas session; shop context from WP-C8; media through Weespas media with scanning; no
   conversation content in Commerce's financial database. **Legitimate integration with M12:** the DPIA, and M12's
   property / occupancy assertions — a shop location's building is the same `wsp_id` (no condition data is shared).
8. **Privacy / security / financial.** Presence is not tracking; one shop never sees another's customer profile or
   conversation; 10-second rule applies to the unopened prompt only, never to financial records or opened
   conversations; consent indicators always visible; recordings of calls: none unless OD-37 decides otherwise.
9. **Deliverables.** Realtime service, prompts, chat, voice notes, calls; floating chat UI in `weespas-frontend`;
   scanning service; retention jobs; DPIA record; abuse controls.
10. **Acceptance criteria.**
    - AC-C12-1 An unopened prompt disappears from the customer's screen at 10 s (± 0.5 s) and its body is no longer
      stored anywhere (store inspected); an opened one persists as a conversation.
    - AC-C12-2 A member of shop A cannot see shop B's presence entries, customer details or conversations (0 over the
      route and event inventory); a member without the presence / conversation permission sees none of shop A's.
    - AC-C12-3 Block, mute, report and end take effect within one message; a blocked shop cannot send a prompt.
    - AC-C12-4 Location and microphone use always show their indicator and require consent per use / session (OD-36,
      OD-37).
    - AC-C12-5 Every attachment is scanned before release; a test-malware file (EICAR) is quarantined, never delivered.
    - AC-C12-6 A voice note sent is playable later by the recipient only; a live call connects customer ↔ authorised
      member and ends cleanly on either side; no recording exists unless OD-37 says so.
    - AC-C12-7 Rate limits: the prompt and message limits hold under a scripted flood (0 deliveries above the limit).
    - AC-C12-8 DPIA completed and recorded before release to real users.
11. **Verification.** Realtime service unit and contract tests; `test_prompt_expiry.py`, `test_shop_floor_isolation.py`,
    `test_customer_controls.py`, `test_attachment_scanning.py`, `test_rate_limits.py`; headless browser journeys for the
    floating window, voice note and call (fake media devices).
12. **Unresolved decisions.** OD-35 (prompt offline / audit / chat retention), OD-36 (presence visibility and contact
    permissions), OD-37 (voice-call lifecycle, consent, recording, retention, abuse) — **latest safe point: start of
    M12**. Meanwhile the conservative reading: no recording; minimal metadata; prompts not queued for offline customers.
13. **Carry-forward.** WP-C13 runs the shop floor end to end across services and unifies attachment quarantine with
    M13's evidence / ADC quarantine.
- **Evidence.** Store inspection after prompt expiry; isolation and abuse test reports; DPIA. **Exclusions.** No call
  recording; no presence outside a shop context.

## 11. WP-C13 — M13: Reputation, verification, cross-platform integration and Commerce acceptance

1. **Original objective** (07 §2): *Field Intelligence and Professional Verification* — "Credential records,
   assignments, evidence workflow, object-storage evidence, general audit log in use" (+ the proposed ADC extension,
   OD-21); verification "05 §6.9; access-control tests per category".
2. **Commerce objective.** Complete reputation (verified and unverified content, replies, moderation, disputes), unify
   evidence-grade handling of uploads, and accept Commerce as a whole across every service.
3. **Assigned features.** F-53 complete; F-55 (cross-platform contracts verified end to end); acceptance of F-01 … F-55.
4. **Reuse.** Everything of WP-C7 … C12; M13's general audit log, evidence workflow and (if confirmed, OD-21) ADC
   quarantine; the cross-service suites (`dev/e2e/*`, `ci/test-twin-e2e.sh`, the Weespas / Commerce e2e scripts).
5. **New work.** Reviews: verified (from a settled order) and unverified (clearly labelled), shop replies, moderation
   queue, reports, disputes with M13's adjudication pattern (Q-06), ranking rules per OD-38; attachment quarantine
   moved onto M13's evidence / ADC path (one scanning and quarantine implementation); the 25 `commerce/e2e/*` scripts
   brought into CI (gap G7); a cross-platform end-to-end suite covering identity → discovery → shop floor → basket →
   order → payment → receipt → notification → WeeStock; security review and privacy-gate closure for Commerce.
6. **Dependencies.** WP-C7 … WP-C12; OD-38 (start of M13); M13's audit log and evidence workflow.
7. **Architecture / interfaces.** No new authority; reviews in Commerce, moderation actions in M13's audit log, uploads
   through the unified quarantine. **Legitimate integration with M13:** verification and dispute workflows are M13's
   own subject; Commerce uses them instead of building a second one.
8. **Privacy / security / financial.** Reviewer identity exposure per OD-38; moderation access scoped (OD-23
   exceptional access where finance is involved); all PRIV-SHOP requirements PASS or formally waived by the owner.
9. **Deliverables.** Reputation features; unified quarantine; CI-integrated Commerce e2e; the cross-platform suite;
   Commerce acceptance record (acceptance register §11 completed).
10. **Acceptance criteria.**
    - AC-C13-1 Verified and unverified reviews are always distinguishable in every response and screen; only a settled
      order produces a verified review.
    - AC-C13-2 A reported review enters moderation; a decision and its reason are in the audit log; a dispute follows
      the M13 workflow to a recorded outcome.
    - AC-C13-3 The cross-platform suite passes end to end, headless, on the CI stack (0 skips, first-time pass).
    - AC-C13-4 Every feature F-01 … F-55 is PASS in the acceptance register, or carries an owner-recorded waiver.
    - AC-C13-5 Security review of Commerce closed (no open high finding); Commerce privacy requirements all PASS.
11. **Verification.** `test_reviews_verified_unverified.py`, `test_moderation.py`, `test_disputes.py`,
    `test_unified_quarantine.py`; the cross-platform suite; `ci/security.sh`; Commerce e2e in CI.
12. **Unresolved decisions.** OD-38 (review eligibility, moderation, verification, rankings, disputes) — **start of
    M13**; OD-21 (ADC in M13) affects only where quarantine lives.
13. **Carry-forward.** M16 (production hardening, gateway wiring incl. commerce) and M14 (neighbourhood intelligence)
    consume an accepted Commerce.
- **Evidence.** Acceptance register §11 complete; suite and e2e reports; security review. **Exclusions.** Production
  deployment (M16).

---

## 12. Feature traceability matrix

Agreement section = the owner's restatement (§0.2). Status = [§3](#3-what-exists-today-evidence-of-2026-12-04).
Every feature of the agreement is listed; none is unassigned.

| ID | Feature / capability | Agr. § | Status today | Evidence / reference | Milestone | Prerequisite | Acceptance test | Open decision |
|---|---|---|---|---|---|---|---|---|
| F-01 | Building, business, shop location as three entities | 11.1 | PARTIAL | `shops`, `shops.wsp_id`; no business | M7 | M5 | AC-C7-1 | — |
| F-02 | One building → many independent shops / businesses | 11.1 | ~~IMPLEMENTED~~ **PARTIAL** *(corrected 2026-12-04: shop rows sharing a `wsp_id` do not prove independent businesses — see §3)* | WS2 "several shops in one building" | M7 | F-01 | AC-C7-1, AC-C7-3 | — |
| F-03 | One business → many branches in many buildings | 11.1 | PARTIAL | seller → many shops | M7 | F-01 | AC-C7-2 | — |
| F-04 | Business before a mapped / verified location | 11.1 | PARTIAL | `shops.lat/lng` NOT NULL | M7 | F-01 | AC-C7-4 | — |
| F-05 | Floor, unit, shop number, entrance, wayfinding | 11.1 | MISSING | — | M7 | F-01 | AC-C7-4 / `test_shop_location.py` | — |
| F-06 | Building ownership ≠ business ownership; no silent merge on building-identity change | 11.1 | PARTIAL | reference only; WS2 apply | M7 | F-01 | AC-C7-6 | — |
| F-07 | Duplicates prevented by the entity's own identity | 11.1 | PARTIAL | unique handle only | M7 | F-01 | AC-C7-5 | — |
| F-08 | Owner: registers, owns, governs, appoints Manager, reads finances (read-only), not building owner | 11.2 | PARTIAL | owner chain seller → shop | M7 (ownership) + M8 (governance) | F-01 | AC-C7-1, AC-C8-7 | OD-30 |
| F-09 | Manager: operations, staff, permissions, permitted finance, bounded delegation, cannot rewrite history | 11.2 | MISSING | — | M8 (+ delegation M10) | F-08 | AC-C8-1 … 7, AC-C10-3 | OD-29, OD-30 |
| F-10 | Staff as individuals; duty profiles (six named) | 11.2 | MISSING | — | M8 | F-09 | `test_memberships.py` | OD-29 |
| F-11 | Outcomes allowed / denied / approval required (Manager approval / PIN) | 11.2 | MISSING | — | M8 | F-09 | AC-C8-7 | OD-29 |
| F-12 | Every sensitive action attributable to the person | 11.2 | PARTIAL | `order_events.actor_uuid` | M8 | F-10 | `test_permission_engine.py` | — |
| F-13 | Permission catalogue — nine areas | 11.2 | MISSING | — | M8 (grid), extended M9 – M12 | F-11 | AC-C8-6 | OD-29 |
| F-14 | Shop-scoped records, server-derived scope, API enforcement | 11.3 | PARTIAL | owner scope from token `sub`; uniform 404 | M8 | F-01, F-09 | AC-C8-1 | — |
| F-15 | Database-level enforcement; `commerce_app` grants; deny on missing context; pooling safe | 11.3 | MISSING | no RLS (asserted) | M8 (decided M7) | F-14 | AC-C8-2, AC-C8-4 | OD-27, OD-28 |
| F-16 | Cross-shop access only for published data or explicit service identities; background jobs with identities | 11.3 | PARTIAL | public routes; no service identities | M8 | F-15 | AC-C8-3, AC-C8-8 | OD-28 |
| F-17 | Revocation and delegation expiry enforced at server (and database) | 11.3 | PARTIAL | session revocation per request | M8 (+ delegation M10) | F-14 | AC-C8-5, AC-C10-3 | OD-27 |
| F-18 | Business / shop profiles, branches, opening hours, location details | 11.4 | PARTIAL | create only; no hours | M9 | F-01, F-13 | AC-C9-1 | — |
| F-19 | Products / services, categories, variants, descriptions, photos, media | 11.4 | PARTIAL | `listings`, shop category | M9 | F-13 | AC-C9-2 | — |
| F-20 | Prices, discounts, promotions, offers | 11.4 | PARTIAL | promo, flash, boosts | M9 | F-19 | `test_offers.py` | — |
| F-21 | Catalogue creation and publishing | 11.4 | PARTIAL | `is_active` | M9 | F-19 | AC-C9-3 | — |
| F-22 | Stock, adjustments, transfers, suppliers | 11.4 | PARTIAL | `stock_qty`, CSV | M9 | F-19 | AC-C9-1, AC-C9-2 | — |
| F-23 | Baskets, orders, sales, order management, fulfilment | 11.4 | PARTIAL | single-listing orders | M9 | F-19 | AC-C9-4 | — |
| F-24 | Per-branch staff, stock, hours, fulfilment | 11.4 | MISSING | — | M9 | F-18 | AC-C9-1 | — |
| F-25 | Customer assistance and shop-level operations | 11.4 | PARTIAL | inquiries (one-way) | M9 (+ conversations M12) | F-23 | AC-C9-5 | — |
| F-26 | Durable, uniquely identified financial / receipt records | 11.5 | IMPLEMENTED | `receipts` | M10 (extended to payments) | F-23 | AC-C10-2 | — |
| F-27 | Records not updatable / deletable by shop users or runtime roles | 11.5 | PARTIAL | grants only; no trigger | M10 | F-26 | AC-C10-1 | OD-32 |
| F-28 | Refunds, reversals, corrections, chargebacks, adjustments as linked records | 11.5 | MISSING | — | M10 | F-26 | AC-C10-2 | — |
| F-29 | Actor, scope, event, time, amount / currency, reason, order / payment, correlation captured | 11.5 | PARTIAL | `order_events` | M10 | F-26 | `test_refunds_linked.py` | — |
| F-30 | WeeStock through explicit, versioned contracts; its source-of-truth preserved | 11.5 | PARTIAL | WeesStock reads `Receipt` | M10 | F-27 | AC-C10-6 | OD-32 |
| F-31 | Temporary financial delegation (scope, action, start / expiry, revocation, reason, every use, no onward, within authority) | 11.6 | MISSING | PRIV-SHOP-05 FUTURE | M10 | F-09, F-27 | AC-C10-3 | — |
| F-32 | Delegation caps, transaction limits, shifts, extra approvals | 11.6 | MISSING | — | M10 (mechanism; values after OD-31) | F-31 | `test_financial_delegation.py` | **OD-31** |
| F-33 | Durable receipt in the Weespas account + in-app notification | 11.7 | MISSING | inbox kinds exclude receipts | M10 | F-26 | AC-C10-4 | OD-33 |
| F-34 | FCM push | 11.7 | MISSING | — | M10 | F-33 | `test_notification_channels.py` | OD-33 |
| F-35 | SMS fallback / chosen | 11.7 | PARTIAL | Weespas SMS (OTP) | M10 | F-33 | same | OD-33 |
| F-36 | WhatsApp Business opt-in adapter | 11.7 | MISSING | — | M10 (adapter, flag) / M13 (go-live if procured) | F-33 | same | OD-33 |
| F-37 | Outbox, idempotency, bounded retries, delivery status, failure log; no duplicate receipts | 11.7 | MISSING (Commerce) | Weespas outbox pattern | M10 | F-33 | AC-C10-4 | OD-33 |
| F-38 | Communication preferences and consent; minimal previews | 11.7 | PARTIAL | follow-as-consent proxy | M10 | F-33 | AC-C10-5 | — |
| F-39 | Receipt ≠ KRA eTIMS invoice; integration path | 11.7 | MISSING | — | M10 (distinction + adapter) | F-26 | AC-C10-7 | **OD-34** |
| F-40 | Shop-scoped presence, visible to authorised members only; not tracking | 11.8 | PARTIAL | `shop_view_events` | M12 | F-13, F-15 | AC-C12-2 | OD-36 |
| F-41 | Quick prompts: 10 s unopened expiry with body deletion; opened → persistent chat | 11.8 | MISSING | — | M12 | F-40 | AC-C12-1 | **OD-35** |
| F-42 | Chat: text, emoji, images, location sharing | 11.8 | MISSING | — | M12 | F-41 | `test_shop_floor_isolation.py` | OD-35 |
| F-43 | Voice notes | 11.8 | MISSING | "Post Audio" lane unbuilt | M12 | F-42 | AC-C12-6 | OD-35 |
| F-44 | Live voice calls | 11.8 | MISSING | — | M12 | F-42 | AC-C12-6 | **OD-37** |
| F-45 | Floating chat window; sender name, shop title / role, photo | 11.8 | MISSING | — | M12 | F-42 | browser journey | — |
| F-46 | Customer controls (accept, mute, block, report, end); consent indicators; permission before contact | 11.8 | MISSING | — | M12 | F-42 | AC-C12-3, AC-C12-4 | OD-36 |
| F-47 | Secure attachments + malware scanning; retention; rate limits / anti-spam | 11.8 | MISSING (rate limits PARTIAL) | admission control only | M12 (+ unified quarantine M13) | F-42 | AC-C12-5, AC-C12-7 | OD-35, OD-24 |
| F-48 | Social Commerce: browse shops, products, media, catalogues, categories, offers | 11.9 | IMPLEMENTED (browse) / PARTIAL (categories, offers) | feed, search, storefronts | M11 | F-19 – F-21 | AC-C11-2 | — |
| F-49 | From a profile: enter shop, ask, basket, order, transaction | 11.9 | PARTIAL | inquiry; single-listing order | M11 | F-23, F-33 | AC-C11-2 | — |
| F-50 | Floating basket marker above a building with ≥ 1 discoverable shop | 11.10 | MISSING (3D) | 2D shop pins only | M11 | F-01, M6 | AC-C11-1 | — |
| F-51 | Popup with every eligible shop as a separate card; card → profile / catalogue | 11.10 | PARTIAL | `GET /insar/shops/by-building` | M11 | F-50 | AC-C11-1 | — |
| F-52 | Filters: shop category, product category, combined, area ("butchers in Kilimani"), street exploration, comparison | 11.10 | PARTIAL | shop category, radius, text | M11 | F-19, M11 areas | AC-C11-3 | — |
| F-53 | Ratings and reviews, verified vs unverified, moderation, disputes | 11.10 | PARTIAL | verified only | M11 (verified on cards) + M13 | F-26 | AC-C13-1, AC-C13-2 | **OD-38** |
| F-54 | Discovery exposes only permitted public fields | 11.10 | PARTIAL | uniform 404; PRIV-SHOP-04 open | M11 (defined M8) | F-16 | AC-C11-4 | OD-25 |
| F-55 | Platform responsibilities and integration rules (§13) | 11.11 | PARTIAL | session authority reused | M7 – M13; accepted M13 | all | AC-C13-3 | — |

**Not assigned: none. Dependencies not yet resolved:** the open decisions in the last column; the agreement document
itself (§0.2).

**F-01 … F-08 after WP-C7 (2026-12-04).** The "Status today" column above is the baseline of this plan (F-02
corrected). What WP-C7 built and tested ([§5.1](#51-wp-c7--implementation-record-2026-12-04); statuses are confirmed
by the runs in the [record](../commerce/wp-c7-acceptance-record.md)):

| ID | Baseline | After WP-C7 | Basis |
|---|---|---|---|
| F-01 | PARTIAL | IMPLEMENTED | `businesses`, `shops.business_id NOT NULL`, `shops.wsp_id`; AC-C7-1 |
| F-02 | PARTIAL (corrected) | IMPLEMENTED | shops of two owners' businesses in one building, listed separately; AC-C7-1, AC-C7-3 |
| F-03 | PARTIAL | IMPLEMENTED | one business, shops in two buildings; AC-C7-2 |
| F-04 | PARTIAL | IMPLEMENTED | business without shop, shop without point or building, excluded from discovery; AC-C7-4 |
| F-05 | MISSING | IMPLEMENTED | floor, unit, shop number, entrance, bounded wayfinding; `test_shop_location.py` |
| F-06 | PARTIAL | IMPLEMENTED | no building-ownership field; building changes reported for review, never applied; AC-C7-6 |
| F-07 | PARTIAL | IMPLEMENTED, with one stated limit | own keys enforced in the service and by unique indexes; a business without a registration reference has no key; AC-C7-5 |
| F-08 | PARTIAL | PARTIAL — the M7 part IMPLEMENTED | the Owner is the owner of the business / shop account, not of a building, and is the only role (owner-only control). Appointing or replacing the Manager and read-only access to financial records are the Owner's **agreed** authority (not open); their implementation, with Manager / Staff, is WP-C8 (M8) |

**F-08 … F-17 after M7 isolation and WP-C8 (note of 2026-12-07).** For these rows too the "Status today" column
is the baseline of 2026-12-04; in particular F-15's "MISSING — no RLS (asserted)" and F-16's "no service identities"
are no longer the state of the code (row-level security and five purpose roles exist since M7). This note assigns no
new per-feature status: what is implemented, what its tests show, and what waits for the Owner are in
[§6.1](#61-wp-c8--status-record-2026-12-07) and the acceptance record. Not delivered by WP-C8, by its own record:
members operating the M7 seller routes (F-09's operations, WP-C9 / WP-C10), non-empty duty-profile bundles (F-10,
OD-29), a production operation that requires approval and a PIN (F-11, OD-29), delegation (F-17's delegation part,
WP-C10).

---

## 13. Architecture and integration

### 13.1 Platform responsibilities (agreed)

| Component | Responsibility | Implication for the work packages |
|---|---|---|
| Weespas | user-facing platform, customer account, identity / session authority, notifications, navigation | Commerce keeps verifying Weespas tokens and introspecting sessions (exists); notifications and channel adapters live in Weespas (R) |
| Commerce | business and shop identity, outlets, memberships, roles, permissions, catalogues, orders, sales, operations | all of WP-C7 … C10 lives here |
| Twin City / building identity | canonical `wsp_id`, spatial building representation, association to shop locations | the WS2 reference bundle stays the association path; the 3D view draws markers from Commerce's public contract |
| WeeStock | controlled consumption of approved financial / source records | only through `pe-commerce-financial-record/1` (WP-C10) |
| Notification service | in-app, push, SMS, optional WhatsApp | one outbox consumer, adapters behind an interface (WP-C10) |
| Media / communications | product images, chat attachments, audio, live voice | Weespas media (exists) + scanning (WP-C12) + realtime service (WP-C12, R) |

### 13.2 Integration contracts

| # | Contract | Producer → consumer | Kind | Introduced |
|---|---|---|---|---|
| IC-1 | Weespas token (RS256, scope `commerce_trade`) + session introspection | Weespas → Commerce, realtime service | existing (A: reuse) | exists |
| IC-2 | Shop context: `shop_id` in the path, membership resolved at the server, transaction-local database context | Commerce internal | R | WP-C8 |
| IC-3 | Building association: `pe-identity-reference-bundle/1` (shops → twin, applied back) | Commerce ↔ twin | existing | exists; extended WP-C7 |
| IC-4 | Public discovery `pe-commerce-discovery/1` (published fields only) | Commerce → web client (2D, 3D, social) | R | WP-C11 |
| IC-5 | Financial record `pe-commerce-financial-record/1` (append-only, versioned) | Commerce → WeeStock | R (fields per OD-32) | WP-C10 |
| IC-6 | Outbox event `commerce.receipt.issued` (idempotency key = receipt id) | Commerce → Weespas notifications | R | WP-C10 |
| IC-7 | Channel adapters FCM / SMS / WhatsApp | Weespas → providers | R | WP-C10 |
| IC-8 | Realtime presence / prompt / chat / signalling API | realtime service ↔ clients; Commerce for permissions | R | WP-C12 |
| IC-9 | Media upload + scan verdict | Weespas media → realtime / Commerce | R | WP-C12, unified WP-C13 |
| IC-10 | eTIMS adapter (statutory invoice reference linked to a receipt) | Commerce → KRA (via adapter) | R, after OD-34 | WP-C10 (interface) |

Rules for all of them (A): reuse the existing session authority; pass authenticated identity and explicit shop
context; never infer authority from a building association; keep financial contracts explicit and versioned; keep
provider credentials and delivery logic behind adapters; keep chat / presence out of financial persistence; give every
cross-shop service its own least-privilege identity and an auditable purpose.

---

## 14. Privacy, tenant isolation and financial integrity

### 14.1 Requirements by package

| Requirement | Package | Existing record |
|---|---|---|
| Shop data private by default; cross-shop denial at API **and** database | WP-C8 | PRIV-SHOP-01, -02 (PASS, application level), PRIV-SHOP-06 (AWAITING APPROVAL → OD-27) *(record of 2026-12-04; database enforcement is built since M7 on the Owner-approved OD-27 direction — the status of the PRIV-SHOP-06 row itself is kept in `docs/privacy/privacy-traceability.md`)* |
| Financial delegates | WP-C10 | PRIV-SHOP-05 (FUTURE) |
| Published fields of a listed shop (credit profile) | WP-C11 if wanted | PRIV-SHOP-04 (AWAITING APPROVAL, OD-25) |
| Viewer phone to shop owner on follow | WP-C12 (presence / contact rules) | PRIV-SHOP-07 (PARTIAL, OD-25) |
| Retention of orders, receipts (7 y), shop data, viewer events (90 d), chat / audio / call metadata | WP-C10, WP-C12 | R-06 … R-08 (recommended, OD-24); chat retention OD-35 |
| Exceptional (support) access to shop finances | WP-C10, WP-C13 | OD-23 |
| DPIA for the shop floor | WP-C12 | 06 (M12 DPIA) |

### 14.2 Published (public) fields — defined in WP-C8, used from WP-C11

Shop location: `shop_id`, `business_id`, trading name, shop category, published description, published media,
building `wsp_id` (when linked), floor / unit / entrance once published, opening hours, verified rating summary.
Product: published name, description, media, category, variant names, public price, availability as in / out of stock
(never the quantity). **Never public:** stock quantities, supplier data and prices, sales and finance figures, staff
and membership data, customer records, conversations, presence entries, registration references.

### 14.3 Financial integrity

Append-only records at the database for every role but the migrator (WP-C10); corrections only as linked records;
Owner read-only; Manager cannot delete or rewrite; delegation bounded, expiring, revocable, audited; WeeStock reads the
contract only. WeeStock's own protected fields are taken from WeeStock's authoritative records (OD-32) — not assumed.

---

## 15. Acceptance and verification strategy

- **With the milestone.** Each work package's acceptance criteria are rows of [acceptance register §11](engineering-acceptance-register.md#11-commerce-workstream-m7--m13--planned-acceptance)
  and are judged with the milestone, using only PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED.
- **Both databases.** Every Commerce test runs on SQLite and on PostgreSQL as `commerce_app` (existing
  `ci/test-backend.sh commerce`); database-level isolation and append-only tests are PostgreSQL-only and must not skip
  (`ci/pytest_pe_guard.py`).
- **Floors only rise.** `ci/baselines/test-floors.json` commerce / commerce-postgres floors are raised with each
  package; no existing assertion is weakened (the one deliberate replacement is named in WP-C8).
- **Headless browsers.** Every journey (seller console, social, Twin City markers, shop floor) runs headless in CI.
- **Cross-service.** Each package extends the existing cross-service suites rather than adding a framework; WP-C13
  adds the end-to-end Commerce journey.
- **Evidence.** Suite reports, cross-service reports and contract documents, filed like the twin's (acceptance register).

---

## 16. Open owner decisions

Full entries (what is agreed, what is open, why it matters, latest safe point, options, recommendation) are in the
[owner-decision register, Update — Commerce workstream M7 – M13](m5-2/owner-decision-register.md#update--commerce-workstream-m7--m13-2026-12-04).
Summary:

| ID | Decision | Affects | Latest safe point | Proceeds meanwhile |
|---|---|---|---|---|
| OD-27 | Database tenant-isolation mechanism for Commerce (the PRIV-SHOP-06 question, until now parked under OD-22) *(row of 2026-12-04; **direction approved by the Owner and implemented in M7** — reconciliation below)* | WP-C8 | end of M7 | WP-C7; isolation spike |
| OD-28 | `commerce_app` grants after isolation; cross-shop service identities and purposes *(row of 2026-12-04; **direction approved by the Owner and implemented in M7** — reconciliation below)* | WP-C8 | end of M7 | WP-C7 |
| OD-29 | Detailed permission catalogue Owner / Manager / Staff (and profiles) — **OPEN**; *2026-12-07:* engineering delivered a proposal (generated, marked NOT POLICY, loaded by nothing); it is not approved | WP-C8 – C12 | start of M8 | engine + minimal catalogue (the safe minimum, in force) *(row of 2026-12-04 / 07 — **DECIDED by the Project Owner, 8 December 2026**; see the reconciliations of 2026-12-15 and 2026-12-17 below)* |
| OD-30 | ~~Manager appointment / removal authority~~ *(corrected 2026-12-04: the authority is **established** — the business Owner appoints or replaces the Manager, and reads financial records read-only; it is not open)*. Open: the detailed governance rules, and who may grant which permission | WP-C8 | start of M8 | Owner-only appointment |
| OD-31 | Delegation caps, transaction limits, shifts, extra approvals | WP-C10 | start of M10 | mechanism without caps beyond scope, time and the Manager's authority |
| OD-32 | WeeStock protected source records and immutable fields | WP-C10 | start of M10 | receipts + order events stay append-only |
| OD-33 | Receipt channel precedence, retry and fallback | WP-C10 | start of M10 | in-app always; others off |
| OD-34 | eTIMS applicability, onboarding, invoice-reference integration (legal + tax advice) | WP-C10 (go-live), WP-C13 | start of M10 for the design; go-live after advice | receipt labelled "not a tax invoice"; adapter interface only |
| OD-35 | Prompt expiry details (offline, queue, audit without content); opened-chat retention | WP-C12 | start of M12 | no offline queue; minimal audit |
| OD-36 | Presence visibility and staff contact permissions | WP-C12 | start of M12 | presence off by default for the customer |
| OD-37 | Voice-call lifecycle, consent, recording (if any), retention, abuse controls | WP-C12 | start of M12 | no recording |
| OD-38 | Review eligibility, moderation, verification, rankings, disputes | WP-C13 (cards from WP-C11) | start of M13 | verified reviews only (as today) *(2026-12-17: the M11 scope is decided by Owner direction of 2026-12-16; the M13 part stays open — reconciliation below)* |
| OD-39 | Relation of this workstream to M14 "Neighbourhood and Commerce Intelligence" | M11, M14 | before M11 | M14 unchanged *(row of 2026-12-04 — **DECIDED, option A (Owner direction, 2026-12-16)**; see the reconciliation of 2026-12-17 below)* |

*Update 2026-12-04.* OD-27 and OD-28 are **still open**. The M7 isolation spike is delivered
([`docs/commerce/isolation-options.md`](../commerce/isolation-options.md)); the register entries now carry its findings
and the exact decisions requested of the owner. Nothing was selected.

*Reconciliation 2026-12-06 (supersedes the status in the paragraph above and in the two table rows; both are kept as
the history of 2026-12-04).* The **direction** of OD-27 and OD-28 was approved by the Project Owner on 2026-12-05 and
restated in the M7 security-hardening assignment of 2026-12-06: PostgreSQL row-level security for private Commerce
data with application authorisation and scoped repositories kept, fail closed, buyers keep access to their own
records, cross-shop access only through explicitly authorised purposes, no general bypass for `commerce_app`. It is
implemented (M7; [`docs/commerce/tenant-isolation.md`](../commerce/tenant-isolation.md)) and WP-C8 builds on it. The
implementation details the Owner did not separately rule on are listed in the register entries. Still open for
WP-C8: **OD-29** (the detailed permission grid) and the **details of OD-30**.

*Precision added 2026-12-07.* "Approved … on 2026-12-05" above is the date of the earliest written record available
to engineering — the Project Owner's M7 engineering-hardening assignment of 2026-12-05, which already speaks of "the
Owner-approved OD-27/OD-28 tenant-isolation design". No separate approval document with its own date is in the
repository; the approval is therefore dated "on or before 2026-12-05", and no other date is asserted. The open
details of OD-30 are: how many Managers; whether a Manager may appoint a Manager; removal notice and hand-over; what
happens to grants after a removal; who accepts a shop-building review (today, unchanged: the Owner-designated
reviewer of M7). WP-C8 was built on the safe minimum for each ([§6.1](#61-wp-c8--status-record-2026-12-07)).

*Reconciliation 2026-12-15 (supersedes, for OD-29 and OD-30, the status in the table rows above, in the notes of
2026-12-06 / 07 and in §6.1 / §7.1; all are kept as the history of their dates).* The Project Owner **decided OD-29
and OD-30 on 8 December 2026** (recorded in the owner-decision register,
[Update — 2026-12-15](m5-2/owner-decision-register.md#update--2026-12-15-od-29-and-od-30-decided-by-the-project-owner-8-december-2026-od-40--od-45-opened-for-m17)).
**OD-29:** predefined, Owner-approved Staff duty profiles; default deny; Staff hold only the approved permissions of
their profile; Managers assign only approved profiles within their scope; Staff grant nothing; no permission is
invented. **OD-30:** the Owner alone appoints and removes Managers; Managers invite, deactivate, remove and assign
approved duty profiles to Staff within their scope; a Manager never appoints or removes a Manager and never grants
beyond their own permissions and scope. They are not open and are not re-asked. **One item remains the Owner's:**
the per-operation content of each approved duty profile — no Owner-approved record of it is in the repository (the
generated grid proposal is still NOT POLICY), so every profile bundle stays empty (default deny) until it is
approved. Still on their recorded safe minimums, not addressed by the decision: the number of Managers per scope,
removal notice and hand-over, the fate of a removed Manager's grants, and who accepts a shop-building review.
**OD-31 … OD-34** remain open (WP-C10, §8.1).

*Reconciliation 2026-12-17 (supersedes, for OD-39 and for the M11 scope of OD-25 and OD-38, the status in the table
rows above; the rows are kept as the history of 2026-12-04. This paragraph quotes the owner-decision register and
records nothing the register does not).* From the register's
[Update — 2026-12-16: M11 Owner directions recorded](m5-2/owner-decision-register.md#update--2026-12-16-m11-owner-directions-recorded-assignment-of-2026-12-16-phase-0c),
which records them as "Owner directions given in that assignment, dated 2026-12-16" with "no signature, signed Owner
decision … or earlier approval date":

- **OD-39** — "**Option A adopted.** WP-C11 owns discovery of PE's **own** Commerce businesses and shop locations
  through the public discovery contract (`pe-commerce-discovery/1`). M14 owns **third-party** place and service
  discovery under its own source licensing." Status there: "**DECIDED (Owner direction, 2026-12-16)**".
- **OD-25 / PRIV-SHOP-04 (M11 scope)** — public discovery "never exposes WeeStock credit profiles, credit limits or
  status, outstanding balances or exposure, private financial figures, or any non-public financial / credit
  information". Status there: "**DECIDED for M11 / WP-C11 (Owner direction, 2026-12-16)**; the wider OD-25 questions
  (contact disclosure) remain as recorded".
- **OD-38 (M11 scope)** — "M11 / WP-C11 shows **existing genuine verified ratings** only". Status there: "**DECIDED
  for M11 (Owner direction, 2026-12-16)**; unverified content / moderation / ranking / disputes remain **open** for
  M13".
- **OD-29 / OD-30** — "Unchanged (decided 2026-12-08)." The per-operation content of each duty profile is still the
  Owner's (reconciliation of 2026-12-15 above).

Still open in the register on 2026-12-17: OD-31 … OD-34; OD-35, OD-36, OD-37 (WP-C12 — built on their interims, see
the register's [Update — 2026-12-17](m5-2/owner-decision-register.md#update--2026-12-17-two-data-pathways-m13m23-integration-open-decision-records));
the contact-disclosure part of OD-25; the M13 part of OD-38; OD-24.

Already open and referenced, not re-decided: OD-21 (ADC in M13), OD-22 (privacy policy status; its Commerce
scheduling gap is answered for Commerce by this plan), OD-23 (exceptional access), OD-24 (retention), OD-25 (contact
disclosure, PRIV-SHOP-04 / -07 — *2026-12-17: PRIV-SHOP-04 is decided for the M11 scope, see the reconciliation
above; contact disclosure, PRIV-SHOP-07, stays open*), OD-26 b (other notification channels).

---

## 17. What does not change, and relation to M14 and M16

- **Milestone objectives, numbering and acceptance criteria of M7 – M13 are unchanged**; Commerce is an added work
  package in each, judged with the milestone. No milestone was renumbered or created.
- **M14 "Neighbourhood and Commerce Intelligence"** (07 §2: "Business/service locations linked to buildings;
  licence-filtered places") keeps its scope. Its first output overlaps WP-C7's shop-location ↔ building association;
  this plan treats WP-C7 as delivering Commerce's **own** shops and M14 as neighbourhood intelligence over
  **third-party** places (DS-COM-001, licence-filtered), consuming WP-C11's public discovery contract. Recorded for
  owner confirmation as **OD-39**; nothing is moved out of M14 meanwhile.
- **M18 – M23** *(added 2026-12-17)*: the programme continues after M17 with six further milestones in which
  Commerce capabilities are extended ([product roadmap](../product/roadmap-m13-m23.md)). They add no work package to
  M7 – M13 and change nothing above.
- **M16** keeps "gateway wiring (incl. commerce)" and production hardening.
- The trading layer's locked decisions ([`weespas_trade_architecture.md`](../../weespas_trade_architecture.md) §11)
  remain in force: no wallet / zero float, the 3 % settlement model, the existing feed and boost rules.
- D-1 … D-4, the M4 / M5.1 imports and the M6 outputs are not touched by Commerce.

### Risks

| Risk | Effect | Mitigation |
|---|---|---|
| Agreement text not in the repository | plan and agreement could differ | owner adds the agreement; §0.2 rule: the agreement wins |
| Isolation retrofit on a live schema (RLS on every shop table) | regressions, performance | decision and spike in M7, implementation with the full suite on PostgreSQL in M8 |
| Real-time stack (presence, calls) is new infrastructure | cost, operations | separate service, DPIA, conservative defaults (OD-35 – 37) |
| Provider prices and policies change (SMS, WhatsApp) | cost | re-check before procurement (agreement figures are snapshots) |
| eTIMS obligations misunderstood | legal exposure | no legal rule encoded before OD-34's advice |
| Milestones M8 – M10 have no functional link to Commerce | parallel work competes for capacity | bounded packages; the milestone's own objective keeps priority in scheduling, not in acceptance |
