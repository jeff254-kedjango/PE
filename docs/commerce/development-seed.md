# Development seed — synthetic Weespas accounts and Commerce population (DISPOSABLE databases only)

Package: `dev/seed/` (tests: `dev/seed/tests/`). Command: `python -m PE.dev.seed`. Nothing in any service imports
it; it is on no production start-up path. Status: engineering tool, round 3 of 2026-12-16.

## 1. What it does — and what it never does

It creates a deterministic, labelled, synthetic population for development and load work:
Weespas accounts (Owners, Managers, Staff, customers) → businesses → shop locations (placed at verified interior
points of genuine M4 building-candidate footprints) → Manager and Staff memberships → shop profiles (opening hours,
branch settings) → published listings (variants, offers) → orders (multi-line basket → checkout) → fulfilment →
SIMULATED paid outcomes → (opt-in) storefront browsing — **only** through the platform's own code, **only** in databases
it has positively identified as disposable, and it records the provenance of every record it generates.

It never: runs in production; writes to a database that is remote, implicit, on a standing cluster (5432 / 5433) or
not marked disposable; connects as a superuser / BYPASSRLS / CREATEROLE role; writes raw SQL to an application
table (the only SQL writes are the three development-data tables of §5 and the simulator's own view rows, §7);
overwrites a record; touches an existing (non-demo) account or record; creates a role, permission, duty-profile
bundle, delegation, approval, Owner decision, financial authority or key; writes a `wsp_id`, a
`building_identity_status`, a reference result, a building, a footprint, an address or a boundary; records a payment,
receipt or financial record for the development population; contacts any SMS / WhatsApp / e-mail / voice / FCM /
payment / eTIMS provider.

## 2. Architecture

| Module | Runs in | Role |
|---|---|---|
| `config.py` | any | profiles, targets, counting definitions, environment (secrets from the environment only), workers |
| `ids.py` | any | the uuid5 namespace (`pe-dev-seed/v1`), the NDC 199 telephone allocator, every synthetic value |
| `safety.py` | any | gates (production, providers, URLs, read-only probes, disposability), network + provider tripwires |
| `plan.py` | any | the layout per index (who owns / manages / staffs / buys where, order lines, target states) |
| `manifest.py` | any | the resumable run manifest (stable run id, per county × entity counters, completed chunks) |
| `locations.py` | twin venv | the GEOGRAPHIC development location source: M6 leaf tiles × genuine ADM1 → a verified placement plan |
| `accounts.py` | Weespas venv | phase `accounts`: accounts, written exactly as `complete_registration` writes them |
| `commerce.py` | Commerce venv | phase `commerce`: N worker processes, each with the Commerce app in-process (TestClient) |
| `devdata.py` | Commerce venv | the ONLY writer of the development-data tables (migration credential) + bulk reconciliation reads |
| `sales.py` | Commerce venv | phase `sales`: simulated paid outcomes (`dev_simulated_sales`) — no money |
| `financial.py` | Commerce venv | phase `financial`: the gate of REAL payments — BLOCKED unless an Owner-approved authority is in force |
| `verify.py` | Commerce venv | the placement verification table (Commerce rows × plan × PostGIS on the twin, read-only) |
| `browsing.py` | Commerce venv | the opt-in heartbeat simulator with durable synthetic sessions and bounded retention |

`--apply --phase all` runs, each as a child process with its service's interpreter: `--prepare-locations` (twin venv,
when the location source is configured) → `accounts` (Weespas) → `commerce` → `sales` → `financial` (Commerce).
The phases share nothing but the deterministic ids, the placement plan and the manifest directory.

### 2.1 Accounts and the NDC 199 telephone allocator

Weespas sign-up is phone-OTP gated: `start_registration` texts a code, `complete_registration` checks it and inserts
`User(name, email, phone, hashed_password, phone_verified_at=now)`. The seeder sends no code, so it performs only the
second half, with the same model and hasher (bcrypt, ONE hash of the shared development password per run). Accounts
sign in through the real `login_user` with e-mail + password **and** with telephone + password
(`dev/seed/tests/login_check.py`).

