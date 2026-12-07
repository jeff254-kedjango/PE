# WP-C7 (M7) — Commerce identity foundation: implementation and acceptance record

> **Status (2026-12-04): IMPLEMENTED and TESTED — not yet accepted by the Project Owner, uncommitted.** This is the
> Commerce work package of Milestone 7
> ([15 §5](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#5-wp-c7--m7-commerce-identity-foundation)).
> Only WP-C7 was built. WP-C8 … WP-C13 (memberships and permissions, database tenant isolation, catalogue / inventory /
> orders, payments and financial records, discovery markers and filters, the shop floor, reviews moderation) are **not**
> implemented and nothing of them was started. OD-27 and OD-28 are **open** owner decisions; this package delivers
> their evidence ([isolation-options.md](isolation-options.md)), not the decision.
> Status words: PASS · FAIL · NOT VERIFIED · NOT APPLICABLE — PASS only from a test that was run.
>
> *2026-12-05 (engineering):* OD-27 / OD-28 / OD-30 directions were approved and implemented — see
> [tenant-isolation.md](tenant-isolation.md). Changes that touch this record: `accept` needs a designated, Weespas-
> verified reviewer (the "who may accept" row below is superseded); `apply` with a stale entry is `partial`, exit 3;
> a shop's `business_id` is now immutable at the database (`trg_shops_business_immutable`). The WP-C7 acceptance
> tests were re-run on both passes with the change (counts in the hand-over report of 2026-12-05).
>
> *Reconciliation 2026-12-07 (documentation only):* the status paragraph above and the AC-C7-8 row say OD-27 and
> OD-28 are "**open**" and that WP-C8 was "not started" — true on 2026-12-04, kept as that date's record, and **not
> the current state**: the direction of OD-27 / OD-28 is Owner-approved and database isolation is in force since M7
> ([tenant-isolation.md](tenant-isolation.md)); WP-C8 is implemented and tested by engineering
> ([wp-c8-acceptance-record.md](wp-c8-acceptance-record.md)). Still open: OD-29 and the details of OD-30.

## 1. What was built

| Area | Where |
|---|---|
| `businesses` (`business_id`), the append-only attribution log `business_identity_events`, the review queue `shop_building_reviews` | `commerce/models/business.py` |
| `shops.business_id NOT NULL`, `floor`, `unit`, `shop_number`, `entrance`, `wayfinding`, `location_status`, nullable `lat` / `lng`, the CHECK and the shop-location unique index; "a shop without a business joins its seller's initial business" | `commerce/models/seller.py` |
| The additive migration (PostgreSQL) and the SQLite upgrade | `commerce/core/database.py` (`_ADDITIVE_DDL`, `_upgrade_sqlite_business_identity`) |
| Business registration, owner-scoped reads, shop-location edits, duplicate rules, attribution | `commerce/services/businesses.py`, `commerce/routers/businesses.py`, `commerce/schemas/business.py` |
| `POST /shops` with `business_id`, location details and no point; listings refused on a shop without a point | `commerce/services/catalog.py`, `commerce/routers/sellers.py`, `commerce/schemas/catalog.py` |
| Building changes reported for review, never applied; unmapped shops exported as `unlink`; `reviews` / `accept` | `commerce/services/building_identity.py`, `commerce/scripts/building_references.py` |
| `business_id` and location details through the Weespas lookup | `weespas/routers/insar.py` (`GET /insar/shops/by-building`) |
| `business_identity_events` append-only for the runtime role | `ops/db/privileges.py` (`COMMERCE.append_only`) |
| Isolation design spike (not product code) | `dev/bench/commerce_isolation_spike.py`, [isolation-options.md](isolation-options.md) |
| Tests | `commerce/tests/test_business_identity.py`, `test_shop_location.py`, `test_building_reviews.py`, `test_business_migration.py`; additions in `test_privilege_separation_postgres.py`, `test_building_identity.py`, `weespas/tests/test_shops_by_building.py`; `dev/e2e/ws2_identity_e2e.py` |

The rules the implementation keeps are stated once, in [`commerce/README.md`](../../commerce/README.md)
("Building, business, shop location"). Where the implementation corrected the plan, and why:
[15 §5.1](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#51-wp-c7--implementation-record-2026-12-04).

## 2. The migration

| Step | PostgreSQL (`db_migrate apply`, as the owner role) | SQLite (development / tests) |
|---|---|---|
| New tables | `create_all` | `create_all` |
| One initial business per existing seller (trading name = storefront name; no legal name, no registration reference) | `INSERT … SELECT` guarded by `origin_seller_id` (unique) and `ON CONFLICT DO NOTHING`; runs only while `shops.business_id` is still nullable, i.e. in the migrating transaction | the same, in one `BEGIN IMMEDIATE` transaction |
| Every existing shop joins its seller's business; `business_id` becomes `NOT NULL` | `ADD COLUMN`, `UPDATE`, `SET NOT NULL` | the table is rebuilt in place by SQLite's documented procedure: same name, same rows, row count checked, foreign keys checked, rolled back on any error |
| Location details, `location_status`, nullable `lat` / `lng`, CHECK, unique index | `ADD COLUMN IF NOT EXISTS`, `DROP NOT NULL`, guarded `ADD CONSTRAINT`, `CREATE UNIQUE INDEX IF NOT EXISTS` | part of the rebuilt table |
| Idempotent | every statement is a no-op on a migrated database | a no-op once `shops.business_id` exists |
| Concurrent start-up | the whole list runs in one transaction under the schema advisory lock | `BEGIN IMMEDIATE`; a second process re-checks after waiting |

No shop row is created, deleted or re-keyed; the `shops` table is neither renamed nor dropped on PostgreSQL. Operating
note: migrate, then restart the service — the previous release cannot create shops once `business_id` is `NOT NULL`.
`gen_random_uuid()` needs PostgreSQL 13 or later (the project runs 14).

## 3. Acceptance criteria

| Criterion | Status | Proven by (executed) |
|---|---|---|
| **AC-C7-1** one building with ≥ 3 independent shop locations of ≥ 2 businesses; records stay separate | **PASS** | `test_business_identity.py::test_ac_c7_1_one_building_three_shops_two_businesses_stay_separate` (4 shops, 3 businesses, 2 owners in one building; separate listing rows; the other owner reads and writes nothing) and `::test_ac_c7_1_an_order_in_one_shop_is_invisible_to_the_other_business_of_the_building`; e2e: "ONE building lists THREE shops of TWO businesses" |
| **AC-C7-2** one business operating ≥ 2 shop locations in ≥ 2 buildings | **PASS** | `::test_ac_c7_2_one_business_operates_shops_in_two_buildings`; e2e: two checks against a real registry |
| **AC-C7-3** building discovery returns every eligible shop separately with its own `business_id` and `shop_id` | **PASS** | `::test_ac_c7_3_building_discovery_returns_each_shop_with_its_own_business_and_shop_id`; `weespas/tests/test_shops_by_building.py::test_m7_every_shop_is_a_separate_item_with_its_own_business_and_nothing_private`; e2e through the real Weespas → Commerce path |
| **AC-C7-4** a business without a shop and a shop without a building can be created; unmapped shops excluded from discovery | **PASS** | `::test_ac_c7_4_a_business_exists_without_any_shop`, `::test_ac_c7_4_shops_without_a_building_exist_and_are_not_discoverable`, `::test_an_unmapped_shop_even_if_marked_linked_is_never_discoverable`; `test_shop_location.py`; e2e |
| **AC-C7-5** duplicate business / shop identities refused by their own keys; two shops in one building are not duplicates | **PASS** | `::test_ac_c7_5_…` (five tests, eight cases: API refusal, the database's own refusal, same unit in one building by two businesses allowed) |
| **AC-C7-6** a building merge / split changes no business identity and causes no silent shop movement; WS2 reports the conflict for review | **PASS** | `test_building_reviews.py` (merge by duplicate correction, physical merge / split reported as conflict, split to an ambiguous point, retirement, acceptance by a named person, idempotence, CLI); e2e: a **real** `merge_into` and a **real** `retire` in the registry — 0 business changes, 0 shops moved by an apply, both reported, the move only after `accept`. *A split is not driven in the e2e; its registry outcomes are exercised in `test_building_reviews.py` only* |
| **AC-C7-7** existing shops assigned businesses additively; row counts and existing data preserved | **PASS** | `test_business_migration.py` on **SQLite and PostgreSQL**, starting from a database built and filled by the pre-M7 release (`5310772`): counts of every pre-M7 table and every pre-M7 shop / seller / listing value unchanged, one business per seller, idempotent, four concurrent upgrades; `test_schema_postgis.py` (older releases reach the fresh schema); `test_privilege_separation_postgres.py::test_a_previous_release_database_moves_into_the_model` (through `db_migrate apply` as the migrator) |
| **AC-C7-8** (as corrected in 15 §5) the OD-27 / OD-28 spike and owner-decision evidence delivered | **PASS** | `dev/bench/commerce_isolation_spike.py`: 31 of 31 expectations, exit 0; [isolation-options.md](isolation-options.md); register entries OD-27 / OD-28 updated, both **open** |

Also required by the assignment:

| Requirement | Status | Proven by |
|---|---|---|
| Registration reference (and legal name, owner id) private to the business owner | **PASS** | `::test_discovery_and_public_shop_reads_disclose_no_private_business_record`, `::test_another_owners_business_is_answered_exactly_as_one_that_does_not_exist`; the Weespas test above; three e2e checks |
| Public / private shop fields | **PASS** | `test_shop_location.py::test_location_details_are_public_only_through_building_discovery_of_a_linked_shop`; exact field sets asserted in `test_building_identity.py` and `test_business_identity.py` |
| Cross-shop denial | **PASS** | `::test_ac_c7_1_…` (404 on every read and write of another owner's business and shop), `test_shop_location.py::test_a_shop_that_is_not_the_callers_is_404_like_one_that_does_not_exist`; e2e |
| Audit attribution | **PASS** | `::test_every_identity_write_is_attributed_to_its_actor`; review events in `test_building_reviews.py`; migration events in `test_business_migration.py` |
| Least privilege | **PASS** | every new test runs in the PostgreSQL pass as `commerce_app`; `test_privilege_separation_postgres.py`: UPDATE / DELETE / TRUNCATE of `business_identity_events` and TRUNCATE of `businesses` refused (42501) for the runtime and the backup role; privilege audit clean after migration |
| New routes covered by the session authority | **PASS** | `test_authority_coverage.py` (walks the real route table) |
| A shop's building is the registry building InSAR records resolve to; no InSAR data reaches Commerce | **PASS** | e2e: a `commerce.shop` reference and an `insar.building_id` reference, both registered through `link-references`, resolve to the same `wsp_id`; Commerce's bundle, applied result and discovery answer name no InSAR record; a bundle in which Commerce names an InSAR reference is refused by the twin |

## 4. Runs

All on 2026-12-04 (the last runs ended 22:05 UTC — 2026-12-05 01:05 local), on the uncommitted working tree on top
of `5310772`, Python 3.12.16, PostgreSQL 14.24 + PostGIS 3.2.0, on a machine shared with four other workstreams.
Evidence directory: `~/.local/share/pe-evidence/m7-eng-2026-12-04-s0bde277a/commerce/`.

| Run | Command | Result | Evidence |
|---|---|---|---|
| Commerce suite, SQLite pass | `ci/test-backend.sh commerce` | **1 192 passed**, 0 failed, 0 skipped (floor 1 121: +71) | `commerce-full-run.console.log`, `junit/commerce.junit.xml` |
| Commerce suite, PostgreSQL + PostGIS pass, as `commerce_app` | the same command, second pass | **1 189 passed**, 0 failed, 0 skipped, 3 deselected by the runner as before (floor 1 118: +71); exit 0 | the same log, `junit/commerce-postgres.junit.xml` |
| WS2 cross-service check (Weespas, Commerce, twin API and worker, Redis, one PostgreSQL cluster — real processes) | `.ci-work/venvs/twin/bin/python dev/e2e/ws2_identity_e2e.py --out …` | **124 of 124 checks** (92 before M7 + 32), exit 0, 131.9 s; synthetic buildings | `ws2-e2e/ws2-identity-e2e.json`, `ws2-e2e/console.log` and the service logs |
| Concurrent start-up, fresh database | `dev/e2e/concurrent_startup_check.py --workers 4 --trials 1` | PASS: Weespas and Commerce, 4 concurrent start-ups each, all exit 0 | `concurrent-startup-check.console.log` |
| Weespas lookup tests | `pytest tests/test_shops_by_building.py tests/test_shops_on_map.py tests/test_authority_coverage.py` (Weespas environment) | 62 passed, exit 0 | `weespas-shops-by-building-tests.log` |
| Isolation spike | `dev/bench/commerce_isolation_spike.py --pg-url … --iterations 1000 --cycles 3` | 31 of 31 expectations, exit 0 | `spike/isolation-spike.json`, `spike/isolation-spike.console.log` |
| `ci/test-cross-service.sh release` | — | **NOT VERIFIED** by this workstream. It was not run: it starts the InSAR read application on the working data directory and creates `.venv` links in the service directories while four other workstreams were working in the same checkout. Its WS2 and concurrent-start-up parts were run directly (rows above); `downstream_revocation_e2e.py` was not run | — |

New tests: `test_business_identity.py` 24, `test_shop_location.py` 22, `test_building_reviews.py` 10,
`test_business_migration.py` 7 (3 on SQLite, 4 on PostgreSQL), `test_privilege_separation_postgres.py` +8 (four
statements × the runtime and the backup role) = **71** in each pass; Weespas `test_shops_by_building.py` +2.

**A defect this work introduced, found by the PostgreSQL pass and fixed.** The first full run failed 4 tests of
`test_seed_weesstock_credit.py::TestPurge` on PostgreSQL only (1 185 of 1 189): the development seeder's `--purge`
deletes its demo sellers, which the new foreign key `businesses.origin_seller_id` refused (SQLite does not enforce
foreign keys, so the SQLite pass was green). CONFIRMED DEFECT, fixed: the purge now also removes a demo seller's
initial business, that business's attribution events and its shops' building reviews, in foreign-key order, and the
purge tests assert it. The failed run is kept (`commerce-full-run-1-FAILED-4-purge-tests-on-postgres.console.log`);
the full run in the table is the one after the fix. Earlier and superseded runs are under `earlier-runs/` and
`spike/earlier-runs/`.

Static analysis of the changed product and spike files (bandit, and the ruff rules of `ci/security.sh`): no finding
added, no `# nosec` added (Commerce: the 4 findings of the baseline; the spike script, `weespas/routers/insar.py`
change and `ops/db/privileges.py` change: none new). The full `ci/security.sh` gates were not run by this workstream.

Existing assertions changed (two, both made **stricter** for the extended contract): in
`commerce/tests/test_building_identity.py`, `test_two_shops_in_one_building_are_both_returned` and
`test_by_building_carries_no_coordinates_or_owner` pinned the exact item shape of `POST /shops/by-building`; they now
pin the M7 shape (the same fields plus `business_id` and the five location details) and assert that the two shops
have different businesses. In `dev/e2e/ws2_identity_e2e.py` the list of FAR's shops used by four checks became three
shops (two businesses) and one check label was corrected ("several businesses" described two shops of one seller).
No test, floor, skip list or threshold was lowered or disabled.

## 5. Limits and what is not verified

| Item | Class |
|---|---|
| One owner's several businesses share one seller account; seller-scoped views (storefront, orders, credit profile) span them. Scoping by business / shop is WP-C8 … C10 | limitation, by scope |
| A business registered without a registration reference has no duplicate key; two such businesses of one owner are not recognised as one | limitation, stated in the README |
| The same registration reference may be registered by two different owners; references are not verified against any registry | limitation — verification is not in WP-C7 |
| No bound on how many businesses one account may register (the global admission control applies) | IMPROVEMENT OPPORTUNITY |
| A split is not driven end to end against the registry (merge and retirement are) | NOT VERIFIED end to end; unit-level only |
| The web clients (`weespas-frontend`, the InSAR frontend) were not checked against a shop with `lat` / `lng` null, nor do they show `business_id` or the location details yet | NOT VERIFIED |
| During a rolling deployment the previous release cannot create shops after the migration | operating note |
| Who may accept a building review (today: the named operator running the tool) | open detail for WP-C8 — recorded under OD-30. *(Superseded 2026-12-05 / 06: only an Owner-designated, Weespas-verified reviewer accepts, nobody is designated by default, and the database enforces it. Whether the business Owner or a Manager should confirm instead remains an open detail of OD-30.)* |
| Retention and account-erasure rules for `businesses` and `business_identity_events` | not implemented (Commerce has none for sellers either); rows proposed for the privacy documents |
| The agreement document itself is still not in the repository | unchanged (15 §0.2) |
