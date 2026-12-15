# 23 — M10 implementation record: critical infrastructure intelligence (CORE, foundations)

- **Date:** 2026-12-15 · **Base:** `10b4fa9` + uncommitted M10 work
- **Scope of this record:** the CORE part of milestone 10 ([07](07-milestone-dependencies-and-risk-register.md), M10
  row): roads, bridges, dams and reservoirs, utilities and facilities in the twin, each with identity, source lineage,
  attributes, a sensitivity class and access control. The Commerce work package WP-C10 is recorded elsewhere.
- **Status in one line:** the **foundations** are implemented and tested — the register, the mandatory sensitivity
  class, database-enforced access, validated ingestion, quality reporting and the API. **No real infrastructure
  dataset exists in the project and none was acquired**: every infrastructure family is `not_acquired` or
  `unavailable` for every county, positional accuracy is **NOT VERIFIED**, and M10 is **not accepted**. Every record
  used to test the software is **SYNTHETIC** and labelled so.

Nothing in this record is an Owner decision. Nothing was downloaded, acquired or requested from any agency. Synthetic
fixtures tested the software; they establish no accuracy, completeness or quality of any real dataset. Migration
`0026` is **prepared, not applied**: the real twin database stays at schema version 25 (§10).

## 1. What exists, re-checked on 2026-12-15 (not taken from documentation)