Telephones: a DEVELOPMENT-ONLY allocator in **NDC 199** of the Kenyan numbering plan — Communications Authority of
Kenya, *Telecommunication Numbering Plan for Kenya*, May 2025 (CA/SRM/NNP/MAY/2025): NDC 199, non-geographic mobile,
national significant number of exactly 9 digits, "Shared resource for internal use for purposes network testing,
experimentations" (<https://ca.go.ke/sites/default/files/CA/Numbering%20Plan/Telecommunication%20Numbering%20Plan%20for%20Kenya%20May%202025.pdf>).
Every synthetic number is `+254 199 XXX XXX`; allocation is deterministic by role and ordinal in disjoint blocks
(`ids.PHONE_BLOCKS`, scheme `ndc199-role-block/v1`): owner 0–49 999, manager 50 000–199 999, staff 200 000–499 999,
customer 500 000–999 999. Unique by construction; an existing account already holding the number (or the e-mail, or
the demo id) is a **collision**: that synthetic account is blocked and the existing one never touched. (The former
convention `+254700000xxx` lay in an operator-assigned block — real numbers — and capped the seed at 3 000 accounts.)

Weespas validation is **unchanged**: `schemas/auth.py normalize_phone` already maps `+254199…`, `254199…`,
`0199…` and `199…` to `+254199XXXXXX`, and the sign-in form's `isKenyanMobileLocal` (`^[17]\d{8}$`) accepts
`199XXXXXX`. Effect: **email + password and phone + password sign-in both work** for synthetic accounts (tested);
the phone-OTP paths would text a code and are never used (provider tripwire).

### 2.2 Commerce phase (in-process API, bounded concurrency)

The real `PE.commerce.main.app` behind Starlette's TestClient, in each of `--workers N` (1–8) spawned worker
processes, each with its own client, pools and assertion cache: routers, permission declarations, the authorisation
engine, `scoped_db`, services, PostgreSQL row-level security — unchanged. Only two things are stood in for:
**authentication** (a real RS256 Commerce token signed with an ephemeral key; the database assertion signed with the
development authority key registered in the disposable database) and **ids** (a `before_insert` hook fills an EMPTY
string primary key with `uuid5(ns, "op:<operation>|<table>|<n>")`; the operation travels with the request through an
in-process ASGI wrapper into a context variable, so concurrent requests never share it).

Chunks of `--batch-size` items run in parallel; steps run in order: account provenance → businesses → shops (+
location via `PATCH /shops/{id}/location`, + placement) → Managers → Staff → shop profiles (`PUT /hours`,
`PATCH /settings`) → listings (create, variants, publish) → offers → orders (basket → checkout; chunked BY CUSTOMER
so a basket is never shared by two workers) → fulfilment (`POST …/fulfilment` one legal step at a time; `…/cancel`
with a reason). Governance (OD-29 / OD-30) exactly as the platform enforces it.

Reconciliation (create-or-verify): each chunk reads what exists for its deterministic ids in bulk, in a READ ONLY
transaction through the migration credential: present and as expected → `already_present` (never modified); present
but different → `blocked` (collision); missing → created through the API. Existing seeded shops are reused (an
unmapped or differently placed one gets the planned point through the API). The manifest also records a
`reconcile_before` / `reconcile_after` snapshot. The databases of the previous seed (2026-12-16 round 2) no longer
exist (brief fact 5): there was nothing to reconcile against outside the new disposable stack.

### 2.3 Geographic development location source (`locations.py`)

Separate from the test-fixture source, DEVELOPMENT ONLY, used only when explicitly configured
(`PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles`, `PE_DEMO_SEED_M6_TILESET=<dir>`), refused in production, refused together
with the test-fixture source, refused for a tileset that is not on the **allowlist** (manifest sha256
`ddeffce9…0ecd` = build-report.json of the M6 full build, processing run `m4run-315a9a014dfc261d`, format
`pe-m6-lod1-tileset/4`, identity scope `none`).

