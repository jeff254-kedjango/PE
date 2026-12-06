# WP-C8 — shop governance, permissions and tenant isolation: acceptance record (engineering)

> **2026-12-06. Engineering record — not an acceptance by the Project Owner. The work is uncommitted**, on
> `7b1ace5` (`main`). Backend and database only. What is built: [shop-governance.md](shop-governance.md).
> Statuses use only PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED; PASS only with an executed test of this record.
> Evidence directory: `~/.local/share/pe-evidence/m8-s7b1ace5/commerce/` — one log per group (the exact command, the
> working directory, start / end, the exit code, pytest's summary line).

## 1. Acceptance criteria

| Criterion | Status | Proven by | Evidence log |
|---|---|---|---|
| **AC-C8-1** API: a member of shop A gets 404 / 403 for every private record of shop B over the full route inventory | **PASS** | `tests/test_tenant_isolation_api.py` (4 tests): all 92 routes × the Owner, the Manager and a Staff member of A aimed at B (276 requests; 138 must-refuse requests refused; no private value of B in any response; every private row of B unchanged); the counter-proof by B's Owner; the symmetric direction; spoofed scope headers / parameters ignored | `ac-c8-1-api-isolation-{sqlite,postgres}.log` |
| **AC-C8-2** direct SQL as `commerce_app` with shop A's verified context reaches no private row of B; no context ⇒ no row | **PASS** | `tests/test_governance_isolation_postgres.py`: `test_ac_c8_2_…` — exact reach of 12 principals (incl. none) on the five governance tables; 15 cross-boundary writes touch 0 rows; 44 forgery statements refused (policy / guard / constraint); the legitimate statements succeed. The M7 tables: `tests/test_tenant_isolation_postgres.py` (unchanged assertions, + the governance tables) | `ac-c8-2-4-5-8-database-and-readiness-realroles.log`, `m7-isolation-regression-realroles.log` |
| **AC-C8-3** public discovery without shop context, published fields only | **NOT VERIFIED as written; PASS for what is tested** | `tests/test_public_discovery_fields.py` (4 tests): each of the 18 discovery routes answers 200 for a person with no business and no membership; no never-public field name or private value in any response; each field set pinned. **Not met as written:** fields that were public before WP-C8 and are not in the §14.2 list remain (§3 below) — removing them changes customer-facing responses and is the Owner's decision | `ac-c8-3-public-discovery-{sqlite,postgres}.log` |
| **AC-C8-4** ≥ 1 000 interleaved requests for two shops on a shared pool, 0 leaks | **PASS** | `test_governance_isolation_postgres.py::test_ac_c8_4_one_thousand_interleaved_requests_of_two_shops_on_a_shared_pool_leak_nothing`: 1 040 API requests, 8 threads, a pool of 2 connections as `commerce_app`: 0 leaks, 0 errors; no idle pooled connection carries a principal. (Transaction level, M7: 2 400 pooled transactions, `test_tenant_isolation_postgres.py`) | `ac-c8-2-4-5-8-…-realroles.log`, `commerce-c8-pool-interleaved.json` |
| **AC-C8-5** a revoked / ended membership is refused on the next request while the Weespas session stays valid | **PASS** | API: `tests/test_revocation_midsession.py` (3 tests; a real HTTP session authority answering "active" throughout; the first request after the revocation is 404). Database: `test_ac_c8_5_a_revoked_membership_is_refused_on_the_next_statement_of_an_open_transaction`, `test_ac_c8_5_a_membership_past_its_end_is_refused_on_the_next_statement` | `ac-c8-5-revocation-api-{sqlite,postgres}.log`, `ac-c8-2-4-5-8-…-realroles.log` |
| **AC-C8-6** every route declares a permission; an undeclared route fails | **PASS** | `tests/test_permission_coverage.py` (7 tests); `main.py` refuses to import with an undeclared route (`permissions.check_routes`) | `ac-c8-6-permission-coverage-{sqlite,postgres}.log` |
| **AC-C8-7** approval-required without approval refused; with approval both persons recorded | **PASS** (mechanism; no production route is approval-required under the safe minimum) | `tests/test_permission_engine.py::test_ac_c8_7_…` (7 tests) on a probe route declared and enforced as a production route, under a synthetic grid; + `test_the_database_refuses_a_decision_that_claims_an_approval_it_does_not_have`; database: the forgery cases of AC-C8-2 | `ac-c8-7-permission-engine-approvals-{sqlite,postgres}.log` |
| **AC-C8-8** a cross-shop service operation runs only under its own identity and records its purpose | **PASS** | `test_governance_isolation_postgres.py::test_ac_c8_8_…` (3 tests): each purpose role records its own purpose under its `session_user`; another purpose, another role name and the runtime role are refused (42501); a real route (WeesStock market) runs on `commerce_weesstock` and leaves its record | `ac-c8-2-4-5-8-…-realroles.log` |

Further required evidence:

| Subject | Status | Proven by | Evidence log |
|---|---|---|---|
| Memberships, invitations, governance rules | **PASS** | `tests/test_memberships.py` (39 tests) | `memberships-invitations-governance-{sqlite,postgres}.log` |
| Permission engine: catalogue, safe minimum, grid validation, generated documents | **PASS** | `tests/test_permission_engine.py` (97 tests incl. one per catalogue permission) | as AC-C8-7 |
| Attribution of every sensitive action | **PASS** | engine routes: `test_memberships.py`, `test_permission_engine.py`; the 24 sensitive M7 owner-account routes: `tests/test_owner_action_attribution.py` (3 tests) | `attribution-owner-account-routes-{sqlite,postgres}.log` |
| Upgrade from the previous schema (`7b1ace5`), no data loss, fresh-install parity | **PASS** | `tests/test_governance_migration.py` (3 tests × SQLite, PostgreSQL) | `upgrade-and-fresh-parity-both-engines.log` |
| Readiness refuses a database missing a protection | **PASS** | `test_production_start_up_refuses_a_database_missing_a_governance_protection` (15 cases), `test_start_up_refuses_a_runtime_role_that_could_rewrite_the_decision_log_or_a_missing_table`, `test_the_installation_is_idempotent_and_replaces_a_tampered_governance_policy` | `ac-c8-2-4-5-8-…-realroles.log` |

## 2. Full tier

`PE_ALLOW_DEV_KEYGEN=1 PE_REPORTS=<evidence>/full-tier bash ci/test-backend.sh commerce` (cwd: the repository root),
log `full-tier/run.log`:

| Pass | Executed | Passed | Failed | Skipped | Floor (unchanged in this work) |
|---|---:|---:|---:|---:|---:|
| SQLite (`commerce`) | 1 682 | 1 682 | 0 | 0 | 1 365 |
| PostgreSQL as `commerce_app` (`commerce-postgres`) | 1 679 | 1 679 | 0 | 0 | 1 362 |

Exit code 0, "all steps passed"; both floor steps pass; the no-skip guard reports 0 skipped / xfailed in both passes.
The PostgreSQL pass deselects three SQLite-only tests by the script's own, unchanged rule (so 1 679 = 1 682 − 3).
Run 2026-12-06 17:46 – 18:37 UTC on a shared machine (SQLite 22 min 25 s, PostgreSQL 28 min 43 s). Logs:
`full-tier-run.log` (the command, the working directory, start / end, the exit code and the script's summary),
`full-tier/commerce.log`, `full-tier/commerce-postgres.log`, `full-tier/steps.tsv`, the JUnit files. The run was made
on the final tree; the per-criterion logs of §1 were produced after it, on the same tree. 262 of the tests are the
nine WP-C8 suites' (`test_memberships` 39, `test_permission_engine` 97, `test_permission_coverage` 7,
`test_governance_isolation_postgres` 99, `test_governance_migration` 6, `test_owner_action_attribution` 3,
`test_public_discovery_fields` 4, `test_revocation_midsession` 3, `test_tenant_isolation_api` 4).

The floors in `ci/baselines/test-floors.json` were not edited by this workstream (the file is outside its
directories): they can be raised to the counts above.

## 3. AC-C8-3 — public fields that are not in the §14.2 list (unchanged, reported)

Pinned per route in `tests/test_public_discovery_fields.py` (`PUBLISHED`, `BEYOND_14_2`):

| Where | Fields public today, not named in §14.2 |
|---|---|
| shop card / storefront | `seller_id`, `contact`, `handle`, `lat`, `lng`, `created_at`, `property_uuid`, `building_identity_status`, `location_status`, `display_name` |
| listing | `seller_id`, `pricing_mode`, `post_kind`, `lat`, `lng`, `created_at`, `currency` |
| feed | `distance_m`, `score`, `save_count`, `comment_count`, `boost_tier`, `is_sponsored`, `is_promoted` |
| shop profile | `follower_count`, `following`, `contact` |
| comment thread | `author_uuid`, `author_name` (the commenter's Weespas id is in the public thread) |
| WeesStock market — **consenting sellers only** | revenue, order counts, buyer counts, rates (sales and finance figures; consent enforced by the database; OD-25 / PRIV-SHOP-04) |

Never in a public response (tested by name and by value): stock quantities, supplier data, staff and membership
data, orders, receipts, inquiries, presence entries, registration references, the legal name, the business owner's
id. `GET /shops/{shop_id}/seller` (the owner's Weespas id, for the Weespas contact uplink) requires the service
scope and is declared `platform`, not discovery.

## 4. Defects found

| # | Defect | Where | State |
|---|---|---|---|
| 1 | The PostgreSQL test harness left an engine on the TEMPLATE database to the garbage collector; when the collector was late, the first tests of a PostgreSQL pass failed with `source database … is being accessed by other users` | `commerce/tests/conftest.py` (`_pg_template`; since the OD-30 hardening) | **Fixed**: the engine is disposed, and the fixture now fails by itself, naming the cause, if anything stays connected to the template |
| 2 | On PostgreSQL, a signed-in visitor whose heartbeat reuses the `session_id` another signed-in visitor already used for the same shop gets **500** (the other visitor's row is invisible under row security, the insert hits the unique index, the retry finds no row) | `commerce/services/shop_views.py` `record_heartbeat` (M7) | **Not fixed** (customer-facing behaviour outside WP-C8; nothing leaks — the caller only fails its own heartbeat). Reported |
| 3 | `docs/commerce/tenant-isolation.md` §5 F-1 says `GET /shops/{shop_id}/seller` answers "any signed-in caller": the route requires the service scope (403 otherwise) | documentation | Not edited (the finding table is the M7 record); stated here |

## 5. What this work did not do

- No seller-console screen (built afterwards against [shop-governance.md §4](shop-governance.md)).
- Members cannot yet operate the M7 seller routes (catalogue, stock, orders, …): owner-account bound; WP-C9 / WP-C10.
- No financial delegation, payment, refund, notification, discovery, chat or reputation work (WP-C9 … C13).
- No Owner-approved grid: the proposal is a document ([permission-grid-proposal.md](permission-grid-proposal.md)).
- No PIN: approvals are in-app decisions of the signed-in approver.
- `ci/baselines/test-floors.json`, `weespas/tests/test_db_readiness_unit.py` (which pins the Commerce role model:
  `COMMERCE.readonly`, `COMMERCE.append_only`) and the plan / register documents were not edited — outside this
  workstream's directories; the pins need the two lines of §6.
- `ci/test-cross-service.sh`, the browser suites and `ci/security.sh` were not run by this workstream (NOT RUN).
  Checked directly: `bandit` over the changed service modules — no finding, and the same 13 suppressed findings of
  `core/rls.py` as on `7b1ace5` (no `# nosec` added); `ruff` (E9, F63, F7, F82) clean.

## 6. For the integrator

`weespas/tests/test_db_readiness_unit.py` pins the Commerce role model and will fail until it follows it:

```python
assert P.COMMERCE.readonly == () and P.COMMERCE.submitter_roles == ("commerce_ranking", "commerce_weesstock")
assert set(P.COMMERCE.append_only) == {"order_events", "receipts", "business_identity_events",
                                       "building_reviewer_designations", "permission_decisions",
                                       "service_purpose_records"}
```

Deployment order is unchanged: provision the role model (it re-applies the grants: the two read purposes gain INSERT
on `service_purpose_records` only), `db_migrate apply`, start the release. No new setting is required;
`COMMERCE_PERMISSION_GRID_FILE`, `MEMBERSHIP_INVITATION_TTL_HOURS`, `MEMBERSHIP_INVITATION_MAX_TTL_HOURS` and
`APPROVAL_TTL_MINUTES` are optional.
