# WP-C9 — core shop operations: acceptance record (engineering)

> **2026-12-07. Engineering record — not an acceptance by the Project Owner. The work is uncommitted**, on `fa1fc89`
> (`main`). Backend and database only; the seller-console and customer screens are the frontend workstream's, built
> against [shop-operations.md](shop-operations.md) (the HTTP contract and the design). Work package: plan 15 §7
> (F-18 … F-25, AC-C9-1 … AC-C9-6). Statuses use only PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED; PASS only with
> an executed test of this record. Evidence directory: `~/.local/share/pe-evidence/m9-sfa1fc89/m9-commerce/` — one
> log per run (the exact command, the working directory, the exit code, pytest's summary line) and the JUnit XML of
> the two full runs.
>
> **Reconciliation 2026-12-15 — M9 / WP-C9 completion; OD-29 and OD-30 are DECIDED (Project Owner, 8 December
> 2026).** This record is the state of 2026-12-07 and is kept as written — including its defects, which §7 names
> (§3 below was committed as a placeholder; the evidence directory cited above is not on the machine of
> 2026-12-15). **§7** records, for 2026-12-15 on baseline `10b4fa9`: the Owner's two decisions and what was built
> for them; the WP-C9 scope re-verified against the current code with tests executed that day; each acceptance
> point with its status and its kind of evidence; and what is still the Owner's. Where §0, §1, §4 and §6 say
> "OD-29 open", "the details of OD-30", "safe minimum" about who manages Staff, §7 supersedes them. **Still an
> engineering record — not an acceptance by the Project Owner.**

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

*Reconciliation 2026-12-15.* The line above is what was committed (`8dbe3a0`): this section was never filled in,
and the evidence directory named in the header (`~/.local/share/pe-evidence/m9-sfa1fc89/m9-commerce/`) does not
exist on the machine of 2026-12-15. The counts and the load observation that §6 no. 11 refers to ("see §3") are
therefore **not on record**. The statuses of §1 were not altered; they are re-established — or not — by the runs of
2026-12-15 in §7.3, each with its command, its counts and its log.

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

## 7. Reconciliation 2026-12-15 — M9 / WP-C9 completion (engineering record; not an Owner acceptance)

Baseline `10b4fa9` (`main`), work uncommitted at the time of this note. WP-C9 **continues** WP-C8: nothing of shop
operations was re-implemented. Three things were done on 2026-12-15 and are recorded here: (a) the Owner's decisions
OD-29 and OD-30 of 8 December 2026 were built where the code was narrower than the decision; (b) the WP-C9 scope was
verified again against the current code, with tests executed that day; (c) the documents were reconciled. Statuses
use only PASS / FAIL / BLOCKED / NOT RUN / NOT VERIFIED / PASS WITH LIMITATIONS, and every status names its kind of
evidence. **All fixtures are synthetic; all PostgreSQL databases are disposable clusters created and destroyed by the
test run; the real `commerce` database was neither read nor written.** A synthetic pass is software verification —
not an acceptance, and not a statement about any real shop.

### 7.1 OD-29 / OD-30 — decided, and what was built

The decisions as the Owner communicated them, what is implemented (permission model, scope rule, deactivation, API,
database policies, the seller console), the safe-minimum table row by row, the engineering choices inside the
decision and the upgrade step: [shop-governance.md §8](shop-governance.md). In one paragraph:

* **OD-30.** The Owner alone appoints and removes a Manager (unchanged, `governance`). A Manager invites, assigns one
  of the predefined duty profiles to, deactivates, reactivates and removes **Staff within the scope of its own
  membership** (new fixed kind `staff_management`; `services/memberships.py::_governs`; policies
  `pe_manager_staff_update`, `pe_manager_staff_insert`, `pe_manager_staff_revoke`; view `commerce_manager_scopes`).
  Never a Manager, never itself, never another shop or business, never beyond its own authority. Staff: none of it.
* **OD-29.** The six predefined duty profiles are the only Staff authority; default deny; Staff grant nothing; no
  per-person permission exists. **Which operation each profile holds is not evidenced by any Owner-approved record
  in the repository** — so every bundle is still EMPTY in production, the generated grid proposal is still a
  proposal (NOT POLICY, no approval reference, refused by the loader), and nothing was promoted.
* **Deactivation** is a reversible suspension of a Staff membership (`memberships.suspended_by / _at / _reason`):
  not in force, refused on the next request and the next statement; reactivated exactly as granted; attributed.

### 7.2 The WP-C9 scope against the current code

Verified by reading the code named and by the tests of §7.3 (run on 2026-12-15). No M9 service, model, router or
schema of this list was changed on 2026-12-15 (`git diff 10b4fa9` is empty for each file named in this table).

| Scope item (plan 15 §7) | Where it is in the current code | Tests executed 2026-12-15 |
|---|---|---|
| Shop profiles and branches; each branch independently scoped | `routers/branches.py`, `services/branches.py`; every branch record keyed by its own `shop_id` (`models/operations.py`) | `test_shop_profile.py`, `test_branches.py` |
| Branch-specific settings | `shop_settings` (one row per shop), `PATCH /shops/{shop_id}/settings` | `test_branches.py::test_ac_c9_1_two_branches_keep_separate_staff_stock_hours_and_fulfilment` |
| Timezone-aware opening hours and date exceptions | `core/opening_hours.py` (`zoneinfo`), `shop_opening_hours`, `shop_hours_exceptions` | `test_opening_hours.py` |
| Catalogue items and categories | the existing `listings` (not replaced by another catalogue) + `product_category`, `item_kind`; `services/catalogue_items.py`; `core/categories.py` | `test_catalogue_publishing.py`, `test_catalogue_variants.py` |
| Variants with independent price and stock | `listing_variants` (own `price_cents`, `stock_qty`, CHECK ≥ 0) | `test_catalogue_variants.py`; `test_operations_concurrency_postgres.py` |
| Draft / publish / withdraw | `listings.catalogue_status`; `Listing.is_public_clause()` in every public query; `catalogue_items.publish / withdraw`; `catalogue_events` | `test_catalogue_publishing.py`; `test_operations_isolation_postgres.py` |
| Prices and offers | `offers`, `services/offers.py`, `services/pricing.py` | `test_offers.py` |
| Inventory adjustments; the append-only inventory ledger | `services/inventory.py` (`change_units`, `reconcile`), `inventory_ledger` (append-only grant + `trg_inventory_ledger_append_only` + `inventory_ledger_guard`) | `test_inventory_ledger.py`; `test_operations_isolation_postgres.py` |
| Suppliers and supplier-private data | `suppliers`, `supplier_prices` (business-level; Owner and business-wide members) | `test_inventory_ledger.py`, `test_api_disclosure.py` |
| Transfers between branches of one business | `inventory.transfer` — one transaction, `stock_transfers` + two ledger rows; `stock_transfers_guard` | `test_branches.py`; `test_operations_isolation_postgres.py`, `test_operations_concurrency_postgres.py` |
| Baskets | `baskets`, `basket_lines`, `services/baskets.py` | `test_basket_orders.py` |
| Multi-line shop orders | `shop_orders`, `shop_order_lines`, `services/shop_orders.py::checkout` | `test_basket_orders.py` |
| Fulfilment transitions | `shop_orders.advance`; `shop_orders_guard` (the machine, for every writer) | `test_fulfilment.py` |
| Cancellations with reason and responsible person | `shop_orders._cancel`; `ck_shop_orders_cancellation`; `shop_order_events` | `test_fulfilment.py` |
| Attribution of sensitive operations | `permission_decisions` through the engine (`core/shop_context.py`), per-row actors on the ledger, transfers, events | `test_operation_permissions.py`, `test_branches.py`, `test_staff_management.py` |

### 7.3 Evidence — the runs of 2026-12-15

Runner: `ci/lib.sh` (a throwaway PostgreSQL 14 + PostGIS cluster and a throwaway Redis per run, removed on exit),
one pytest process at a time, `-p pytest_pe_guard` (no skips), in `commerce/`. "SQLite" = the suite's default
in-memory database; the `*_postgres` / `*_migration[postgresql]` tests in such a run use the run's disposable
PostgreSQL. "PostgreSQL mode" = `COMMERCE_TEST_DB=postgres`: every test database is a fresh disposable PostgreSQL
built by the migration path under the production role model, the test acting as `commerce_app`. Logs and JUnit:
`~/.local/share/pe-evidence/2026-12-15-m9-m10/wp-c9/<name>.log` / `.junit.xml`; `runs.tsv` (exit code, seconds).
`dev/keys/insar_jwt_*.pem` is deliberately absent from the checkout: the runs sign their synthetic tokens with a
throwaway key pair kept outside the repository.

| Run (log / JUnit name) | Database | What | Files and tests | Result |
|---|---|---|---|---|
| `01-governance-api-sqlite` | SQLite | governance through the API | `test_memberships.py` (38), `test_staff_management.py` (19), `test_revocation_midsession.py` (5), `test_permission_engine.py` (106), `test_permission_coverage.py` (7) | **175 passed, 0 failed** (190s, exit=0) |
| `02-governance-api-postgres` | PostgreSQL mode (disposable; the API as `commerce_app`) | the same five files | `test_memberships.py` (38), `test_staff_management.py` (19), `test_revocation_midsession.py` (5), `test_permission_engine.py` (106), `test_permission_coverage.py` (7) | **175 passed, 0 failed** (239s, exit=0) |
| `03-governance-database-realroles` | disposable PostgreSQL, real restricted roles, direct SQL | governance at the database | `test_staff_management_postgres.py` (55), `test_governance_isolation_postgres.py` (105) | **160 passed, 0 failed** (138s, exit=0) |
| `04-upgrade-both-engines` | SQLite file + disposable PostgreSQL | upgrade from an earlier release (`git archive`) | `test_staff_management_migration.py` (6), `test_governance_migration.py` (6) | **12 passed, 0 failed** (193s, exit=0) |
| `05-wpc9-operations-sqlite` | SQLite | the WP-C9 scope through the API | `test_shop_profile.py` (12), `test_branches.py` (6), `test_opening_hours.py` (27), `test_catalogue_variants.py` (7), `test_catalogue_publishing.py` (3), `test_offers.py` (17), `test_inventory_ledger.py` (7), `test_basket_orders.py` (9), `test_fulfilment.py` (14), `test_operation_permissions.py` (5), `test_api_disclosure.py` (6), `test_public_discovery_fields.py` (4), `test_tenant_isolation_api.py` (4) | **120 passed, 1 failed** (634s, exit=1). Failed: `test_operation_permissions.py::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` |
| `06-wpc9-operations-postgres` | PostgreSQL mode (disposable; the API as `commerce_app`) | the same thirteen files | `test_shop_profile.py` (12), `test_branches.py` (6), `test_opening_hours.py` (27), `test_catalogue_variants.py` (7), `test_catalogue_publishing.py` (3), `test_offers.py` (17), `test_inventory_ledger.py` (7), `test_basket_orders.py` (9), `test_fulfilment.py` (14), `test_operation_permissions.py` (5), `test_api_disclosure.py` (6), `test_public_discovery_fields.py` (4), `test_tenant_isolation_api.py` (4) | **120 passed, 1 failed** (882s, exit=1). Failed: `test_operation_permissions.py::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` |
| `07-wpc9-database-realroles` | disposable PostgreSQL, real restricted roles, real concurrency | operations at the database | `test_operations_isolation_postgres.py` (31), `test_operations_concurrency_postgres.py` (6) | **37 passed, 0 failed** (112s, exit=0) |
| `08-schema-and-privilege-pins` | disposable PostgreSQL | schema parity with earlier releases; the role model; the M7 isolation pins | `test_schema_postgis.py` (6), `test_privilege_separation_postgres.py` (72), `test_tenant_isolation_postgres.py` (60) | **138 passed, 0 failed** (247s, exit=0) |

Also kept: `baseline-governance-sqlite` — `test_memberships.py`, `test_permission_engine.py`,
`test_permission_coverage.py`, `test_revocation_midsession.py` on the untouched baseline `10b4fa9`, before any change
of 2026-12-15: 147 passed (SQLite). Frontend and contract evidence: §7.6. The runner scripts are in `runner/` of the
evidence directory.

Notes on what the runs are and are not:

* The working tree of 2026-12-15 holds this workstream's change **and** the uncommitted M10 / WP-C10 work of
  another workstream (new files, and its own sections of `core/permissions.py`, `core/rls.py`, `ops/db/privileges.py`
  and several test pins). The runs above are of that tree as it stood when each run started; a failure that comes
  from the other workstream's files is named as such, not counted as a WP-C9 failure, and not "fixed" here.
* After runs 01 – 03, the six Staff-management policies of `core/rls_governance.py` were re-typed as plain literals
  (they had been assembled with `+`, which the static-analysis ratchet reports). The SQL text of every policy was
  checked to be byte-identical before and after, and runs 03 and 04 were repeated afterwards: the results listed for them are of the repeat.
* The first execution of run 04 failed twice in `test_governance_migration.py` (the pin "the upgrade from `7b1ace5`
  adds exactly the governance and the M9 tables", against the M10 tables being added that day). The M10 workstream
  extended that pin; the repeat — the result listed — passed.
* Targeted runs only. The full Commerce suite, `ci/test-cross-service.sh`, `ci/security.sh` and the browser suites
  were NOT RUN by this workstream.

### 7.4 Acceptance points

Kinds of evidence used below: **S** = SQLite (run 05 / 01); **P** = disposable PostgreSQL, the API as the restricted
runtime role `commerce_app` under the production row-level security (run 06 / 02); **D** = disposable PostgreSQL,
direct SQL with the real restricted roles, and real concurrency (run 07 / 03); **U** = upgrade of a database built
by an earlier release, both engines (run 04); **F** = mocked frontend + source reading (§7.6). All fixtures are
synthetic. No evidence here is of the real database, of real source data or of an independent real-world
validation, and none is an Owner acceptance.

| Point | Status 2026-12-15 | Evidence | Tests (all in `commerce/tests/`) |
|---|---|---|---|
| **AC-C9-1** two branches keep separate staff, stock, hours and fulfilment; a transfer writes two ledger rows and the person | **PASS** | S, P, D | `test_branches.py::test_ac_c9_1_two_branches_keep_separate_staff_stock_hours_and_fulfilment`, `::test_ac_c9_1_a_transfer_creates_two_linked_ledger_rows_with_the_responsible_person`, `::test_a_transfer_is_idempotent_atomic_and_never_goes_negative`, `::test_a_transfer_is_refused_across_businesses_and_outside_the_callers_scope`; `test_opening_hours.py`; D: `test_operations_isolation_postgres.py::test_a_transfer_is_atomic_a_failure_in_its_second_half_leaves_nothing`, `test_operations_concurrency_postgres.py::test_concurrent_transfers_never_deadlock_never_go_negative_and_conserve_stock`. *Separate staff, since 2026-12-15, also means: a shop-scoped Manager manages the Staff of its own branch only* — `test_staff_management.py::test_od30_a_shop_manager_reaches_no_other_shop_and_not_the_whole_business` |
| **AC-C9-2** ≥ 3 variants priced and stocked per variant; a sold variant decrements its own stock only; overselling refused | **PASS** | S, P, D | `test_catalogue_variants.py::test_ac_c9_2_…` (3); `test_basket_orders.py::test_overselling_is_refused_and_nothing_of_the_checkout_stays`; D: `test_operations_concurrency_postgres.py::test_overselling_is_impossible_under_concurrency`, `::test_a_variant_is_never_oversold_and_the_other_variants_are_untouched` |
| **AC-C9-3** a draft is invisible in every public response; publishing makes it visible | **PASS** | S, P, D | `test_catalogue_publishing.py::test_ac_c9_3_a_draft_is_invisible_in_every_public_response_and_publishing_makes_it_visible`, `::test_what_cannot_be_published`, `::test_existing_listings_stay_published_and_behave_as_before`; D: `test_operations_isolation_postgres.py::test_with_no_context_no_private_row_is_reachable_and_a_draft_is_no_row` |
| **AC-C9-4** a ≥ 3-line basket becomes one order; every fulfilment state; a cancellation records reason and person | **PASS** | S, P, D | `test_basket_orders.py::test_ac_c9_4_a_three_line_basket_becomes_one_order_atomically`, `::test_checkout_is_idempotent_a_retry_returns_the_same_order`; `test_fulfilment.py::test_ac_c9_4_…` (2), `::test_invalid_transitions_are_refused`, `::test_a_client_cannot_set_an_arbitrary_state`; D: `test_operations_isolation_postgres.py::test_the_fulfilment_machine_is_the_databases_too`, `test_operations_concurrency_postgres.py::test_a_duplicate_idempotent_checkout_creates_one_order`, `::test_concurrent_fulfilment_moves_have_one_winner` |
| **AC-C9-5** each operation refused for Staff without the permission and allowed with it | **PASS WITH LIMITATIONS** — PASS for production (Staff refused every one of the 39 M9 operations: every bundle is empty) and for the engine under a **synthetic, test-only grid**. "Allowed with it" cannot be shown for production: no Owner-approved content of the duty profiles exists (§7.8 no. 1). One of the five tests — `::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` — **FAILS on the working tree** in runs 05 and 06, at its last textual guard only ("no service module mentions `apply_grid(` or `TEST-ONLY`"): the word `TEST-ONLY` stands in a docstring of `commerce/core/financial_authority.py`, a new file of the M10 / WP-C10 workstream. Its substantive assertions passed before that line (no grid in force, every bundle empty, no grid file configured, the proposal refused by the loader). Not a WP-C9 behaviour and not edited here; reported to the integrator | S, P | `test_operation_permissions.py::test_every_m9_operation_has_a_probe_and_declares_an_operation_permission`, `::test_ac_c9_5_staff_are_refused_every_m9_operation_under_the_production_safe_minimum`, `::test_ac_c9_5_each_operation_is_allowed_for_staff_when_a_test_only_grid_grants_it`, `::test_ac_c9_5_a_manager_runs_every_operation_in_its_own_scope_and_none_outside`; `::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` |
| **AC-C9-6** no public response carries stock levels, supplier data or sales figures | **PASS WITH LIMITATIONS** — PASS for the M9 responses, for every `discovery` / `public` response model and for `GET /me/saves`; the pre-existing public fields outside plan §14.2 are unchanged and not claimed (AC-C8-3 stays NOT VERIFIED as written; §5) | S, P | `test_api_disclosure.py` (6); `test_public_discovery_fields.py` (4) |
| Each branch independently scoped | **PASS** | S, P, D | as AC-C9-1; D: `test_operations_isolation_postgres.py::test_each_principal_reaches_exactly_its_tenants_rows_in_every_new_table` |
| Business and shop isolation at the API | **PASS** | S, P | `test_tenant_isolation_api.py` (4 — the full route table of the day, the two new Staff-management routes included); `test_api_disclosure.py::test_private_m9_records_are_reachable_only_with_authority`; `test_staff_management.py` (other shop, other business) |
| Business and shop isolation at the database | **PASS** | D | `test_operations_isolation_postgres.py` (31); `test_governance_isolation_postgres.py` (105); `test_staff_management_postgres.py` (55) |
| Inventory movements atomic and append-only | **PASS** | S, P, D | `test_inventory_ledger.py` (7); D: `test_operations_isolation_postgres.py::test_append_only_tables_refuse_update_delete_and_truncate_for_every_role`, `::test_a_ledger_row_must_carry_the_balance_of_the_item_it_names`, `::test_a_transfer_is_atomic_…`; `test_operations_concurrency_postgres.py::test_concurrent_adjustments_lose_no_update` |
| Overselling prevented | **PASS** | S, P, D | as AC-C9-2 |
| Catalogue visibility correct | **PASS** | S, P, D | as AC-C9-3 |
| Public responses expose no private stock or supplier data | **PASS WITH LIMITATIONS** (as AC-C9-6) | S, P | as AC-C9-6 |
| Every operation under the approved permission model | **PASS WITH LIMITATIONS** — every route declares its permission and the engine enforces it; the approved model's default deny is in force; the per-profile content is not approved, so no Staff member operates | S, P | `test_permission_coverage.py` (7); `test_operation_permissions.py`; `test_permission_engine.py` (106) |
| Manager assignment (OD-30) | **PASS** | S, P, D, U | `test_staff_management.py` (19): a Manager invites / assigns an approved profile / deactivates / reactivates / removes Staff in scope; refused in another shop, business-wide for a shop Manager, in another business, for Manager targets, for unknown profiles, beyond its own authority; Owner exclusivity over Managers; attribution rows. D: `test_staff_management_postgres.py` (55). U: `test_staff_management_migration.py` (3 × 2 engines) |
| Staff restrictions (OD-29) | **PASS** | S, P, D | `test_staff_management.py::test_od29_staff_grant_nothing_to_themselves_or_to_other_staff`, `::test_od29_the_duty_profiles_are_the_predefined_set_and_every_bundle_is_empty_in_production`, `::test_od29_only_a_predefined_duty_profile_can_be_assigned`; `test_memberships.py::test_staff_invite_assign_deactivate_remove_and_read_nobody`; D: the Staff rows of `OUT_OF_REACH` / `REFUSED` in `test_staff_management_postgres.py` |
| Mid-session refusal (≤ 1 request) for removed / deactivated Staff | **PASS** | S, P, D | `test_revocation_midsession.py` (5, incl. `test_od30_a_staff_member_deactivated_by_its_manager_is_refused_on_the_next_request_while_the_session_stays_valid`, `test_od30_a_removed_manager_manages_no_staff_on_the_next_request`); D: `test_staff_management_postgres.py::test_od30_a_deactivated_staff_member_is_refused_on_the_next_statement_of_an_open_transaction`, `::test_od30_a_removed_manager_manages_nobody_on_the_next_statement`; `test_operations_isolation_postgres.py::test_a_revoked_membership_opens_nothing_on_the_next_statement` |
| Seller-console and customer journeys call the actual API contract | **PASS WITH LIMITATIONS** — by source reading and mocked unit tests; the browser journeys are NOT RUN | F | §7.6 |
| Financial boundary (an M9 order is not money) | **PASS** | S, P + source reading | §7.5; `test_fulfilment.py::test_fulfilment_is_not_settlement_a_delivered_order_is_not_paid` |
| Upgrade of an existing database (OD-30 schema change) | **PASS** on disposable databases; **NOT RUN** on the real database (the Owner's step) | U | `test_staff_management_migration.py` (baseline `10b4fa9` → current: no data loss, the rule in force, idempotent, fresh-install parity; SQLite and PostgreSQL) |

### 7.5 The financial boundary (verified, preserved)

* **An M9 shop order is not a financial transaction.** `services/shop_orders.py` still returns
  `financial_state: FINANCIAL_STATE_NONE` and `schemas/operations.py::ShopOrderOut.financial_state` is still
  `Literal["none"]`; no M9 service writes a row of `orders`, `receipts`, `order_events` or any payment table for a
  shop order (`test_fulfilment.py::test_fulfilment_is_not_settlement_a_delivered_order_is_not_paid`,
  `test_basket_orders.py::test_ac_c9_4_a_three_line_basket_becomes_one_order_atomically`). None of the M9 files
  named in §7.2 was edited on 2026-12-15.
* **Payment, cash, refunds, delegation, shop-order receipts and the notification outbox are M10 / WP-C10** — being
  built on the same day by another workstream, in its own files (`routers/finance.py`, `models/finance.py`,
  `services/financial_*.py`, `core/rls_financial.py`, …). This workstream built none of it and blocked none of it:
  the shared files were edited section by section (`core/permissions.py`: the Staff-management entries only).
  The one interface between the two: a financial delegation is held by a membership, so "in force" there also means
  "not deactivated" — WP-C10's policies read `memberships.suspended_at` and, independently, a deactivated membership
  is hidden from its holder at the database (shop-governance.md §8.3).
* **The legacy single-listing order and settlement flow is as it was** (`models/order.py`, `services/settlement.py`:
  unchanged on 2026-12-15), and the listing model was not replaced by another catalogue: a catalogue item IS the
  listing (§6 no. 1).

### 7.6 The seller console and the customer screens against the API contract

Kind of evidence: **source reading + mocked frontend** (no browser, no dev server, no backend process). It shows
that the screens ask for the routes the service has and behave on the answers a test supplies; it is not a journey
through a running stack.

* **Client against the route table** (`frontend-contract-check.py` → `frontend-contract-check.json`, in the evidence
  directory): every request site of `weespas-frontend/src/api/shopOperations.ts` (50, over 41 distinct paths — the
  seller-console operations and the customer basket / shop-order routes) and of `src/api/governance.ts` (17, over 16
  paths) names a path the Commerce application serves, with the method the route has (the two idempotent POSTs —
  inventory adjustment and checkout — go through the client's POST helper). 67 of 67 resolve; the application
  serves 165 routes that day (the M10 routes of the other workstream included).
* **Unit tests (API mocked at the client boundary):** `npx vitest run` over the team screens, the operations
  screens, the customer basket / order pages and the two API clients — **36 files, 1 042 tests, 0 failed**
  (`frontend-team-and-operations.log` / `.junit.xml`). `npx tsc --noEmit`: exit 0 (`frontend-tsc.log`). ESLint on
  the changed files: no finding.
* **The team screens assumed "Owner only" for managing people** — the console header and "My roles" offered the
  management page to an Owner only; the members list had no deactivation; the invite form always offered the
  Manager role and the whole business. Adjusted minimally: a Manager is offered "Manage staff" (never "Manage
  people"); the members list offers Deactivate / Reactivate on Staff rows where the backend's introspection allows
  `staff.member.deactivate`; the invite form offers the Manager role only where it allows `staff.manager.appoint`
  and, for a shop-scoped Manager, only its own shop. Presentation only — each request is authorised again by the
  backend, and its refusal is shown (tests: `MembersPanel.test.tsx`, `InviteForm.test.tsx`, `TeamNav.test.tsx`,
  `MyRoles.test.tsx`, `BusinessTeamPage.test.tsx`, `SellerConsolePage.team.test.tsx`, `api/governance.test.ts`).
* **NOT RUN:** the headless browser journeys (plan §7 item 11), `ci/test-e2e.sh`, the full frontend suite and the
  production build.

### 7.7 Defects found on 2026-12-15

| # | Defect | Where | State |
|---|---|---|---|
| 1 | **§3 of this record was committed as the literal line `RESULTS-PLACEHOLDER`**, and the evidence directory named in its header is not on the machine: the test counts and the load observation of 2026-12-07 are not on record | this record (`8dbe3a0`) | Recorded in place (§3); not reconstructed. The statuses are re-established by the runs of §7.3 |
| 2 | **A Staff invitation or membership without a duty profile passed the database** (a CHECK passes on NULL) — against OD-29's "predefined duty profile" | `models/governance.py` `_ROLE_PROFILE_CHECK` (M8) | **Fixed** at the guards, for every writer (WP-C8 record §7.3 no. 4). Found by `test_staff_management_postgres.py` |
| 3 | The team screens of the seller console offered staff management to the Owner only | `weespas-frontend` `TeamNav`, `MyRoles`, `MembersPanel`, `InviteForm`, `BusinessTeamPage` | **Adjusted** (§7.6) |
| 4 | `dev/keys/insar_jwt_private.pem` / `_public.pem` are absent from the checkout and `ci/lib.sh` does not generate them on a developer machine; every Commerce API suite reads them by path | environment of 2026-12-15 (deliberate) | Not changed. The runs of §7.3 supplied a throwaway pair from outside the repository. A full-suite run needs the pair (or `PE_ALLOW_DEV_KEYGEN=1`) |
| 5 | `test_operation_permissions.py::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` **fails on the working tree** (runs 05 and 06): its last guard greps the service for `apply_grid(` / `TEST-ONLY`, and the word `TEST-ONLY` stands in a docstring of `commerce/core/financial_authority.py` | a new file of the M10 / WP-C10 workstream, against a WP-C9 guard | **Not changed by this workstream** (not its file). No grid is applied by that module — the guard matches a word. To be reworded there by the integrator; the test then needs no change |

### 7.8 Not done, and what is still the Owner's

**Not done (and why).**

* The real `commerce` database was not upgraded and not read. The upgrade is additive and goes through
  `db_migrate apply`; it is the Owner's step ([shop-governance.md §8.7](shop-governance.md)).
* No real Staff membership, invitation or account was created anywhere.
* No duty-profile bundle was filled; the grid proposal was not promoted (regenerated only — its two paragraphs of
  introduction now say that the model is decided and the content is what is asked).
* The seller-console **browser** journeys of plan §7 item 11 are still NOT RUN (no browser and no dev server were
  started on the shared machine). What was done instead is §7.6.
* The full Commerce suite was not run by this workstream (targeted runs only; the coordinator runs the full suites).
* `rls_operations.py`, the M9 services, models, routers and schemas: not edited.
* `ops/db/privileges.py`, `commerce/main.py`: not edited by this workstream (no guard, role, grant or route
  registration changed; the two new routes are in the governance router already included).

**Still the Owner's** (none was decided by engineering; each is on a recorded safe default):

| # | Item | In force meanwhile |
|---|---|---|
| 1 | **The per-operation content of each approved duty profile** (OD-29's one remaining item): which operation each of the six profiles holds; which operations need a Manager's approval; whether any Manager operation cell is restricted | every bundle empty — Staff run no operation; no operation is approval-required; a Manager holds every operation within its scope |
| 2 | How many Managers may hold one scope | one Manager in force per scope (business-wide; each shop) |
| 3 | Removal notice and hand-over of a Manager | none: "remove, then invite" |
| 4 | What happens to the grants and approvals of a Manager who is later removed | unused approvals voided; unanswered Staff invitations withdrawn; used approvals and accepted Staff memberships stand |
| 5 | Who accepts a shop-building review | unchanged: the Owner-designated reviewer (M7) |
| 6 | Whether the public fields outside plan §14.2 (the pre-existing ones and the M9 ones of §5) stay public | unchanged; AC-C8-3 stays NOT VERIFIED as written |
| 7 | The engineering choices inside OD-30 listed in [shop-governance.md §8.5](shop-governance.md) (reactivation by whoever may deactivate; a Manager may withdraw a pending Staff invitation of its scope; only Staff are deactivated; out-of-scope answers) | as built — open to the Owner's review |
| 8 | The planned catalogue key `staff.permission.change` ("change a member's individual permissions", marked `planned: OD-29` since WP-C8) has no basis in OD-29 as decided — Staff authority is a duty profile, nothing per person. It has no route and nobody holds it; it was left in the catalogue, unused, for the Owner to confirm its removal | planned, undeclarable by a route, denied to Manager and Staff |

### 7.9 Pins changed on 2026-12-15 (each legitimately extended or reconciled — none loosened)

| Test file | What changed | Why |
|---|---|---|
| `test_memberships.py` | `test_only_the_owner_invites_removes_and_reads_the_members[manager]` removed; the `[staff]` case renamed `test_staff_invite_assign_deactivate_remove_and_read_nobody` and extended (deactivate, reactivate, self-invitation: 12 refused attempts instead of 8); `test_nobody_grants_beyond_their_own_authority`: a Manager's `staff.staff.assign` is now `allowed`, + Staff denied eight keys; `test_the_service_refuses_a_grant_by_a_non_owner…`: a Manager's Manager invitation, a Staff member's invitations and a forged "Manager" authority are refused (was: a Manager's Staff invitation refused). 39 → 38 tests | OD-30: the cases pinned the superseded safe minimum "a Manager manages no Staff" |
| `test_governance_isolation_postgres.py` | `REACH` for the three Managers (+ the Staff rows of their scope); `CROSS_ZERO` 15 → 18; `FORGERIES` 44 → 47 (each statement that is now a Manager's right replaced by the same statement from outside the scope, and by one against a Manager / itself) | OD-30 |
| `test_permission_engine.py` | `SAFE_MINIMUM` + the kind `staff_management` (allowed, allowed, denied); the introspection test: a Manager's `staff.staff.assign` is `allowed`, + its `staff.manager.appoint` / `.remove` / `staff.audit.read` are `denied` | OD-30; the catalogue grew by three Staff-management keys, each tested by the per-permission parametrisation |
| `test_permission_coverage.py` | `by_service` + `staff.staff.deactivate`, `staff.staff.reactivate` | checked in the service under the route permission `staff.member.deactivate`, like assign / remove |
| `test_revocation_midsession.py` | + 2 tests (deactivated by the Manager; a removed Manager) | new behaviour |
| new | `test_staff_management.py` (19), `test_staff_management_postgres.py` (55), `test_staff_management_migration.py` (3 × 2 engines) | new behaviour |
| `weespas-frontend` | `MyRoles.test.tsx`, `TeamNav.test.tsx`, `SellerConsolePage.team.test.tsx`: "a Manager gets no management entry" → a Manager gets "Manage staff" (never "Manage people"); `governanceHarness.ts`: the Owner's mocked outcomes + `staff.member.deactivate`, `staff.manager.appoint`; new tests in `MembersPanel`, `InviteForm`, `BusinessTeamPage`, `api/governance` | OD-30 |

Counts that changed and that a full-suite run or a floor file may pin: the permission catalogue (+3 keys by this
workstream: `staff.member.deactivate`, `staff.staff.deactivate`, `staff.staff.reactivate`; WP-C10 adds its own);
the route table (+2 routes by this workstream); the policy set of `memberships` (3 → 4) and of
`membership_invitations` (4 → 6); two views; three columns and one CHECK on `memberships`; the policy label
(`permissions.POLICY_SAFE_MINIMUM` — its text changed, the constant did not).

## 8. Reconciliation 2026-12-15 (second engineering pass on `e2b7e038`) — engineering record, not Owner acceptance

§7 above was written on baseline `10b4fa9` with the work uncommitted; it was published as **`e2b7e038`**. This pass
is on the working tree after `e2b7e038`, uncommitted. The evidence directory named in this record's header
(`m9-sfa1fc89/m9-commerce/`) does not exist on this machine and is **not** current evidence. Current evidence:
`~/.local/share/pe-evidence/2026-12-15-m9-m10/wp-c9/r2-c9ops-*` (one line per run in `r2-c9ops-runs.tsv`); other
`wp-c9/r2-*` files come from a separate session's isolated worktree (see `coordinator/r2-lead-evidence-index.md`).

**Corrected:** `test_operation_permissions.py::test_ac_c9_5_the_test_grid_is_not_loaded_in_production` — the textual
`TEST-ONLY` grep (a false positive on another module's docstring) is replaced by behavioural checks: production
start-up (`main.lifespan` with production settings) starts on the safe minimum; nine grid files (the proposal, the
suite's synthetic grid, TEST-ONLY variants, PROPOSAL status, blank reference, governance / staff-management /
financial keys) are refused by the loader and by the production start; a syntax-tree check proves `apply_grid` has
exactly one non-test call site (main.py start-up). `core/permissions.load_grid_file` now refuses a grid naming
itself TEST-ONLY. Policy content unchanged: six profiles, six EMPTY bundles.

| Run | Count | Status |
| --- | --- | --- |
| `r2-c9ops-01` operation permissions, SQLite / `-02` PostgreSQL | 6 / 6 each (39/39 operations declared; 273/273 Staff refusals; synthetic-grid positives; Manager scope; cross-shop / cross-business refused) | **PASS** |
| `r2-c9ops-03` / `-04` governance API (OD-29 / OD-30), SQLite / PostgreSQL | 175 / 175 each | **PASS** |
| `r2-c9ops-05` governance, database real roles | 160 / 160 | **PASS** |
| `r2-c9ops-06` WP-C9 database real roles | 37 / 37 | **PASS** |
| `r2-c9ops-07` seller console vitest (mocked component tests) | 1042 / 1042 | PASS (mocked — not browser) |
| `r2-c9ops-08` `tsc --noEmit` | 0 errors | **PASS** |
| Browser journeys, real stack (disposable PG/Redis, Weespas API, Commerce as `commerce_app`, production SPA build, Chromium desktop): team-governance 7, team-od30 5 (new), basket-orders 5, shop-operations 10 | **27 / 27**, but across attempts: 3 (team, od30, basket) and 5 (shop-operations); attempts 2–4 had failures (one test bug, two stale clicks fixed; one basket-orders "still placed after 200" and one session-authority 503 **not explained**) | **PASS WITH LIMITATIONS** |

Proposed least-privilege Staff matrix: [staff-duty-profile-proposal](staff-duty-profile-proposal.md) — PROPOSAL,
NOT ACTIVATED; `staff.permission.change` kept visible for the Owner. **Remaining limitation:** the OD-29 grid loader
still accepts an ordinary-looking text `approval_reference` (it now refuses test / proposal markers only). No grid is
configured in production. Recommendation: record the OD-29 grid as a verified Owner decision, the mechanism now used
for financial authority ([financial-authority](financial-authority.md)).