* **Candidates**: the M6 LoD1 LEAF tiles (a leaf holds every building of its area; inner tiles repeat the largest),
  decoded one tile at a time with `twin/tiles3d/glb.py`; positions converted from tile-local ENU (glTF axes) to WGS 84
  through each tile's absolute transform (the tree walked with `twin/tiles3d/validate.check_tileset_tree`, transforms
  composed as 3D Tiles composes them) and `twin/tiles3d/geodesy.ecef_to_geodetic`. Keyed by `building_ref` (=
  candidate_id: identity scope none — no wsp_id exists). Duplicates across leaves are counted (0 in the full scan).
* **Counties**: the accepted M3 ADM1 boundaries (geoBoundaries, `m3.geoboundaries_ken_adm1`; KE-28 Mombasa, KE-30
  Nairobi, KE-31 Nakuru) loaded into the DISPOSABLE twin with `python -m PE.twin.ingest_m3 <bundle>`. Membership is
  PostGIS `ST_Contains` (per tile: envelope inside / disjoint, else per point) of each candidate's representative point
  (the centroid of its largest roof triangle — inside the footprint by construction). Reported as **candidate
  inventory coverage** — never a census of admitted buildings.
* **Selection**: eligible = representative point inside the county and footprint ≥ 20 m². Rank = sha256(seed |
  candidate_id); per county the lowest ranks (bounded heap, ≤ 1.25 × shops + 50 entries). County shares = eligible
  coverage (configurable: `--county-weights`). Every 10th shop of a county shares the candidate of the shop before it
  (`PE_DEMO_SEED_LOCATION_SHARE_EVERY`).
* **Points**: the first shop of a candidate at PostGIS `ST_PointOnSurface(footprint)`; further shops at distinct
  roof-triangle centroids. **Every point is verified** (PostGIS, read-only): footprint valid, point inside the
  footprint AND inside the county; a failing candidate is rejected (counted) and the next one taken.
* **Footprint rebuild**: rings from the wall edges (a_foot → b_foot) of the feature; exterior CCW / holes CW.
* **Derivation caveat** (in the plan, in `placement_method` `m6-lod1-footprint-interior-point/float32+5mm-simplified`,
  and here): the footprint is the M4 representative footprint *as stored in the tile* — float32 tile-local positions,
  vertices within 5 mm (or 4 float32 steps) merged, near-collinear vertices dropped — converted back to WGS 84. The
  point is verified against THIS footprint.
* **Output**: a placement plan (`<state>/locations/plan-<key>.json`, 0600): coverage, verification counters, and per
  shop (county, candidate_id, tile ref, lat, lng, footprint WKT). The Commerce phase sends each point through
  `PATCH /shops/{id}/location` (normal validation; `location_status = 'mapped'`; the database counts the location
  revision) and records the simulated placement in `dev_shop_placements` — **never** `shops.wsp_id` /
  `building_identity_status`, never a reference result.
* The test-fixture source (Antarctic points) remains for the automated tests only, only on a database marked
  `pe-demo-seed:disposable:test-fixture`; it writes no placement row.

### 2.4 Listings, orders, fulfilment, sales, reviews

* Listings: approved product categories matching the shop category; titles from stems × qualifiers × sizes; price
  bands per category; stock 50–499; ~40 % of clothing / footwear / beauty / electronics / home / beverage items with
  2–4 variants (own price and stock; `POST …/variants`); every description says it is synthetic. Offers: a
  listing-scoped percentage offer (5–20 %, 30 days) for ~1 shop in 4. Opening hours per shop (weekdays, Saturday,
  some Sundays) and branch settings (Africa/Nairobi, collection, preparation minutes).
* Orders: 1–3 distinct items per order (a variant where the item has variants), quantity 1–3, basket → checkout
  (collection), deterministic `Idempotency-Key`. Target fulfilment state per order: placed 15 % · accepted 10 % ·
  prepared 10 % · ready 10 % · collected 50 % · cancelled 5 %, reached through the fulfilment API by the shop's
  Manager.
* Sales: **simulated** — `dev_simulated_sales` (outcome `simulated_paid`) for the first ≤ `sales` seeded orders that
  reached `collected`, through the migration credential, with provenance. No payment, financial record, receipt,
  settlement, commission, WeeStock row or provider call; the order row is not changed (it never appears paid). The
  protected C10 workflow (`financial.py`) stays BLOCKED in every development run (no Owner-approved authority);
  genuine C10 payments exist only in the disposable synthetic-authority tests.
