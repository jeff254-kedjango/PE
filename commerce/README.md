# commerce — neighbour commerce (the trading layer's marketplace)

A social, proximity-native marketplace in which a seller is found because they are next door:
- shops, listings and POS stock;
- a proximity feed, search, trending and flash-sale grids;
- engagement, reviews and receipts;
- a settlement ledger.

It has its own PostgreSQL + PostGIS database and its own port (:8003), and it verifies Weespas-minted RS256 tokens with
the public key only. Design: [`../weespas_trade_architecture.md`](../weespas_trade_architecture.md) (§6–§8, the
locked decisions). Project overview: [`../README.md`](../README.md).

**Development plan.** Commerce's next development is planned as one work package in each milestone M7 – M13 (owner
directive 2026-12-04): [15 — Commerce development plan](../docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md)
(what each milestone builds, its acceptance criteria and tests, the decisions OD-27 … OD-39 — the direction of OD-27 / OD-28 and the Owner's authority in OD-30 are settled, the others open). The status table
below is the implementation as it stands; the plan's §3 maps it to the agreed product direction.

**M7 — WP-C7, Commerce identity foundation (implemented 2026-12-04).** Building, business and shop location are three
identities: [what was built and how it was verified](../docs/commerce/wp-c7-acceptance-record.md). M8 – M13 (roles and
permissions, database tenant isolation, operations, money, discovery, shop floor, reputation) are **not** implemented.
The tenant-isolation mechanism is still the owner's decision (OD-27 / OD-28):
[isolation design spike — evidence and options](../docs/commerce/isolation-options.md).
*(The paragraph above is the state of 2026-12-04, kept as history; it is superseded by the next one.)*

**M8 — WP-C8, shop governance, permissions and tenant isolation (backend + database; implemented 2026-12-06, not
accepted by the owner).** Memberships (Manager / Staff with a duty profile; the Owner stays
`businesses.owner_user_uuid`), invitations accepted only by the invited Weespas person, the permission engine with a
catalogue in nine areas and a declared permission on every route, in-app approvals, an append-only decision log, and
row-level security derived from the verified principal's memberships in force:
[what is built, the API and the safe-minimum choices](../docs/commerce/shop-governance.md) ·
[acceptance record](../docs/commerce/wp-c8-acceptance-record.md) ·
[generated permission catalogue](../docs/commerce/permission-catalogue.md) ·
[proposed grid for the owner (OD-29) — not policy](../docs/commerce/permission-grid-proposal.md).
The paragraph above predates it: database tenant isolation (OD-27 / OD-28) is in force since M7
([tenant-isolation.md](../docs/commerce/tenant-isolation.md)); roles and permissions are WP-C8; **not** implemented
are M9 – M13 (operations by members, money, delegation, discovery, shop floor, reputation).

Four things, kept apart (2026-12-07): **implemented** — the above, under the **safe minimum** (Owner: governance;
Manager: operations within the scope of the membership; Staff: the duty profile, every bundle empty; nothing financial
delegable). **Tested** by engineering, not accepted by the Owner — AC-C8-1, -2, -4, -5, -6, -8 PASS; AC-C8-7 PASS for
the mechanism only (a probe route under a test-only grid: no production route is approval-required under the safe
minimum); AC-C8-3 NOT VERIFIED as written. **Proposed, not in force** — the permission-grid proposal (a proposal for
the Owner, loaded by nothing). **Unresolved Owner decisions** — OD-29 (the grid) and the details of OD-30 (Manager
count, Manager-appoints-Manager, removal notice and hand-over, grants after removal, who accepts a building review).
Settled and not re-asked: the direction of OD-27 / OD-28; the business Owner may appoint or replace the Manager and
reads financial records read-only. Known open defect: a signed-in visitor's heartbeat reusing another signed-in
visitor's `session_id` answers 500 on PostgreSQL (acceptance record §4).

## Status

| Area | State |
|---|---|
| Proximity feed, search, trending rail, Quick Buys, Flash Sales (`routers/feed.py`, `search.py`, `trending.py`, `quick_buys.py`, `flash_sales.py`) | **Implemented and verified** (suite below) |
| Seller write path: shops, listings, POS stock, bulk CSV with no cross-tenant existence oracle (`routers/sellers.py`); shop ranking and live viewers (`shop_ranking.py`, `shop_views.py`) | **Implemented and verified** |
| Engagement, reviews gated on a settled order, read-only receipts (`engagement.py`, `reviews.py`, `receipts.py`) | **Implemented and verified** |
| Settlement and orders (`orders.py`) | **Partially implemented**: the ledger and state machine are in place, with append-only `order_events` / `receipts` and a Redis denylist that fails closed; the payment rail is a **stub** (no live M-Pesa) |
| WeesStock discovery and analytics (`weesstock.py`) | **Implemented** as discovery and analytics only: nothing transacts |
| Authentication | every protected request checks the Weespas session authority (`POST /internal/auth/introspect`, `SECURITY.md` §11.12); 503 when it is unreachable or not configured. In production the service refuses to start without its JWT public key |
| Database roles | `commerce_owner` / `commerce_migrator` / `commerce_app` (DML only, bound by row-level security; `ops/README.md`) and, since M7, five purpose roles for cross-shop operations (`commerce_sweeper`, `commerce_references`, `commerce_staff`, `commerce_ranking`, `commerce_weesstock`); schema changed only by `python -m PE.commerce.scripts.db_migrate` (credential `COMMERCE_MIGRATION_DATABASE_URL`); verify-only start-up in production |
| Shop governance (M8 / WP-C8: `routers/governance.py`, `core/permissions.py`, `core/shop_context.py`, `services/memberships.py`, `services/authorisation.py`, `services/attribution.py`, `models/governance.py`, `core/rls_governance.py`) | **Implemented and tested** (2026-12-06, backend + database): memberships and invitations, the permission engine (allowed / denied / approval-required) with the **safe-minimum** policy, approvals, the decision log, policies and guards for the five new tables, a purpose record for every cross-shop service operation. **Not implemented:** the seller-console screens *(as of the backend work of 2026-12-06; team screens have since been added in `weespas-frontend` — `BusinessTeamPage`, `ShopTeamPage` — and are verified by the frontend workstream, not by the WP-C8 acceptance record)*; members operating the M7 seller routes (WP-C9 / WP-C10); financial delegation (WP-C10); an Owner-approved grid (OD-29) |
| Core shop operations (M9 / WP-C9: `routers/branches.py`, `catalogue.py`, `inventory.py`, `baskets.py`; `services/branches.py`, `catalogue_items.py`, `offers.py`, `pricing.py`, `inventory.py`, `baskets.py`, `shop_orders.py`; `models/operations.py`; `core/opening_hours.py`, `core/rls_operations.py`) | **Implemented and tested** (2026-12-07, backend + database; engineering record, not an Owner acceptance): per-branch profile, settings, opening hours and exceptions with a timezone-aware "open now"; catalogue items (the existing listing) with a product / service taxonomy, variants priced and stocked per variant, and a draft → published → withdrawn workflow (a draft is in no public response, and no row for PostgreSQL either); offers (one reduction per line, never stacked); an **append-only inventory ledger** for every stock change, adjustments, suppliers (private, per business) and atomic transfers between branches of one business; baskets (one active per customer per shop) → **shop orders** (many lines, price snapshot, fulfilment states, cancellation with reason and person). A shop order is **not money** — payment, receipts and financial records are WP-C10; the legacy single-listing orders and the 3 % settlement are unchanged. Every operation declares a WP-C8 permission; **policy in force: the safe minimum — Staff are refused every M9 operation until the Owner approves a grid (OD-29)**. Contract: [`../docs/commerce/shop-operations.md`](../docs/commerce/shop-operations.md); evidence: [`../docs/commerce/wp-c9-acceptance-record.md`](../docs/commerce/wp-c9-acceptance-record.md) |
| Business / shop-location identity (M7, `routers/businesses.py`, `services/businesses.py`, `models/business.py`) | **Implemented and verified** (2026-12-04): `businesses` (`business_id`), every shop in exactly one business, shop-location details, shops without a point, duplicate rules by the entity's own key, owner-only control, building changes reported for review. **Not implemented:** Manager / Staff roles (M8), database-level isolation between shops (M8, mechanism undecided) *(state of 2026-12-04; since then both are built — database isolation in M7 on the Owner-approved direction, Manager / Staff memberships in M8: the rows above and the bullet "Tenant isolation at the database" below)* |

## Building, business, shop location (M7)

| Entity | Identifier | Owned by | In commerce |
|---|---|---|---|
| Building | `wsp_id` | the twin's identity registry | a reference on the shop (`shops.wsp_id`), written only by applying a twin result — never from a request |
| Business | `business_id` = `businesses.id` | commerce | the commercial entity; owner = one Weespas account (`owner_user_uuid`), trading name, optional legal name and registration reference |
| Shop location | `shop_id` = `shops.id` | commerce | one outlet of exactly one business (`shops.business_id NOT NULL`); optional floor, unit, shop number, entrance, wayfinding; a point, or none yet (`location_status` `mapped` / `unmapped`) |

- One building may hold many shops of many businesses; one business may have shops in many buildings; a business may
  have no shop; a shop may have no building and no point. A shop without a point is in no building, is not listed by
  building discovery and cannot hold listings (a listing carries its shop's position).
- **Being in a building is not owning it.** Commerce has no building-ownership field. The Owner here is the owner of
  the business / shop account. Roles other than the owner do not exist yet (M8) *(written 2026-12-04; Manager and
  Staff memberships exist since WP-C8 — they hold no building or business ownership either)*.
- **Duplicates are decided on the entity's own key**: a business by (owner, registration reference — compared as
  letters and digits only); a shop location by (business, building, floor, unit) once it is linked to a building and
  states a floor or a unit. `wsp_id` alone is never unique: two shops in one building are two shops. A business
  registered **without** a registration reference has no key to compare, so two such businesses of one owner are not
  recognised as duplicates.
- **Private to the business owner:** registration reference, legal name, the owner's user id. No response to anybody
  else has a field for them. Public: `business_id`, `shop_id`, the shop's name and category, and — only in building
  discovery, which lists linked shops — its floor, unit, shop number, entrance and wayfinding text.
- **A building event never moves a shop or merges businesses.** When the registry merges, splits or retires a
  building, `building_references apply` does not point the shop at another building: it reports the change
  (`review_required`, `building_changes` in its summary; a row in `shop_building_reviews`) and a named person — since
  2026-12-05 only an Owner-designated, Weespas-verified reviewer (see "Who may accept a building review" below) — accepts
  it for that one shop (`building_references reviews` / `accept REVIEW_ID --actor …`). A shop whose building simply
  ended becomes explicitly not linked and is reported too. No path touches `shops.business_id`.
- **A twin result is applied to the shop state it was exported for** (hardening of 2026-12-05). Every exported
  reference names the shop's location state — `source_state`: `mapped:<n>` / `unmapped:<n>`, `n` =
  `shops.location_revision`, which the **database** raises on every change of the point (a trigger; PostgreSQL: a
  registered guard, so a production start-up refuses a database without it). The twin echoes it with the `action`.
  `apply` refuses an inconsistent **document** whole before writing anything (an outcome that does not answer its
  action — e.g. `unlinked` for a `link` —, an entry without its `source_state`, a wrong entry count, a bad hash,
  another source, a dry run). An **entry** whose state is no longer the shop's — the owner moved, placed or removed the
  point after the export — is stale: it is refused for that one shop (nothing changes; listed under `skipped_stale`)
  while the current entries apply; the release is then `partial` (exit 3), never an unqualified success. So an unlink answer only ever reaches a shop that has no point now, in the exported
  revision, and an old result cannot undo a newer association. The shop's row is locked while a result is applied and
  while its owner edits the location. A document hash proves integrity, not currency — and neither authenticates the
  twin: the result file is not signed; its handling stays an operator responsibility.
- Every identity write appends a row to `business_identity_events` (who, what, when); the runtime role cannot update
  or delete it. For the operator tools the "who" is honest about what it is: `actor` is the label the operator typed
  (`--actor`, required, **not verified**), and `detail.recorded_by` holds what the system verified — the database
  login the tool connected as and the operating-system account — supporting evidence, not a person.
- **Who may accept a building review (OD-30 direction, 2026-12-05):** only a reviewer the Project Owner designated
  (`building_references designate-reviewer` / `withdraw-reviewer`, migration credential only; append-only
  `building_reviewer_designations`; nobody by default), identified by the subject Weespas verified from the
  operator's own Commerce token (`accept REVIEW_ID --actor … --token-file FILE`). Refusals are recorded. No role
  (staff, admin) grants it.
- **Release outcome of `apply`:** `status: complete` → exit 0; `status: partial` (a stale entry was NOT applied) →
  exit 3, run another round; refused → exit 2.
- **Tenant isolation at the database (OD-27 / OD-28):** every table has row-level security; each request's
  transactions carry the verified principal; cross-shop purposes run on their own roles
  (`COMMERCE_SWEEPER_DATABASE_URL`, `COMMERCE_REFERENCES_DATABASE_URL`, `COMMERCE_STAFF_DATABASE_URL`,
  `COMMERCE_RANKING_DATABASE_URL`, `COMMERCE_WEESSTOCK_DATABASE_URL`; refused in production when unset).
  [docs/commerce/tenant-isolation.md](../docs/commerce/tenant-isolation.md).

Routes (all through the Weespas session authority; the business routes need the owner's `create:trades` token and
answer another owner's business exactly like one that does not exist — 404):

| Route | Purpose |
|---|---|
| `POST /api/v1/businesses` | register a business; 409 `business-duplicate` |
| `GET /api/v1/businesses` | the caller's own businesses (how the owner of a migrated business learns its `business_id`) |
| `GET /api/v1/businesses/{id}` | the private record, owner only |
| `GET /api/v1/businesses/{id}/shops` | its shop locations, each with its own `shop_id`, including unmapped ones |
| `PATCH /api/v1/shops/{id}/location` | floor, unit, shop number, entrance, wayfinding; place, move or remove the point. A new point clears the building association to "unchecked" until the next reference round; 409 `shop-location-duplicate`, `shop-has-listings` |
| `POST /api/v1/shops` (existing) | now also takes `business_id` (the caller's own; default: the caller's initial business), the location details, and no point |
| `POST /api/v1/shops/by-building` (existing) | every linked shop of the buildings as a separate item with `business_id` and `shop_id` and its location details; Weespas `GET /api/v1/insar/shops/by-building` passes them through |

**Upgrading an existing database** (`python -m PE.commerce.scripts.db_migrate apply`, as before): one initial business
is created for every existing seller (trading name = the storefront name; legal name and registration reference left
empty) and every existing shop joins its seller's; no shop row is created, deleted or re-keyed and the `shops` table
keeps its name. Run the migration, then restart the service: the previous release cannot create shops once
`business_id` is `NOT NULL`. The migration needs PostgreSQL 13 or later (`gen_random_uuid()`).

Outstanding within Commerce:
- the live payment rail and its provider integration;
- linking shops to permanent `wsp:` building identities (M5.2 Workstream 2): implemented (*the statement that stood
  here until 2026-12-04 — "not yet run against a twin or on PostgreSQL (SQLite tests only)" — was out of date: the
  suite runs on PostgreSQL as `commerce_app`, and `dev/e2e/ws2_identity_e2e.py` runs it against a real twin; both are
  recorded in the M7 record above*). A shop keeps its own id — a shop id is a reference
  to a building, never an identity. `python -m PE.commerce.scripts.building_references export --out BUNDLE.json`
  writes one reference per shop (id + stored point, mode 0600); the twin's worker resolves it; `… apply RESULT.json`
  stores `shops.wsp_id` / `building_identity_status` in one transaction. Unresolved, ambiguous and conflicting
  shops stay explicitly not linked (nothing is guessed). Reads: `POST /api/v1/shops/by-building`,
  `GET /api/v1/shops/{id}/building`, and `wsp_id` on `/shops/by-property` (`services/building_identity.py`).
  The three new `shops` columns need `db_migrate apply` before a verify-mode start-up.

## Interfaces and dependencies

- **Weespas:** issues the `commerce_trade` RS256 tokens and is the session authority (`PE_COMMERCE_INTROSPECTION_SECRET`).
- **PostgreSQL + PostGIS:** the durable graph.
- **Redis:** the denylist; money actions fail closed without it.
- **Frontend:** `weespas-frontend` (`/trade`, `/trade/sell`).

## Run and test locally

```bash
dev/commerce-backend.sh          # :8003 (venv commerce/.venv; settings from commerce/.env)
dev/commerce-sweeper.sh          # negotiation expiry (a separate process, not Celery)
ci/test-backend.sh commerce      # SQLite pass + PostgreSQL / PostGIS pass as commerce_app; floors: ci/baselines/test-floors.json
python -m PE.commerce.scripts.permission_docs          # regenerate docs/commerce/permission-*.md|json (--check in the suite)
node commerce/e2e/run_all.js     # live checks against a running stack (commerce/e2e/README.md)
```

## Limitations

- The payment rail is a stub, so no real money moves.
- **Privacy (platform policy, `../docs/privacy/`).** A shop's orders, receipts and settlement are readable only by
  the parties; one owner never reads another's shop; staff and administrators have no route to a shop's finances;
  a shop is listed on WeStock only by its owner's switch (default off) — all enforced in the application and tested.
  Not implemented: financial delegates and shop managers (resource-level grants); database-level isolation between
  shops (one runtime role reads every shop's rows — measured in the M7 spike; the mechanism is OD-27, undecided).
  *(That sentence is the state of 2026-12-04. Now: database-level isolation between shops is in force since M7 on the
  Owner-approved OD-27 / OD-28 direction; Manager / Staff memberships exist since M8 but do not yet operate the seller
  routes; financial delegates are still not implemented — WP-C10.)* Awaiting the owner: which figures a WeStock listing publishes,
  and an explicit viewer setting for sharing a phone number with a shop (today: following the shop). See
  [`privacy-traceability.md`](../docs/privacy/privacy-traceability.md) PRIV-SHOP-01 … 07.
- The demo seeders (`dev/commerce-*-demo.sh`) fabricate synthetic sellers and are double-gated off in production.
- One owner with several businesses still has ONE seller account behind them: the seller-scoped views (storefront,
  orders, credit profile) span that owner's businesses. Scoping them by business or shop is M8 – M10.
- The web client has not been checked against a shop without coordinates (`lat` / `lng` null in `ShopOut`).
- Commerce does no matching or identity resolution, so the project's deferred real-world evaluation phase does not
  apply to it. Engineering performance targets are listed in the project's acceptance register.
