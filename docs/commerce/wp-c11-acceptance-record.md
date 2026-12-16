# WP-C11 — Social Commerce and Twin City Commerce discovery: acceptance record (engineering)

> **2026-12-16, round 3 (completion and hardening). Engineering record — not an acceptance by the Project Owner. The
> work is uncommitted**, on baseline `8199009` (`main`), in a tree other workstreams edit concurrently. Statuses:
> PASS / FAIL / NOT RUN / DATA-BLOCKED / NOT VERIFIED; PASS only with an executed test of this record. Round-3
> evidence: `~/.local/share/pe-evidence/2026-12-16-r3/wp-c11/`. Sections R1 … R8 are round 3; §1 … §8 below them are
> the round-2 record, kept for history (its browser evidence stubbed Weespas / Commerce and the twin's identity answer
> — it is NOT real-integration evidence).

## R1. What round 3 changed

| Area | Change | Files |
|---|---|---|
| Service-to-service auth | Weespas door decides the session, requires a device session (`sid`), rate-limits per user, mints a 60 s `read:feed`-only Commerce token bound to `sub` + `sid` + `ae` with the EXISTING RS256 minter (`create_commerce_token(…, ttl_seconds=)`, additive), calls Commerce once (no retry, no redirect, bounded timeout), filters the answer through its own allow-list, answers failures explicitly (`<list>: null, partial: true, status: unavailable, reason`). Four new door routes (`neighbourhoods`, `shops`, `products`, `dev/placements`). Commerce discovery routes now REQUIRE `read:feed`. | `weespas/services/commerce_discovery_client.py`, `weespas/routers/insar_discovery.py`, `weespas/services/auth_service.py` (one optional parameter + `iat`), `weespas/core/config.py` (two appended settings), `commerce/routers/discovery.py` |
| Twin admission field | `GET /v1/assets/{wsp_id}` publishes `admission_record: {present, admitted_at}` to every reader (read from the existing `v_identity_admission`; NO migration; the evidence stays reviewer-only). **Lead informed: an edit of `twin/api/app.py`.** | `twin/api/app.py`, `twin/tests/test_discovery_admission_record.py` |
| Twin client | Fail-closed identity verification (`verifyIdentity`), bounded twin / Weespas fetches, session-keyed cache with TTL + revalidation, markers only from drawn tiles inside the view, marker spreading, coarse-pointer hit targets, standalone shop points, development-only labelled simulated placements, the discovery workbench (4 filter kinds, profile, catalogue, comparison, keyboard list of buildings in view, order link), honest loading / unavailable / withheld / unverified states. | `src/lib/workspace/commerceDiscovery.ts`, `src/components/workspace/{DiscoveryWorkbench,CityWorkspace,WorkspaceMap,BuildingShops}.tsx` (+ tests) |
| Ratings | Durable provenance (`synthetic_provenance`, the seeder's table) is the source of truth: a review is excluded when its review / order / reviewer account / listing / listing's shop is recorded; `demo-` kept as a second guard; provenance unreadable → `available: false` (fail safe). Round 3 found and fixed a correlation bug (the shop check's scalar subquery was uncorrelated — PostgreSQL refused it and the fail-safe published "unavailable"; now a join). | `commerce/services/discovery.py`, `commerce/schemas/discovery.py` |
| Simulated placements | `GET /api/v1/discovery/dev/placements` (Commerce) and `/insar/discovery/dev/placements` (Weespas): development only (404 in production whatever the flag; off unless `COMMERCE_DISCOVERY_DEV_PLACEMENTS=1` / `INSAR_DISCOVERY_DEV_PLACEMENTS=true` with `APP_ENV` development/test), labelled rows only, no candidate / tile / run id. | as above |
| Catalogue | `products?shop_id=` (one shop's public catalogue). | `commerce/services/discovery.py`, router |
| Weespas trade | `ratingText` shows "Ratings unavailable" for `available: false`. | `weespas-frontend/src/api/discovery.ts` (+ test) |
| Live journey | Orchestrator + spec + config (real Weespas + Commerce + Twin + both web clients on disposable DBs). | `twin/e2e/discovery_fullstack.py`, `twin/e2e/discovery-fullstack.live.cjs`, `twin/e2e/playwright.discovery.config.cjs`; the stubbed spec `twin/e2e/commerce-discovery.e2e.cjs` updated for the new fields (not re-run this round) |
| Pinned inventories (legitimate surface changes) | 9 discovery routes (+ dev placements), rating `available`, 15 telemetry routes in Weespas, sweep queries; the permission catalogue regenerated. | `commerce/tests/{test_public_discovery_fields,test_discovery_public_fields,test_tenant_isolation_api,operations_support,test_discovery_postgres}.py`, `weespas/tests/test_authority_coverage.py`, `docs/commerce/permission-catalogue.md` |

## R2. Auth flow (exact)

Twin browser → `GET {weespas}/api/v1/insar/discovery/…` with `Authorization: Bearer <Weespas telemetry token>` →
`require_insar_telemetry_principal` (RS256/HS256 verify, session authority: active account, current `auth_epoch`,
device session not revoked; 401 / 503) → `sid` required → rate limit → `mint_discovery_token`:
`{"sub": <user id>, "role": "user", "scope": "commerce_trade", "scopes": ["read:feed"], "ae": <epoch>, "sid": <session>,
"iat": now, "exp": now + 60 s}` (TTL clamped 10 … 300 s), signed RS256 with Weespas' existing key (HS256 dev fallback
unchanged) → one `GET {commerce}/api/v1/discovery/…` (connect ≤ 2 s, read ≤ 3 s, `Retry(total=0, read=False, …)`,
`allow_redirects=False`, `trust_env=False`) → Commerce `get_current_principal`: RS256 public key, `exp`, audience
`commerce_trade`, then `POST {weespas}/internal/auth/introspect` (Commerce's own secret) → inactive for a revoked
session or a rotated epoch → 401 → the door answers `unavailable` / `commerce-auth-refused`; `require_scope("read:feed")`
→ 403 without it. The minted token exists only in a local variable; it is never returned, logged (failure lines carry
a fixed reason code), placed in a URL or in client state.

## R3. Identity check, cache and marker rules

Identity (twin, fail closed): object for exactly the canonical `wsp_id`; `kind == building`; `status == active`;
`origin_class` ∈ {satellite_derived, field_observation, external_reference} (missing / unknown / `simulated` → no);
`admission_record.present === true`; `identity.wsp_id == wsp_id`, `identity.status == active`, `identity.current` a
non-empty array of canonical ids containing `wsp_id`. 404 → ineligible (unresolved); timeout (6 s) / network / 5xx /
non-JSON → unverified. Cache: per session key `sub:sid:ae` (decoded from the telemetry token, used only to scope the
cache); a different key empties it; cards and verdicts live ≤ 60 s; verdicts older than half the revalidation period
(30 s; a development build may shorten it) are re-asked on each tick; an unverified answer is never cached; a changed
verdict drops the building's cards; an expired verdict is not eligible. Markers: only for identities in the features
of the tiles drawn NOW, anchor inside the reported view bbox, one per building, count = its cards; colliding markers
are spread on rings (each keeps its own button); async answers are merged into the cache and the shown set is always
derived from the CURRENT view (never dropped, never a stale overwrite).

## R4. Tests (round 3; under the shared lock; 0 skipped everywhere — PE_CI_GUARD / pytest_pe_guard for pytest)

| Run (evidence file stem) | Command (abridged) | DB / role | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|---|
| `wc11-commerce-pg-2` | `pytest test_discovery_contract test_discovery_public_fields test_area_filters test_public_discovery_fields test_tenant_isolation_api test_api_disclosure test_permission_coverage test_permission_engine test_financial_permissions::…discovery… test_discovery_postgres` | disposable PostgreSQL 14 + PostGIS, as `commerce_app` (restricted runtime role, production policies) | 0 | 169 / 169 / 0 / 0 | 2316 s |
| `wc11-commerce-sqlite-2` | the same minus `test_discovery_postgres` | SQLite per test | 0 | 165 / 165 / 0 / 0 | 887 s |
| `wc11-weespas-1` | `pytest test_insar_discovery test_authority_coverage test_shops_by_buildings test_internal_auth` | suite SQLite + private Redis | 0 | 77 / 77 / 0 / 0 | 193 s |
| `wc11-twin-1` | `pytest test_discovery_admission_record test_twin_api::test_lookup_by_permanent_identity test_twin_api::test_restricted_dwellings_…` | disposable PostgreSQL + PostGIS, twin role model | 0 | 4 / 4 / 0 / 0 | 155 s |
| `wc11-twin-frontend-1` | `tsc -b --noEmit`; `vitest run commerceDiscovery DiscoveryPopup TwinBuildingInsarShops DiscoveryWorkbench CityWorkspace twinShops` | jsdom (component tests — not browser evidence) | 0 / 0 | 124 / 124 / 0 / 0 | 132 s |
| `wc11-weespas-frontend-1` | `tsc --noEmit -p .`; `vitest run DiscoverPage routerContract` | jsdom | 0 / 0 | 13 / 13 / 0 / 0 | 89 s |
| `live-iter-6/` | `python -m PE.twin.e2e.discovery_fullstack` (headless Chromium, real processes) | disposable PostgreSQL 14 cluster (R5) | 0 | 12 / 12 / 0 / 0 | 602 s |

Iteration runs (`iter-*`, `live-iter-1 … 5`, `wc11-commerce-pg-1`) are kept as found: `wc11-commerce-pg-1` FAILED
9 tests — the provenance correlation bug of R1 (PostgreSQL `CardinalityViolation`, the fail-safe answered
"unavailable"), the PG rating pin, the dev-route sweep and the stale permission catalogue — all fixed before
`wc11-commerce-pg-2`. Each `.meta` holds command, cwd, env, DB class / version, role, exit, counts, duration.

## R5. Live full-stack journey — `live-iter-6` (exit 0, 12 / 12 Playwright tests, 602 s)

Real processes on one disposable PostgreSQL 14 cluster: Weespas (`weespas_app`, test SMS outbox), Commerce
(`commerce_app`), twin API (TEST registry, synthetic M4 run, origin `simulated`), the Twin web client (vite dev) and
the Weespas web client (production build). Data: SYNTHETIC development accounts (+254 199 numbers, NDC 199), businesses,
20 shops and items created through the real APIs and recorded in `synthetic_provenance` (disposable marker); the
Kilimani butcher at `m4cand:9a014dfc261d:c97031fbfb0c2bced71c` (36.78754, −1.28800) and the Westlands butcher at
`m4cand:9a014dfc261d:e7fbc7f56b62bc57a2ef` (36.80744, −1.26399) — interior points (largest roof-triangle centroid) of
genuine M4 candidate footprints read from the M6 LoD1 leaf tiles (float32 + 5 mm simplification; internal engineering,
D-4; inside Commerce's Kilimani / Westlands rectangles; the ADM1 county containment was NOT checked here). Evidence:
`live-iter-6/{run.log,run.meta,results.json,results.junit.xml,wpc11-live-evidence.json,log-scan.txt,artifacts/ (traces of every test),logs/}`.
Earlier iterations 1 … 5 failed on harness defects (env of the migration / seeding steps, a key name, a page selector,
a 180 s test timeout on the loaded host) — no product change was needed between 5 and 6.

Journey points (numbering of this record; the assignment's 20 points mapped onto them):

| # | Point | Status | Kind | Test |
|---|---|---|---|---|
| 1 | real Weespas session (UI sign-in on the Weespas web client) → telemetry token | PASS | real | J01–J03 |
| 2 | Twin calls the Weespas discovery door only (0 browser → Commerce requests) | PASS | real | J01–J03 |
| 3 | Weespas mints the scoped token → Commerce → allow-listed response (no JWT / private key in any answer or storage; 96 server-side Commerce requests) | PASS | real (token claims themselves: unit-tested, R4) | J01–J03 + log scan |
| 4 | shop discovery | PASS | real | J01, J04 |
| 5 | product discovery | PASS | real | J04–J07 |
| 6 | the four filter kinds (shop category, product category, neighbourhood, text); ward filter shown unavailable | PASS | real | J04–J07 |
| 7 | "butchers in Kilimani" (Westlands butcher and Kilimani bakery excluded) | PASS | real | J04–J07, J09 |
| 8 | card → shop profile (hours, fulfilment) / catalogue → link into the Weespas shop page | PASS | real | J08 |
| 9 | Weespas `/trade/discover` → shop page → basket → checkout → one order (201, `placed`, financial state `none`) | PASS | real | J09 |
| 10 | comparison | PASS | real | J10 |
| 11 | street exploration | PASS | real | J11 |
| 12 | standalone point for an unlinked shop (genuine M4 candidate interior point) | PASS | real | J12 |
| 13 | simulated development placement shown only labelled, never a cart | PASS | real (development configuration) | J12 |
| 14 | building marker WITHHELD (linked to TEST-registry identities: the real twin answers `simulated`); a shop claiming a building with no applied reference stays unlinked | PASS | real | J13–J14 |
| 15 | genuine linked-shop marker in real data | DATA-BLOCKED | — | R6 |
| 16 | genuine multi-shop popup in real data | DATA-BLOCKED | — | R6 |
| 15F/16F | one marker per eligible building, popups with 8 / 3 / 1 separate cards (2 businesses), markers do not overlap | PASS | **TEST-FIXTURE** | J15–J16 |
| 17 | invalid / retired / simulated / unresolved never produce markers (retired: real lifecycle `demolish`; unresolved: 404 and malformed `identity.current`: injected; simulated: real) | PASS | mixed: simulated real (J13); retired / unresolved / malformed TEST-FIXTURE (J15) | J13, J15 |
| 18 | identity becoming inactive is not kept by the cache (removed from the open page, popup closed) | PASS | **TEST-FIXTURE** (real demolish, browser-rewritten origin) | J17 |
| 19 | Twin timeout (twin API SIGSTOPped) → "could not be checked", no marker | PASS | real | J18 |
| 20 | Commerce timeout (Commerce SIGSTOPped) → "unavailable (commerce-timeout)", never "no shops"; recovers after resume | PASS | real | J19 |
| 21 | pointer, touch (tap, `hasTouch`) AND keyboard (focus + Enter, Escape) | PASS | **TEST-FIXTURE** (markers) / real (workbench, popups of points) | J15–J16, J12 |


Log scan (`log-scan.txt`): Commerce served 96 discovery requests, every one from Weespas server-side; the browser made
0 requests to Commerce; 0 JWT-like strings in any service log; the Weespas failure line carries the reason code only.

## R6. Genuine linked-shop markers per county

| County | Status | Exact missing record / operation |
|---|---|---|
| Nairobi (KE-30) | **DATA-BLOCKED** | No admitted building identity (standing twin: `asset` 0, `identity_admission` 0) — needs M5.2 registration `python -m PE.twin.identity import <M4 RUN_DIR>` then `register`, blocked because the M4 run directory no longer exists (brief fact 1); and no genuine Commerce shop with an APPLIED `pe-identity-reference-result/1` `linked` result to such an identity (standing commerce: 64 shops, 0 linked) — needs the reference workflow (export → twin resolve → `building_identity.apply_result`) on genuine shops after admission. |
| Mombasa (KE-28) | **DATA-BLOCKED** | same two missing records / operations |
| Nakuru (KE-31) | **DATA-BLOCKED** | same two missing records / operations |

Positive marker / popup rendering is shown ONLY in the TEST-FIXTURE tests J15–J17 (test registry; the twin's answer's
`origin_class` rewritten in the browser) — not real-data acceptance.

## R7. Acceptance (round 3)

| Criterion | Status | Proven by |
|---|---|---|
| S2S auth: telemetry token only to Weespas; short-lived least-privilege Commerce token bound to sub+sid+epoch; refused by Commerce once revoked / rotated | **PASS** | `test_insar_discovery.py` (claims, lifetime clamp, introspection inactive after epoch rotation and session revocation, door 401); `test_every_discovery_route_requires_the_read_scope_and_nothing_more`; live J01–J03 |
| Rate limit, bounded timeout, no retry, allow-list filter, explicit partial, no credential leak | **PASS** | `test_insar_discovery.py`; live J19 + log scan |
| No direct browser → Commerce call with the telemetry bearer | **PASS** | grep of the Twin frontend (none); `commerceDiscovery.test.ts` (Weespas-only URLs); live J01 (0 Commerce requests) |
| Twin identity verification, fail closed (full matrix) | **PASS** | `commerceDiscovery.test.ts` (23 negative cases + timeouts), `TwinBuildingInsarShops.test.tsx`, `test_discovery_admission_record.py`; live J13–J14 (real simulated answers withheld), J15 (retired / unresolved / malformed → none, TEST-FIXTURE) |
| Cache freshness, epoch invalidation, visible-tile-only markers, race handling | **PASS** | `commerceDiscovery.test.ts`; live J17 (withdrawn identity removed from an open page, TEST-FIXTURE) |
| Marker UX: one per building, 1 / 3 / 8 cards, several businesses, spread, pointer / touch / keyboard, states | **PASS (TEST-FIXTURE)** | live J15–J16, J20; component tests |
| Standalone points; simulated placements dev-only and labelled | **PASS** | live J12; Commerce / Weespas dev-placement tests; unit tests |
| Workbench + Weespas /trade/discover → shop → catalogue → basket → checkout | **PASS** | live J04–J11; `DiscoveryWorkbench.test.tsx`, `DiscoverPage.test.tsx` |
| Ratings by durable provenance; fail safe; one review per settled order; nothing deleted | **PASS** | `test_a_review_resting_on_any_synthetic_record_is_not_counted_durable_provenance[5 kinds]`, `test_ratings_are_unavailable_never_computed_when_the_provenance_cannot_be_read` (SQLite + PostgreSQL as `commerce_app`) — NOT exercised in the live journey (no settled orders / reviews were seeded there) |
| Neighbourhoods ≠ wards; ward filter 409 | **PASS** | `test_area_filters.py`; Weespas relay test; live J04 (ward unavailable shown) |
| Genuine linked-shop marker in real data | **DATA-BLOCKED** (all three counties) | R6 |
| P-07 / P-08 | **NOT RUN** (no reference hardware) — no frame-timing claim | — |

## R8. Limitations (round 3)

- No genuine admitted identity / linked shop exists; every positive marker statement rests on the TEST-FIXTURE run.
- The live twin is a TEST registry with synthetic tiles; the Kilimani / Westlands points are on the basemap / terrain,
  not inside drawn 3D buildings of that registry.
- The Weespas trade page (`/trade/discover`) labels a Commerce-linked shop "in a building of the 3D city" from
  Commerce's link alone (it does not ask the twin); only the Twin map applies the twin confirmation.
- The Weespas rate limit fails OPEN on a Redis error (the existing `check_rate_limit` posture; auth is the control).
- Ratings remain per SELLER (existing mechanism).
- The stubbed twin e2e spec `commerce-discovery.e2e.cjs` was updated for the new fields but not re-run in round 3.
- The development-only placement flag is refused in production by the route itself (404) and logged; there is no
  start-up refusal.
- P-07 / P-08 NOT RUN.


---


> **2026-12-16. Engineering record — not an acceptance by the Project Owner. The work is uncommitted**, on baseline
> `00be017` (`main`), in a tree other workstreams edit concurrently. Work package: plan 15 §9 (F-48 … F-54,
> AC-C11-1 … AC-C11-5); milestone M11 (07 — M11 row). Statuses: PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED; PASS
> only with an executed test of this record. Evidence: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/wp-c11/`.

## 1. Scope and sources

Built: the versioned public discovery contract `pe-commerce-discovery/1` ([public-discovery-contract.md](public-discovery-contract.md))
for PE's OWN businesses, shop locations and products; shop and product discovery with shop-category, product-category,
neighbourhood, text and bbox filters; street exploration and shop comparison; building markers and multi-shop popup
cards in the Twin map (MapLibre + deck.gl, the integrated renderer); a Social Commerce "Discover" page in the Weespas
trade frontend; every card leads into the EXISTING shop page → catalogue → basket → order path.

Settled directions applied (not reopened): OD-39 A (own shops only; M14 may consume this contract), OD-25 (no WeeStock
credit / finance figure in any discovery payload), OD-38 (existing genuine verified ratings only), OD-29 / OD-30
(unchanged), production renderer MapLibre + deck.gl only (no CesiumJS markers — lead reconciliation of AC-C11-5 /
deliverable 9), the shop → building identity rule, the neighbourhood / ward distinction (lead reconciliation: the
Commerce `neighbourhoods` are offered as NEIGHBOURHOOD areas, never wards; official ward filtering is unavailable).

Sources read: plan 15 §9, §13.2 (IC-4), §14.2; 07 (M11 row); 02 §7.4; owner-decision register (OD-25, OD-29, OD-30,
OD-38, OD-39); 14 (P-07 / P-08); WP-C7 … WP-C10 records; the existing code named in §4.

## 2. Readiness (what the work rests on — inspected, 2026-12-16)

| Dependency | State found | Consequence |
|---|---|---|
| Public shop / catalogue fields (WP-C8 / WP-C9) | present; pinned by `test_public_discovery_fields.py`, `test_api_disclosure.py` | cards reuse them; the discovery routes were added to both pins |
| Shop → building link (WP-C7, `pe-identity-reference-result/1`) | present; `shops.building_identity_status = 'linked'` set only by applying a twin result | the building rule of the contract |
| Twin admission state | `GET /v1/assets/{wsp_id}` (kind, status, origin_class, identity.current); a non-simulated building exists only through an admission (twin 0007) | the client confirms each identity before a marker; no twin migration or twin code change |
| Verified ratings (`services/reviews.py`) | per seller, one per settled order | used as is; synthetic demo reviews (`demo-…`) excluded |
| Standing commerce DB (read-only, runtime role) | 64 shops, **0 linked** to a building; 34 reviews, **all 34 by the synthetic demo seeder** | in the standing environment discovery shows no building and no rating — honestly |
| Standing twin DB (lead, read-only) | asset 0, identity_admission 0, admin_boundary_version 0 | no marker can appear in the standing environment; ward filter unavailable |
| M11 ward indicators | no admitted ward boundary | official ward filter: 409 `ward-boundaries-unavailable` |

## 3. Contract

`pe-commerce-discovery/1` — eight `GET` routes under `/api/v1/discovery` (`contract`, `neighbourhoods`, `shops`,
`shops/{shop_id}`, `products`, `buildings`, `street`, `compare/{shop_id}`), all `discovery` access class (signed in, no
shop context), reads only. Exact shapes, refusals and rules: [public-discovery-contract.md](public-discovery-contract.md).
Weespas door for the Twin client: `GET /api/v1/insar/discovery/{buildings,street,shops/{shop_id},compare/{shop_id}}`.

## 4. Implementation

| Part | Files |
|---|---|
| Commerce contract | `commerce/services/discovery.py`, `commerce/schemas/discovery.py`, `commerce/routers/discovery.py` (new); `commerce/main.py` (router registration, additive); `commerce/core/rls.py` (one new owner-owned, non-updatable view `public_business_names` in `VIEWS` — additive; no table, no policy change; `core/database.py` unchanged) |
| Weespas door | `weespas/services/commerce_discovery_client.py`, `weespas/routers/insar_discovery.py` (new); `weespas/main.py` (registration, additive) |
| Twin client (MapLibre + deck.gl) | `src/lib/workspace/commerceDiscovery.ts`, `src/components/workspace/DiscoveryPopup.tsx`, `src/components/workspace/StreetExplorer.tsx` (new); `CityWorkspace.tsx` (minimal: the discovery hook replaces the old by-buildings hook, the popup replaces the old dialog, the withheld notice and the street panel button) |
| Weespas trade frontend | `src/api/discovery.ts`, `src/pages/DiscoverPage.tsx` (new, route `/trade/discover`); `src/App.tsx` (route, additive) |
| Generated | `docs/commerce/permission-catalogue.md` (regenerated by `scripts/permission_docs.py` for the eight routes) |

Linked vs unlinked shops:
- **Linked** (the twin applied a `linked` result for that canonical `wsp_id`, and the shop has a point): card carries
  `building`; listed in `/discovery/buildings` for that identity; drawn under a marker ONLY when the twin answers, now,
  that the identity is an active, admitted, non-simulated building. Otherwise the building is counted as "withheld"
  on the map (no marker).
- **Unlinked** (no link, conflict, review, unresolved, ambiguous, never checked, or no point): `building: null`; in the
  shop / product lists, street exploration, comparison and its own card with its own published point only; never in a
  building answer, never under a marker.

## 5. Acceptance

| Criterion | Status | Proven by |
|---|---|---|
| AC-C11-1 N eligible shops → one marker, a popup with exactly N separate cards (N = 1, 3, 8, ≥ 2 businesses); none → no marker | **PASS** (contract, client, real browser with the identity answer stubbed) | `test_discovery_contract.py::test_ac_c11_1_*` (SQLite + PostgreSQL); `DiscoveryPopup.test.tsx` (N = 1, 3, 8); `TwinBuildingInsarShops.test.tsx`; `twin/e2e/commerce-discovery.e2e.cjs` test 2 (8 / 3 / 1 cards in headless Chromium) |
| Building rule (explicit link to an active admitted canonical identity only) | **PASS** | `test_building_rule_only_linked_shops_never_conflict_review_unmapped_or_proximity`; `commerceDiscovery.test.ts` (marker rule); `TwinBuildingInsarShops.test.tsx` (simulated / retired / not a building / twin down → no marker); e2e test 1 (REAL twin answer for a test registry → no marker, withheld notice) |
| AC-C11-2 card → profile / catalogue → basket → order | **PASS** (API); browser: card link verified, the basket / order screens are the existing `/trade/shops/:id` | `test_ac_c11_2_*` (existing basket + checkout routes; no payment / receipt written); e2e test 2 (card href); `DiscoverPage.test.tsx` |
| AC-C11-3 "butchers in Kilimani", product-category, combined | **PASS** (neighbourhood areas); official wards **BLOCKED** (no admitted boundary — unavailable, not zero) | `test_area_filters.py` |
| AC-C11-4 / OD-25 0 private fields in any discovery response | **PASS** | `test_discovery_public_fields.py` (schema allow-list over all 8 routes, live sweep with a WeeStock-consenting seller, popup / comparison / street cards); `test_public_discovery_fields.py`, `test_api_disclosure.py`, `test_financial_permissions.py::test_no_discovery_response_carries_anything_financial_on_the_wire` (unchanged) |
| RLS: public reads as `commerce_app` with no principal | **PASS** | `test_discovery_postgres.py` (production role model, no harness policy) |
| AC-C11-5 markers in the integrated renderer; P-07 / P-08 repeated with markers | markers **PASS** (MapLibre + deck.gl only, by direction); P-07 / P-08 **NOT RUN** (no reference hardware / procedure); the exploratory software-WebGL timing test **FAILED its own sampling floor** (9 / 5 frames in 5 s) — no performance statement is made | e2e tests 2 and 4 (§8) |

## 6. Evidence

Runs and files: §8. P-07 / P-08: not measured. The exploratory frame timing (headless Chromium, SwiftShader, shared
host under load, 3 markers) is `c11-twin-browser-4-playwright/wpc11-frame-timing.json`: without markers 9 frames in
5 s (median 233 ms), with markers 5 frames (median 400 ms). Too few frames to compare anything; not P-07 / P-08; no
threshold is claimed or changed.

## 7. Limitations

- Ratings are per SELLER (the existing mechanism); a seller with several businesses shows one rating on each. Synthetic
  reviews are recognised only by the documented seeder prefix `demo-`.
- The neighbourhoods are approximate rectangles; a shop's neighbourhood is resolved by the reverse-geocode priority rule.
- Street geometry is the user's trace (no street register); street search matches shop points within a corridor.
- In the standing environment there is no linked shop and no admitted identity: no marker can appear there today.
- The browser test stubs the Weespas / Commerce answers (this twin stack has neither) and, in tests 2 – 4, the twin's
  identity answer; the contract itself is proven in the Commerce suites. No real Weespas + Commerce + twin stack was run
  together in a browser.
- The legacy Weespas route `/insar/shops/by-buildings` and `lib/workspace/twinShops.ts` remain (the study-area view's
  pins and other callers); the 3D city no longer uses them.
- No reference-environment acceptance is claimed.

## 8. Runs

Evidence directory `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/wp-c11/` (each run: `.log` with command, cwd,
exit and duration; `.junit.xml` where the tool writes one; `.meta`). Every command ran under the shared test lock;
databases were disposable (ci/lib.sh / the twin e2e stack); the standing databases were only read (read-only
transactions, runtime role) for §2's counts.

| Run | Command (abridged) | DB | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|---|
| `c11-commerce-sqlite` | `run.sh … sqlite` — `test_discovery_contract.py test_area_filters.py test_discovery_public_fields.py test_public_discovery_fields.py test_api_disclosure.py test_tenant_isolation_api.py test_financial_permissions.py::test_no_discovery_response_carries_anything_financial_on_the_wire test_permission_engine.py test_permission_coverage.py` | SQLite (per test) | 0 | 155 / 155 / 0 / 0 | 368 s |
| `c11-commerce-postgres` | `run.sh … postgres` — the same + `test_discovery_postgres.py`, as `commerce_app` | disposable PostgreSQL 14 + PostGIS | 0 | 159 / 159 / 0 / 0 | 458 s |
| `c11-weespas` | `pytest tests/test_insar_discovery.py tests/test_authority_coverage.py tests/test_shops_by_buildings.py` | suite SQLite | 0 | 21 / 21 / 0 / 0 | 4 s |
| `c11-twin-frontend` → `c11-twin-frontend-2` (after a hook fix) | `tsc -b --noEmit`; `vitest run commerceDiscovery.test.ts DiscoveryPopup.test.tsx TwinBuildingInsarShops.test.tsx CityWorkspace.test.tsx twinShops.test.ts` | — | 0 / 0 | 89 / 89 → 90 / 90 / 0 / 0 | 53 s / 47 s |
| `c11-weespas-frontend` | `tsc --noEmit -p .`; `vitest run DiscoverPage.test.tsx routerContract.test.tsx` | — | 0 | 12 / 12 / 0 / 0 | 40 s |
| `c11-twin-browser` | `python -m PE.twin.e2e.stack commerce-discovery.e2e.cjs` (headless Chromium) | disposable (stack) | 1 | 4: 1 failed (stack: "Authentication is temporarily unavailable"), 3 not run | 100 s |
| `c11-twin-browser-2` | same | disposable | 1 | 4: 1 failed — a real client bug (an answer arriving after the view moved was dropped), fixed; 3 not run | 58 s |
| `c11-twin-browser-3` | same | disposable | 1 | 4: 1 passed, 1 failed (neighbouring markers overlap and intercept a pointer click), 2 not run | 66 s |
| `c11-twin-browser-4` | same (marker activated by keyboard) | disposable | 1 | 4: **3 passed** (real-twin withheld; markers + popup N = 8 / 3 / 1 + compare + card link; street exploration), 1 failed (exploratory timing sampling floor) | 117 s |

Browser-test status: real browser (headless Chromium, SwiftShader WebGL) against the real twin stack; the Weespas /
Commerce answers are stubbed in the browser (that stack has neither) and, for tests 2 – 4, the twin's identity answer
too. No run of a real Weespas + Commerce + twin stack in one browser session.