* Reviews: **0** — OD-38 admits only genuine verified-purchase reviews of a SETTLED order; seeded orders are never
  settled.

## 3. Command

```bash
export PE_DEMO_SEED_WEESPAS_DATABASE_URL=postgresql+psycopg2://weespas_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_DATABASE_URL=postgresql+psycopg2://commerce_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_MIGRATION_SET_ROLE=commerce_owner
export PE_DEMO_SEED_TWIN_DATABASE_URL=postgresql+psycopg2://twin_api@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_AUTHORITY_KEY=/path/dev-authority.pem PE_DEMO_SEED_AUTHORITY_KID=<kid>
export PE_DEMO_SEED_PASSWORD_FILE=~/.config/pe-demo-seed/password      # chmod 600
export PE_DEMO_SEED_REDIS_URL=redis://127.0.0.1:<disposable port>/0
export PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles
export PE_DEMO_SEED_M6_TILESET=~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c
# the disposable twin needs the genuine ADM1 counties first:
#   TWIN_DATABASE_URL=<twin_worker url> python -m PE.twin.ingest_m3 <accepted M3 ingest-bundle.json>
PY=PE/.ci-work/venvs/commerce/bin/python
$PY -m PE.dev.seed --dry-run --profile default                         # zero writes; prints the plan and the gates
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --apply --profile default --workers 6 --batch-size 200
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --simulate-browsing --duration 120 --concurrency 4 --rate 20 --shops 300
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --simulator-cleanup --retain-seconds 3600
```

Each target database must be marked by whoever created it: `COMMENT ON DATABASE <db> IS 'pe-demo-seed:disposable'`.
Options: `--profile test|small|default`, `--target ENTITY=N`, `--batch-size 1..2000`, `--workers 1..8`,
`--phase all|accounts|commerce|sales|financial`, `--prepare-locations [--force]`, `--county-basis`,
`--county-weights`, `--report FILE`. Exit: 0 done · 2 configuration · 3 refused (nothing written) · other = failed.

## 4. Profiles and counting definitions

| Entity (counts) | test | small | default |
|---|---|---|---|
| owners (unique accounts, one business each) | 3 | 50 | 1 000 |
| managers (unique accounts; one Manager membership each, one shop) | 6 | 250 | 5 000 |
| staff (unique accounts; one Staff membership, one approved duty profile) | 8 | 500 | 10 000 |
| customers (unique accounts, buyers only) | 10 | 1 000 | 20 000 |
| businesses (`businesses` rows) | 3 | 50 | 1 000 |
| shops (`shops` rows = shop locations; each placed at a verified point with the location source) | 6 | 250 | 5 000 |
| listings (published catalogue items) | 18 | 1 250 | 25 000 |
| orders (`shop_orders` by checkout of a 1–3-line basket) | 24 | 2 000 | 40 000 |
| sales (SIMULATED paid outcomes, `dev_simulated_sales`; ≤ 1 per collected order) | 8 | 1 000 | 20 000 |

Derived entities, reported the same way: `account_provenance`, `shop_locations` (point set through the API),
`placements` (`dev_shop_placements`), `manager_memberships`, `staff_memberships`, `shop_profiles`, `offers`,
`fulfilment` (order reached its target state). Per county × outcome: requested · planned · created ·
already_present · skipped (dependency missing) · blocked (refused / impossible, with reason and examples). A county is
the county of the shop (with the location source: the ADM1 county its verified point lies in).

## 5. Development-data contract (Commerce; owned by the seeder)

`commerce/models/development.py`, `commerce/core/rls_development.py`, registered in `core/rls.py`,
`models/__init__.py` and `ops/db/privileges.py` (COMMERCE `append_only`, `migration_only`, `guards`,
`COMMERCE_ROW_SECURITY`). Created by `create_all` on PostgreSQL and SQLite alike (fresh install and upgrade: a missing
table is created; its policies and triggers come with `apply_row_security` on PostgreSQL, its append-only triggers
with the table on SQLite).

