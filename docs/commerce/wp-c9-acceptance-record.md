# WP-C9 — core shop operations: acceptance record (engineering)

> **2026-12-07. Engineering record — not an acceptance by the Project Owner. The work is uncommitted**, on `fa1fc89`
> (`main`). Backend and database only; the seller-console and customer screens are the frontend workstream's, built
> against [shop-operations.md](shop-operations.md) (the HTTP contract and the design). Work package: plan 15 §7
> (F-18 … F-25, AC-C9-1 … AC-C9-6). Statuses use only PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED; PASS only with
> an executed test of this record. Evidence directory: `~/.local/share/pe-evidence/m9-sfa1fc89/m9-commerce/` — one
> log per run (the exact command, the working directory, the exit code, pytest's summary line) and the JUnit XML of
> the two full runs.

## 0. Status at a glance — four things kept apart

| Kind | What it covers here | Where |
|---|---|---|
| **Implemented behaviour** | per-branch profile, settings, opening hours and exceptions with a timezone-aware "open now / next change"; the catalogue workflow draft → published → withdrawn on the existing listing; a product / service taxonomy; variants priced and stocked per variant; offers (one reduction per line); the append-only inventory ledger, adjustments, suppliers, atomic transfers between branches of one business; baskets → multi-line **shop orders** with a fulfilment state machine and cancellations; assisted baskets and order notes; row-level security and guards on every new table | [shop-operations.md](shop-operations.md); §2 |
| **Passing test evidence** (engineering; not an Owner acceptance) | AC-C9-1, -2, -3, -4: PASS. AC-C9-5: PASS for the **production safe minimum** (Staff refused every M9 operation) and for the **engine** (allowed under a test-only grid). AC-C9-6: PASS for every M9 response and for `GET /me/saves`; pre-existing public fields outside plan §14.2 are unchanged and stay as WP-C8 recorded them (AC-C8-3 NOT VERIFIED as written) | §1, §3, §5 |
| **Proposed policy — awaiting the Owner, not in force** | the regenerated permission-grid **proposal** (`permission-grid-proposal.md` / `.json`) now carries cells for the M9 operations. It is marked NOT POLICY, names no approval and is refused by the loader. It is a proposal; it is not "the grid" | OD-29; §4 |
| **Unresolved Owner decisions** | **OD-29** — until it is approved, **no Staff member can run any M9 operation in production** (every duty-profile bundle is empty); the **details of OD-30** (unchanged); whether the public fields outside §14.2 — the pre-existing ones and the new M9 ones of §5 — stay public; the engineering choices of §6 are open to review | §4, §5, §6 |

Not built here, by the work package's exclusions (M10 / WP-C10): payment capture, new rails, financial records or
ledgers, refunds and reversals, financial delegation, receipts for shop orders and the notification outbox, WeeStock
financial contracts, eTIMS / tax invoices. A shop order carries `financial_state: "none"`.

## 1. Acceptance criteria

| Criterion | Status | Implementation | Tests (all in `commerce/tests/`) |
|---|---|---|---|
| **AC-C9-1** Two branches of one business keep separate staff, stock, hours and fulfilment; a transfer moves stock between them with two ledger rows and the person recorded | **PASS** | every branch record is keyed by its own `shop_id` (`models/operations.py`; `services/branches.py`); memberships scope a person to one shop (WP-C8); `services/inventory.py::transfer` — one transaction, `stock_transfers` + two `inventory_ledger` rows sharing `reference_id` and `actor_user_uuid`; database: `stock_transfers_guard`, `inventory_ledger_guard` | `test_branches.py::test_ac_c9_1_two_branches_keep_separate_staff_stock_hours_and_fulfilment`, `::test_ac_c9_1_a_transfer_creates_two_linked_ledger_rows_with_the_responsible_person`, `::test_a_transfer_is_idempotent_atomic_and_never_goes_negative`, `::test_a_transfer_is_refused_across_businesses_and_outside_the_callers_scope`, `::test_a_profile_edit_never_alters_the_building_association`; `test_opening_hours.py` (branch independence); `test_operations_isolation_postgres.py::test_a_transfer_is_atomic_a_failure_in_its_second_half_leaves_nothing`; `test_operations_concurrency_postgres.py::test_concurrent_transfers_never_deadlock_never_go_negative_and_conserve_stock` |
| **AC-C9-2** A product with ≥ 3 variants is priced and stocked per variant; a sold variant decrements its own stock only; overselling refused | **PASS** | `listing_variants` (own `price_cents`, `stock_qty`, CHECK ≥ 0); `services/catalogue_items.py`; `services/inventory.py::change_units` (one conditional statement per unit); `services/shop_orders.py::checkout` | `test_catalogue_variants.py::test_ac_c9_2_a_product_with_variants_is_priced_and_stocked_per_variant`, `::test_ac_c9_2_a_sold_variant_decrements_its_own_stock_only`, `::test_ac_c9_2_overselling_a_variant_is_refused`; `test_basket_orders.py::test_overselling_is_refused_and_nothing_of_the_checkout_stays`; real concurrency: `test_operations_concurrency_postgres.py::test_overselling_is_impossible_under_concurrency`, `::test_a_variant_is_never_oversold_and_the_other_variants_are_untouched` |
| **AC-C9-3** A draft product is invisible in every public response; publishing makes it visible | **PASS** | `listings.catalogue_status`; `Listing.is_public_clause()` in every public query (`services/proximity.py`, `search.py`, `trending.py`, `quick_buys.py`, `flash_sales.py`, `feed.py`, `engagement.py`, `settlement.py`, `catalog.py`); `services/catalogue_items.py::publish / withdraw`; PostgreSQL: `listings.pe_public_read` = `catalogue_status <> 'draft'` + `pe_operator_read` | `test_catalogue_publishing.py::test_ac_c9_3_a_draft_is_invisible_in_every_public_response_and_publishing_makes_it_visible` (every `discovery` route from the route table + every customer route that names or lists a listing, for a draft and again for a withdrawn item), `::test_what_cannot_be_published`, `::test_existing_listings_stay_published_and_behave_as_before`; database: `test_operations_isolation_postgres.py::test_with_no_context_no_private_row_is_reachable_and_a_draft_is_no_row`, `::test_each_principal_reaches_exactly_its_tenants_rows_in_every_new_table` |
| **AC-C9-4** A basket with ≥ 3 lines becomes one order; the order moves through each fulfilment state, and a cancellation records reason and person | **PASS** | `baskets`, `basket_lines`, `shop_orders`, `shop_order_lines`, `shop_order_events`; `services/baskets.py`, `services/shop_orders.py` (`checkout`, `advance`, `_cancel`); database: `shop_orders_guard` (the machine, for every writer), `ck_shop_orders_cancellation` | `test_basket_orders.py::test_ac_c9_4_a_three_line_basket_becomes_one_order_atomically`, `::test_checkout_is_idempotent_a_retry_returns_the_same_order`; `test_fulfilment.py::test_ac_c9_4_a_three_line_order_moves_through_each_state_to_collected`, `::test_ac_c9_4_a_cancellation_records_reason_and_person_and_returns_the_stock`, `::test_a_delivery_order_is_dispatched_then_delivered`, `::test_invalid_transitions_are_refused` (6), `::test_a_client_cannot_set_an_arbitrary_state`, `::test_fulfilment_is_not_settlement_a_delivered_order_is_not_paid`; `test_operations_concurrency_postgres.py::test_a_duplicate_idempotent_checkout_creates_one_order`, `::test_concurrent_fulfilment_moves_have_one_winner` |
| **AC-C9-5** Each operation is refused for a Staff member without the permission and allowed with it (permission matrix over all operations of this package) | **PASS** — for the **production safe minimum** and for the **engine under a test-only grid**. In production no Staff member holds any M9 permission (OD-29 open), so "allowed with it" is proven only under the synthetic grid | every M9 member route: `@declare(<key>, binding=MEMBERSHIP, scope=…)` + `Depends(authorised)` (`routers/branches.py`, `catalogue.py`, `inventory.py`, `baskets.py`); `core/permissions.py` (9 planned keys activated, 1 added) | `test_operation_permissions.py::test_every_m9_operation_has_a_probe_and_declares_an_operation_permission` (the 39 operations come from the route table), `::test_ac_c9_5_staff_are_refused_every_m9_operation_under_the_production_safe_minimum` (7 Staff members — the six duty profiles and a business-wide one — × 39 operations = 273 refusals, nothing changed), `::test_ac_c9_5_each_operation_is_allowed_for_staff_when_a_test_only_grid_grants_it`, `::test_ac_c9_5_the_test_grid_is_not_loaded_in_production`, `::test_ac_c9_5_a_manager_runs_every_operation_in_its_own_scope_and_none_outside` |
| **AC-C9-6** No public response carries stock levels, supplier data or sales figures (schema-level test) | **PASS** for the M9 routes and models, for every `discovery` / `public` response model of the application, and for `GET /me/saves` (leak closed). **Unchanged and not claimed:** the pre-existing public fields outside §14.2 and the consent-gated WeesStock figures (§5) | `schemas/operations.py` (public vs private families; requests `extra="forbid"`); `schemas/engagement.py::SavedListingItemOut` | `test_api_disclosure.py::test_ac_c9_6_schema_no_public_response_model_carries_stock_supplier_or_sales_fields`, `::test_ac_c9_6_schema_no_customer_response_model_carries_the_shops_stock_or_supplier_data`, `::test_ac_c9_6_live_no_public_response_carries_stock_supplier_or_sales`, `::test_ac_c9_6_live_no_customer_response_carries_the_shops_stock_or_supplier_data`, `::test_me_saves_no_longer_carries_another_sellers_stock_levels`, `::test_private_m9_records_are_reachable_only_with_authority`; `test_public_discovery_fields.py` (the four M9 discovery routes have a reviewed field set) |

Other features of the package, without a criterion of their own: F-20 offers — `test_offers.py` (17); F-18 hours —
`test_opening_hours.py` (27); F-22 ledger, adjustments, suppliers, opening balance — `test_inventory_ledger.py` (7);
F-25 assisted baskets and order notes — `test_basket_orders.py::test_a_member_assists_a_customers_basket`,
`test_fulfilment.py::test_order_notes_are_shared_operational_notes`.

## 2. What was built

### 2.1 Files

| Layer | Files (new unless marked) |
|---|---|
| Models | `commerce/models/operations.py` (15 tables); `models/listing.py` (changed: 4 columns, 1 index, 1 CHECK, `is_public_clause`); `models/__init__.py` (changed) |
| Database | `commerce/core/rls_operations.py` (policies, guards, the additive DDL — literal SQL); `core/rls.py` (changed: the listings read policy, the listings guard, the hook); `core/database.py` (changed: the hook, the SQLite upgrade); `core/tenancy.py` (changed: the scoped-ORM criteria of the private entities); `ops/db/privileges.py` (changed: COMMERCE `append_only`, `guards`, `COMMERCE_ROW_SECURITY`) |
| Core | `commerce/core/opening_hours.py`; `core/permissions.py` (changed), `core/categories.py` (changed: `PRODUCT_CATEGORIES`), `core/config.py` (changed: `shop_default_timezone`) |
| Services | `services/operations.py`, `branches.py`, `catalogue_items.py`, `offers.py`, `pricing.py`, `inventory.py`, `baskets.py`, `shop_orders.py`; changed: `catalog.py` (ledger rows, row locks, `removed`), `settlement.py` (ledger row of a settled unit; variants and drafts refused), `engagement.py`, `feed.py`, `proximity.py`, `search.py`, `trending.py`, `quick_buys.py`, `flash_sales.py` (the public predicate) |
| API | `routers/branches.py`, `catalogue.py`, `inventory.py`, `baskets.py`; `schemas/operations.py`; changed: `main.py`, `routers/sellers.py` (409 `listing-has-variants`), `routers/engagement.py`, `schemas/catalog.py` (3 added fields), `schemas/engagement.py` (saved-listing shape) |
| Generated | `docs/commerce/permission-catalogue.md`, `permission-grid-proposal.md`, `permission-grid-proposal.json` (`python -m PE.commerce.scripts.permission_docs`; `scripts/permission_docs.py` changed: proposal cells for the M9 keys) |
| Tests | new: `test_branches.py`, `test_opening_hours.py`, `test_catalogue_variants.py`, `test_catalogue_publishing.py`, `test_offers.py`, `test_inventory_ledger.py`, `test_basket_orders.py`, `test_fulfilment.py`, `test_operation_permissions.py`, `test_api_disclosure.py`, `test_operations_isolation_postgres.py`, `test_operations_concurrency_postgres.py`, `operations_support.py`, `operations_pg_support.py`; changed pins: `governance_support.py`, `test_tenant_isolation_api.py`, `test_public_discovery_fields.py`, `test_schema_postgis.py`, `test_tenant_isolation_postgres.py` (§3.3) |

### 2.2 API

52 new routes (39 membership-bound operations, 9 customer routes, 4 discovery routes) and the additive changes of
8 existing routes: [shop-operations.md §3](shop-operations.md). The application has 144 routes; every one declares
its permission (`tests/test_permission_coverage.py`).

### 2.3 Database — schema-evolution identifiers

No migration framework exists in Commerce: the schema evolves through `create_tables()` (`create_all` for new
tables + the idempotent additive list), run by `python -m PE.commerce.scripts.db_migrate apply` with the migration
credential. The WP-C9 identifiers:

| Identifier | What it does |
|---|---|
| `commerce/models/operations.py` (via `create_all`) | creates `shop_settings`, `shop_opening_hours`, `shop_hours_exceptions`, `listing_variants`, `catalogue_events`, `offers`, `inventory_ledger`, `suppliers`, `supplier_prices`, `stock_transfers`, `baskets`, `basket_lines`, `shop_orders`, `shop_order_lines`, `shop_order_events` with their keys, CHECKs and indexes ([shop-operations.md §11.1](shop-operations.md)) |
| `core/rls_operations.py::OPERATIONS_ADDITIVE_DDL` (appended to `core/database.py::_ADDITIVE_DDL`) | `listings` + `catalogue_status` (default `published`), `product_category`, `item_kind`, `has_variants`; a listing soft-deleted before M9 → `removed`; `ck_listings_stock_nonnegative` (NOT VALID); `ix_listings_shop_status`; **the opening balance**: one `inventory_ledger` row per existing product listing equal to its current quantity, inserted only where the listing has no ledger row |
| `core/database.py::_upgrade_sqlite_operations` | the SQLite (development) spelling of the same |
| `core/rls_operations.py::OPERATIONS_POLICIES` (51 policies) + `core/rls.py` `listings.pe_public_read` | ENABLE + FORCE row-level security on the 15 new tables; operators / business-wide / customer policies; a draft listing readable by operators only |
| `core/rls_operations.py::OPERATIONS_GUARD_DDL` | the helper `commerce_operates_shop(text)` and 10 triggers: `trg_inventory_ledger_append_only`, `trg_inventory_ledger_guard`, `trg_stock_transfers_append_only`, `trg_stock_transfers_guard`, `trg_catalogue_events_append_only`, `trg_shop_order_lines_append_only`, `trg_shop_order_events_append_only`, `trg_shop_orders_guard`, `trg_listing_variants_party_write_guard`, `trg_shops_member_write_guard`; `listings_party_write_guard` extended (operators; the customer's ordered quantity). All invoker-rights — no SECURITY DEFINER |
| `ops/db/privileges.py` COMMERCE | `append_only` += `inventory_ledger`, `stock_transfers`, `catalogue_events`, `shop_order_lines`, `shop_order_events` (no UPDATE / DELETE / TRUNCATE for a runtime role); `guards` += the 10 triggers (production start-up refuses a database without one); `COMMERCE_ROW_SECURITY` += the 15 tables. No role was added; no purpose role is named in a new policy |

Applied to an existing database: additive and idempotent, no quantity changed, every existing listing stays
published — proven on a database built by the M8 release
(`test_operations_isolation_postgres.py::test_a_database_built_by_the_m8_release_keeps_its_listings_published_and_its_stock`;
`test_schema_postgis.py::test_a_database_built_by_an_earlier_release_upgrades_to_the_fresh_schema[fa1fc89]`) and on
both engines for a live table (`test_inventory_ledger.py::test_existing_stock_gets_an_opening_balance_and_is_never_reset`).

### 2.4 Permission declarations

| Key | Kind | Was | Routes |
|---|---|---|---|
| `shop_profile.hours.manage` | operation | planned WP-C9 → in use | `PUT …/hours`, `PUT` / `DELETE …/hours/exceptions/{on_date}` |
| `shop_profile.settings.manage` | operation | planned → in use | `PATCH …/settings` |
| `shop_profile.profile.update` | operation | **added** (no existing key named the published profile; `location.update` is the location, `settings.manage` the branch settings) | `PATCH …/branch/profile` |
| `catalogue.variant.manage` | operation | planned → in use | variants `POST` / `PATCH` / `DELETE` |
| `catalogue.discount.manage` | operation | planned → in use | offers `POST` / `PATCH` / `…/end` |
| `catalogue.publish` | operation | planned → in use | `…/publish`, `…/withdraw` |
| `inventory.transfer.manage` | operation | planned → in use | `POST …/inventory/transfers` (source **and** destination) |
| `inventory.supplier.manage` | operation | planned → in use | the six supplier routes (business scope; business-wide members only) |
| `sales.basket.manage` | operation | planned → in use | `GET …/baskets`, `GET` / `PUT …/baskets/{basket_id}…` |
| `sales.fulfilment.update` | operation | planned → in use | `…/fulfilment`, `…/notes` |
| existing keys, now also declared by member routes | operation | in use (owner-account routes since WP-C8) | `shop_profile.storefront.read`, `shop_profile.location.update`, `catalogue.listing.create`, `catalogue.listing.update`, `inventory.stock.read`, `inventory.stock.adjust`, `sales.order.read`, `sales.order.cancel` |

The catalogue has 65 permissions (64 + 1). Nothing financial was touched: every `financial_write` permission is
still planned and denied for everybody.

## 3. Test evidence

RESULTS-PLACEHOLDER

## 4. Permissions and policy — what the safe minimum means for M9

* **In force:** the WP-C8 safe minimum, unchanged. Owner: allowed. Manager: allowed within the scope of the
  membership (a branch Manager in its branch only; business-level supplier records need a business-wide
  membership). **Staff: refused every one of the 39 M9 operations** — all six duty-profile bundles are empty.
  Customers use the nine `self` routes on their own records.
* **Consequence to state plainly:** a shop that wants a Staff member to adjust stock, prepare orders or publish items
  cannot have it until the Owner approves a grid (OD-29). Until then the Owner and Managers do that work.
* **The engine is ready:** under a synthetic, test-only grid every operation is allowed for the duty profile it
  names and still refused for another (`test_operation_permissions.py`); the fixture is applied by the test and
  removed, and nothing in the service loads it.
* **Proposal (NOT POLICY):** `permission-grid-proposal.md` / `.json` were regenerated; they now also carry cells for
  `shop_profile.hours.manage`, `shop_profile.profile.update` (approval required for one profile each),
  `shop_profile.settings.manage` and `inventory.supplier.manage` (explicitly denied). The Owner decides; nothing was
  approved or loaded.
* **The database enforces the tenant, not the role.** A policy admits "an operator of this shop" (the Owner, any
  membership in force that covers it) — it cannot read an unapproved grid. Which role or duty profile may run an
  operation is the API's permission engine. A holder of the runtime credential with a Staff member's verified
  session could therefore write its own branch's operational rows directly; it could not reach another branch or
  business, rewrite the ledger, or break a guard.

## 5. Public fields (AC-C9-6) — what is and is not claimed

* **M9 responses:** no public or customer response model, and no live response, carries a stock quantity, a
  threshold, a SKU, a ledger field, a supplier field or a sales figure. Availability is a boolean.
* **Closed:** `GET /me/saves` returned the seller-console `ListingOut` — another seller's `stock_qty`,
  `low_stock_threshold`, `is_low_stock` and `intent_weight` — to any buyer (the WP-C8 finding). It now returns a
  buyer shape without them (`is_out_of_stock` stays). The frontend did not read the removed fields
  (`weespas-frontend/src` was searched). This IS a change of an existing response.
* **Checked and found clean today:** the public storefront, feed, search, trending, quick-buys and flash-sale
  schemas already carried no stock quantity.
* **Unchanged, not fixed, reported:** the pre-existing public fields outside plan §14.2 (`BEYOND_14_2` in
  `tests/test_public_discovery_fields.py`: `seller_id`, `lat` / `lng`, `contact`, counts of saves / comments /
  followers, …) and the sales figures of sellers who consented to the WeesStock market (OD-25). AC-C8-3 stays
  NOT VERIFIED as written.
* **New public fields that §14.2 does not name literally** (pinned in the same test, for the Owner): on the public
  item `item_kind`, `pricing_mode`, `currency`, `effective_price_cents`, `offer` (its name, `percent_off`,
  `amount_off_cents`, `ends_at`), `has_variants`, variant `attributes`; on public hours `timezone`, `status`,
  `fulfilment` (`collection_offered`, `delivery_offered`, `preparation_minutes`) and an exception's `note`.
* **Legacy `OrderOut`** (the buyer's and seller's own order) still carries `commission_cents` to both parties, as
  before M9; it is a party view, not a public response, and was not changed.

## 6. Engineering choices open to review, and outstanding issues

| # | Item |
|---|---|
| 1 | **A catalogue item is the existing listing**; variants are child rows; a listing with variants cannot be ordered or stocked through the single-listing routes (409). `listings.stock_qty` of such a listing is the sum of its active variants |
| 2 | **Basket orders are a new aggregate** (`shop_orders`) beside the legacy `orders`, which keeps its price / settlement machine, receipts, reviews, ranking and WeesStock reads untouched. Shop orders feed none of those until WP-C10 decides how they become money |
| 3 | **Stock is decremented at checkout** (not reserved in the basket, not at acceptance) and returned on cancellation; a cancellation is possible until `ready` (the customer only while `placed`) |
| 4 | `item_kind: "service"` is a classification only: a service is stocked like a product |
| 5 | Product categories are a fixed allow-list in code (20 slugs), like the shop categories |
| 6 | A branch-only Manager cannot read or name the business's suppliers (business-level records need a business-wide membership) |
| 7 | "Every stock change has a ledger row" is enforced by the code paths (all of them go through `services/inventory.py` or write the row beside the balance) and verified by `inventory.reconcile` in the tests; the database refuses a ledger row with a wrong balance and any rewrite of the ledger, but it does **not** refuse a direct `UPDATE listings SET stock_qty` by the Owner's own credential without a ledger row |
| 8 | The database tenant boundary of M9 is "operator of the shop", not "Manager" (§4) |
| 9 | Offers apply to shop-order lines only; legacy single-listing orders keep locking the list / flash price |
| 10 | The seller-console browser journeys of plan §7 item 11 are NOT RUN here (frontend workstream) |
| 11 | **Load-sensitive existing test:** `test_tenant_isolation_postgres.py::test_no_context_leaks_across_2000_interleaved_pooled_transactions_with_rollbacks_and_errors` (8 threads on a pool of 2, 30 s pool timeout; it reads `orders` only) — see §3 for what was observed on the shared host |