| Checked | Result | Evidence kind |
|---|---|---|
| Infrastructure datasets on disk (`~/.local/share/pe-*`, `dev/`, `uploads/`: roads, bridges, dams, utilities, facilities, OSM extracts, GeoPackage / shapefile / PBF) | **None found.** No directory or file of any DS-INF source. | file-system search |
| Infrastructure sources registered in the schema (`data_source` rows written by migrations `0001`–`0025`) | **None.** No row names a DS-INF or dam source. `0026` adds exactly one row: `m10.synthetic_fixture` (origin `simulated`). | repository + disposable PostgreSQL |
| Asset kinds for infrastructure | **Already existed** since `0002`: `road_segment`, `bridge`, `dam_reservoir`, `utility_asset`, `facility` (ADR-0003 identity, `wsp:<kind>:<ULID>`). Until `0026` such an asset could be created **without any class and was publicly readable** (0018's public policy is `kind <> 'dwelling'`) — see §9, defect D-1. | repository + disposable PostgreSQL |
| Real twin database | **Not read and not written by this work.** Whether it holds any asset of an infrastructure kind is NOT VERIFIED here; the Owner's pre-flight query is in §10. | — |

### 1.1 Data-source status (03 §G and §E), as recorded and as found today

| ID | Dataset | Catalogue status | Acquired | Licence / agreement | State in the twin | May be ingested |
|---|---|---|---|---|---|---|
| DS-INF-001 | Kenya road network (KRB 2017) via ENERGYDATA.INFO | PUBLIC-DOWNLOAD (S) | NOT ACQUIRED | CC BY 4.0 graded S — page not read, NOT VERIFIED | `not_acquired` | **No** |
| DS-INF-002 | KeNHA / KURA / KeRRA networks | PARTNER-DEPENDENT | NOT ACQUIRED | NOT VERIFIED; needs an agreement | `unavailable` | **No** |
| DS-INF-003 | OSM roads (HOT export) | PUBLIC-DOWNLOAD (S) | NOT ACQUIRED | ODbL; ADR-0008 unresolved | `not_acquired` | **No** |
| DS-INF-004 | Bridges register | PARTNER-DEPENDENT | NOT ACQUIRED | source unknown; needs an agreement | `unavailable` | **No** |
| DS-INF-005 | Kenya electricity network (KPLC, 2020) | PUBLIC-DOWNLOAD (S) | NOT ACQUIRED | one layer CC0 (S); others NOT VERIFIED; sensitive | `not_acquired` | **No** |
| DS-INF-006 | Water and sanitation networks | PARTNER-DEPENDENT | NOT ACQUIRED | source unknown; needs agreements; sensitive | `unavailable` | **No** |
| DS-INF-007 | Kenya Master Health Facility Registry | CATALOGUE-VISIBLE | NOT ACQUIRED | NOT VERIFIED; API login NOT VERIFIED | `not_acquired` | **No** |
| DS-INF-008 | Schools (Ministry of Education / OSM) | NOT VERIFIED | NOT ACQUIRED | official register NOT VERIFIED; OSM is ODbL | `unavailable` | **No** |
| DS-FLD-011 | Dams and reservoirs register (NWHSA / WRA) | PARTNER-DEPENDENT | NOT ACQUIRED | NOT VERIFIED; web map only | `unavailable` | **No** |
| DS-FLD-012 | FAO AQUASTAT geo-referenced dams | CATALOGUE-VISIBLE | NOT ACQUIRED | NOT VERIFIED; large dams only | `not_acquired` | **No** |

The state of a family × county is the most advanced state any of its sources supports: roads, utilities, facilities
and dams / reservoirs `not_acquired` (a route is named and was never exercised); bridges `unavailable` (no register,
no route). OpenStreetMap tags are **not** an official register (`bridge=yes` is a proxy) and ODbL share-alike is
undecided (ADR-0008): nothing from OSM is used. The table is `CATALOGUE` in `twin/infrastructure_contract.py`; a test
checks it against document 03 line by line.

## 2. What is built

| Part | File | What it does |
|---|---|---|
| Schema | `twin/migrations/0026_m10_infrastructure.sql` | Forward-only, additive. Five tables (`infrastructure_dataset`, `infrastructure_asset`, `infrastructure_public_generalised`, `infrastructure_access_grant`, `infrastructure_read_request`), their guards and indexes, row-level security, two audited SECURITY DEFINER read functions. Creates **no** infrastructure record. |
| Contract | `twin/infrastructure_contract.py` | `pe-infrastructure-contract/1`: families, kinds, types, geometry types, the classification, accepted CRSs, the catalogue with its ingestion state, the state of a family without data. |
| Ingestion | `twin/ingest_infrastructure.py` | Validates a `pe-infrastructure-bundle/1` whole, then writes it in one transaction as `twin_worker`; idempotent; refuses real sources (§1.1). |
| Quality | `twin/infrastructure_quality.py` | Per family × county: attribute completeness, sensitivity assignment, freshness, positional accuracy — with the strict evidence language of §7. |
| API | `twin/api/infrastructure.py` | Six routes under `/v1/infrastructure` (§6). |
| Readiness and roles | `twin/schema_check.py`, `ops/db/privileges.py` (TWIN) | The new tables, index, guards, policies and functions are part of readiness and of the role audit: a database without them is **not ready**. |

**Identity is the existing one.** An infrastructure asset is a row of `asset` (0002, ADR-0003) with a permanent
`wsp:<kind>:<ULID>` minted by the database and recorded on the issuance ledger (0007). Its geometry is an
`asset_geometry_version` (EPSG:4326, valid, not empty — 0002). Its source record id is an `asset_xref`. Its lineage
is `dataset_generation` → `processing_run` (→ `simulation_run` for synthetic data) → `provenance` (ADR-0004). The
register `infrastructure_asset` adds what infrastructure needs: family, type, **sensitivity class**, class /
owner-operator / source date, county, dataset. No second identity, no copy of the geometry.

**What the database itself guarantees** (not the writer, not the API):

- `sensitivity_class` is `NOT NULL`, has **no default**, and is `C0` or `C4`; a utility asset is `C4`;
- an asset of an infrastructure kind **cannot be committed** without its register row (deferred constraint trigger)
  — so "sensitivity class assigned" is 100 % by construction, for real and synthetic records alike;
- a register row agrees with its asset (kind), dataset, provenance (source and generation), geometry (type allowed
  for the family, SRID 4326, inside lon / lat bounds) and county (the geometry touches the county boundary when one is
  loaded — this catches swapped axes and wrong CRSs);
- unknown attributes are `NULL` **and** named in `missing_metadata` (never an empty string);
- synthetic is synthetic everywhere: dataset ⇔ synthetic source ⇔ simulated generation ⇔ simulated asset ⇔
  provenance resting on simulation, and the label `SYNTHETIC`. A synthetic dataset cannot be stored as real, nor a
  real one as synthetic;
- a real dataset needs a source row with `licence_verified` and the Owner's `authorized_internal_engineering`
  (0005) — and no such row exists;
- every table is append-only (the owner included); grants and read requests are migration-only;
- no infrastructure coverage record can say `validated` / `validated_with_limitations`, and none can rest on
  synthetic records.

## 3. Asset classification

| Family | Asset kind (0002 / 04 §2) | Types accepted (engineering vocabulary of this version) | Geometry | Coverage layer |
|---|---|---|---|---|
| `road` | `road_segment` | `road_segment` | LineString, MultiLineString | `infrastructure_roads` |
| `bridge` | `bridge` | `road_bridge`, `rail_bridge`, `footbridge`, `culvert`, `other` | LineString, MultiLineString, Polygon, MultiPolygon | `infrastructure_bridges` |
| `dam_reservoir` | `dam_reservoir` | `dam`, `reservoir`, `dam_and_reservoir` | Polygon, MultiPolygon, LineString (dam axis) | `infrastructure_dams_reservoirs` |
| `utility` | `utility_asset` | `power_line`, `power_substation`, `power_plant`, `water_pipeline`, `water_treatment`, `water_storage`, `water_pumping`, `sanitation_pipeline`, `wastewater_treatment`, `other` | Point, LineString, MultiLineString, Polygon, MultiPolygon | `infrastructure_utilities` |
| `facility` | `facility` | `health_facility`, `school`, `other` | Point, Polygon, MultiPolygon | `infrastructure_facilities` |

The **source's own class** (a road class, a facility level) is kept verbatim in `asset_class`; the type vocabulary
above is an engineering choice of this version and is **not** an official classification — it must be confirmed
against the first real source and is extended only by a migration.

## 4. Sensitivity classification — the existing scheme of 06 §2

No new scheme is introduced. The source lines ([06 §2, §3, §4](06-security-privacy-governance.md)):

> `| C0 Public geographic | Boundaries, terrain, public footprints, aggregated coverage, public hazard layers | Public |`
>
> `| C4 Sensitive infrastructure | Utility networks, substations, dam internals, water-network topology | Institutional / authorised operator |`
>
> `| **Institutional / authorised operator** | County authority, infrastructure operator, under agreement | C4 for their jurisdiction / network; C5 where agreement allows | … | Weespas session + authority role + organisation agreement record |`
>
> `| **Platform staff** | Weespas staff | Operational need only; break-glass for C3/C4 with reason logged | … |`
>
> `| Sensitive-infrastructure generalisation | C4 geometries published publicly only generalised (e.g. ≥ 500 m) or not at all | — | M10 |`
>
> `| Audit history | Append-only log of every read of C3/C4/C5 and every write/decision: who, what (wsp_id), when, why | … |`

| 06 §2 class | Applied to an infrastructure asset record | Mapping |
|---|---|---|
| **C0** Public geographic | yes | the record is public: attributes, operator, exact geometry |
| **C4** Sensitive infrastructure | yes | the record is restricted; **every utility asset is C4** (04 §2 row 13: "restricted sensitivity class") |
| C1 Public-derived analytics | refused | an analytic product, not an asset record |
| C2 Personal / C3 Sensitive personal | refused | an infrastructure record names an organisation, never a person |
| C5 Professional evidence | refused | inspection records are M13 |

The class is stated **per record** by the source or the ingesting operator, with its basis (`sensitivity_basis`).
Nothing defaults it. Which real roads, bridges, dams and facilities are C0 and which are C4 is **not decided here**
(§11, decision OD-M10-2); only the utility rule is taken from the existing documents.

## 5. Access matrix — as tested

Measured by direct SQL as each runtime role and through the API, on disposable PostgreSQL with synthetic records
(`twin/tests/test_infrastructure_database.py`, `test_twin_api_infrastructure.py`).

| Reader | C0 record | C4 register row, attributes, operator | C4 identity (`asset`, ledger), geometry, source reference, views | Generalised cell (only where a dataset records the decision) | Grants, read requests, audit trail |
|---|---|---|---|---|---|
| `twin_api` (the API's read credential) | read | **nothing** (row security) | **nothing** | read | permission denied |
| `twin_reviewer` (the API's review credential) without a verified, granted session | read | **nothing**; the read functions refuse (42501) | **nothing** | read | permission denied |
| `twin_reviewer` presenting a database-verified session of an account with an Owner grant for the family and county (`authority` → `institutional_read`; `staff` / `admin` → `staff_break_glass`) | read | **only through `twin_infrastructure_read_request` (committed) + `twin_infrastructure_read`**: ≤ 100 assets per request, a stated reason, one audit row per asset | through the same functions only | read | written by the functions; not readable |
| `twin_contributor` | permission denied | permission denied | permission denied | permission denied | permission denied |
| `twin_worker` (registrar) | read, insert | read, insert (append-only) | read | written by the database's trigger only | reads; cannot grant |
| `twin_owner` (migrations) | read | read | read | — | writes grants (append-only) |
| `twin_backup` | read (BYPASSRLS; SELECT only) | read | read | read | read |
| a role nobody named | nothing | nothing | nothing | nothing | nothing |

Through the API (every route needs a Weespas session):

| Caller | `/coverage`, `/assets`, `/export` | `/assets/{wsp_id}` of a C4 asset | `/restricted` | Export of C4 |
|---|---|---|---|---|
| any signed-in user | C0 only | **404** — the same answer as an identifier that does not exist | 403 | 403 `export_refused` |
| `authority` / `staff` / `admin` **without** a grant | C0 only | 403 (for existing and invented identifiers alike); 400 without `X-Access-Reason` | 403 | 403 |
| `authority` **with** a grant for the family and county, with a reason | C0 only (the public routes never widen) | 200, audited | 200, audited per asset | 403 — no bulk path exists for C4, for anyone |
| the same account, another family or county; another account | C0 only | 404 | 403 | 403 |

Fail closed: no grant exists until the Owner records one (`infrastructure_access_grant` is empty and migration-only),
so **today nobody reads C4**. A missing class cannot exist; an infrastructure-kind asset without a register row is
invisible to everyone but the registrar. The existing generic routes (`/v1/assets/{wsp_id}` and its sub-routes,
`/v1/xrefs/resolve`) answer 404 / nothing for a C4 asset, because the database hides the identity itself.

**Public generalisation.** Default: C4 is **absent** from every public answer. Only when a dataset is ingested with
`c4_public_disclosure = 'generalised'` and the reference of the decision that allows it does the database derive
`infrastructure_public_generalised`: the family and a **1 000 m** cell of the EPSG:32737 grid (≥ the 500 m of 06 §4) —
no identifier, type, operator, count or position. A CHECK constraint makes a finer or shifted cell unstorable.

## 6. API

| Route | For | Answer |
|---|---|---|
| `GET /v1/infrastructure/coverage` | any session | family × county: ADR-0009 state, its source (coverage record or contract default), reason, catalogue sources, external dependency; public record counts (real / synthetic). Never a statement that there is no infrastructure. |
| `GET /v1/infrastructure/assets?bbox=…` | any session | C0 assets in a mandatory bounding box (≤ `TWIN_API_MAX_BBOX_KM2`), family / county filters, page ≤ 500, keyset cursor; generalised C4 cells where they exist; the coverage states. |
| `GET /v1/infrastructure/assets/{wsp_id}` | any session; C4 under a grant | one asset. |
| `GET /v1/infrastructure/restricted` | account with an Owner grant | C4 assets of one family in one county, optional bbox, page ≤ 100; `X-Access-Reason` mandatory; audited. |
| `GET /v1/infrastructure/export` | any session | a GeoJSON FeatureCollection page of C0 assets. C4 is never exported. |
| `GET /v1/infrastructure/quality` | identity reviewer | the quality report over what the read credential sees (C0); the full report is the registrar's CLI. |

Every asset answer carries `sensitivity_class`, `positional_accuracy: NOT VERIFIED`, its source and the synthetic
flag. A **production** instance serves no synthetic record at all.

**Frontend integration: NOT RUN.** The layer registry lives in `InSAR-Final-main/frontend/src/lib/workspace/layers.ts`
with a typed layer union, a context object, API client functions and tests; adding an honest "infrastructure: not
acquired" entry there is a change to another workstream's files and is not a one-line addition. The route it would
read exists (`/v1/infrastructure/coverage`). Proposed entry: group `infrastructure`, kind `status`, source "Twin
infrastructure contract (GET /v1/infrastructure/coverage)", default off, no legend, state text from the route.

## 7. Quality requirements and their honest status (05 §6.8, §6.10)

The 05 §6.8 figures are **provisional engineering targets**, not Owner-approved thresholds.

| Requirement | Target (provisional) | Mechanism | Status today |
|---|---|---|---|
| Positional accuracy | RMSE vs an independent reference sample of ≥ 50 per class per county: roads ≤ 5 m, point facilities ≤ 25 m | `infrastructure_quality.positional_accuracy()` — fails closed: a missing, synthetic, non-independent, unnamed or undersized reference gives NOT VERIFIED; a real one gives MEASURED, never PASS | **NOT VERIFIED** — no reference sample exists; no target is defined for bridges, dams, utilities |
| Attribute completeness | class, owner / operator, source date ≥ 95 % | report per family × county; PASS / FAIL only on real records | **NOT RUN** — no real record. (Synthetic fixture: measured, reported as a number, NOT VERIFIED.) |
| Sensitivity class assigned | 100 % | database constraint + deferred check; report counts unclassified assets | **Enforced by the database** on disposable PostgreSQL with synthetic records (software verification). On real records: **NOT RUN** — none exist |
| Freshness | 05 §6.10 names **no** SLA for infrastructure | report gives oldest / newest source date and age | **NOT VERIFIED** — no SLA is defined; none is invented (decision OD-M10-4) |

## 8. Acceptance items — separate lines

| Item | Status | Evidence kind |
|---|---|---|
| Identity and lineage | PASS WITH LIMITATIONS — software verified; matching a new version of a source to existing identities is not built (ingestion refuses instead of duplicating) | disposable PostgreSQL, synthetic fixture |
| Geometry and CRS | PASS WITH LIMITATIONS — validity, SRID, declared-CRS transformation, county consistency verified on synthetic geometry only | disposable PostgreSQL, synthetic fixture |
| Asset classification | PASS WITH LIMITATIONS — vocabulary is an engineering choice, unconfirmed against any real source | disposable PostgreSQL, synthetic fixture |
| Sensitivity class on every registered asset | PASS (software) — unstorable otherwise; on real data NOT RUN | disposable PostgreSQL, synthetic fixture |
| Restricted / public access | PASS (software) — per role by direct SQL and through the API; no real grant, operator or agreement exists | disposable PostgreSQL, synthetic fixture, test authorization context |
| Freshness and quality reporting | PASS WITH LIMITATIONS — report implemented; positional accuracy NOT VERIFIED, freshness SLA undefined | disposable PostgreSQL, synthetic fixture |
| API integration | PASS (software) | disposable PostgreSQL, FastAPI test client, synthetic fixture |
| Frontend integration | NOT RUN (§6) | — |
| No fabricated infrastructure | PASS — no real-looking record is created by any migration, module or test; every fixture is labelled SYNTHETIC and cannot be stored or served as real | repository, disposable PostgreSQL |
| Performance | PASS WITH LIMITATIONS — bounded reads measured on a synthetic workload only (§8.1) | disposable PostgreSQL, synthetic workload |
| Real database at version 26 | NOT RUN — migration prepared, not applied (§10) | — |
| **M10 Core acceptance** | **BLOCKED** — no real dataset, no partner agreement, no reference sample, no Owner decisions (§11) | — |

### 8.1 Bounded spatial reads — synthetic-workload evidence, nothing more

`twin/tests/test_infrastructure_performance.py`, run with `TWIN_M10_PERF_PER_CELL=2000`: **30 000 invented records**
(2 000 per county × family; 8 001 of them C4; 4 624 generalised cells) spread uniformly over three synthetic county
squares, in a throwaway PostgreSQL 14 + PostGIS cluster with `fsync` off, on the development host while other suites
ran. Ingestion of the bundle: 31 s. Each read measured 15 times after a warm-up (the audited read 8 times), as the
role that runs it, with `EXPLAIN (ANALYZE, BUFFERS)` recorded (`06-performance-30000.json`).

| Read (bounding box ≈ 87 km²) | Role | Rows | Median | p95 | Index the plan uses |
|---|---|---|---|---|---|
| Public assets in a bounding box, page of 100 | `twin_api`, row security on | 101 | 22.9 ms | 27.2 ms | `ix_asset_geometry_geom` (0002, GiST) |
| Public roads of one county in a bounding box, page of 500 | `twin_api` | 153 | 28.8 ms | 34.0 ms | `ix_infrastructure_asset_lookup` (0026) |
| One public asset by permanent identifier | `twin_api` | 1 | 2.6 ms | 3.3 ms | primary keys |
| Generalised cells of sensitive assets in a bounding box | `twin_api` | 101 | 3.4 ms | 3.7 ms | `ix_infrastructure_public_generalised_cell` (0026, GiST) |
| Audited read of sensitive assets, page of 100 — request + read, two transactions, assertion verified twice, 101 audit rows | `twin_reviewer` + verified session + grant | 100 | 150 ms | 154 ms | — (whole path timed) |

This shows that every read is bounded and indexed on this workload. It is **not** a capacity figure, a latency
commitment or a statement about any real dataset: real road networks are denser and unevenly distributed, and the
host was shared.

### 8.2 Tests

All on **disposable PostgreSQL** clusters created by the suite (`twin/tests/conftest.py`), with **synthetic fixtures**
and a **test authorization context** (no Weespas, no real account). Evidence:
`~/.local/share/pe-evidence/2026-12-15-m9-m10/m10-infrastructure/`.

| File | What it covers |
|---|---|
| `test_infrastructure_contract.py` | contract rules, classification against 06 §2, catalogue against 03, refusal of every real source, positional-accuracy harness (no database) |
| `test_ingest_infrastructure.py` | ingestion, idempotency, no second identity, refusals write nothing, CRS transformation, the two locks against real sources, quality report |
| `test_infrastructure_database.py` | migration ready / audited / forward-only, upgrade 25 → 26, readiness fails closed, 100 % sensitivity at the database, append-only, access matrix per role by direct SQL, audited read, generalisation, coverage guards |
| `test_twin_api_infrastructure.py` | every route: sessions, bounds, pagination, C0-only public answers for every role, 404 / 403 / 400 rules, audited read, export refusal, production serves no synthetic record |
| `test_infrastructure_performance.py` | §8.1 |

Result of the targeted run of these five files on 2026-12-15: **119 passed, 0 failed, 0 skipped**
(`06-all-infrastructure.junit.xml`). The full twin suite is run by the coordinator, not by this workstream.

## 9. Defects found

| ID | Defect | Where | Resolution |
|---|---|---|---|
| D-1 | Before `0026`, an asset of an infrastructure kind (`utility_asset`, `dam_reservoir`, …) could be created with no class, and its identity, geometry, attributes and source references were readable by every API credential (0018's public policy hides dwellings only) and served by `/v1/assets/{wsp_id}`. No such real record is known to exist. | `asset` + 0018 policies | Closed by `0026`: the register row is mandatory and the RESTRICTIVE policies hide an infrastructure asset that has no readable (C0) register row. An asset that predates the upgrade is hidden, not deleted. |
| D-2 | 05 §6.10 has no freshness SLA for infrastructure although 07 lists "05 §6.8" and the brief expects freshness reporting. | 05 §6.10 | Not changed (roadmap document). Reported; the report states NOT VERIFIED. |
| D-3 | 03 §G lists no dam source although M10 covers dams; they are in §E (DS-FLD-011 / 012). | 03 | Not changed. The contract references both. |

## 10. Applying migration 0026 to the real twin database — the Owner's step

**Not done by this work.** The real database stays at version 25 until the Owner approves. Stated plainly: **the twin
API, the workers and every ingestion tool of this code refuse a version-25 database** — readiness is fail-closed
(`schema versions applied [0..25], this release expects 0..26`). Deploying this code without applying `0026` stops
the twin services; applying `0026` without this code leaves the previous release refusing version 26. They go
together.

1. Back up the twin database (existing procedure, `ops/backup`), and verify the backup.
2. Pre-flight, read-only: `SELECT kind, origin_class, count(*) FROM asset WHERE kind IN ('road_segment','bridge',
   'dam_reservoir','utility_asset','facility') GROUP BY 1, 2;` — expected: no rows. Any row found has no class and
   will be **hidden** from the API after the upgrade (kept, never deleted); decide what it is before upgrading.
3. Stop the twin API and workers.
4. `python -m PE.twin.migrate apply` with the migration credential (as `twin_owner`) — applies `0026` in one
   transaction and re-applies the role grants. It creates one `data_source` row and no infrastructure record.
5. `python -m PE.twin.schema_check --role migration` and `--role runtime` → `READY`; `python -m PE.ops.db audit
   --service twin` → no finding.
6. Start the services with this code. `GET /v1/infrastructure/coverage` answers `not_acquired` / `unavailable` for
   every family and county.

Forward-only: there is no down-migration. `0026` changes no existing row; what it adds to existing tables is one
RESTRICTIVE policy on `asset` and on `wsp_identity_ledger`, one deferred trigger on `asset` and one trigger on
`coverage_record`. M9 is untouched.

## 11. For the Project Owner — external dependencies and open decisions

**External dependencies (exact):**

| Needed | From whom | Question to settle |
|---|---|---|
| Road network | KeNHA / KURA / KeRRA (DS-INF-002) under a data-sharing agreement; or DS-INF-001 (KRB 2017) after reading and verifying its CC BY 4.0 licence text; or DS-INF-003 (OSM) after the ADR-0008 decision | Which source; licence verified; permitted internal use; attribution |
| Bridges register | KeNHA / KURA / KeRRA (DS-INF-004) | Agreement; an OSM proxy is not a register |
| Dams and reservoirs | NWHSA / WRA (DS-FLD-011) under partnership; FAO AQUASTAT (DS-FLD-012) after licence verification | Agreement / licence; which dam information is C4 ("dam internals") |
| Electricity network | KPLC / KETRACO (DS-INF-005) | Licence per layer; operator agreement for C4 data; who at the operator may read it |
| Water and sanitation networks | Nairobi, Mombasa and Nakuru water and sewerage companies (DS-INF-006) | Agreements; C4 |
| Health facilities | Ministry of Health, KMHFR (DS-INF-007) | Terms of use; API access |
| Schools | Ministry of Education (DS-INF-008) | An official register; or ADR-0008 for OSM |
| Independent reference sample | a survey or an authoritative source **independent** of each ingested dataset: ≥ 50 positions per class per county (roads; point facilities) | Who collects it; the protocol; the approved thresholds |

**Decisions that are open (the safe default is in force for each):**

| ID | Decision | Default in force |
|---|---|---|
| OD-M10-1 | Approve applying migration `0026` to the real twin database (§10) | not applied; version 25 |
| OD-M10-2 | Which real roads, bridges, dams, facilities are C0 and which C4 (only "utility = C4" is taken from 04 / 06) | none ingested; a record must state its class |
| OD-M10-3 | Whether C4 presence is published generalised, and at what cell (≥ 500 m) | **withheld** (not at all); mechanism built, off |
| OD-M10-4 | A freshness SLA for infrastructure layers (05 §6.10 has none) | none; freshness NOT VERIFIED |
| OD-M10-5 | Approval of the 05 §6.8 thresholds and of a positional-validation protocol | provisional; never PASS |
| OD-M10-6 | Who is granted C4 access: which operator accounts, which staff break-glass accounts, under which agreement | nobody (the grant table is empty) |
| OD-M10-7 | ADR-0008 (ODbL) and the licence verification of each public source | nothing acquired |
| OD-M10-8 | Whether a reclassification (C0 ↔ C4) of a registered asset is needed, and its approval path | not possible in this version (append-only register); needs a later migration |