| Table | Columns | Rules |
|---|---|---|
| `synthetic_provenance` | id, entity_kind (CHECK: account, business, shop, shop_placement, listing, order, simulated_sale, review, browsing_session, view_event), entity_id, seed_namespace, seed_run_id, created_at; UNIQUE (entity_kind, entity_id) | commerce_app SELECT (all rows) — so aggregates and reports can exclude synthetic data |
| `dev_shop_placements` | shop_id PK → shops, m4_processing_run_id, candidate_id, county_code, lat, lng, placement_method, tile_ref, seed_run_id, created_at, label = 'simulated_development_placement' (CHECK) | commerce_app SELECT; never a building link |
| `dev_simulated_sales` | id, order_id → shop_orders (UNIQUE), amount_cents > 0, currency, outcome = 'simulated_paid' (CHECK), seed_run_id, created_at | commerce_app SELECT only where the shop order is visible to it |

For all three: RLS ENABLED + FORCED; no runtime or purpose role may INSERT / UPDATE / DELETE (migration-only); the
statement trigger `commerce_append_only()` refuses UPDATE / DELETE / TRUNCATE for every role (owner included); the
row trigger `commerce_dev_data_guard()` refuses every INSERT unless the database carries the disposable marker —
**production refusal at the database level** (a production database never carries it). At the application level
the seeder refuses `COMMERCE_ENV` / `APP_ENV` / `TWIN_ENV` = production and writes only through `devdata.py`, which
also refuses a migration login that is privileged, names another database, or lacks the marker. Provenance is
written for every account, business, shop, placement, listing, order, simulated sale, browsing session and view event
(review: none generated).

## 6. Safety gates, determinism, recovery

Gates (any refusal = exit 3, nothing written): production environment; live provider settings; URLs (PostgreSQL,
explicit loopback, explicit port, no libpq overrides, three distinct databases); read-only probes (identity of each
database, login flags, loopback server); for writes: `PE_DEMO_SEED_ALLOW=1`, not 5432 / 5433, not privileged, the
disposable marker. Tripwires: non-loopback sockets / name lookups refused and counted; SMS / OTP / M-Pesa /
notification / receipt-channel send functions replaced by refusing counters. Both counters are in every manifest
(0 in every run here).

Determinism: uuid5 ids (`weespas.user:<role>:<i>`, `op:<operation>|<table>|<n>`), NDC 199 numbers by role + ordinal,
location ranks by sha256(seed | candidate_id). Resume: rerun the same command — completed chunks are re-verified in
bulk, the interrupted chunk item by item; tested with SIGKILL of the commerce parent and its worker processes.

## 7. Browsing simulator and retention

`POST /api/v1/shops/{id}/heartbeat` (the storefront telemetry). Off by default; `--simulate-browsing` only. Shops
spread over the three counties; a FIXED pool of sessions `pe-demo-sim-<shop>-<k>`, each anonymous or one fixed
synthetic customer, so at most shops × sessions rows; view-event ids are deterministic and the whole pool is
registered in `synthetic_provenance` (browsing_session, view_event) before the first heartbeat. Retention
(`--retain-seconds`, at the start and end of a run, or `--simulator-cleanup`): bounded batches of
`DELETE … WHERE session prefix AND view_event provenance AND browsing_session provenance AND the database's
disposable marker` (all evaluated by the database), through the migration credential of the disposable database.
A genuine viewer's row has no provenance and is never touched (tested with a genuine row and a prefix-only row
present).

## 8. Results (2026-12-16, round 3)

Evidence: `~/.local/share/pe-evidence/2026-12-16-r3/seed/` (disposable clusters only; `.log` + `.junit.xml` +
`.meta` per run; runners in the session scratchpad `seed/run-tests.sh`, `seed/run-commerce.sh`, `seed/volume.sh`).

### 8.1 Tests

