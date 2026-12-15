# WP-C8 — shop governance, permissions and tenant isolation: acceptance record (engineering)

> **2026-12-06. Engineering record — not an acceptance by the Project Owner. The work is uncommitted**, on
> `7b1ace5` (`main`). Backend and database only. What is built: [shop-governance.md](shop-governance.md).
> Statuses use only PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED; PASS only with an executed test of this record.
> Evidence directory: `~/.local/share/pe-evidence/m8-s7b1ace5/commerce/` — one log per group (the exact command, the
> working directory, start / end, the exit code, pytest's summary line).
>
> **Reconciliation 2026-12-07 (M8 follow-up hardening; documentation only — no test was re-run for it and no result
> changed).** The work was committed as `6934d44`; "uncommitted" above is the state of 2026-12-06. Every test file
> and test function named in §1 was checked to exist at `6934d44`. §0 was added so that four different things are
> never read as one. Two statements below were true on 2026-12-06 and are now history, marked in place: defect 3 of
> §4 (the stale F-1 note is now annotated in `tenant-isolation.md`) and the "pins will fail" remark of §5 / §6 (the
> integrator applied the two lines; `weespas/tests/test_db_readiness_unit.py` carries them at `6934d44`).
>
> **Reconciliation 2026-12-15 — OD-29 and OD-30 are DECIDED (Project Owner, 8 December 2026); not reopened.** This
> record is the state of 2026-12-06 / 07 and is kept as written. Where it says "OD-29 … open", "the details of OD-30
> … unresolved", "safe minimum" for who manages Staff, or "awaiting the Owner" about those two decisions, **§7**
> supersedes it: what the Owner decided, what was built for it on 2026-12-15, which rows of this record changed
> meaning, and the one item that is still the Owner's (the per-operation content of each duty profile). Still an
> engineering record — not an acceptance by the Project Owner.

## 0. Status at a glance — four things kept apart

| Kind | What it covers here | Where |
|---|---|---|
| **Implemented behaviour** | memberships and invitations; the permission engine with the **safe minimum** (Owner: governance; Manager: operations within the scope of the membership; Staff: the duty profile, every bundle **empty**; nothing financial delegable); in-app approvals; the decision log; row-level security derived from memberships in force; a purpose record per cross-shop operation | [shop-governance.md](shop-governance.md), [tenant-isolation.md](tenant-isolation.md) |
| **Passing test evidence** (engineering; not an Owner acceptance) | AC-C8-1, -2, -4, -5, -6, -8: PASS. AC-C8-7: PASS for the **mechanism only** — on a probe route under a test-only grid, because no production route is approval-required under the safe minimum. AC-C8-3: **NOT VERIFIED as written** (PASS only for what is tested; public fields outside plan §14.2's list remain — §3) | §1, §2 |
| **Proposed policy — awaiting the Owner, not in force** | the permission-grid **proposal** (`permission-grid-proposal.md` / `.json`, generated, marked NOT POLICY, refused by the loader). It is a proposal; it is not "the grid" | OD-29 |
| **Unresolved Owner decisions** | **OD-29** the detailed grid; the **details of OD-30** (how many Managers; whether a Manager may appoint a Manager; removal notice and hand-over; what happens to grants after a removal; who accepts a shop-building review — today, unchanged, the Owner-designated reviewer of M7); whether the pre-existing public fields of §3 stay public (AC-C8-3); OD-31 (WP-C10). Each safe-minimum choice made meanwhile: [shop-governance.md §6](shop-governance.md) | register OD-29 … OD-31 |

Not open, and not re-asked: the **direction** of OD-27 / OD-28 (Owner-approved; row-level security for private
Commerce data, scoped repositories kept, fail closed, no general bypass for `commerce_app`, cross-shop access only
for explicitly authorised purposes) and the settled part of OD-30 (the business Owner may appoint or replace the
Manager under the applicable governance rules, and reads the business's financial records read-only). The
implementation details inside the OD-27 / OD-28 direction that the Owner did not separately rule on are engineering
choices open to review (register, OD-27 / OD-28 reconciliation notes).

## 1. Acceptance criteria

| Criterion | Status | Proven by | Evidence log |
|---|---|---|---|
| **AC-C8-1** API: a member of shop A gets 404 / 403 for every private record of shop B over the full route inventory | **PASS** | `tests/test_tenant_isolation_api.py` (4 tests): all 92 routes × the Owner, the Manager and a Staff member of A aimed at B (276 requests; 138 must-refuse requests refused; no private value of B in any response; every private row of B unchanged); the counter-proof by B's Owner; the symmetric direction; spoofed scope headers / parameters ignored | `ac-c8-1-api-isolation-{sqlite,postgres}.log` |
| **AC-C8-2** direct SQL as `commerce_app` with shop A's verified context reaches no private row of B; no context ⇒ no row | **PASS** | `tests/test_governance_isolation_postgres.py`: `test_ac_c8_2_…` — exact reach of 12 principals (incl. none) on the five governance tables; 15 cross-boundary writes touch 0 rows; 44 forgery statements refused (policy / guard / constraint); the legitimate statements succeed. The M7 tables: `tests/test_tenant_isolation_postgres.py` (unchanged assertions, + the governance tables) | `ac-c8-2-4-5-8-database-and-readiness-realroles.log`, `m7-isolation-regression-realroles.log` |
| **AC-C8-3** public discovery without shop context, published fields only | **NOT VERIFIED as written; PASS for what is tested** | `tests/test_public_discovery_fields.py` (4 tests): each of the 18 discovery routes answers 200 for a person with no business and no membership; no never-public field name or private value in any response; each field set pinned. **Not met as written:** fields that were public before WP-C8 and are not in the §14.2 list remain (§3 below) — removing them changes customer-facing responses and is the Owner's decision | `ac-c8-3-public-discovery-{sqlite,postgres}.log` |
| **AC-C8-4** ≥ 1 000 interleaved requests for two shops on a shared pool, 0 leaks | **PASS** | `test_governance_isolation_postgres.py::test_ac_c8_4_one_thousand_interleaved_requests_of_two_shops_on_a_shared_pool_leak_nothing`: 1 040 API requests, 8 threads, a pool of 2 connections as `commerce_app`: 0 leaks, 0 errors; no idle pooled connection carries a principal. (Transaction level, M7: 2 400 pooled transactions, `test_tenant_isolation_postgres.py`) | `ac-c8-2-4-5-8-…-realroles.log`, `commerce-c8-pool-interleaved.json` |
| **AC-C8-5** a revoked / ended membership is refused on the next request while the Weespas session stays valid | **PASS** | API: `tests/test_revocation_midsession.py` (3 tests; a real HTTP session authority answering "active" throughout; the first request after the revocation is 404). Database: `test_ac_c8_5_a_revoked_membership_is_refused_on_the_next_statement_of_an_open_transaction`, `test_ac_c8_5_a_membership_past_its_end_is_refused_on_the_next_statement` | `ac-c8-5-revocation-api-{sqlite,postgres}.log`, `ac-c8-2-4-5-8-…-realroles.log` |
| **AC-C8-6** every route declares a permission; an undeclared route fails | **PASS** | `tests/test_permission_coverage.py` (7 tests); `main.py` refuses to import with an undeclared route (`permissions.check_routes`) | `ac-c8-6-permission-coverage-{sqlite,postgres}.log` |
| **AC-C8-7** approval-required without approval refused; with approval both persons recorded | **PASS** (mechanism only; no production route is approval-required under the safe minimum, so no production operation exercises it) | `tests/test_permission_engine.py::test_ac_c8_7_…` (7 tests) on a probe route declared and enforced as a production route, under a synthetic, **test-only** grid (not the proposal, not an approved grid); + `test_the_database_refuses_a_decision_that_claims_an_approval_it_does_not_have`; database: the forgery cases of AC-C8-2 | `ac-c8-7-permission-engine-approvals-{sqlite,postgres}.log` |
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

*Scope of that sentence, stated 2026-12-07:* "never in a public response" is tested on the **18 discovery routes**.
One `self` route is outside it and does return a quantity: `GET /me/saves` answers the full `ListingOut` of each
saved listing, with another seller's `stock_qty` and `low_stock_threshold` (finding F-3 of
[tenant-isolation.md §5](tenant-isolation.md), M7, unchanged). It is one more reason AC-C8-3 is NOT VERIFIED as
written, and it is the Owner's ruling with the table above.

## 4. Defects found

| # | Defect | Where | State |
|---|---|---|---|
| 1 | The PostgreSQL test harness left an engine on the TEMPLATE database to the garbage collector; when the collector was late, the first tests of a PostgreSQL pass failed with `source database … is being accessed by other users` | `commerce/tests/conftest.py` (`_pg_template`; since the OD-30 hardening) | **Fixed**: the engine is disposed, and the fixture now fails by itself, naming the cause, if anything stays connected to the template |
| 2 | On PostgreSQL, a signed-in visitor whose heartbeat reuses the `session_id` another signed-in visitor already used for the same shop gets **500** (the other visitor's row is invisible under row security, the insert hits the unique index, the retry finds no row) | `commerce/services/shop_views.py` `record_heartbeat` (M7) | **Not fixed — OPEN DEFECT** (customer-facing behaviour outside WP-C8; nothing leaks — the caller only fails its own heartbeat). Reported. *2026-12-07:* still open at `6934d44` (the code path is unchanged; not re-executed for this note); no test pins it; also listed in §5. ***2026-12-07, engineering correction (after `fa1fc89`; not yet integrated or accepted):*** reproduced through the heartbeat route on PostgreSQL 14 as the runtime role under the production policies (500; the same 500 for a *signed-out* heartbeat on a session id a signed-in visitor used — a logout on the same browser — which this row did not name), then corrected: the upsert key of `shop_view_events` is now (shop, session id, viewer) — `ux_shop_view_events_shop_session_viewer`, the anonymous viewer being one more viewer — instead of (shop, session id). Each visitor gets and refreshes a row of its own; no policy, grant or role changed; the second visitor's answer is a first visit's, so nothing about the first is observable. Existing databases: the additive DDL builds the new index, then drops `ux_shop_view_events_shop_session` (no row changes). Pinned by `commerce/tests/test_heartbeat_session_collision_postgres.py` (both passes). Details: [tenant-isolation.md](tenant-isolation.md) §4 no. 3 |
| 3 | `docs/commerce/tenant-isolation.md` §5 F-1 says `GET /shops/{shop_id}/seller` answers "any signed-in caller": the route requires the service scope (403 otherwise) | documentation | Not edited on 2026-12-06 (the finding table is the M7 record); stated here. *2026-12-07:* a dated note at F-1 in `tenant-isolation.md` §5 now says so (the M7 row is kept); verified in `commerce/routers/sellers.py` — `require_scope("resolve:shop-owner")`, declared `platform` |

## 5. What this work did not do

- No seller-console screen (built afterwards against [shop-governance.md §4](shop-governance.md)).
- Members cannot yet operate the M7 seller routes (catalogue, stock, orders, …): owner-account bound; WP-C9 / WP-C10.
- No financial delegation, payment, refund, notification, discovery, chat or reputation work (WP-C9 … C13).
- No Owner-approved grid: the proposal is a document ([permission-grid-proposal.md](permission-grid-proposal.md)).
- No PIN: approvals are in-app decisions of the signed-in approver.
- **Open defect carried forward (§4 no. 2):** on PostgreSQL a signed-in visitor's heartbeat that reuses a
  `session_id` another signed-in visitor used for the same shop answers 500. An M7 defect, not fixed by WP-C8.
  *(2026-12-07, engineering correction: corrected after `fa1fc89` — see the dated entry at §4 no. 2. The sentence
  above is the state of this record's date and is kept.)*
- AC-C8-7 is proven on a probe route under a test-only grid; AC-C8-3 is NOT VERIFIED as written (§1, §3).
- `ci/baselines/test-floors.json`, `weespas/tests/test_db_readiness_unit.py` (which pins the Commerce role model:
  `COMMERCE.readonly`, `COMMERCE.append_only`) and the plan / register documents were not edited — outside this
  workstream's directories; the pins need the two lines of §6. *(State of 2026-12-06. Since then the pins were
  updated by the integrator, and the plan and register carry dated reconciliation notes.)*
- `ci/test-cross-service.sh`, the browser suites and `ci/security.sh` were not run by this workstream (NOT RUN).
  Checked directly: `bandit` over the changed service modules — no finding, and the same 13 suppressed findings of
  `core/rls.py` as on `7b1ace5` (no `# nosec` added); `ruff` (E9, F63, F7, F82) clean.

## 6. For the integrator

`weespas/tests/test_db_readiness_unit.py` pins the Commerce role model and will fail until it follows it
*(written 2026-12-06; done — the file carries these assertions at `6934d44`)*:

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

## 7. Reconciliation 2026-12-15 — OD-29 and OD-30 as decided by the Project Owner (8 December 2026)

Engineering record of the M9 / WP-C9 completion work of 2026-12-15 on baseline `10b4fa9` (uncommitted at the time of
this note). Nothing above was rewritten. Built behaviour: [shop-governance.md §8](shop-governance.md). Evidence
(commands, counts, logs, JUnit): [wp-c9-acceptance-record.md §7](wp-c9-acceptance-record.md).

### 7.1 The four kinds of §0, as they stand now

| Kind | 2026-12-15 |
|---|---|
| **Implemented behaviour** | as §0, **plus**: a Manager invites, assigns a predefined duty profile to, deactivates, reactivates and removes **Staff within the scope of its own membership** — API, permission engine and database policies; Staff manage nobody; the Owner alone appoints and removes a Manager. Deactivation is a reversible suspension of a Staff membership, refused on the next request / statement like a revocation. Every duty-profile bundle is still **empty** |
| **Passing test evidence** (engineering; not an Owner acceptance) | the WP-C8 criteria were not re-established as a whole by this note. Re-run on 2026-12-15, after the change, with the result recorded in the WP-C9 record §7: `test_memberships.py`, `test_permission_engine.py`, `test_permission_coverage.py`, `test_revocation_midsession.py`, `test_governance_isolation_postgres.py`, `test_governance_migration.py`, `test_tenant_isolation_api.py`, and the new `test_staff_management.py`, `test_staff_management_postgres.py`, `test_staff_management_migration.py` |
| **Proposed policy — awaiting the Owner, not in force** | unchanged in substance: the permission-grid proposal is still a proposal (NOT POLICY, no approval reference, refused by the loader). It is now what the Owner is asked to approve as **the content of the approved duty profiles** |
| **Owner decisions** | **Decided 2026-12-08, recorded 2026-12-15:** OD-29 (the model: predefined, Owner-approved duty profiles; default deny; Staff grant nothing) and OD-30 (the Owner alone appoints and removes Managers; Managers manage Staff within their scope; no Manager appoints or removes a Manager; nobody grants beyond their own permissions and scope). **Still the Owner's:** the per-operation content of each duty profile (no Owner-approved record of it exists in the repository); how many Managers per scope; removal notice and hand-over; what happens to grants and approvals of a removed Manager; who accepts a shop-building review; whether the public fields outside §14.2 stay public (AC-C8-3); OD-31 (WP-C10) |

### 7.2 Statements of this record that changed meaning (kept above as history)

| Where | Was (2026-12-06 / 07) | Is (2026-12-15) |
|---|---|---|
| §0 "Implemented behaviour"; §1 AC-C8-2 "exact reach of 12 principals" | a Manager reads no membership but its own | a Manager also reads the **Staff** memberships and Staff invitations of its scope; never a Manager's. The pinned reach matrix of `test_governance_isolation_postgres.py` was changed for the three Managers of its fixture, and nothing else in it |
| §1 AC-C8-2 "15 cross-boundary writes touch 0 rows; 44 forgery statements refused" | included a business-wide Manager revoking a Staff member, withdrawing a Staff invitation and inviting Staff — refused | those three are now the Manager's right. Each was **replaced** by the same statement from a Manager outside the scope, plus statements against a Manager and against itself: 18 cross-boundary writes and 47 forgery statements in that file today; the Manager boundary itself is `test_staff_management_postgres.py` |
| §1 "Memberships, invitations, governance rules — `test_memberships.py` (39 tests)" | "only the Owner invites, removes and reads the members" for a Manager **and** a Staff member | the Staff case stays (extended to deactivation and to self-invitation); the Manager case moved to `test_staff_management.py` and asserts the decision |
| §1 "Permission engine — safe minimum" | kind `governance` held every `staff.*` management permission: Manager denied | kind `staff_management` (Owner, Manager; fixed; no grid) holds the Staff-management permissions; `governance` keeps what names a Manager and the audit log |
| §5 "No Owner-approved grid" | open decision | the model is decided; the content is still not approved — unchanged in effect: every bundle is empty |

### 7.3 Defects found on 2026-12-15 in the WP-C8 code

| # | Defect | Where | State |
|---|---|---|---|
| 4 | **A Staff invitation or membership with NO duty profile passed the database.** `ck_membership_invitations_duty_profile` / `ck_memberships_duty_profile` are `… OR (role = 'staff' AND duty_profile IN (…))`; with `duty_profile` NULL the expression is NULL, and a CHECK passes on NULL. The service refused it (422), so no route could write one; a holder of the runtime credential with an Owner's verified context could, by direct SQL. Such a Staff member would have held the member basics only (no profile: every operation denied) — fail-closed, but not the "predefined duty profile" rule | `commerce/models/governance.py` `_ROLE_PROFILE_CHECK` (M8) | **Fixed at the guards** (`membership_invitations_guard`, `memberships_guard`: 23514 for every writer; the SQLite insert trigger too). The CHECK text was left as it is — replacing a constraint is not additive; the guard is installed by the same migration run on a fresh and on an upgraded database. Proven: `test_staff_management_postgres.py::…[a-manager-assigns-staff-without-a-profile]` |
| 5 | The evidence directory this record cites (`~/.local/share/pe-evidence/m8-s7b1ace5/commerce/`) is **not present** on the machine of 2026-12-15 | this record, header | Not recoverable by engineering. The PASS statuses above therefore rest on the record's own text, not on logs that can be opened today; what was re-run on 2026-12-15 is listed in the WP-C9 record §7 with its own logs |
