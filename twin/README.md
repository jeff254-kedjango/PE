# twin — the digital-twin spatial core

A separate PostgreSQL / PostGIS database and its tooling (Milestone 2), the building inventory (M4), the permanent
identity registry (M5.1, M5.2), — since M5.2 — **the twin API** (`api/`: `uvicorn PE.twin.api.app:app`) and — since
M6 — **the LoD1 3D tile builder** ([`tiles3d/`](tiles3d/README.md): OGC 3D Tiles 1.1 from an M4 run; an
implementation candidate, see docs/insar-city-digital-twin/14). 2D vector tiles are still to come (07).

## Status (2026-11-30)

| Area | State |
|---|---|
| M2 spatial core: database, roles, migrations, provenance / observation contract, InSAR publication boundary | **Implemented and verified** |
| M3 environmental layers | technical **ACCEPTED WITH LIMITATIONS** (2026-11-24); distribution **NOT CLEARED** (legal review pending) — details below |
| Rainfall: TAMSAT 3.1 and NASA GPM IMERG V07B as separate layers (migration 0011, `ingest_rainfall.py`, `../dev/rainfall/`) | TAMSAT **implemented and verified on real acquired data** (2020; 2026-12-01, incl. ingestion of the real bundle into a disposable twin database); IMERG **implemented, verified on synthetic fixtures only** (no NASA Earthdata account) — `../dev/rainfall/README.md` |
| M8 flood-hazard regional screening (migration 0023, `ingest_flood.py`, `flood_contract.py`, `api/flood.py`, `../dev/flood/`) | **implemented; one real regional run produced (2026-12-06) — UNVALIDATED**: terrain screening indices at 30 m ("regional") for the three counties and one TAMSAT 3.1 rainfall-input product per county (2020 only); return period **not established**; real-world CSI validation **NOT VERIFIED — DATA-BLOCKED** (no independently mapped event extent; the tests are synthetic engineering verification); coastal inundation, scenario hazard, IMERG, drainage: explicit `not_acquired` / `unavailable` states — `../docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md` |
| M9 landslide terrain screening (migration 0025, `ingest_landslide.py`, `landslide_contract.py`, `api/landslide.py`, `../dev/landslide/`) | **implemented; one real run produced (2026-12-07; Nakuru first) — REGIONAL, PROVISIONAL, UNVALIDATED**: nothing trained or calibrated, no classes, no probability; ROC AUC validation **NOT VERIFIED — DATA-BLOCKED** (no landslide inventory, DS-LS-004); no path to a validated state in this version |
| M4 building inventory | **implemented and executed on real data; not accepted** (no reference sample) — `inventory/README.md` |
| M5.1 identity foundation, M5.2 WS1 identity operations, twin API, review workbench | **implemented**; engineering verification in progress (`../docs/insar-city-digital-twin/engineering-acceptance-register.md`); **not owner-accepted** |
| M5.2 Workstream 2 (Weespas listings, Commerce shops, InSAR references → `wsp:` identities; migrations `0013`, `0014`) | **implemented (committed by the owner as `1a7ef10`) and verified in CI** — suites on SQLite and PostgreSQL, and the release-tier cross-service check over real processes (2026-12-02; hardening uncommitted); **NOT ACCEPTED**; no real record linked — [13](../docs/insar-city-digital-twin/13-m5-2-ws2-application-integration.md) |

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** For the twin this
means:
- the identity matcher's precision and recall on real buildings;
- M4 inventory completeness;
- the SRV-REF performance targets.

These are **pending, not waived**. The engineering checks that run now (API latency on a defined workload, ingestion
correctness, refusal behaviour) are in the acceptance register.

The twin is where contributed datasets will be registered and served from once the Weespas data-contribution platform
exists (ADR-0014). It already holds the provenance, generation and validate-then-register model that platform needs.