| Run (evidence name) | Command | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|
| `dev-geo-try2` | `pytest dev/seed/tests/test_seed_geo.py -x` | 0 | 6 / 6 / 0 / 0 | 138 s |
| `seed-tests-r3a` | `pytest dev/seed/tests` (whole seeder suite: 21 earlier + 6 round-3) | 0 | 27 / 27 / 0 / 0 | 1 268 s |
| `seed-tests-r3b` | `pytest dev/seed/tests` — FINAL, after the assertion-window / exception-capture changes (28 tests) | 0 | 28 / 28 / 0 / 0 | 1 319 s |
| `assertion-expiry-r3a` | the expired-assertion reproduction (before the Commerce fix: 500) | 0 | 1 / 1 / 0 / 0 | 66 s |
| `assertion-expiry-r3b` | same, after the Commerce fix (expects 503) | 0 | 1 / 1 / 0 / 0 | 83 s |
| `commerce-pins-r3a` | Commerce pinned lists: test_schema_postgis, test_tenant_isolation_postgres, test_privilege_separation_postgres, test_od30_database_enforcement_postgres, test_financial_records_append_only_postgres, test_business_migration | 1 | 181 / 177 / 4 / 0 | 556 s |
| `commerce-pins-r3b` | rerun of the 4 failures after adding the three tables to test_business_migration's exclusion list | 1 | 8 / 4 / 4 / 0 | 281 s |

The commerce-pins failures are not caused by this change. test_business_migration ×3 failed on `owner_decisions`,
a 2026-12-15 table missing from its pre-M7 exclusion list; this was diagnosed with a snapshot diff, and the lead has
since fixed the list. `test_no_context_leaks_across_2000_interleaved_pooled_transactions…` timed out its 2-connection
pool under host saturation (2 101 and 1 903 of 2 400 done); that is a known environmental flake, and the test was
left unchanged. All pinned trigger, policy and table lists that include the new tables passed: test_schema_postgis,
test_tenant_isolation_postgres (every table classified, enabled, forced; commerce_app sees exactly its rows), the
privilege audit and runtime_self_check.

Round-3 tests (`dev/seed/tests/test_seed_geo.py`):
* the NDC 199 allocator: deterministic, 36 000 distinct `+254199XXXXXX` numbers, disjoint role blocks, refusal beyond
  a block;
* the real Weespas validator, unchanged: accepts 199 numbers in every typed form and refuses malformed ones;
  `weespas/schemas/auth.py` and `weespas-frontend/src/utils/phone.ts` are unchanged in the checkout;
* the contract at the database:
  * commerce_app cannot insert (42501) but can read;
  * the migration credential is refused by `commerce_dev_data_guard` in a database without the marker;
  * UPDATE / DELETE / TRUNCATE are refused for the owner (append-only);
* the location source refuses: no configuration, a non-allowlisted tileset, COMMERCE_ENV / TWIN_ENV production, the
  test-fixture source at the same time, and an unprepared plan. In every refused case nothing is written;
* the geographic population end to end (`--apply --profile test --workers 2`, M6 tiles × genuine ADM1, partial
  25-leaf scan):
  * the plan is reproducible (identical when rebuilt into another state directory);
  * every shop is mapped at exactly the planned point, verified independently with PostGIS to lie inside both its
    footprint and its county;
  * a shared candidate gets distinct points;
  * no wsp_id, no building status, no reviews; the twin identity tables are unchanged;
  * 18 listings published and 24 multi-line orders, all through the API; fulfilment states reached;
  * 8 simulated sales, each equal to its order total, with all financial tables at 0;
  * provenance for account / business / shop / shop_placement / listing / order / simulated_sale;
  * the simulator covers ≥ 2 counties, and its retention deleted exactly the simulator rows while a genuine row and a
    prefix-only row stayed;
  * a rerun creates nothing and leaves row counts unchanged;
* resume: the commerce parent and its worker processes SIGKILLed mid-listings, then resumed with no duplicates;
* the expired-assertion reproduction (§8.5).

### 8.2 Standing environment (127.0.0.1:5433) — dry run only

`--dry-run --profile default` with
`PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'` and the runtime roles of ~/.pgpass,
with the m6-tiles source configured (`standing-dry-run-r3.{json,stderr,exit}`): exit 0, read-only transactions only,
nothing written. What blocks `--apply` there:

| Blocker | Finding |
|---|---|
| Weespas credential | none on this host: target `weespas_app@…/weespas` **unreachable** (no password) — the accounts phase cannot run |
| Commerce migration credential | `commerce_migrator`: **fe_sendauth: no password supplied** — the development-data tables (and reconciliation reads) cannot be used |
| Commerce schema | `findings: missing table dev_shop_placements; missing table dev_simulated_sales; missing table synthetic_provenance; table idempotency_keys lacks column(s) request_fingerprint` — the C10 upgrade and this contract are not applied (Commerce refuses to start against it) |
| Authority key | no `PE_DEMO_SEED_AUTHORITY_KEY/_KID` exists for the standing database; registration not checkable (`authority_key_registered: null`) and no development key may be registered there |
| Disposable marker / opt-in / port | commerce and twin: `PE_DEMO_SEED_ALLOW=1` not set; port 5433 is a standing cluster; no `pe-demo-seed:disposable` marker — refused by design |
| Twin geography | 0 admin units, 0 admitted counties, 0 admitted identities (schema 27): the location plan cannot be prepared there (needs the ADM1 boundaries) |
| Login flags | commerce_app: not superuser / BYPASSRLS / CREATEROLE (fine) |

### 8.3 Volume run — DEFAULT profile (bounded; orders / fulfilment / sales NOT reached at volume)

Disposable stack (ci/lib.sh), nice -n 10, not under the shared lock, 6 worker processes, batch 200. Genuine ADM1
counties were loaded with ingest_m3 (14 s), and the full M6 leaf scan was used. Host: 8 CPUs, load ~15–27 from
outside the sandbox, swap full.

* **r3a** — *last live readings; manifest lost*. The commerce phase was killed at 20:47 by the driver's own 8 h
  per-phase timeout, and the ci/lib.sh trap then removed the cluster.
  * Reached: accounts 36 000 (24 s) · businesses 1 000 (55 s) · shops 5 000 mapped + placed (573 s) · Managers 5 000
    (728 s) · Staff ≈ 10 000, 2 blocked (2 695 s) · profiles 5 000 (1 091 s) · listings 25 000 planned, 3 blocked
    (15 253 s) · offers done · orders ≈ 4 600 of 40 000.
  * JIT was on until ~18:55, so every phase before orders ran with it.
* **r3b** — *exact DB counts* (`volume-default-r3b-capture-live1.json`, 22:05). Relaunched with jit off from the
  start and stopped on instruction during the Manager step.
  * Timings: plan 520 s (r3a: 95 s) · accounts 79.5 s · account provenance 103 s · businesses 240 s · shops 1 898 s.
  * Peak process-tree RSS ≤ 170 MB per phase driver; workers ≈ 125–135 MB each (≤ ~0.9 GB total).

r3b exact counts. Planned = requested for every row; already-present / skipped / blocked = 0, except Manager
memberships, which were stopped mid-step:

| Entity | Requested (default) | Nairobi | Mombasa | Nakuru | Total created |
|---|---|---|---|---|---|
| owner accounts | 1 000 | 361 | 128 | 511 | 1 000 |
| manager accounts | 5 000 | 1 805 | 640 | 2 555 | 5 000 |
| staff accounts | 10 000 | 3 610 | 1 280 | 5 110 | 10 000 |
| customer accounts | 20 000 | 7 622 | 2 463 | 9 915 | 20 000 |
| businesses | 1 000 | 361 | 128 | 511 | 1 000 |
| shops (all `mapped`) | 5 000 | 1 805 | 640 | 2 555 | 5 000 |
| dev_shop_placements | 5 000 | 1 805 (KE-30) | 640 (KE-28) | 2 555 (KE-31) | 5 000 |
| Manager memberships (stopped mid-step) | 5 000 | 730 | 214 | 964 | 1 908 |
| Staff memberships / listings / orders / simulated sales | 10 000 / 25 000 / 40 000 / ≤ 20 000 | — | — | — | 0 (not reached) |

* Provenance rows: account 36 000 · business 1 000 · shop 5 000 · shop_placement 5 000.
* financial_records 0 · shop_receipts 0 · receipts 0 · dev_simulated_sales 0 · shop_building_reviews 0.
* Shops with wsp_id 0 · with building_identity_status 0.
* Twin: asset / identity_admission / wsp_identity_ledger 0.
* DB growth (bytes): Weespas 11.7 MB → 32.3 MB · Commerce 22.8 MB → 65.9 MB · twin 32.0 MB → 32.2 MB (ADM1 load).
* Batching: accounts one transaction per 200; Commerce one transaction per API request; manifest checkpoint per
  chunk; provenance / placement inserts in batches of ≤ 1 000.

