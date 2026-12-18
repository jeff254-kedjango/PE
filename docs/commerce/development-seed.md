# Development seed — synthetic Weespas accounts, Commerce population and development building links

Package: `dev/seed/` (tests: `dev/seed/tests/`). Command: `python -m PE.dev.seed`; the standing development
environment: `dev/seed/standing.sh`. Nothing in any service imports it; it is on no production start-up path.
Status: engineering tool; this revision 2026-12-17 (M12 increment — the two-tap rule). Earlier rounds: §11.

## 1. What it does — and what it never does

It creates a deterministic, labelled, synthetic population for development and load work:
Weespas accounts (Owners, Managers, Staff, customers) → businesses → shop locations (placed at verified interior
points of genuine M4 building-candidate footprints) → **development building identities for those footprints (issued
by the Twin) and the shops linked to them by the real reference workflow** → Manager and Staff memberships → shop
profiles (opening hours, branch settings) → published listings (variants, offers) → orders (multi-line basket →
checkout) → fulfilment → SIMULATED sales → (opt-in) storefront browsing — **only** through the platform's own code,
**only** in databases positively marked for development data, and it records the provenance of every record it
generates.

It never: runs in production; writes to a database that is remote, implicit or not marked for development data;
connects as a superuser / BYPASSRLS / CREATEROLE role; writes raw SQL to an application table (the only SQL writes
are the three development-data tables of §6 and the simulator's own view rows, §8); overwrites a record; touches an
existing (non-demo) account or record; creates a role, permission, duty-profile bundle, delegation, approval, Owner
decision, reviewer designation, financial authority or key; **issues a building identity itself or writes a `wsp_id`
/ `building_identity_status` itself** (the Twin issues; the reference workflow links); invents a building, a
footprint, an address or a boundary; presents a `candidate_id` as a `wsp_id`; records a payment, receipt or financial
record for the development population; contacts any SMS / WhatsApp / e-mail / voice / FCM / payment / eTIMS provider.

## 2. The two-tap rule (Owner direction, 2026-12-17)

The software is built end to end on synthetic development data first; real data comes later, "like switching a tap".
The tap is each service's **existing** environment setting (`COMMERCE_ENV`, `TWIN_ENV`, Weespas `APP_ENV`).

| | DEVELOPMENT tap | PRODUCTION tap |
|---|---|---|
| Building identities | the Twin issues a **development identity** for each genuine M4 candidate footprint a seeded shop is placed in: a normal `wsp:building:<ULID>` through the normal admission, with the schema's non-real classes — run evidence class `artificial_test_fixture`, policy scope `test_fixture`, asset origin `simulated` — and the limitation "development identity for an M4 candidate footprint; not a real-data admission" | refused: `TWIN_ENV` must be stated and be `development`; a database without a development marker, or holding any real-data identity evidence, is refused; the policy cannot admit real evidence (database-enforced, 0007) |
| Shop ↔ building | linked by the **real** reference workflow (`pe-identity-reference-result/1`: Commerce export → Twin resolve → Commerce apply) — a point inside exactly one building footprint; proximity never links | the same workflow, against genuine admitted identities only |
| Labels | every seeded record in `synthetic_provenance`; every such link as kind `shop_building_link`; the Twin's `origin_class = simulated` and admission evidence class travel with the identity (WP-C11 reads them server-side: `discovery_eligibility`, `development_data = true`) | development identities, placements, synthetic shops / products / orders / sales are refused or excluded server-side |
| Sales | **simulated sales** only (`dev_simulated_sales`), never a payment | the protected financial workflow under an Owner-approved authority |

Switching taps = pointing the environment at real data and the production setting. Same code, same workflow.

## 3. Architecture

| Module | Runs in | Role |
|---|---|---|
| `config.py` | any | profiles, targets, counting definitions, environment (secrets from the environment only), workers |
| `ids.py` | any | the uuid5 namespace (`pe-dev-seed/v1`), the NDC 199 telephone allocator, every synthetic value |
| `safety.py` | any | gates (production, providers, URLs, read-only probes, markers, standing-development opt-in), tripwires |
| `plan.py` | any | the layout per index (who owns / manages / staffs / buys where, order lines, target states) |
| `manifest.py` | any | the resumable run manifest (stable run id, per county × entity counters, completed chunks, snapshots) |
| `locations.py` | twin venv | the GEOGRAPHIC development location source: M6 leaf tiles × genuine ADM1 → a verified placement plan |
| `accounts.py` | Weespas venv | phase `accounts`: accounts, written exactly as `complete_registration` writes them |
| `identities.py` | twin venv | phase `identities`: the plan's candidates → the Twin's development identity pathway (`twin/identity/development.py`) |
| `commerce.py` | Commerce venv | phase `commerce`: N worker processes, each with the Commerce app in-process (TestClient) |
| `links.py` | Commerce venv | phase `links`: the reference round (export → twin → apply) and the development-link labels |
| `devdata.py` | Commerce venv | the ONLY writer of the development-data tables (migration credential) + bulk reconciliation reads |
| `sales.py` | Commerce venv | phase `sales`: simulated sales (`dev_simulated_sales`) — no money |
| `financial.py` | Commerce venv | phase `financial`: the gate of REAL payments — BLOCKED unless an Owner-approved authority is in force |
| `verify.py` | Commerce venv | the placement / link verification table (Commerce rows × plan × PostGIS on the twin, read-only) |
| `browsing.py` | Commerce venv | the opt-in heartbeat simulator with durable synthetic sessions and bounded retention |
| `standing.sh` | shell | the operator's wrapper for the standing development environment (§9) |

`--apply --phase all` runs, each as a child process with its service's interpreter: `--prepare-locations` (twin venv,
when the location source is configured) → `accounts` (Weespas) → `identities` (twin) → `commerce` → `links` → `sales`
→ `financial` (Commerce). `identities` and `links` run only with the m6-tiles location source (it names the
candidates). The phases share nothing but the deterministic ids, the placement plan and the manifest directory.

### 3.1 Accounts and the NDC 199 telephone allocator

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

### 3.2 Commerce phase (in-process API, bounded concurrency)