| File | Purpose |
|---|---|
| `migrations/0001_foundation.sql`, `0002_assets_observations.sql` | **M2** schema: provenance and lineage, simulation and satellite-product records, observations (incl. field-observation foundation), asset identity, boundaries and coverage (structure only) |
| `migrations/0003_environmental_foundation.sql`, `0004_m3_remediation.sql`, `0005_m3_integration.sql` | **M3**: environmental layers — boundaries of both sources and their crosswalk, catchments and rivers, processing extents, the raster register, coverage states |
| `migrate.py` | `python -m PE.twin.migrate apply --database twin`: checksummed, versioned migrations behind target-safety gates |
| `schema_check.py` | Readiness (versions, PostGIS, SRIDs, GiST indexes, privileges); every twin process passes it before its first statement |
| `db.py` | Engines for the runtime and migration credentials (timeouts, TLS policy; never `DATABASE_URL`) |
| `publish_insar.py` | The publication boundary: a validated InSAR generation → the twin, with a mandatory `--expect-origin` |
| `ingest_m3.py` | M3 integration: ingests the validator's bundle (`dev/m3qa`) — boundaries of both sources with a code crosswalk, catchments, processing extents, coverage, lineage — only for layers whose QA gate passed |
| `migrations/0011_rainfall_providers.sql`, `ingest_rainfall.py` | **Rainfall (ADR-0013)**: the TAMSAT 3.1 and NASA GPM IMERG V07B data sources and the `PE_RAINFALL_DATA_ROOT` storage area; ingestion of a validated `pe-rainfall-bundle/1` (one layer per provider, never merged) — `../dev/rainfall/README.md` |
| `migrations/0023_m8_flood_screening.sql`, `flood_contract.py`, `ingest_flood.py`, `api/flood.py` | **M8 flood-hazard regional screening**: the `flood_product` register (the database holds the scenario contract: regional-screening class only, "regional" label from 30 m, scenario + date mandatory, return period "not established" unless established with its basis, validation NOT VERIFIED — a declared MEASURED CSI is a declaration and decides nothing; since `migrations/0024_m8_flood_formal_validation.sql` a validated state is derivable only from a verified FORMAL PASS evidence row under the Project Owner's approvals in `flood_validation_approval`, which is empty); the flood-layer contract with the state, reason and external dependency of every layer that has no data; ingestion of a `pe-flood-bundle/1` written by `../dev/flood/` (lineage, products, coverage per layer × county × dimension — missing data recorded as missing); `GET /v1/flood/coverage`, `/v1/flood/products`, `/v1/flood/at` — coverage states and scenario metadata, never a hazard value |
| `migrations/0025_m9_landslide_screening.sql`, `landslide_contract.py`, `ingest_landslide.py`, `api/landslide.py` | **M9 landslide terrain screening**: the `landslide_product` register (append-only; the database stores only `NOT VERIFIED`, no score, the labels REGIONAL / PROVISIONAL / UNVALIDATED), the guard that refuses a `validated` coverage record for any landslide layer, the contract of 10 landslide layers × 3 counties with the state, reason and external dependency of every layer without data, ingestion of a `pe-landslide-bundle/1`, and `GET /v1/landslide/coverage`, `/products`, `/at` — coverage states and metadata, never a value |
| `inventory/` | **M4 county-wide building inventory** (batch; DuckDB over GeoParquet, no database server): source ingestion with full accounting, cross-source match / duplicate / merge diagnostics, run-scoped candidates, the 05 §6.1 quality assessor and its reference-data contract — `inventory/README.md` (the M4 record; a separate `10-m4-…` document was never written) |
| `migrations/0006_m5_identity_evidence.sql`, `0007_m5_identity_admission.sql`, `0008_m5_identity_hardening.sql` | **M5.1**: the M4 evidence (source records with deterministic occurrence keys, candidates, members, every evaluated pair, run provenance), the identifier ledger, admission policies and decisions, lifecycle and lineage safeguards |
| `identity/` | **M5.1 permanent asset identity foundation**: resumable, verifiable import of an M4 run (`python -m PE.twin.identity import`), controlled and idempotent admission of a candidate into `asset` under an approved policy, lifecycle operations. No policy is installed: nothing is admitted until the owner approves one. *(Corrected 2026-12-04: D-1 and D-2 were approved on 4 December 2026; migration `0015` installs the production admission policies, the matching authorisation and the automatic operating mode — `identity/README.md`.)* See `identity/README.md` and `docs/insar-city-digital-twin/11-m5-1-identity-foundation.md` |
| `migrations/0009_m5_2_identity_operations.sql`, `identity/registration.py`, `matching.py`, `adjudication.py`, `hierarchy.py` | **M5.2 Workstream 1**: registration and reconciliation of permanent identities, match proposals with their evidence, reviewer adjudication, lifecycle, the property hierarchy (docs/insar-city-digital-twin/12) |
| `migrations/0010_m5_2_identity_hardening.sql` | **M5.2 WS1.b**: hardening of the identity operations — version binding enforced when a decision is applied, row locks in the resolution and hierarchy rules, valid-time and one-building rules of the hierarchy, final states of units, lineage shapes, server-assigned audit columns. Forward-only; `0001`–`0009` untouched ([12 §12a](../docs/insar-city-digital-twin/12-m5-2-identity-operations.md)) |
| `../dev/m5/synthetic_pairs.py`, `synthetic_matching_eval.py`, `identity_db_acceptance.py`, `identity_ops_compare.py` | **M5.2 WS1.b acceptance tools**: a deterministic generator of SYNTHETIC labelled footprint pairs and the evaluation of the matcher on them (synthetic validation — never real-world accuracy); independent database acceptance runs on disposable clusters; a verified like-for-like performance comparison of revisions ([12 §12b, §12d](../docs/insar-city-digital-twin/12-m5-2-identity-operations.md)) |
| `migrations/0012_dwelling_admission_gate.sql`; `tests/test_dwelling_access_matrix.py` | **Dwelling privacy (platform privacy policy, `../docs/privacy/`; OD-12 and D-6 open)**: the **database** refuses a dwelling asset that does not rest on simulation, for every caller (`trg_asset_real_dwelling_gate`, a guard of the role model: a database without it is not ready). It is the safe default enforced at the database level — **not** the read restriction, which is the open decision. The access matrix test gives every actor and operation on a dwelling record an explicit outcome under the production (explicit-grant) configuration, with the audit evidence, and measures the latency of the gate. |
| `api/audit.py`, `api/limits.py`; `tests/test_twin_api_residual_hardening.py`, `tests/test_database_privilege_boundary.py` | **M5.2 WS1 residual hardening**: structured audit events for every refusal and reviewer operation (never a credential; budgeted against flooding); per-process backstops (failed authentications per client address, decisions per reviewer — the shared limit belongs to the gateway) and trusted-proxy client addresses; tests of the API's security boundary (explicit environment, https to the session authority, no contract in production, `iss` / `aud`, explicit review grant, route inventory) and of the database boundary (role / privilege matrix, the pinned dwelling-privacy gap, a row-security prototype that is NOT shipped). See `../docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md`. |
| `api/` | **M5.2 the twin API** (FastAPI): identity and spatial lookup, references, lineage, proposals, the review queue, reviewer decisions. Reads as `twin_api` (SELECT only); files decisions as `twin_reviewer` (INSERT on two tables); authenticates with Weespas tokens and the Weespas session authority. Local run: `dev/twin-api.sh` (:8005) and the worker that applies decisions, `dev/twin-adjudications.sh`; liveness `GET /healthz`, readiness `GET /readyz`. Not exposed by the gateway by default |
| `e2e/` | The identity-review workbench in a real browser against a throwaway stack (`ci/test-twin-e2e.sh`) |
| `contributions/`, `api/contributions.py`, `migrations/0016_csv_contribution.sql` | **M7 the initial professional CSV data contribution** (the first slice of ADR-0014 — not the ADC platform): an explicitly authorised contributor submits a CSV file for a declared purpose (`match_reference_labels`, `field_observations`) through `POST /v1/contributions`; it is stored verbatim with its SHA-256 (filed as `twin_contributor`, which cannot read it back), validated, rejected or quarantined with reasons, or registered by the worker (`python -m PE.twin.contributions process --watch`, as `twin_worker`) as an immutable dataset version in the existing generation / label / observation tables. Calibration and evaluation label sets never share a pair. **Not owner-accepted; no real dataset was submitted; D-3 is deferred.** See `../docs/insar-city-digital-twin/16-m7-csv-data-contribution.md` |
| `migrations/0017_m7_authority_and_reference_trust.sql` | **M7 integrated hardening (2026-12-05), two interim fail-closed boundaries; no Owner decision taken.** (A) a split or a physical merge of building identities needs an authority on record (`identity_operation_authority`, migration-only, none installed: OD-6 / OD-16 are open) — refused by the database, the lifecycle functions, the adjudication worker and the API; ordinary review, duplicate correction and the D-1 withdrawal of an incorrect footprint are unchanged. (B) a contributed reference-label set is `contributor_declared`, never `independent_reference`: a contributor's declaration yields no `real_reference` evidence and no production promotion. See `../docs/insar-city-digital-twin/12-m5-2-identity-operations.md` §15 and `16-m7-csv-data-contribution.md` §8a |
| `crs_validation.py` | CRS accuracy at representative locations, against an independent geodesic reference |
| `tests/` | the twin suite on throwaway PostgreSQL / PostGIS clusters, at least **571** tests (`ci/baselines/test-floors.json`): `ci/test-backend.sh twin`, which first runs the M3 validator's tests (`dev/m3qa/tests`, 58) and the M3 input downloader's network-policy tests (`dev/scripts/tests/test_download_m3_inputs.py`) |

Operator procedures: `ops/README.md` (§1 credential map, §2.1 fresh install, §3 backup).
Design and evidence: `docs/insar-city-digital-twin/08-m2-spatial-foundation.md`.

---

## Record by milestone (moved from the root README, 2026-11-30)

### M9 — landslide terrain screening (REGIONAL · PROVISIONAL · UNVALIDATED)

Method, limits, results and what is blocked: `../docs/insar-city-digital-twin/22-m9-landslide-susceptibility-screening.md`.

```bash
# 1. the screening run (system Python + GDAL; reads the accepted M3 derived surface model, slope and extents)
cd dev && /usr/bin/python3 -m landslide run --out ~/.local/share/pe-m9-landslide --data-root ~/.local/share/pe-m3-inputs
/usr/bin/python3 -m landslide verify ~/.local/share/pe-m9-landslide/runs/<run id>

# 2. registration in the twin (after the M3 ingestion: a landslide bundle never creates geography)
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
python -m PE.twin.ingest_landslide <run dir>/landslide-bundle.json --run-dir <run dir>
python -m PE.twin.ingest_landslide --coverage-only     # only the states of layers that have no product
```

- **What is registered.** Per county five products: aspect, profile curvature, plan curvature, local relief (terrain
  factors of the Copernicus DEM GLO-30 **Digital Surface Model** — not bare earth) and one unitless screening index
  (`0.60·sin β + 0.25·relief/330 m + 0.15·convergence`; the weights are engineering assumptions). The slope itself is
  the M3 product and is not registered a second time. Rasters stay files in `PE_M9_LANDSLIDE_ROOT`.
- **No validated state exists.** There is no landslide inventory (DS-LS-004), no Owner-approved validation protocol,
  and the AUC target of 05 §6.7 is provisional. So in this version: the contract refuses any product or bundle that
  claims a validation status, a score, an evidence class, an approval, a validated coverage state, classes, thresholds
  or a probability (a re-signed bundle too — the hash shows integrity, not authority); `landslide_product` can store
  only `NOT VERIFIED` / `none` / no AUC — for every writer; a `coverage_record` of a landslide layer cannot be
  inserted as `validated` or `validated_with_limitations` (trigger `trg_coverage_record_landslide_validated`); and the
  API answers `inconsistent_validation_record` with the value withheld if such a record is ever found. Every product
  is `processed_awaiting_qc`.
- **Layers without data are states, not silence.** Susceptibility model, national inventory, NASA GLC / COOLR,
  LHASA and a rainfall-trigger model each have a recorded state (`unavailable` / `not_acquired`), reason and external
  dependency per county.
- **API.** `/v1/landslide/coverage`, `/v1/landslide/products`, `/v1/landslide/at` need a session and return states and
  metadata (labels, scenario, epoch, CRS, resolution, NoData, checksum, method, inputs, limitations, valid / NoData
  cell counts). They never return a factor or index value, a statistic of the values, a class or a file. A missing
  value is stated not to be low susceptibility and not a stable slope.
- **Privileges.** `landslide_product` is append-only: `twin_worker` SELECT + INSERT, `twin_api` SELECT, the
  contribution credential nothing; the data source row is migration-only. Migration 0025 issues no grant and defines
  no SECURITY DEFINER function.
- Tests: `dev/landslide/tests` (system Python), `tests/test_ingest_landslide.py`, `tests/test_twin_api_landslide.py` —
  on a SYNTHETIC run built by the real pipeline. Synthetic results test the software; they are never accuracy.

### M8 — flood-hazard regional screening

Method, limits, outputs and what is blocked: `../docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md`.

```bash
# 1. the screening run (system Python with GDAL, like dev/m3qa and dev/rainfall) — reads the accepted M3 derived
#    products and a VALIDATED rainfall bundle, writes a NEW run directory; nothing is downloaded
cd dev && /usr/bin/python3 -m flood run --out ~/.local/share/pe-m8-flood --data-root ~/.local/share/pe-m3-inputs \
    --rainfall-bundle <rainfall root>/bundles/rainfall-bundle-<id>.json --rainfall-root <rainfall root>
/usr/bin/python3 -m flood verify ~/.local/share/pe-m8-flood/runs/<run id>

# 2. registration in the twin (after the M3 ingestion: a flood bundle never creates geography)
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
python -m PE.twin.ingest_flood <run dir>/flood-bundle.json --run-dir <run dir>
python -m PE.twin.ingest_flood --coverage-only        # only the states of layers that have no product

# 3. a validation record of ONE registered product (M8 closure, migration 0024). EXPLORATORY: stored, changes no state.
#    FORMAL: refused unless the Project Owner's approvals of exactly its CSI threshold and binary-extent rule are rows
#    of flood_validation_approval (EMPTY), and only through the owner path (TWIN_MIGRATION_DATABASE_URL).
python -m PE.twin.ingest_flood --validation-record <record.json> [--owner-path]
```

- Every product is a **regional screening** index (30 m): not a validated hydraulic model, not a site-level depth, not
  an authoritative warning. Return period: **not established**. Validation against independently mapped event extents:
  **NOT VERIFIED — DATA-BLOCKED** (an Owner / external-data dependency; what is required: doc 20 §1.7.1).
- **Validation fails closed (M8 closure, 2026-12-07; doc 20 §2).** A layer × county is `validated_with_limitations`
  only behind a *verified formal PASS*: an evidence row (`flood_validation_evidence`) of the exact product — checksum,
  run, generation, model — with a correct integrity hash, an independent documented observation that is no file of
  the run, classified FORMAL, under the Project Owner's approvals of exactly the CSI threshold and exactly the
  binary-extent rule scored, both rows of `flood_validation_approval`. That registry is migration-only and append-only
  — `twin_worker`, `twin_api`, `twin_reviewer` read it, `twin_contributor` does not, none can write it — and it is
  **empty**: nothing is approved (0.5 is provisional), so nothing is validated. A product's own
  `validation_status = MEASURED` / CSI is a declaration: a bundle that carries one is refused, a hand-written one is
  not believed, a hand-written `validated` coverage record is answered `inconsistent_validation_record`. The proof of
  an approval is access control (only the owner role writes the registry), not an Owner signature — doc 20 §2.5 states
  what that does and does not cover. `dev/flood/owner-approvals.json` (the offline harness; shipped empty) is not
  believed by the twin.
- The API returns a coverage **state** per layer and county (ADR-0009) and scenario metadata — never a hazard value. A
  layer without data answers `not_acquired` / `unavailable` with its reason and external dependency; that is never a
  statement of low or no hazard.
- TAMSAT 3.1 and IMERG V07B are separate products; TAMSAT is acquired for 2020 only; IMERG is not acquired. CHIRPS is
  not used.
- Tests: `dev/flood/tests` (system Python), `tests/test_ingest_flood.py`, `tests/test_twin_api_flood.py`,
  `tests/test_flood_formal_validation.py`, `tests/test_flood_forged_validation.py` (the positive path of the last two
  uses TEST-ONLY approvals in disposable databases and temporary files — never policy). They run on
  synthetic rasters and fixtures: **synthetic engineering verification** of the software (the CSI harness included) —
  not a measurement of flood-extent skill. Acceptance is three separate lines (doc 20 §1.11): processing / software
  tests PASS; synthetic scenario evaluation is software verification only; independent real-world validation
  NOT VERIFIED — DATA-BLOCKED.

### M3 — environmental and geographic foundation (digital twin)

**Status: technical ACCEPTED WITH LIMITATIONS (2026-11-24; every gate PASS or owner-approved limitation — `09-m3-environmental-acceptance.md` §F).**
**External distribution: NOT CLEARED — pending the owner's legal review.**

#### Scope

Nairobi, Nakuru and Mombasa. The M3 layers are:

- county boundaries;
- HydroBASINS Level-12 catchments and HydroRIVERS reaches;
- corrected processing extents;
- the Copernicus GLO-30 surface model and its slope;
- ESA WorldCover 2021;
- SoilGrids 2.0 at its native 250 m grid;
- CHIRPS v3 monthly rainfall, 1981.01–2026.10 (the accepted M3 record; **superseded as the supported rainfall source by
  TAMSAT 3.1 and NASA GPM IMERG V07B** — ADR-0013, `../dev/rainfall/README.md`).

Rasters stay files (COG, static STAC). The twin database (PostGIS) holds:

- boundaries, catchments, rivers and extents;
- a register of every raster file;
- coverage states and provenance.

Code and commands: `../dev/m3qa/README.md`.

#### Boundaries

- **geoBoundaries Kenya ADM1** is the operational baseline and supplies the operational county codes.
- **OCHA COD-AB Kenya ADM1** is kept as an independent cross-check. Both sources and their own identifiers are
  retained, and the codes are not interchangeable.
- **Processing extents** cover the union of both county geometries plus every upstream HydroBASINS L12 catchment,
  buffered 2 km on the ground (owner-approved tolerance ±1 m).
- **Neither source is a legally authoritative surveyed or cadastral boundary** (ADR-0012).

#### Licensing

The owner has authorised internal engineering and private database integration of the acquired sources. That
authorisation is **not** legal approval, and it does not allow publication, customer export or commercial
redistribution. Every source's licence status is recorded:

- `../docs/insar-city-digital-twin/03-data-source-catalogue.md` §M3;
- `data_source.internal_use`, `distribution_clearance` and `legal_review` in the database.

The legal review (ADR-0008) is **pending**. Notable terms:

- **HydroSHEDS:** no stand-alone redistribution; distribution only inside derivative works under an end-user
  licence; indemnity.
- **Copernicus DEM:** custom ESA licence with mandatory notices; its identification with GLO-30 Public is still open.
- **geoBoundaries:** licence known only from the aggregator's declaration.

#### Known limitations — read before using these layers

- **Copernicus GLO-30:**
  - It is a **Digital Surface Model** (buildings and canopy included), not bare earth. Its slope is a
    **surface-model slope**.
  - Vertical accuracy is **not** independently verified against survey or GNSS benchmarks in these counties.
  - It is not validated for cadastral survey, engineering design or site-level flood depth.
- **CHIRPS:** cells are ≈ 5.5 km, coarse for urban storms (Mombasa holds 8 cell centres). Files were retrieved
  from a third-party mirror of the CHC files. The crops were re-cut for the corrected extents; the original crops
  are kept as history.
- **SoilGrids:** modelled global predictions, not field data. Not for local or farm-level decisions. NoData is the
  provider's own masking (1.7–3.9 % of the extents).
- **HydroBASINS:** catchments are coarse for urban drainage.
- **HydroRIVERS:** only streams above its extraction thresholds (upstream area > 10 km² or discharge > 0.1 m³/s).
  **It is not a complete stream inventory.** Four Nakuru catchments (`1120044500`, `1120047610`, `1122079580`,
  `1122080990`) have **no reach attributed to them** in the acquired version; neighbouring catchments' reaches cross
  them and keep their source attribution. That does **not** mean no watercourse exists.

#### Data quality and fitness for purpose

The **Weespas Geospatial Data Quality Framework** (provisional, informed by ISO 19157-1:2023 and ISO 19131:2022;
no conformity is claimed) defines:

- how quality is measured, evidenced and disclosed;
- how each threshold's authority is recorded;
- how technical readiness is kept separate from legal distribution clearance.

M3 acceptance means technical correctness for **regional environmental context**. **Every downstream product (M4
onwards) must establish its own fitness for purpose and its own thresholds.** M3 thresholds do not carry over
automatically.

#### Future work that must not be overlooked

- Survey / GNSS control for DEM vertical accuracy.
- An authoritative boundary source (ADR-0012).
- Completion of the legal review (ADR-0008).
- Field validation of the soil estimates.
- A local stream network for urban drainage.
- Product specifications (ISO 19131) and customer quality declarations.
- Temporal update requirements.

Full register: framework §10.

---

### M4 — county-wide building inventory (digital twin)

**Status: implemented and executed on the acquired real footprint sources (Stage 3, 2026-11-27); NOT accepted.**
A batch pipeline (DuckDB over GeoParquet, no database server) turns the footprint sources into a traceable
multi-source **candidate** inventory for the three counties, with full accounting and match / duplicate diagnostics.
Acceptance still needs an independent reference sample and its quality assessment, approved thresholds in place of
the provisional ones, the owner's decisions and a legal review before any distribution. Record: `inventory/README.md`
(§ "What acceptance still needs").

---

### M5 — permanent asset identity and property hierarchy (digital twin)

**Engineering status (M5.2 WS1 + WS1.b): implemented; verified by automated tests on disposable PostgreSQL / PostGIS
databases and by evaluation on SYNTHETIC data.**
**Operational matching quality on real data: `NOT VERIFIED`. No production admission policy is installed, automatic
matching does not exist as an operating mode, and the identity API is not cleared for exposure — owner decisions
D-1 … D-4 (and the M5.2 register OD-1 … OD-21, except OD-18) are open.**
*(Correction, 2026-12-04: **D-1 — APPROVED, 4 December 2026**; **D-2 — APPROVED, 4 December 2026**; **D-3 — DEFERRED**. Migration `0015` installs the production admission policies, the
matching authorisation and the automatic operating mode — `identity/README.md`. D-4 and the identity API's exposure
are unchanged and still open.)*
**Engineering acceptance of M5.2 WS1 (2026-11-30, `42eb0d2`): NOT COMPLETE** — every security and regression gate
passes locally, but one acceptance criterion is open (the CHIRPS download-size limit is an estimate: the official
host was unreachable); the owner has not accepted the workstream (`m5-2/ws1-bandit-closure-report.md` §16).
*Superseded 2026-11-30:* the owner replaced CHIRPS with TAMSAT 3.1 and NASA GPM IMERG V07B (ADR-0013), so the CHIRPS
size limit no longer blocks anything. Hosted CI is not part of the verification policy (local only). The current
engineering criteria and their results are in `../docs/insar-city-digital-twin/engineering-acceptance-register.md`. Full description: `../docs/insar-city-digital-twin/12-m5-2-identity-operations.md` (and `11-…` for
the M5.1 foundation).

#### What is implemented

| Capability | What it is | Verified by |
|---|---|---|
| Two identifiers per asset | `asset_uid` — the internal UUID, never shown as an identity; `wsp_id` — the permanent external Weespas identity `wsp:<kind>:<ULID>`, issued once, never changed, never reused (a ledger keeps every identifier ever issued, also after retirement) | `twin/tests/test_identity_*` |
| Registration | an eligible M4 provisional candidate becomes a permanent asset under an approved admission policy; its candidate id, source records, releases, provenance and M4 evidence stay on file; a candidate the policy does not cover is **not** converted and says why | registry and conversion tests |
| Reconciliation | the same source records seen again (another run) resolve to the identity they already have — nothing is minted twice; idempotent under retries and under concurrent runs | registry tests, race tests |
| Matching evidence, human review | match **proposals** between candidates and identities with seven geometric / attribute features, bound to exact source-record and geometry versions. A proposal is never a decision; the score is an uncalibrated rule baseline, never a probability; **every** proposed match waits for a reviewer | matching tests; synthetic evaluation |
| Five adjudication outcomes | `same`, `different`, `split`, `merge`, `not_a_building`, filed by an authenticated reviewer and applied all-or-nothing by a separate worker. `merge` is two different things that are never conflated: a **duplicate correction** (two identities issued for one unchanged building: the earlier one survives, by rule) and a **physical merge** (separate structures became one: the old identities end, a new identity is issued) | adjudication tests, browser tests of all outcomes |
| Version binding | a decision applies to the evidence the reviewer saw; if a source record or a geometry changed since, it is refused as stale — by the worker and by the database | hardening tests |
| Lineage, retirement, non-reuse | every status change has its lineage event (split, merge, duplicate correction, demolition, replacement, retirement, reinstatement), ordered; a retired identity is never issued again | lifecycle tests |
| Property hierarchy | parcels (optional), buildings, building parts and dwellings with valid time and system time; a building is on one parcel on any date, a dwelling in one building; no ownership, tenure or occupant data | hierarchy tests |
| Security boundaries | the API reads with a read-only database role and files decisions with a role that can insert a request and nothing else; a third role applies them; every request carries a Weespas session checked with the session authority on every call; dwellings are restricted, reading one needs a stated reason and is audited | API tests, role-matrix test |

*(Correction, 2026-12-04: automatic matching and a production admission policy are no longer absent — D-1 and D-2
were approved on 4 December 2026 and are implemented by migration `0015`; real-data registration has not been run.
The list below is the record of M5.2.)*
Not implemented, not verified, or deliberately absent: automatic matching or merging; a production admission policy;
real-data registration; parcels and dwellings from real sources. Cross-application integration (Workstream 2:
Weespas listings, Commerce shops, InSAR references — the applications keep their own native identifiers, tied to
the permanent identity through `asset_xref`) is implemented and not accepted: no real record has been linked.

#### How it is validated today: realistic synthetic data

There is no approved, independently labelled real-world reference dataset yet. Until one exists, engineering
validation uses **realistically constructed synthetic datasets** that emulate the geographic, building and
source-data conditions the platform is expected to meet: dense urban blocks, dense irregular settlement, peri-urban
and rural patterns; shared walls and narrow gaps; small, large and irregular footprints; several source systems with
different positional error and generalisation; releases, duplicates, changed footprints, splits, merges, demolition
and replacement; multipart and invalid geometry; missing attributes; coordinates in several CRSs.

Synthetic data gives **controlled ground truth** — the generator invents the buildings first and derives each label
from which invented buildings a drawing depicts, never from the matcher — and **reproducible** functional validation:
`dev/m5/synthetic_pairs.py` (deterministic, standard-library only) and `dev/m5/synthetic_matching_eval.py`.

On the reference synthetic set (generator 1.0.0, seed 5201: 1 800 labelled pairs, 600 per profile) the current rule
baseline behaves as follows — **synthetic results, under assumed error models**:

| | Dense urban | Dense irregular | Peri-urban / rural | All |
|---|---:|---:|---:|---:|
| Same building proposed for review (recall of the proposal) | 0.993 | 0.614 | 0.806 | 0.806 |
| Proposals that are the same building (precision of the proposal) | 0.894 | 0.850 | 0.879 | 0.878 |
| Precision of the *would-be* automatic band | 0.960 | 0.917 | 0.928 | 0.941 |
| Pairs that would be matched wrongly **if** the automatic band were enabled | 8 | 7 | 11 | 26 |

Read this table as what it is:

- **Synthetic results are not real-world matching accuracy.** The error models are assumptions, not measurements of
  any provider.
- **Operational matching quality remains `NOT VERIFIED`.** Approved, independently labelled real-world reference
  data is still required (decisions D-2, D-3).
- **Synthetic evaluation does not authorise automatic merging.** Even on synthetic data the would-be automatic band
  is below the proposed 0.97 precision and would have produced wrong matches — which is why every proposed match is
  reviewed and why no automatic mode exists in the code.
  *(Correction, 2026-12-04: the Owner authorised automatic matching — D-2, approved 4 December 2026 — and an automatic
  mode now exists for unambiguous candidate-to-building matches. The synthetic evaluation still authorises nothing
  and is still not accuracy evidence: real-world quality is D-3, deferred.)*

#### Planned: staff-operated reference data and calibration — not implemented

The intended long-term operating model is that authorised staff — engineers, surveyors, geospatial analysts and
other explicitly authorised data-quality personnel — manage reference data **through the application**, so that a
new approved dataset or a recalibration needs no application-code change:

1. authorised staff upload an independently labelled reference dataset;
2. Weespas validates its file structure, schema, CRS, geometry, metadata, provenance, licence and label completeness;
3. the dataset is versioned and registered;
4. matching quality is evaluated against its independent labels automatically;
5. precision, recall, false-positive and false-negative rates, score calibration and behaviour by geographic and
   building condition are reported;
6. weaknesses are identified and calibration recommendations prepared;
7. versioned calibration profiles record dataset versions, parameters, results and limitations;
8. an authorised approver — never the upload or the calibration run itself — approves activation;
9. approved profiles are compared, monitored, rolled back and audited.

**This is future engineering work. None of it is implemented in M5.2 WS1 or WS1.b** (what exists: two empty label
tables, a measurement function, and the synthetic evaluation tool). Constraints the design must keep: an uploaded
file is not ground truth by being uploaded; labels must be independently established; calibration and holdout data
are separated; unapproved labels cannot establish operational quality; a calibration run cannot approve its own
production policy; a high score never authorises an identity merge. Design outline and open design work:
`12-m5-2-identity-operations.md` §12c.

#### Remaining work

**Technical acceptance** — status after the M5.2 WS1 acceptance-gap closure
(`../docs/insar-city-digital-twin/m5-2/ws1-acceptance-gap-closure-report.md`, with the final acceptance matrix; evidence
under the ignored `.ci-work/m5-2/` directory, not part of the repository; reproducible with the commands in the
report and in `12-…` §12d):

| Item | Status |
|---|---|
| Correctness fixes of the WS1.b closure (test-key isolation, M4 conversion query, sequence-privilege check, exact backend termination, exact catalogue comparison) | done; covered by tests |
| Complete Twin and Weespas suites, frontend, migration / database acceptance | run on the candidate — results in the report §J |
| Browser end-to-end | run; the intermittently failing session-ended test had two successive test defects, now corrected; the failed runs are kept in the record (report §I) |
| Security | per-revision attribution done: WS1.a **did** introduce three CRITICAL dev-only dependency advisories (vitest / tinypool) — **remediated**, and the dependency gate made lock-aware; secret findings verified false positives (pre-WS1), gate passes; bandit ratchet fails on pre-WS1 debt only (0 real risk among the reviewed MEDIUM findings); **the dependency gate still fails** on a newly published Weespas `pillow` advisory (not WS1, owner action) |
| M3 QA native crash (exit 139, once) | **not reproduced under tested conditions** (48 fresh-process runs incl. debug-memory checks); **root cause unexplained**; the CI step now prints the Python stack on a native crash |
| Performance | paired WS1.a / WS1.b comparison at 1 / 5 / 20 concurrent callers done on a developer machine; **acceptance BLOCKED** — no approved target (proposed targets pending owner approval) and no reference server |
| Real-world matching accuracy | **NOT VERIFIED** — no approved labelled dataset; acquisition plan proposed (`m5-2/ground-truth-acquisition-plan.md`) |
| API exposure | reviewed (repository configuration only); **not authorised**; decisions in `m5-2/owner-decision-register.md` |
| Independent acceptance review and formal owner sign-off | **not done** — outside engineering |

**Residual hardening (2026-11-30)** — `../docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md` (the
table above describes commit `616a882`; this is what changed after it — M5.2 WS1 is still **not accepted**):

| Item | Status |
|---|---|
| Cross-service tokens | a real defect fixed: Weespas accepted any correctly signed token whose scope was not on a two-entry deny-list (and RS256 tokens without a scope) as a full access token — now an allow-list. Issuer / audience claims, a dedicated twin scope and per-service keys: design and the twin API's verifier side done, **switched off**, owner decision OD-13. Mobility has no revocation path (OD-15) |
| Twin API | refuses to start without an explicit `TWIN_ENV`; production requires `https` to the session authority and serves no `/docs`, `/redoc`, `/openapi.json`; identity review is an explicit grant in production (nobody is named by default — OD-3); every refusal and reviewer operation is an audit event; per-process limits only — the shared limit is the gateway's (OD-14) |
| Database boundary | role / privilege matrix verified on a disposable database; **known gap pinned by a test**: the API's read credential can read dwelling rows directly (the API hides them, the database does not); real dwelling records are refused at registration **and, since migration 0012, by the database itself** until the owner decides (D-6, OD-12); a row-security design was prototyped and tested, not shipped |
| Static analysis | 39 findings hidden by `# nosec` in WS1 code reviewed one by one (38 retained with a rule and a reason, 1 removed); suppressions are now gated; the bandit ratchet **still fails** on 82 inherited pairs |
| Dependencies | the gate was failing open for legacy entries, severity changes and empty scans — fixed and tested; it **still fails** on `pillow` 12.3.0 (no fixed release for Python 3.10) |
| Secret scan | the two working-tree exceptions were not bound to content — replaced by exact-text allowlists; passes; exceptions not owner-approved |
| Development keys | launchers and examples made portable and consistent; the CI helper no longer generates a key pair on a developer machine; **the existing pair could not be verified — it is absent from the checkout this work ran in** |
| M3 QA crash | 32 more fresh-process runs (forced garbage collection, memory debugging): **not reproduced — root cause unresolved** |
| Performance, matching accuracy | evidence audited; both labelling plans recalculated (under-powered as published); **BLOCKED** — no approved target, reference environment or labelled data |
| Hosted CI | **not run**: the account is still locked for billing and the candidate is not on the remote |

**Final security closure (2026-11-30)** — `../docs/insar-city-digital-twin/m5-2/ws1-final-security-closure-report.md`
(what changed after `d55b59e`; M5.2 WS1 is still **not accepted**):

| Item | Status |
|---|---|
| Rate limiting (twin API, per process) | admission is atomic: 100 simultaneous requests against a limit of 10 admit exactly 10 (the code of `d55b59e` admitted all 100); authentication attempts reserve allowance before any work and settle or release it afterwards; a full key table shares one strict overflow bucket instead of failing open. Still a per-process backstop; the gateway route stays disabled |
| Vulnerability gate | only `ACCEPTED[ pending upgrade\|, no fix available]: <rationale>` authorises an advisory; `--write-baseline` resets an advisory whose severity rose to `TRIAGE` and never adds a lock to an approval |
| Dependencies | **gate passes.** Pillow 13.0.0 (fixes the HIGH advisory and 42 others) — Weespas now runs on **Python 3.12** (`ci/lib.sh pe_python_version`; the other services stay on 3.10); tornado 6.6.1; twin pytest 9.2.0. 82 inherited advisories remain under the CI author's dispositions — not owner-approved. Deploying Weespas needs Python 3.12 (OD-19) |
| Bandit | 267 inherited findings reviewed one by one: 46 fixed (including three SQL-injection paths in the identity importer and sampler), 216 verified false positives with reviewed suppressions, **5 open** in `dev/scripts/download_m3_inputs.py`, which was not modified — `sast-bandit` failed on that file pending OD-18. Baseline not raised. *Closed afterwards — see the next table* |
| Database access to dwelling rows | role-by-table matrix and a least-privilege recommendation delivered; the **read** access is unchanged — owner decision OD-12 (options and the exact approval needed: `../docs/insar-city-digital-twin/m5-2/owner-decision-register.md`, update of 2026-12-01). The **creation** of a real dwelling record is refused by the database (migration 0012) |

**Bandit closure and acceptance verification (2026-11-30, `0524a6b` and `42eb0d2`)** —
`../docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md` (this is the current state):

| Item | Status |
|---|---|
| Bandit | **gate passes.** The last five findings, in the M3 input downloader, closed under the owner's authorisation (OD-18): 4 fixed in code (HTTPS-only exact-host allowlist, validated redirects, resolved-address (SSRF) checks, connect ≤ 10 s / read inactivity ≤ 30 s, per-source size limits enforced while streaming), 1 reviewed false positive (retry jitter). Baseline unchanged |
| Suppressions, Ruff, secrets | nosec audit 335 / 335 recorded, 0 problems; Ruff 0; secret scans pass |
| Downloader regression tests | 67, run in CI by `ci/test-backend.sh twin` (local servers only) |
| CHIRPS download-size limit | **NOT VERIFIED** — 12 MiB is an estimate from the raster size; the official host is unreachable from the build machine. Fails closed. *Superseded the same day: rainfall moved to TAMSAT 3.1 and NASA GPM IMERG V07B (ADR-0013), whose limits are measured on the full archives* |
| Environment proxies | the downloader no longer uses them (it did implicitly before); no checked-in configuration needs one — owner decision OD-20 |
| Hosted CI | `42eb0d2` is on the remote; its run failed in every job **without starting** ("account is locked due to a billing issue"). *Not a blocker: verification is local only (owner decision 2026-11-30)* |

**Reference data and calibration** — all open, none started: an approved reference-data schema and file standard;
staff upload and data-management interfaces; independent labelling with quality control; the automated evaluation
and calibration pipeline; versioned calibration profiles; approval, monitoring, rollback and drift handling;
real-world matching-quality validation.

**Owner decisions and approvals** — all open (`../docs/insar-city-digital-twin/m5-1/owner-decisions.md`; nothing in
that register has been decided):

| Decision | What is needed | Why it blocks |
|---|---|---|
| *2026-12-04* | **D-1 and D-2 are APPROVED (4 December 2026); D-3 is DEFERRED** — the two rows below are the record of the options before the decision | implemented by migration `0015` (`identity/README.md`) |
| D-1 Production admission policy | which single-source candidates may be admitted automatically (sources, confidence floor, flagged candidates) | no policy row exists, so no real candidate becomes an identity |
| D-2 Automatic cross-source merging | the metrics, thresholds, reference size and approver under which a multi-source group may be admitted without a reviewer | automatic merging stays disabled; the 0.85 / 0.50 bands stay provisional |
| D-3 Independent reference sample | who labels, where, how many (recommended ≥ 500 pairs per county), by when | without it every statement about real matching quality is `NOT VERIFIED` |
| D-4 Licence review of the footprint sources | internal-use authorisation, licence choice, share-alike position, what may be shown downstream | the identity API must not be exposed beyond the internal network before it |