Placement verification at volume (r3b live DB; plan × Commerce rows × PostGIS on the twin):

| County | Candidates considered | Selected | Points created | Rejected invalid | Outside footprint | Outside county | Candidates shared by > 1 shop | Shops with valid mapped location | wsp_id created | Identity refs created/changed |
|---|---|---|---|---|---|---|---|---|---|---|
| Nairobi (KE-30) | 1 625 | 1 625 | 1 805 | 0 | 0 | 0 | 180 | 1 805 | 0 | 0 |
| Mombasa (KE-28) | 576 | 576 | 640 | 0 | 0 | 0 | 64 | 640 | 0 | 0 |
| Nakuru (KE-31) | 2 300 | 2 300 | 2 555 | 0 | 0 | 0 | 255 | 2 555 | 0 | 0 |
| Total | 4 501 | 4 501 | 5 000 | 0 | 0 | 0 | 499 | 5 000 | 0 | 0 |

Candidate inventory coverage (full leaf scan; never a census of admitted buildings):

| County | Candidates in leaf tiles (= manifest) | Duplicates | Representative point inside ADM1 | Outside ADM1 | Below 20 m² | Eligible |
|---|---|---|---|---|---|---|
| Nairobi | 1 552 454 | 0 | 1 530 234 | 22 220 | 246 585 | 1 283 649 |
| Mombasa | 481 293 | 0 | 473 887 | 7 406 | 53 635 | 420 252 |
| Nakuru | 2 530 113 | 0 | 2 506 489 | 23 624 | 798 827 | 1 707 662 |

Orders, fulfilment and simulated sales were **not reached at default scale**. They are proven through the real APIs
at test-profile scale only:
* `test_geographic_population_through_the_platform` — 18 listings, 24 multi-line orders, fulfilment states, 8
  simulated sales, all financial tables 0;
* `test_orders_and_the_financial_gate` — 24 orders; 8 real payments only under the TEST-ONLY synthetic authority;
* `test_commerce_phase_resumes_after_a_kill_without_duplicates`.

### 8.4 Limitations

* The full DEFAULT population was not completed. On this shared, saturated host the API-only commerce path ran at
  ~1–5 requests/s in total (nice 10). A full run is resumable with the same command on a quieter host; a run that
  cannot finish should not be wrapped in a driver timeout that tears its cluster down.
* Accounts are written as `complete_registration` writes them (no OTP is sent). Authentication is stood in for: the
  session authority's assertion is signed with the disposable development key.
* The geographic placement is a SIMULATED development placement on stored M6 footprints (float32 + 5 mm caveat). It
  is not a building identity, and real-data building-marker journeys stay DATA-BLOCKED (0 admitted wsp_id).
* No reviews are generated (OD-38). Simulated sales are not money.

### 8.5 Findings for other owners (reported to the lead)

* **HTTP 500s in volume run r3a.** Two staff invitations and three listing writes returned 500. The cause was
  dropped connections: Commerce's TCP liveness settings (keepalives / tcp_user_timeout) gave up on connections while
  the host was starved (PG log: "Connection reset by peer" / "unexpected EOF … open transaction" at the same
  moments). The resulting OperationalError was unhandled. The items are counted as blocked and retried by the
  rerun.
* **An assertion expiring mid-request ended in an unhandled 500.** pe_auth refused the post-commit transaction, then
  `pe_auth.clear()` ran inside the aborted transaction. The lead fixed it in Commerce: rollback, then 503 +
  Retry-After. On the seeder side, the stand-in now reuses an assertion for at most 15 s (≥ 105 s left per request).
* **PostgreSQL JIT on RLS plans.** Inflated cost estimates triggered 5–11 s of JIT compilation per query on
  listing_variants (EXPLAIN: 10 481 ms; with jit off: 38 ms). The lead fixed it in Commerce: `-c jit=off` on every
  pooled connection. The volume cluster also sets it per database.