The real `PE.commerce.main.app` behind Starlette's TestClient, in each of `--workers N` (1–8) spawned worker
processes, each with its own client, pools and assertion cache: routers, permission declarations, the authorisation
engine, `scoped_db`, services, PostgreSQL row-level security — unchanged. Only two things are stood in for:
**authentication** (a real RS256 Commerce token signed with an ephemeral key; the database assertion signed with the
development authority key registered in the development database) and **ids** (a `before_insert` hook fills an EMPTY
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
`reconcile_before` / `reconcile_after` snapshot.

Progress, timing and recovery (2026-12-17):
* per step the manifest note `progress` holds planned / done / chunks / seconds / items per second / API requests /
  requests per second (also logged every 30 s with an ETA), `step_seconds` the wall time; per entity × county the
  counters requested / planned / created / already_present / skipped / blocked with reasons. `--status` prints both
  with what the databases hold (read-only).
* a chunk that raises is retried (twice); a worker process that dies (out of memory, a kill) is replaced by a new
  pool and every chunk in flight runs again — create-or-verify makes that safe. A chunk that still fails is recorded
  (`failed_chunks`), the phase ends `incomplete` and the command exits 4: rerun it to resume.
* state is durable: `PE_DEMO_SEED_STATE_DIR` (default `~/.local/share/pe-demo-seed`) must not be a job's temporary
  directory (the run warns: `state_dir_warning`); `PE_DEMO_SEED_SNAPSHOT_DIR` receives a copy of the manifest after
  every step and at the end of every phase. No phase has a time limit of its own.
* `--threads T` (1–8, default 1): API requests in flight per worker; items that depend on each other (one owner's
  shops, one shop's items, one customer's orders) stay in order on one thread. It helps only where workers idle
  waiting for PostgreSQL while CPU is free (§10.2: no gain on a saturated host).
* `--steps a,b,…` runs only those steps of the phase (in its order) — e.g. `account_provenance,businesses,shops`,
  then `--phase links`, then the whole phase: the shops are linked before the catalogue and the orders are built.
  The phase ends `steps_pending` until every step has completed.
* `PE_DEMO_SEED_PROFILE_DIR=<dir>` (development aid) writes, per worker and step, a wall-clock sampling profile of
  every thread inside a request (5 ms samples; self and inclusive), so waits on PostgreSQL are visible next to
  Python time.

### 3.3 Geographic development location source (`locations.py`)

Separate from the test-fixture source, DEVELOPMENT ONLY, used only when explicitly configured
(`PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles`, `PE_DEMO_SEED_M6_TILESET=<dir>`), refused in production, refused together
with the test-fixture source, refused for a tileset that is not on the **allowlist** (manifest sha256
`ddeffce9…0ecd` = build-report.json of the M6 full build, processing run `m4run-315a9a014dfc261d`, format
`pe-m6-lod1-tileset/4`, identity scope `none`).

* **Candidates**: the M6 LoD1 LEAF tiles (a leaf holds every building of its area; inner tiles repeat the largest),
  decoded one tile at a time; footprints are read with the Twin's own reader of the M6 output
  (`twin/urban/candidates.footprints` — the same function, and so the same coordinates, the development identity
  pathway registers). Keyed by `building_ref` (= candidate_id).
* **Counties**: the accepted M3 ADM1 boundaries (geoBoundaries, `m3.geoboundaries_ken_adm1`; KE-28 Mombasa, KE-30
  Nairobi, KE-31 Nakuru) loaded into the twin with `python -m PE.twin.ingest_m3 <bundle>`. Membership is PostGIS
  `ST_Contains` (per tile: envelope inside / disjoint, else per point) of each candidate's representative point.
  Reported as **candidate inventory coverage** — never a census of admitted buildings.
* **Selection**: eligible = representative point inside the county and footprint ≥ 20 m². Rank = sha256(seed |
  candidate_id); per county the lowest ranks (bounded heap, ≤ 1.25 × shops + 50 entries). County shares = eligible
  coverage (configurable: `--county-weights`).
* **Several shops, several businesses in one building** (`share_groups`): every 10th shop of a county
  (`PE_DEMO_SEED_LOCATION_SHARE_EVERY`) joins a building that already holds a shop — alternately the most recent
  building with no shop of its own business (a **multi-business building**) and the building of the shop before it
  (two shops of one business). Until a county has its first multi-business building the first rule is tried on every
  turn. Deterministic.
* **Points**: the first shop of a candidate at PostGIS `ST_PointOnSurface(footprint)`; further shops at distinct
  roof-triangle centroids — each shop of a shared footprint gets its own, independently verified point. **Every point
  is verified** (PostGIS, read-only): footprint valid, point inside the footprint, **at least 5 cm from its boundary**
  (the development identity's geometry is the footprint on the M4 pipeline's 1e-7° grid, ~1 cm) AND inside the
  county, with the WHOLE footprint inside the county (a footprint that straddles the ADM1 boundary is outside the
  processing extent of the identity pathway's M4 run and would get no identity); a failing candidate is rejected
  (counted) and the next one taken.
* **One point**: the verified point of the plan is THE point of the shop. The Commerce phase sends exactly it through
  `PATCH /shops/{id}/location` and writes exactly it to `dev_shop_placements`; a footprint centroid is never
  substituted (`verify.py`: `db_shop_point_equals_placement_point`, compared as stored).
* **Derivation caveat** (in the plan, in `placement_method` `m6-lod1-footprint-interior-point/float32+5mm-simplified`,
  and here): the footprint is the M4 representative footprint *as stored in the tile* — float32 tile-local positions,
  vertices within 5 mm (or 4 float32 steps) merged, near-collinear vertices dropped — converted back to WGS 84.
* **Output**: a placement plan (`<state>/locations/plan-<key>.json`, format `pe-dev-seed-location-plan/2`, 0600):
  coverage, verification counters, and per shop (county, candidate_id, tile ref, lat, lng, footprint WKT,
  `shared_by`, `businesses_in_building`).
* The test-fixture source (Antarctic points) remains for the automated tests only, only on a database marked
  `pe-demo-seed:disposable:test-fixture`; it writes no placement row and names no candidate (no identity, no link).

### 3.4 Development building identities (`twin/identity/development.py`, phase `identities`)

The Twin's identity authority — not the seeder — issues them, by its existing architecture end to end:

```
M6 leaf tiles ─► a development ACQUISITION: the selected footprints as a project-held GeoJSON-lines document + the
                 genuine geoBoundaries KEN ADM1 file                               (twin/urban/candidates.py reader)
              ─► the M4 pipeline, sources = project                                 (twin/inventory/pipeline.py)
              ─► import as evidence class artificial_test_fixture                   (twin/identity/importer.py)
              ─► registration under policy development.m4-candidate-footprint/1     (twin/identity/registration.py →
                 (scope test_fixture)                                                admission.admit: decision →
                                                                                     twin_mint_wsp_id → asset →
                                                                                     admission record → ledger)
              ─► attribute assertion `development_m4_candidate` on each identity: the ORIGINAL candidate_id, run,
                 tileset, tile, caveat, limitation                                  (provenance — never the identity)
```

* **Classes** (the schema's existing non-real ones; no migration): `m4_run.evidence_class = artificial_test_fixture`,
  `identity_policy.scope = test_fixture`, `asset.origin_class = simulated` (forced by the admission trigger of 0007).
  The policy row is written with the twin's migration credential when missing; its approval reference says it is
  "not an Owner approval"; the database refuses it for any run that is not an artificial fixture.
* **Geometry**: the candidate's footprint from the tile (float32 / 5 mm caveat), then the M4 pipeline's own
  normalisation (1e-7° grid). Never invented.
* **Deterministic and idempotent**: a candidate that already has a development identity (found by its attribute) is
  never registered again — the same candidate keeps the same identity on every rerun, with or without the work
  directory; a grown selection registers only what is new.
* **Honest outcomes**: a candidate the M4 pipeline or the registration leaves a candidate (outside this
  acquisition's processing extent, held by the issuance guard because it matches an existing identity, …) is
  reported `not_registered` with the reason and blocks nothing else; a shop placed in it stays unlinked.
* **Refusals** (nothing written): `TWIN_ENV` unset or not `development`; no development marker on the database
  (`pe-demo-seed:disposable…` or exactly `pe-demo-seed:development`); any `real_data` run, any building that is not
  simulated, any admission of real evidence in the database; a tileset whose files differ from its manifest.
* Command (also used by `twin/e2e` stacks):
  `TWIN_ENV=development TWIN_DATABASE_URL=<twin_worker> TWIN_MIGRATION_DATABASE_URL=<twin_migrator> python -m
  PE.twin.identity.development register --tileset DIR --selection SELECTION.json --work DIR --actor WHO`;
  `… development status` (read-only).

### 3.5 The reference workflow (phase `links`)

1. `python -m PE.commerce.scripts.building_references export` (Commerce: shop id, stored point, `source_state`), on
   the references purpose credential (`commerce_references`) where configured;
2. the bundle is narrowed to the SEEDED shops (those in `synthetic_provenance`) — the seeder sends no shop it did not
   create into a round; nothing else changes and the hash is recomputed with Commerce's function;
3. `python -m PE.twin.identity link-references` (Twin, `twin_worker`): a point inside exactly one active building
   footprint → `linked`; none → `unresolved`; several → `ambiguous`. No nearest-building rule exists;
4. `python -m PE.commerce.scripts.building_references apply` (Commerce): the existing acceptance path. A first link
   needs no reviewer; a change to an established building would be reported for a designated reviewer and is never
   forced — the seeder designates nobody and creates no Owner decision.

`shops.wsp_id` and `shops.building_identity_status = 'linked'` are written by step 4 alone. The seeder then labels
each seeded shop the workflow linked to a development identity (checked on the twin: origin `simulated`, the
development attribute naming the shop's own placement candidate) with a `synthetic_provenance` row of kind
`shop_building_link`. A rerun is a new round that changes nothing (`already_linked`; apply stores nothing).

### 3.6 Listings, orders, fulfilment, simulated sales, reviews

* Listings: approved product categories matching the shop category; titles from stems × qualifiers × sizes; price
  bands per category; stock 50–499; ~40 % of clothing / footwear / beauty / electronics / home / beverage items with
  2–4 variants (own price and stock; `POST …/variants`); every description says it is synthetic. Offers: a
  listing-scoped percentage offer (5–20 %, 30 days) for ~1 shop in 4. Opening hours per shop (weekdays, Saturday,
  some Sundays) and branch settings (Africa/Nairobi, collection, preparation minutes).
* Orders: 1–3 distinct items per order (a variant where the item has variants), quantity 1–3, basket → checkout
  (collection), deterministic `Idempotency-Key`. Target fulfilment state per order: placed 15 % · accepted 10 % ·
  prepared 10 % · ready 10 % · collected 50 % · cancelled 5 %, reached through the fulfilment API by the shop's
  Manager.
* **Simulated sales** — `dev_simulated_sales` (outcome `simulated_paid`) for the first ≤ `sales` seeded orders that
  reached `collected`, through the migration credential, with provenance. A simulated sale is not a sale in any
  financial sense: no payment, financial record, receipt, settlement, commission, eTIMS document, WeeStock row,
  Owner decision or provider call; the order row is not changed (it never appears paid). The protected C10 workflow
  (`financial.py`) stays BLOCKED in every development run (no Owner-approved authority); genuine C10 payments exist
  only in the disposable synthetic-authority tests.
* Reviews: **0** — OD-38 admits only genuine verified-purchase reviews of a SETTLED order; seeded orders are never
  settled.

## 4. Command

```bash
export PE_DEMO_SEED_WEESPAS_DATABASE_URL=postgresql+psycopg2://weespas_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_DATABASE_URL=postgresql+psycopg2://commerce_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_MIGRATION_SET_ROLE=commerce_owner
export PE_DEMO_SEED_COMMERCE_REFERENCES_DATABASE_URL=postgresql+psycopg2://commerce_references@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_TWIN_DATABASE_URL=postgresql+psycopg2://twin_api@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL=postgresql+psycopg2://twin_worker@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL=postgresql+psycopg2://twin_migrator@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_AUTHORITY_KEY=/path/dev-authority.pem PE_DEMO_SEED_AUTHORITY_KID=<kid>
export PE_DEMO_SEED_PASSWORD_FILE=~/.config/pe-demo-seed/password      # chmod 600
export PE_DEMO_SEED_REDIS_URL=redis://127.0.0.1:<port, not 6379>/0
export PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles
export PE_DEMO_SEED_M6_TILESET=~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c
export PE_DEMO_SEED_STATE_DIR=~/.local/share/pe-demo-seed              # durable (the default)
# the twin needs the genuine ADM1 counties first:
#   TWIN_DATABASE_URL=<twin_worker url> python -m PE.twin.ingest_m3 <accepted M3 ingest-bundle.json>
PY=PE/.ci-work/venvs/commerce/bin/python
$PY -m PE.dev.seed --dry-run --profile default                         # zero writes; prints the plan and the gates
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --apply --profile default --workers 6 --batch-size 100
$PY -m PE.dev.seed --status --profile default                          # read-only: databases + manifests
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --simulate-browsing --duration 120 --concurrency 4 --rate 20 --shops 300
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --simulator-cleanup --retain-seconds 3600
```

Each target database must be marked by whoever owns it: `COMMENT ON DATABASE <db> IS 'pe-demo-seed:disposable'` (a
throwaway database) or `'pe-demo-seed:development'` (the standing development environment, §9).
Options: `--profile test|small|default`, `--target ENTITY=N`, `--batch-size 1..2000`, `--workers 1..8`,
`--threads 1..8`, `--steps …` (commerce phase),
`--phase all|accounts|identities|commerce|links|sales|financial`, `--prepare-locations [--force]`, `--county-basis`,
`--county-weights`, `--report FILE`. Exit: 0 done · 2 configuration · 3 refused (nothing written) · 4 a phase ended
incomplete (rerun to resume) · other = failed.

## 5. Profiles and counting definitions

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
| sales (SIMULATED sales, `dev_simulated_sales`; ≤ 1 per collected order) | 8 | 1 000 | 20 000 |

Derived entities, reported the same way: `account_provenance`, `shop_locations` (point set through the API),
`placements` (`dev_shop_placements`), `development_identities` (one per distinct candidate of the plan),
`building_links` (seeded shops linked by the workflow to a development identity), `manager_memberships`,
`staff_memberships`, `shop_profiles`, `offers`, `fulfilment` (order reached its target state). Per county × outcome: requested · planned · created ·
already_present · skipped (dependency missing) · blocked (refused / impossible, with reason and examples). A county is
the county of the shop (with the location source: the ADM1 county its verified point lies in).

## 6. Development-data contract (Commerce; owned by the seeder)

`commerce/models/development.py`, `commerce/core/rls_development.py`, registered in `core/rls.py`,
`models/__init__.py` and `ops/db/privileges.py` (COMMERCE `append_only`, `migration_only`, `guards`,
`COMMERCE_ROW_SECURITY`). Created by `create_all` on PostgreSQL and SQLite alike (fresh install and upgrade: a missing
table is created; its policies and triggers come with `apply_row_security` on PostgreSQL, its append-only triggers
with the table on SQLite).

| Table | Columns | Rules |
|---|---|---|
| `synthetic_provenance` | id, entity_kind (CHECK: account, business, shop, shop_placement, listing, order, simulated_sale, review, browsing_session, view_event, **shop_building_link**), entity_id, seed_namespace, seed_run_id, created_at; UNIQUE (entity_kind, entity_id) | commerce_app SELECT (all rows) — so aggregates and reports can exclude synthetic data. `shop_building_link` (2026-12-17): the seeded shop `entity_id` was linked to a development identity by the reference workflow; an existing table's CHECK is widened by `apply_row_security` (idempotent, additive) |
| `dev_shop_placements` | shop_id PK → shops, m4_processing_run_id, candidate_id, county_code, lat, lng, placement_method, tile_ref, seed_run_id, created_at, label = 'simulated_development_placement' (CHECK) | commerce_app SELECT; the placement itself is never a building link (the workflow reads the shop's own point) |
| `dev_simulated_sales` | id, order_id → shop_orders (UNIQUE), amount_cents > 0, currency, outcome = 'simulated_paid' (CHECK), seed_run_id, created_at | commerce_app SELECT only where the shop order is visible to it |

For all three: RLS ENABLED + FORCED; no runtime or purpose role may INSERT / UPDATE / DELETE (migration-only); the
statement trigger `commerce_append_only()` refuses UPDATE / DELETE / TRUNCATE for every role (owner included); the
row trigger `commerce_dev_data_guard()` refuses every INSERT unless the database carries a development-data marker
(`pe-demo-seed:disposable…`, or exactly `pe-demo-seed:development`) — **production refusal at the database level**
(a production database never carries either). At the application level the seeder refuses `COMMERCE_ENV` /
`APP_ENV` / `TWIN_ENV` = production and writes only through `devdata.py`, which also refuses a migration login that
is privileged, names another database, or lacks the marker. Provenance is written for every account, business, shop,
placement, listing, order, simulated sale, development link, browsing session and view event (review: none
generated).

## 7. Safety gates, determinism, recovery

Gates (any refusal = exit 3, nothing written): production environment; live provider settings; URLs (PostgreSQL,
explicit loopback, explicit port, no libpq overrides, three distinct databases); read-only probes (identity of each
database, login flags, loopback server); for writes: `PE_DEMO_SEED_ALLOW=1`, not privileged, and a development-data
marker on every target database:

| Target | Marker (set by the database's owner) | Port | Extra opt-in |
|---|---|---|---|
| a disposable database | `pe-demo-seed:disposable` (or `…:test-fixture`) | any but 5432 / 5433 | — |
| the standing development environment | exactly `pe-demo-seed:development` | 5433 | `PE_DEMO_SEED_STANDING_DEVELOPMENT=1` |
| the system cluster | — | 5432 | never a target |

A disposable marker is not accepted on a standing port; the development marker is not accepted without the flag;
the flag without the marker is refused. The twin's write target (`identities`, `links`) passes the same gates, and
the twin's own (§3.4). Tripwires: non-loopback sockets / name lookups refused and counted; SMS / OTP / M-Pesa /
notification / receipt-channel send functions replaced by refusing counters. Both counters are in every manifest.

An operator's HOLD: `<state dir>/HOLD` stops new `--apply` phases without touching a running one (empty file =
every phase; otherwise the phases it names). Exit 3, nothing written; remove the file to continue.

Determinism: uuid5 ids (`weespas.user:<role>:<i>`, `op:<operation>|<table>|<n>`), NDC 199 numbers by role + ordinal,
location ranks by sha256(seed | candidate_id), sharing groups by index. Resume: rerun the same command — completed
chunks are re-verified in bulk, the interrupted chunk item by item; identities are found by their candidate
attribute; a reference round on linked shops answers `already_linked`; a simulated sale exists at most once per
order (UNIQUE). Tested with SIGKILL of the commerce parent and its worker processes.

## 8. Browsing simulator and retention

`POST /api/v1/shops/{id}/heartbeat` (the storefront telemetry). Off by default; `--simulate-browsing` only. Shops
spread over the three counties; a FIXED pool of sessions `pe-demo-sim-<shop>-<k>`, each anonymous or one fixed
synthetic customer, so at most shops × sessions rows; view-event ids are deterministic and the whole pool is
registered in `synthetic_provenance` (browsing_session, view_event) before the first heartbeat. Retention
(`--retain-seconds`, at the start and end of a run, or `--simulator-cleanup`): bounded batches of
`DELETE … WHERE session prefix AND view_event provenance AND browsing_session provenance AND the database's
development-data marker` (all evaluated by the database), through the migration credential of that database.
A genuine viewer's row has no provenance and is never touched (tested with a genuine row and a prefix-only row
present).

## 9. The standing development environment (127.0.0.1:5433) — the operator's path

The Owner seeds his own local development environment himself; an agent or CI job never does (they hold runtime
credentials only and use `--dry-run`, which is read-only). The port rule no longer makes that environment
unseedable — it makes seeding it an explicit decision of its owner:

1. **Bring the three databases to this release** — `dev/env/upgrade.sh` (dev/env/README.md; migration credentials).
2. **Mark each database for development data** — `dev/env/upgrade.sh --mark-development`
   (= `COMMENT ON DATABASE weespas|commerce|twin IS 'pe-demo-seed:development'`, as the owner role). A production
   database never carries the marker; the database-level guards (§3.4, §6) refuse without it.
3. **Load the genuine ADM1 counties into the twin** (once) —
   `TWIN_ENV=development TWIN_DATABASE_URL=<twin_worker> python -m PE.twin.ingest_m3 <accepted M3 ingest-bundle.json>`.
4. **Settings** in `dev/dev.env` (the launchers' own variables; `dev/seed/standing.sh` maps them, an explicit
   `PE_DEMO_SEED_*` wins): `PE_WEESPAS_DATABASE_URL`, `PE_COMMERCE_DATABASE_URL`, `PE_COMMERCE_MIGRATION_DATABASE_URL`,
   `PE_COMMERCE_REFERENCES_DATABASE_URL` (optional), `PE_TWIN_API_DATABASE_URL`, `PE_TWIN_WORKER_DATABASE_URL`,
   `PE_TWIN_MIGRATION_DATABASE_URL`, `AUTHORITY_DB_ASSERTION_KEY_PATH` / `AUTHORITY_DB_ASSERTION_KID` (the development
   session-authority key whose public half is registered in the Commerce database), `PE_DEMO_SEED_PASSWORD_FILE`
   (chmod 600), `PE_DEMO_SEED_REDIS_URL` (a Redis that is not the standing one on 6379). Passwords live in
   `~/.pgpass`, never in a URL.
5. **Look first** — `dev/seed/standing.sh dry-run --profile default` (read-only twice over: the seeder's READ ONLY
   transactions and `default_transaction_read_only=on`). It prints the plan and every remaining blocker under
   `apply_refusals`, `buildings.twin_write_target`, `development_data_writer`, `location_source`.
6. **Seed** — the two opt-ins of a write are exported by the operator, never set by a script:

   ```bash
   export PE_DEMO_SEED_STANDING_DEVELOPMENT=1 PE_DEMO_SEED_ALLOW=1
   dev/seed/standing.sh prepare-locations --profile default        # ~2–9 min: the full leaf scan (read-only)
   dev/seed/standing.sh apply --profile default --workers 6 --batch-size 100
   dev/seed/standing.sh status --profile default                   # read-only: what was planned / created / blocked
   ```

   An interrupted run resumes with the same `apply` command; nothing is duplicated (§7).

What stays refused there: `COMMERCE_ENV` / `TWIN_ENV` / `APP_ENV` = production (before anything else, whatever the
flags say); port 5432; a database without the marker; the marker without the flag; a superuser / BYPASSRLS /
CREATEROLE login; a twin that holds any real-data identity evidence. Seeded shops are linked only to development
identities; nothing the seed writes can be presented as genuine (WP-C11 reads the Twin's origin and admission class
and the Commerce provenance server-side).

## 10. Results (2026-12-17, M12 increment)

Evidence: `~/.local/share/pe-evidence/2026-12-17-m12/devdata/` (disposable clusters only, every run under the shared
test lock; `.log` + `.junit.xml` + `.meta` per test run). Everything below is **development / fixture evidence**:
no real-data identity, no genuine linked shop, no real sale exists in it.

### 10.1 Tests

| Run (evidence name) | Command | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|
| `dev-identity-try1` | `pytest twin/tests/test_identity_development.py -x` (first attempt) | 1 | 7 / 6 / 1 / 0 | 61 s |
| `dev-identity-try2` | the same, all tests (the failing expectation corrected: a candidate outside the processing extent is reported, not registered) | 0 | 9 / 9 / 0 / 0 | 137 s |
| `seed-geo-try1` | `pytest dev/seed/tests/test_seed_geo.py -x` (first attempt: the links phase imported Commerce settings before configuring them) | 1 | 6 / 5 / 1 / 0 | 193 s |
| `seed-geo-try2` | the same after the fix — the two-tap end-to-end run | 0 | 9 / 9 / 0 / 0 | 476 s |
| `seed-core-try1` | `pytest dev/seed/tests/test_seed.py` | 0 | 25 / 25 / 0 / 0 | 968 s |
| `commerce-pins-try1` | Commerce pinned lists on PostgreSQL: test_schema_postgis, test_tenant_isolation_postgres, test_privilege_separation_postgres, test_business_migration | 1 | 145 / 144 / 1 / 0 | 600 s |
| `commerce-leak-rerun` | the one failed test of `commerce-pins-try1` alone | 1 | 1 / 0 / 1 / 0 | 50 s |
| `dev-identity-final` | `pytest twin/tests/test_identity_development.py` on the final tree | 0 | 9 / 9 / 0 / 0 | 141 s |
| `seed-geo-final` | `pytest dev/seed/tests/test_seed_geo.py` (all nine) | 0 | 9 / 9 / 0 / 0 | 485 s |
| `seed-final2` | `test_seed_geo.py` + `test_seed.py::test_orders_and_the_financial_gate` + `::test_request_threads_…` after the last change to the orders step | 0 | 11 / 11 / 0 / 0 | 1 479 s |
| `seed-hold-and-refusals` | `test_seed.py`: the operator HOLD, dry run, standing-development matrix, database guard markers, manifest snapshots | 0 | 5 / 5 / 0 / 0 | 47 s |
| `seed-core-final` | `pytest dev/seed/tests/test_seed.py` — the whole file, before the basket-resume fix | 0 | 26 / 26 / 0 / 0 | 724 s |
| `seed-basket-resume-try1` | the new test `test_a_run_stopped_between_basket_and_checkout_resumes_to_exactly_one_order` (first attempt: the test itself lacked the test-fixture database marker; the seeder refused, nothing ran) | 1 | 1 / 0 / 1 / 0 | 61 s |
| `seed-basket-resume-try2` | the same test with the marker (two stops at the same point, then the resume) | 0 | 1 / 1 / 0 / 0 | 175 s |
| `seed-core-final2` | `pytest dev/seed/tests/test_seed.py` — the whole file on the final seeder code, including the new test for one stop and for two stops | 0 | 28 / 28 / 0 / 0 | 842 s |

**FAIL (not relabelled):** `test_no_context_leaks_across_2000_interleaved_pooled_transactions_with_rollbacks_and_errors`
failed in `commerce-pins-try1` and again alone in `commerce-leak-rerun` (1 802 of 2 400 transactions done; the log
shows `QueuePool limit of size 2 overflow 0 reached, connection timed out, timeout 30.00` in the worker threads while
the test body took 33–39 s on the loaded host; the property it measures held for every completed transaction:
0 inherited, 0 foreign rows). The test and `core/tenancy.py` are unchanged by this workstream; it stays FAIL until a
rerun passes. Every pinned table / policy / trigger / constraint list that includes the development tables passed
with the widened provenance CHECK and the two-marker guard (144 passed).

What the tests establish:
* **Development identities** (`twin/tests/test_identity_development.py`, genuine M6 footprints, genuine ADM1 file):
  refusals (tap unstated / production, database unmarked, database facts with real-data evidence, wrong tileset,
  candidate not in its tile, the command line) with nothing written; identities issued by the normal path
  (decision → `twin_mint_wsp_id` → asset → admission → ledger) with the non-real classes and the limitation text;
  the candidate kept as an attribute, never an identifier; geometry within 3e-7° of the tile footprint;
  deterministic and idempotent with and without the work directory; a grown selection registers only what is new;
  no real-data admission row; `registry_integrity` PASS.
* **Reference workflow on development identities**: a shop inside a development building links; two shops link to
  the same building; a shop 3 m outside links nowhere (`unresolved`); a repeated bundle changes nothing; a
  reference creates, changes or retires no asset.
* **The seeder's two taps** (`test_seed_geo.py`): 10 shops of 5 businesses; one development identity per distinct
  candidate; the commerce phase leaves every shop unlinked; the reference round links all 10 (`apply_result`
  changed 10, no review, no designation, no Owner decision); each shop is linked to the identity of its own
  placement candidate and its stored point lies inside the Twin's stored geometry; a building with shops of several
  businesses exists in the database; `shop_building_link` provenance for every link; the shop row and the placement
  row hold the same point; a rerun creates nothing (identities, links, orders, simulated sales) and does not even
  re-stamp a link; production settings refuse `identities`, `links` and `all`; financial tables stay at 0; the
  Twin's genuine admitted identities stay at 0.
* **Safety** (`test_seed.py`): the standing-development opt-in matrix (flag × marker × port × login), the database
  guard's two markers, durable snapshots and the state-directory warning, request threads keeping dependent items in
  order — plus every earlier refusal, determinism, resume and governance test, unchanged.

### 10.2 Where the time goes — measured

Disposable clusters, under the lock, on the shared host (8 CPUs; load average 14–33 during the runs; `top` showed
3 % idle CPU during the last one). Scale: 1/50 of the default profile unless stated.

| Run (evidence) | Seeder | Workers × threads, batch | Commerce phase | listings | orders | fulfilment |
|---|---|---|---|---|---|---|
| `bench-before-w4-c` | git HEAD (before) | 4 × 1, 50 | 1 125 s | 6.9 req/s | 5.5 req/s | 5.6 req/s |
| `bench-profile-w4t1` (1/125 scale, sampling profile on) | this revision | 4 × 1, 20 | 566 s | 5.3 req/s | 4.5 req/s | 4.8 req/s |
| `bench-after-w4t2` (slow-statement logging on) | this revision | 4 × 2, 20 | 1 274 s | 6.1 req/s | 4.7 req/s | 5.2 req/s |

* **No throughput gain was measured.** The profile (wall-clock samples of every thread, `PE_DEMO_SEED_PROFILE_DIR`)
  shows a request thread waiting in `psycopg2` for PostgreSQL ≈ 77 % of its time and ≈ 20 % in Python
  (SQLAlchemy statement construction), which suggested request threads; but on the saturated host two threads per
  worker changed nothing — the ceiling is CPU, ≈ 0.3 core-s of Python and ≈ 0.2 core-s of PostgreSQL per API
  request. `--threads` stays available and defaults to 1.
* **Per API request** the Commerce database runs 4.2 transactions, returns ≈ 2 850 rows and fetches ≈ 370
  (`pg_stat_database`). `pg_stat_user_tables` at this scale (100 shops, 800 orders): `shops` was scanned
  sequentially ≈ 18 times per request and `shop_orders` in full inside statements on `shop_order_lines` /
  `shop_order_events` (plans: `bench-after-w4t2-slow-statements.txt`). The policies are correlated EXISTS
  (`commerce/core/rls_operations.py`); a sequential scan / hashed sub-plan is the planner's choice for tables this
  small. **Whether those scans persist at volume is not established by this run** — the volume run measures it at
  two checkpoints (§10.4). Nothing in Commerce was changed on this evidence.
* **What was changed in the seeder** (all writes still through the real workflows): chunk retry and worker-pool
  recovery; per-step progress / ETA / request counts; durable manifest snapshots; the durable-state warning;
  `--steps` (shops can be linked before the catalogue and the orders are built); small steps no longer run on one
  worker when the batch is larger than the step (use `--batch-size` ≤ step size ÷ workers); the phase has no time
  limit of its own.
* **Projection** for the default profile on this host as measured: ≈ 334 000 API requests (orders ≈ 118 000,
  fulfilment ≈ 104 000, listings ≈ 59 000, memberships 30 000, shops + profiles 20 000) at 5–6 requests/s ≈ 15–18 h.

### 10.3 Standing environment (127.0.0.1:5433) — dry run only

`--dry-run --profile default` with the runtime roles of `~/.pgpass`, `PE_DEMO_SEED_STANDING_DEVELOPMENT=1`,
`PE_DEMO_SEED_ALLOW=1` and `PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'`
(`standing-dry-run-m12b.{json,stderr,exit}`; `-m12a` is a mistyped invocation that never started Python): exit 0,
`writes: 0`, read-only transactions only. With the operator's flag set the port is **no longer** what refuses the
run; what remains is the operator's to establish:

| Blocker | Finding |
|---|---|
| Development marker | `commerce` and `twin` are not marked `pe-demo-seed:development` (`dev/env/upgrade.sh --mark-development`) |
| Weespas credential | none on this host: `weespas_app@…/weespas` unreachable (no password) |
| Commerce migration credential | `commerce_migrator`: no password supplied — the development-data tables cannot be written |
| Twin write target | `twin_worker` is reachable; refused only for the missing marker; no `twin_migrator` credential here (needed once, for the development policy row) |
| Twin geography | 0 admin units / 0 admitted counties (schema 27): load the ADM1 bundle with `ingest_m3` |
| Identities | 0 genuine admitted identities, 0 development identities |
| Location plan | not prepared (`standing.sh prepare-locations`) |

`dev/seed/standing.sh dry-run --profile default` (the operator's wrapper, with this host's `dev/dev.env`;
`standing-sh-dry-run-m12c.{stderr,exit}`): exit 3, `REFUSED: PE_DEMO_SEED_WEESPAS_DATABASE_URL is not set` — the
launchers' file on this host names no Weespas database URL, so the wrapper has nothing to map; nothing was contacted
or written. `standing.sh apply` was NOT RUN (an agent never runs `--apply` against the standing environment).

### 10.4 Volume run — default profile

`volume-default-m12a` — the default profile on its own disposable cluster (initdb in a durable directory, loopback,
random port, trust; outside the shared test lock by the lead's decision), 4 workers × 1 thread, batch 50, no
process-priority change, bounded slot of 5 h 30 min: **07:45:32 → 12:50:23 EAT (5 h 05 min), two invocations of the
same resumable command** (`-r1`: 07:45–10:40; `-r2`: 10:41–12:50, with orders given priority after the first 5 000
listings — lead decision). The slot ended 25 min early: further Commerce phases were put on HOLD while a Commerce
change was being verified. At the end of this first slot the building-linked population was complete and the catalogue, the orders and the
simulated sales partial (the final state of the profile is at the end of this section). Evidence: `volume-default-m12a-r{1,2}.log`,
`…-r{1,2}-facts.json` (counts, sizes, timings, checkpoints), one `.json` + `.stderr` per seeder command,
`volume-default-m12a-snapshots/` (130 manifest snapshots: after every step, every phase, every 20 min).

**Reached at the end of the first slot (database counts at 12:50; targets = the default profile):**

| Entity | Target | Reached | Nairobi (KE-30) | Mombasa (KE-28) | Nakuru (KE-31) |
|---|---|---|---|---|---|
| owner accounts | 1 000 | 1 000 | 361 | 128 | 511 |
| manager accounts | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| staff accounts | 10 000 | 10 000 | 3 610 | 1 280 | 5 110 |
| customer accounts | 20 000 | 20 000 | 7 622 | 2 463 | 9 915 |
| businesses | 1 000 | 1 000 | 361 | 128 | 511 |
| shop locations (all `mapped`, placed) | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| development identities (Twin; one per distinct candidate) | 4 501 candidates | 4 499 | 1 624 of 1 625 | 576 of 576 | 2 299 of 2 300 |
| shops **linked** by the reference workflow (development links) | 5 000 | 4 998 | 1 804 | 640 | 2 554 |
| Manager memberships | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| Staff memberships | 10 000 | 10 000 | 3 610 | 1 280 | 5 110 |
| shop profiles (hours + settings) | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| published listings | 25 000 | **5 003** (+ 2 drafts in flight at the stop; 2 086 variants) | 1 815 | 640 | 2 548 |
| offers | (derived) | 0 (step not reached) | — | — | — |
| checkout orders | 40 000 | **2 746** (2 751 lines) | 1 037 | 316 | 1 393 |
| … of which reached `collected` | — | 1 375 | 509 | 166 | 700 |
| simulated sales (`dev_simulated_sales`) | 20 000 | **1 368** | 505 | 165 | 698 |

Accounts carry a county as a plan label; every other row is counted by the ADM1 county of the shop's verified
placement. Orders: every order whose items were all published was created (2 746); the other 37 254 were counted
`skipped: an item of the order is not published yet` — no request was made for them; a later run creates them.
Fulfilment states of the 2 746 orders: placed 397 · accepted 271 · prepared 284 · ready 288 · collected 1 375 ·
cancelled 131 (each reached through the fulfilment API, one legal step at a time). Simulated sales: 1 368, each for
a collected order of the planned sale list and equal to its order total; 0 on any other order.

**Never touched:** `financial_records` 0 · `shop_receipts` 0 · `receipts` 0 · `receipt_outbox` 0 ·
`financial_delegations` 0 · `shop_building_reviews` 0 · `building_reviewer_designations` 0 · `owner_decisions` 0 ·
Twin admissions of real evidence 0 · Twin buildings that are not simulated 0 · genuine admitted identities 0.
Provenance rows: account 36 000 · business 1 000 · shop 5 000 · shop_placement 5 000 · shop_building_link 4 998 ·
listing 4 900 (the 103 listings of the chunks in flight at the two stops get theirs on the next run) · order 2 746 ·
simulated_sale 1 368.

**Development identities and links.** 4 501 candidates → 4 499 identities (Twin: 4 499 assets, all `simulated`,
`active`, ledger-issued, admission evidence class `artificial_test_fixture`; 0 duplicates by candidate); 2 candidates
were held by the issuance guard (`held_for_review: geometry_matches_an_existing_asset` — they overlap another
selected candidate) and were not forced. Reference round: 5 000 references exported → Twin: 4 998 `linked`,
1 `ambiguous` (its point lies in two development footprints), 1 `unresolved` (its candidate is one of the two
held) → Commerce `apply_result`: 4 998 shops linked, status complete, 0 reviews, 0 stale (export 3.5 s, Twin 164 s,
apply 33 s). 4 498 buildings hold linked shops; 500 hold two shops; **251 hold shops of two businesses** (Nairobi
91, Mombasa 32, Nakuru 128).

**Placement verification** (plan × Commerce rows × PostGIS on the Twin, after the links phase):

| County | Candidates considered | Selected | Points | Rejected (invalid / outside footprint / outside county / straddles county / too close to edge) | Shared by > 1 shop | … by several businesses | Shops mapped at the planned point | Shop point = placement point | Point inside footprint and county | Linked | Linked point inside the Twin's identity geometry |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Nairobi | 1 625 | 1 625 | 1 805 | 0 / 0 / 0 / 0 / 0 | 180 | 90 | 1 805 | 1 805 | 1 805 | 1 804 | 1 804 |
| Mombasa | 576 | 576 | 640 | 0 / 0 / 0 / 0 / 0 | 64 | 32 | 640 | 640 | 640 | 640 | 640 |
| Nakuru | 2 300 | 2 300 | 2 555 | 0 / 0 / 0 / 0 / 0 | 255 | 128 | 2 555 | 2 555 | 2 555 | 2 554 | 2 554 |
| Total | 4 501 | 4 501 | 5 000 | 0 | 499 | 250 | 5 000 | 5 000 | 5 000 | 4 998 | 4 998 |

4 997 linked shops are linked to the identity of their own placement candidate; 1 (Nairobi) to the overlapping
neighbour its point also lies in (a development identity; the workflow's rule — a point inside exactly one
registered footprint) — which is why the databases show 500 buildings with two shops and 251 with two businesses
where the plan shares 499 candidates, 250 of them between businesses. Candidate inventory coverage of the full leaf
scan is unchanged from round 3 (Nairobi 1 552 454 / Mombasa 481 293 / Nakuru 2 530 113 candidates; 0 duplicates).

**Timings** (wall clock; the host was shared and its load average moved between 8 and 33):

| Step | Items | API requests | Seconds | Requests/s |
|---|---|---|---|---|
| stack (templates, ADM1 ingest) | — | — | 117 + 27 | — |
| placement plan (full leaf scan, 4 563 860 candidates) | 5 000 shops | — | 530 | — |
| accounts | 36 000 | — | 90 | — |
| development identities (tiles 61 s, M4 pipeline 27 s, import 17 s, registration 513 s) | 4 501 | — | 638 | — |
| account provenance | 36 000 | 0 | 170 | — |
| businesses | 1 000 | 1 000 | 619 | 1.6 (load 22–29) |
| shops + locations + placements | 5 000 | 10 000 | 1 069 | 9.4 |
| reference round (links) | 5 000 | — | 222 | — |
| Manager memberships | 5 000 | 10 000 | 1 165 | 8.6 |
| Staff memberships | 10 000 | 20 000 | 2 626 | 7.6 |
| shop profiles | 5 000 | 10 000 | 2 399 | 4.2 (load 22–27 at the end) |
| listings (to 5 003) | 5 003 | ≈ 11 900 | ≈ 2 300 over three runs | ≈ 5.2 |
| orders (20 000 customers examined, 2 746 orders created) | 2 746 | ≈ 5 400 | 2 252 | 2.4 |
| fulfilment (2 349 orders moved) | 2 746 | ≈ 7 300 | 3 488 | 2.1 |
| simulated sales | 1 368 | — | 71 | — |

Memory: peak resident set of the whole seeder process tree 125–325 MB for the single-process phases, 636–1 027 MB
for the commerce phase (4 workers). Database growth: Weespas 12.2 → 33.4 MB · Commerce 22.7 → 172.1 MB · Twin
32.4 → 108.0 MB.

**Resume proof.** At 10:38 the commerce phase (parent and its 4 workers) was SIGKILLed in the middle of the listings
step (674 listings stored, the manifest left `running`) and restarted by the same command; the run was later stopped
and restarted twice more (the plan change at 10:40, the listings layer at 11:13). Counts before the kill → at the
end: businesses 1 000 → 1 000, shops 5 000 → 5 000, memberships 15 000 → 15 000, invitations 15 000 → 15 000,
Twin assets 4 499 → 4 499, listings 674 → 5 005. Duplicate checks on the final databases, all 0: listings by
(shop, title); active memberships by (account, shop, role); invitations by (invitee, shop, role); shops by
(business, name); accounts by e-mail and by telephone; `collected` events per order; simulated sales per order;
open shop references per shop in the Twin; development identities per candidate.

**Two checkpoints** (lead's request: `pg_stat_user_tables` deltas and `auto_explain` plans over 50 ms, no ANALYZE):

| | Checkpoint 1 — after the 5 000 shops were linked (membership steps) | Checkpoint 2 — after 2 000 orders (orders + fulfilment) |
|---|---|---|
| window | 2 413 s, 19 400 requests | 1 806 s, 3 752 requests |
| requests/s | 8.04 (load ≈ 13) | 2.08 (load 18–21) |
| transactions / request | 4.36 | 5.58 |
| rows returned / fetched per request | 259.5 / 96.6 | 58 715 / 28 406 |
| `shops` (5 000 rows): sequential scans | 0 (78 457 index scans) | 20 977 (104 885 000 rows read; 5.59 per request) |
| `shop_orders`: sequential scans | none that read a row (the table was empty) | 2 868 (4 288 054 rows read; 0.76 per request) |

At 5 000 shops the planner serves the row-security policies from indexes; the sequential scan of `shops` that
remains in the order path (statements on `shop_orders`, `shop_order_lines`, `shop_order_events` and the stock
UPDATE, mean 77–213 ms each; `volume-default-m12a-r2-seq-scan-statements.txt`) is a sub-plan
`Seq Scan on shops … Filter: ((hashed SubPlan) OR (SubPlan))`. The lead traced it to the application's own filter
(`commerce/core/tenancy.py`, the "operated shops" criterion: an OR of the owner branch and a correlated membership
test) and rewrote it; this run measured the code **before** that change.

**Resume command** (same name → same cluster data, port, state; completed work is verified and skipped):
`SEED_PLAN=orders_priority SEED_MAX_SECONDS=<seconds> SEED_WORKERS=4 SEED_THREADS=1 SEED_BATCH=50 SEED_RESUME_PROOF=0
SEED_RERUN=0 <scratch>/devdata/volume.sh default-m12a` after removing
`~/.local/share/pe-demo-seed-volume/default-m12a/seed-state/HOLD`; inside the seeder it is
`python -m PE.dev.seed --apply --profile default --workers 4 --batch-size 50 [--phase …]` with the environment of §4.

**Second slot (14:28:21 → 17:28:35 EAT, 3 h, invocation `-r3`) and a completion pass (17:28:55 → 17:54:58, 26 min,
`-r4`: fulfilment and simulated sales only, no new listing or order).** Same cluster, same state, the same
resumable command; 4 workers × 1 thread. The slot ran on the Commerce code as the lead changed it during the day
(`commerce/core/tenancy.py`: the application's "operated shops" filter, then its `my_orders` / `my_baskets`
sub-selects, each rewritten from an OR into two index-served branches; no policy, index or migration change). New
phases were held (`HOLD`) whenever a change was on disk but not yet confirmed; no process loaded an unconfirmed
change (the workers of each run and the file's modification time are in the evidence).

**State after the second slot and the completion pass (17:55) — superseded by the final state below:**

| Entity | Target | Reached (17:55) | Nairobi (KE-30) | Mombasa (KE-28) | Nakuru (KE-31) |
|---|---|---|---|---|---|
| accounts (owners / managers / staff / customers) | 36 000 | 36 000 (1 000 / 5 000 / 10 000 / 20 000) | 13 398 | 4 511 | 18 091 |
| businesses | 1 000 | 1 000 | 361 | 128 | 511 |
| shop locations, mapped and placed | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| development identities (Twin) | 4 501 candidates | 4 499 | 1 624 | 576 | 2 299 |
| shops linked by the reference workflow | 5 000 | 4 998 | 1 804 | 640 | 2 554 |
| Manager / Staff memberships | 5 000 / 10 000 | 5 000 / 10 000 | 1 805 / 3 610 | 640 / 1 280 | 2 555 / 5 110 |
| shop profiles | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| published listings | 25 000 | **15 004** (+ 4 drafts in flight; 6 054 variants) | 5 421 | 1 920 | 7 663 |
| checkout orders | 40 000 | **9 813** (13 590 lines) | 3 724 | 1 225 | 4 864 |
| … reached `collected` | — | 4 949 | 1 883 | 646 | 2 420 |
| simulated sales | 20 000 | **4 928** | 1 875 | 644 | 2 409 |
| offers | (derived) | 0 (step not reached) | — | — | — |

Every one of the 9 813 orders is at its target fulfilment state (placed 1 459 · accepted 956 · prepared 974 ·
ready 987 · collected 4 949 · cancelled 488; 0 blocked). Simulated sales: 4 928, each on a collected order of the
planned sale list, amount = order total; 5 collected orders were refused a simulated sale because their provenance
row had not been written when the orders step was stopped at the budget (`blocked: the order carries no seed
provenance` — the rule working as designed; a resume of the orders step writes it). Still 0: `financial_records`,
`shop_receipts`, `receipts`, `receipt_outbox`, `shop_building_reviews`, `building_reviewer_designations`,
`owner_decisions`, Twin admissions of real evidence. Provenance rows: account 36 000 · business 1 000 · shop 5 000 ·
shop_placement 5 000 · shop_building_link 4 998 · listing 14 899 · order 9 806 · simulated_sale 4 928 (the listings
and orders of the chunks in flight at a stop get theirs on the next run). Database sizes: Weespas 33.4 MB ·
Commerce 282.8 MB · Twin 108.0 MB. Duplicate checks on the final databases, all 0 (as in slot 1, plus: an order's
repeated fulfilment event; lines without an order; orders without lines; a simulated sale on an order that is not
collected, differs in amount or has no provenance). All 15 008 listing rows carry a planned deterministic id; three
(shop, title) pairs repeat because the synthetic catalogue generator gave two different items of one shop the same
title (different ids and prices) — not duplicates.

Slot 2 timings: listings 5 003 → 10 004 in 1 884 s and → 15 004 in 2 238 s (≈ 5.3 requests/s); orders + fulfilment
round 1 in 4 827 s; the orders step of round 2 was stopped by the budget after 1 767 s; completion pass: fulfilment
of the remaining 2 593 orders in 1 507 s (5.4 requests/s), simulated sales 34 s. Peak resident set of the seeder
process tree 656–681 MB.

**Checkpoints across the three states of the Commerce code** (same measures; windows of ≥ 2 000 requests):

| | CP2 — before (orders end + fulfilment) | CP3 — first change, orders step | CP3b — first change, fulfilment step | CP4 — second change, orders step |
|---|---|---|---|---|
| requests/s (load average) | 2.08 (18–21) | 4.54 (≈ 12.7) | 5.42 (11–14) | 4.83 (24 → 12) |
| transactions / request | 5.58 | 5.09 | 4.62 | 4.66 |
| rows returned / fetched per request | 58 715 / 28 406 | 2 666 / 310 | 1 378 / 562 | 1 125 / 390 |
| `shops` sequential scans per request | 5.59 | 0.00 | 0.00 | 0.00 |
| `shop_orders` sequential scans per request | 0.76 | 0.52 | 0.01 | 0.01 |
| SELECT shop_order_lines — n > 50 ms (mean) | 2 376 of 3 752 requests (156 ms) | 1 of 2 047 | 55 of 2 070 (62 ms) | 3 of 2 119 |
| SELECT shop_order_events rows | 2 336 (157 ms) | 2 | 65 (59 ms) | 4 |
| SELECT shop_order_events.seq | 2 319 (167 ms) | 0 | 49 (64 ms) | 0 |
| SELECT shop_orders | 3 022 (109 ms) | 0 | 3 (71 ms) | 1 |
| UPDATE shop_orders SET fulfilment_status | 2 281 (135 ms) | 0 (not this step) | 559 (61 ms) | 0 (not this step) |
| UPDATE listings SET stock_qty | 477 (131 ms) | 158 (62 ms) | 19 (61 ms) | 118 (111 ms) |

What this establishes, and what it does not: the full scans of `shops` and of `shop_orders` in the order path —
which made every order-path request read tens of thousands of rows at 5 000 shops — are gone after the two changes
(scan counts and rows per request do not depend on the host's load). The request rate did not rise in proportion:
with the scans gone it is ≈ 4.5–5.4 requests/s for 4 workers at load 11–14, i.e. the ceiling is the per-request
CPU of the application and the database on a shared, loaded host (≈ 4.6 transactions and several dozen policy-bound
statements per request), not a cost the seeder can remove. The windows are not identical mixes of statements and the
host load differed, so the requests/s column is indicative only. One observed cost remains, recorded and not
changed: statements on `listings` evaluate the database policy `MY_SHOPS` (`commerce/core/rls.py`: seller OR
business) as `Seq Scan on shops sh … Filter: ((hashed SubPlan) OR (hashed SubPlan))` — a full scan of the 5 000-row
`shops` table per statement, cheap per row (1 449 `UPDATE … stock_qty`, 456 `UPDATE … has_variants` and 70 `INSERT`
statements over 50 ms in slot 2); changing a row-security policy needs its own migration and isolation proof.

**Third slot — run to the end of the profile (`-r5`: 18:01:52 → 20:35:41 EAT, 2 h 34 min; paused at the lead's
request for a quiet-host window, 20:35:41 → 23:11:27, which is neither seeding time nor a failure; `-r6`:
23:11:27 → 03:36:10 on 2026-12-18, 4 h 25 min).** Same cluster, same state, the same resumable command, 4 workers × 1
thread, outside the lock, no priority change, no seeder code change. `-r6` ended with every phase `complete` and the
driver's exit code 0 (`apply_commerce` 15 746 s, `apply_sales` 98 s, `apply_financial` 6 s). Seeding time to that
point: ≈ 15 h 30 min (5 h 05 min + 3 h 00 min + 26 min + 2 h 34 min + 4 h 25 min; the pause excluded).

**State at the end of `-r6` (03:36): every target met except two — 39 994 of 40 000 orders and 19 998 of 20 000
simulated sales.** Cause — a defect of the seeder's resume path, found by this run: the six orders were those whose
basket had been opened when a slot was stopped (three at 17:28:21, one at 20:03:53, two at 20:34). On resume the
orders step abandoned such a stale basket through the API (the six rows are `abandoned`, `shop_order_id` empty) and
then set the first item again under the same operation name `basket:<order>:0`; because the seeder derives row ids
from the operation name, Commerce inserted a basket with the id of the abandoned row and answered 500
(`UniqueViolation … baskets_pkey`; six tracebacks in `volume-default-m12a-r6-apply_commerce.stderr`; manifest:
`orders blocked 6`, `fulfilment skipped 6`, `sales skipped 2`). The failure was deterministic: no rerun of that code
could create them. H-SEED-1 was FAIL on that state (`…-r6-facts.json`, `volume-default-m12a-final-checks.txt`).

**The fix** (`dev/seed/commerce.py`, orders step only; Commerce unchanged): the basket of a planned order has an
attempt ordinal — the first ordinal for which no `baskets` row and no `basket_lines` row of that order exists, **read
from the database** in the chunk's bulk read, never kept in process memory. Attempt 0 keeps the old operation names
(`basket:<o>:<j>`); a basket that replaces an abandoned one is `basket:<o>:<j>:retry<k>` — other ids, as
deterministic as the first. The order's own id never depends on the attempt (`checkout:<o>`, with the same
idempotency key), so however often a run is stopped at that point there is exactly one order; after 16 abandoned
baskets of one order the item is `blocked` with that reason. The other steps were examined for the same pattern
(an operation re-sent while rows of its earlier attempt remain): the checkout is one request and one transaction
whose ids are the order's; a fulfilment move or a cancellation is one transaction per state and is sent only for a
state the order has not reached; listings, variants, publication, invitations, acceptances, hours and settings are
each re-sent only when their row is absent; simulated sales are `INSERT … ON CONFLICT (order_id) DO NOTHING`. None
of them leaves rows behind that a retry would collide with; only the basket did, because an abandoned basket is
kept. Test: `test_a_run_stopped_between_basket_and_checkout_resumes_to_exactly_one_order[1 stop | 2 stops]`
(`dev/seed/tests/stop_before_checkout.py` SIGKILLs the seeder and its worker when the checkout of one order is about
to be sent; §10.1).

**`-r7` — the resume with the fixed seeder (03:50:05 → 03:57:34, 7 min 29 s; same cluster, state and command):**
orders `already_present 39 994, created 6, blocked 0` (6 baskets reopened after an abandoned one), fulfilment
`created 4` (the other two orders are planned to stay `placed`), simulated sales `created 2`, everything else
verified and unchanged; every phase `complete`, exit 0. **Total seeding time over all slots: ≈ 15 h 37 min.**

**FINAL STATE of the default profile (database counts at 03:57, `volume-default-m12a-r7-facts.json`) — every
numeric target of the profile is met:**

| Entity | Target | Reached | Nairobi (KE-30) | Mombasa (KE-28) | Nakuru (KE-31) |
|---|---|---|---|---|---|
| owner accounts | 1 000 | 1 000 | 361 | 128 | 511 |
| manager accounts | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| staff accounts | 10 000 | 10 000 | 3 610 | 1 280 | 5 110 |
| customer accounts | 20 000 | 20 000 | 7 622 | 2 463 | 9 915 |
| accounts in total | 36 000 | 36 000 | 13 398 | 4 511 | 18 091 |
| businesses | 1 000 | 1 000 | 361 | 128 | 511 |
| shop locations, mapped and placed | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| Manager / Staff memberships | 5 000 / 10 000 | 5 000 / 10 000 | 1 805 / 3 610 | 640 / 1 280 | 2 555 / 5 110 |
| shop profiles | 5 000 | 5 000 | 1 805 | 640 | 2 555 |
| published listings | 25 000 | 25 000 (5 per shop; 10 059 variants; 0 unpublished) | 9 025 | 3 200 | 12 775 |
| checkout orders | 40 000 | 40 000 (79 987 lines, 146 328 events) | 15 244 | 4 926 | 19 830 |
| … reached `collected` | — | 20 136 | 7 662 | 2 567 | 9 907 |
| simulated sales | 20 000 | 20 000 | 7 610 | 2 556 | 9 834 |
| offers | (derived: 1 272 planned) | 1 272 | — | — | — |
| development identities (Twin) | 4 501 candidates | 4 499 (2 held by the issuance guard) | 1 624 | 576 | 2 299 |
| shops linked by the reference workflow | 5 000 | 4 998 (1 `ambiguous`, 1 `unresolved`) | 1 804 | 640 | 2 554 |
| buildings with linked shops / with several shops / with several businesses | — | 4 498 / 500 / 251 | 1 623 / 181 / 91 | 576 / 64 / 32 | 2 299 / 255 / 128 |

Fulfilment states of the 40 000 orders, each at its planned state (0 blocked, 0 skipped): placed 5 945 · accepted
4 018 · prepared 4 009 · ready 3 928 · collected 20 136 · cancelled 1 964. Simulated sales: 20 000, one per order,
each on a collected order of the planned sale list (136 collected orders are not on that list and carry none).
Provenance rows: account 36 000 · business 1 000 · shop 5 000 · shop_placement 5 000 · shop_building_link 4 998 ·
listing 25 000 · order 40 000 · simulated_sale 20 000. Still 0: `financial_records`, `shop_receipts`, `receipts`,
`receipt_outbox`, `shop_building_reviews`, `building_reviewer_designations`, `owner_decisions`, Twin admissions of
real evidence, Twin buildings that are not `simulated`. The financial phase recorded `BLOCKED: no Owner-approved
financial authority is in force` and created nothing. Database sizes: Weespas 33.4 MB · Commerce 612.8 MB · Twin
108.0 MB; the kept cluster directory is 3.4 GB.

**End-of-profile verification** (the seeder's `placement_verification` and reconciliation in the commerce manifest of
`-r7`): shops planned 5 000 = mapped at the planned point 5 000 = placement rows matching 5 000 = shop point equal to
the placement point 5 000 = point inside its footprint 5 000 = point inside its county 5 000 (outside: 0; every
rejection class 0); linked 4 998, each with a `wsp_id` and its point inside the Twin's identity geometry (outside: 0),
4 997 to the identity of their own candidate and 1 to the overlapping neighbour; reconciliation: businesses 1 000 of
1 000, shops 5 000 of 5 000, listings 25 000 of 25 000, orders 40 000 of 40 000; Twin: 4 499 assets = 4 499
admissions = 4 499 ledger rows, 0 genuine admitted identities, 0 admissions of real evidence; 0 building reviews or
events on seeded shops.

**Duplicate and consistency checks on the final databases** (`volume-default-m12a-final-checks-r7.txt`, read-only
sessions): 40 000 orders with 40 000 distinct ids; 20 000 simulated sales on 20 000 distinct orders; baskets:
40 000 `checked_out` (exactly one per order), 6 `abandoned` (the six kept from the stops, none carrying an order),
0 `active`. All 0: listing ids repeated; memberships by (business, account, shop); shops by (business, name);
accounts by e-mail and by telephone; orders without lines; lines without an order; a fulfilment state reached twice
by one order; simulated sales per order above one; a simulated sale on an order that is not collected or does not
exist; linked shops without a `wsp_id`; Twin admissions per candidate above one; rows in the financial tables.
53 (shop, title) pairs repeat because the synthetic catalogue generator gave two different items of one shop the same
title (different deterministic ids; every shop has exactly 5 listings) — not duplicates.

Slot 3 timings: `-r5` listings 15 004 → 25 000 in 3 494 s, offers 131 s, orders 9 813 → 17 108 until the pause; `-r6`
orders step 7 735 s (22 886 orders created), fulfilment 7 785 s (25 697 orders moved), simulated sales 98 s
(15 070 created); `-r7` the whole commerce phase 340 s (a verification of 40 000 orders plus 30 API requests). Peak
resident set of the seeder process tree 730–749 MB. API requests of the commerce phase over all runs: 337 434.

The cluster's data directory, port, databases and seeder state are kept under
`~/.local/share/pe-demo-seed-volume/default-m12a/` (PostgreSQL stopped).

## 11. Limitations

* **The default profile is complete on a disposable cluster only** (§10.4): every numeric target is met after
  ≈ 15 h 37 min of seeding on the shared host, in six resumed invocations and one resume after a seeder fix (the
  basket-resume defect that had left 6 orders and 2 simulated sales uncreated). 4 998 of 5 000 shops are linked and
  4 499 of 4 501 selected candidates have a development identity: the Twin's own guards held the rest (two
  overlapping footprints), and they were not forced. The standing environment has not been seeded (§10.3).
* **Throughput.** No seeder change raised the request rate: it is bounded by the per-request cost of the Commerce
  application and its row-security policies and by the host's load (1.2–13 requests/s for 4 workers over the day).
* **Development evidence only.** Every identity here is a development identity (origin `simulated`, admission
  evidence class `artificial_test_fixture`) and every linked shop a development link. None of it is evidence about a
  real building, a genuine linked shop, a real customer or a real sale. No admitted real-data identity exists in any
  reachable database; the production tap has nothing to serve until real identities are admitted.
* **Geometry.** A development identity's footprint is the M4 representative footprint as stored in the M6 tile
  (float32 tile-local positions, 5 mm vertex merge), on the M4 pipeline's 1e-7° grid — not the provider polygon.
  The footprints derive from the Google / Microsoft / OpenStreetMap sources whose distribution is not cleared
  (owner decision D-4 open): internal engineering use only.
* **Processing extent.** The identity pathway's M4 run uses the geoBoundaries ADM1 baseline alone (no OCHA
  cross-check file is part of the development acquisition); a candidate whose footprint is not inside the baseline
  county gets no identity. The location source therefore selects only candidates whose whole footprint lies inside
  the county.
* **One round, seeded shops only.** The reference round sends only seeded shops. A non-seeded shop of a development
  database is linked by the ordinary operator round (`building_references export` → twin → `apply`), not by the
  seeder.
* **Authentication is stood in for** in the commerce phase (the session authority's assertion is signed with the
  development key registered in the database); accounts are written as `complete_registration` writes them (no OTP
  is sent).
* **No reviews** are generated (OD-38). **Simulated sales are not money.**
* **SQLite**: an existing SQLite development file created before 2026-12-17 keeps the earlier provenance CHECK (SQLite
  cannot alter a CHECK); no runtime path writes the development tables on SQLite.

## 12. Owner decisions and operator actions

No new Owner decision is needed to use the development tap, and none was created, approved or assumed.

| Item | Status | What is implemented (safe default) | What stays gated |
|---|---|---|---|
| Seeding the standing development environment (127.0.0.1:5433) | operator action of the Owner, not a decision record | refused unless the Owner marks each database `pe-demo-seed:development` AND exports `PE_DEMO_SEED_STANDING_DEVELOPMENT=1` + `PE_DEMO_SEED_ALLOW=1`; agents only run `--dry-run` | every write there |
| D-4 (distribution of the footprint sources) — OPEN | unchanged | development identities are internal engineering data; nothing here publishes a footprint | any public display / export of footprints |
| OD-30 (who may accept a building review) — unchanged | nobody designated | a first link needs no reviewer; a change to an established building is reported, never forced; the seeder designates nobody | accepting a review |
| Real-data identities (D-1 policies, production) | unchanged | the development policy is scope `test_fixture`; the D-1 production policies are untouched and admit no fixture | every real-data admission |
| Financial authority (C10) | none in force | simulated sales only (`dev_simulated_sales`) | every real payment |

## 13. Earlier rounds (history)

* **Round 3 (2026-12-16)** — evidence `~/.local/share/pe-evidence/2026-12-16-r3/seed/`. NDC 199 allocator, the
  development-data tables, the M6 location source, simulated sales, the browsing simulator's retention. The default
  population reached 36 000 accounts, 1 000 businesses and 5 000 mapped + placed shops (all unlinked: no identity
  pathway existed); listings / orders / simulated sales were not reached at volume. Run r3a lost its manifest (state
  under the job's temporary directory, an 8 h driver timeout); r3b was stopped on instruction during the Manager
  step. Findings fixed by the lead then: PostgreSQL JIT on row-security plans (`jit=off` on every Commerce
  connection); an assertion expiring mid-request ending in an unhandled 500 (now 503 + Retry-After).
* The rule of those rounds — "the seeder never links a shop; no wsp_id exists" — is replaced by the two-tap rule
  (§2): on the development tap the Twin issues development identities and the reference workflow links the shops.
