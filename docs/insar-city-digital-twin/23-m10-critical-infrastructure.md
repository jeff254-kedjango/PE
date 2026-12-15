# 23 — M10 implementation record: critical infrastructure intelligence (CORE, foundations)

- **Date:** 2026-12-15 (first record) · **Reconciled:** 2026-12-15 (§12) · **Published base:** `e2b7e038` ("Advance M9,
  M10 and Commerce C9/C10 implementation") + the uncommitted reconciliation work of §12. (An earlier draft named
  `10b4fa9`; the published M10 commit is `e2b7e038`.)
- **Scope of this record:** the CORE part of milestone 10 ([07](07-milestone-dependencies-and-risk-register.md), M10
  row): roads, bridges and culverts, dams and reservoirs (and their internal components), utilities and facilities in the
  twin, each with identity, multi-source lineage, attributes, a sensitivity class and access control. The Commerce work
  package WP-C10 is recorded elsewhere.
- **Status in one line:** the **foundations** are implemented and verified by engineering tests on disposable
  databases — the register, the mandatory sensitivity class, dam-internal components (C4), database-enforced access,
  **verified Owner decisions** for every C4 opening, multi-source reconciliation, validated ingestion, quality reporting
  and the API. **No real infrastructure dataset exists in the project and none was acquired**: every family is
  `not_acquired` or `unavailable` for every county, positional accuracy is **NOT VERIFIED**, and M10 is **not
  accepted**. Every record used to test the software is **SYNTHETIC** and labelled so.

**Engineering verification is not Owner acceptance.** Everything marked PASS below is a software test on disposable
PostgreSQL with synthetic records and a synthetic test key. Nothing in this record is an Owner decision. Nothing was
downloaded, acquired or requested from any agency. Migrations `0026` and `0027` are **prepared, not applied**: the
standing twin database stays at schema version 25 (§10). **No Project-Owner key is registered in any standing
database**, so no Owner decision can be recorded there and every C4 path stays closed.

## 1. What exists, re-checked on 2026-12-15 (not taken from documentation)

| Checked | Result | Evidence kind |
|---|---|---|
| Infrastructure datasets on disk (`~/.local/share/pe-*`, `dev/`, `uploads/`: roads, bridges, dams, utilities, facilities, OSM extracts, GeoPackage / shapefile / PBF) | **None found.** | file-system search |
| Infrastructure sources registered in the schema (`data_source` rows written by `0001`–`0025`) | **None.** `0026` adds one SIMULATED row (`m10.synthetic_fixture`), `0027` two more (`m10.synthetic_register`, `m10.synthetic_candidate`); no real source. | repository + disposable PostgreSQL |
| Asset kinds for infrastructure | Already existed since `0002`: `road_segment`, `bridge`, `dam_reservoir`, `utility_asset`, `facility` (ADR-0003). Until `0026` such an asset could be created without a class and was publicly readable (§9, D-1). | repository + disposable PostgreSQL |
| Standing twin database | **Not read and not written by this work** (schema version 25 as reported by the coordinator). Whether it holds an infrastructure-kind asset is NOT VERIFIED here: the pre-flight script of §10 answers it, read-only. | — |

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

The per-source, per-field catalogue (20 candidate sources × 19 fields) is §4.1 and [03 §G.2](03-data-source-catalogue.md).

## 2. What is built

| Part | File | What it does |
|---|---|---|
| Schema (foundation) | `twin/migrations/0026_m10_infrastructure.sql` | Published in `e2b7e038`, **unchanged** (SHA-256 `e5abca51…3e36`). Register, datasets, generalised cells, grants, read requests, row security, two audited read functions. |
| Schema (reconciliation) | `twin/migrations/0027_m10_infrastructure_reconciliation.sql` | **New, forward-only** (§12.1). Verified Owner decisions, disclosure policies, dam-internal components, source observations, two simulated sources; replaces four 0026 functions and two 0026 CHECKs (0026 objects only). |
| Contract | `twin/infrastructure_contract.py` | `pe-infrastructure-contract/2`: families, types (incl. dam-internal), evidence kinds, the per-field source catalogue, pathways, coverage states, reconciliation parameters, record / dataset / component checks. |
| Owner decisions | `twin/infrastructure_owner_decisions.py` | Canonical decision documents, `dsh` digest, recording under the Owner's assertion, application-level in-force check. Signs nothing. |
| Ingestion | `twin/ingest_infrastructure.py` | Validates a `pe-infrastructure-bundle/2` whole, reconciles every record (§12.4), writes it in one transaction as `twin_worker`; idempotent; refuses real sources. |
| Quality | `twin/infrastructure_quality.py` | Per family × county AND per dataset (§7). |
| API | `twin/api/infrastructure.py` | Six routes under `/v1/infrastructure`; additive fields (§6.1). |
| Pre-flight | `twin/preflight/m10_infrastructure_preflight.sql` | Read-only pre-flight / post-upgrade check (§10). |
| Readiness and roles | `twin/schema_check.py`, `ops/db/privileges.py` (TWIN part only) | New tables, policies, guards, restricted reads and migration-only tables are part of readiness and of the role audit. |

**Identity is the existing one** (ADR-0003, ADR-0004): `asset` + `wsp:<kind>:<ULID>` on the issuance ledger,
`asset_geometry_version`, `asset_xref` (one per source identifier — several per reconciled asset), `dataset_generation`
→ `processing_run` (→ `simulation_run`) → `provenance`. `0027` adds `infrastructure_observation` (every source record,
kept) and `infrastructure_component` (a dam-internal component → its ONE dam) — no competing identity.

## 3. Asset classification

| Family | Asset kind | Types accepted (engineering vocabulary of this version) | Geometry | Coverage layer |
|---|---|---|---|---|
| `road` | `road_segment` | `road_segment` | LineString, MultiLineString | `infrastructure_roads` |
| `bridge` | `bridge` | `road_bridge`, `rail_bridge`, `footbridge`, `culvert`, `other` (API `bridge_subtype`: road, railway, pedestrian, culvert, other) | LineString, MultiLineString, Polygon, MultiPolygon | `infrastructure_bridges` |
| `dam_reservoir` | `dam_reservoir` | physical: `dam`, `reservoir`, `dam_and_reservoir`; **dam-internal (always C4)**: `dam_spillway_gate`, `dam_outlet_works`, `dam_instrumentation`, `dam_internal_gallery`, `dam_internal_other` | physical: Polygon, MultiPolygon, LineString; internal: Point, (Multi)LineString, (Multi)Polygon | `infrastructure_dams_reservoirs` |
| `utility` | `utility_asset` | `power_line`, `power_substation`, `power_plant`, `water_pipeline`, `water_treatment`, `water_storage`, `water_pumping`, `sanitation_pipeline`, `wastewater_treatment`, `other` (always C4) | Point, LineString, MultiLineString, Polygon, MultiPolygon | `infrastructure_utilities` |
| `facility` | `facility` | `health_facility`, `school`, `other` | Point, Polygon, MultiPolygon | `infrastructure_facilities` |

The source's own class is kept verbatim in `asset_class`; the vocabulary is an engineering choice, not an official
classification, and is extended only by a migration.

### 3.1 Dam-internal components — the choice and why

06 §2 names "dam internals" as C4. 0026 recognised only `dam`, `reservoir`, `dam_and_reservoir` and imposed no C4 floor.
**Chosen: distinct asset TYPES in the `dam_reservoir` family + a mandatory link to ONE physical dam** (rather than an
`is_internal_component` flag on any record). Reasons: (a) a type is what every layer already checks (contract,
bundle, register CHECK, geometry rules, API), so "C4 by type" is enforced at each layer with one vocabulary and cannot be
set to false by a writer; (b) a flag would let a `dam` record be declared "internal" or not at will; (c) a component
is a physical object of its own (a gate, a gallery, an instrument) with its own geometry and lifecycle, while the DAM
keeps exactly ONE physical `wsp_id` — its restricted detail is the linked C4 component, never a second record of the
dam. Enforcement:

| Layer | Rule |
|---|---|
| Contract (`check_record`) | a dam-internal type must be C4 and must name `component_of` (the dam's source record id); only a dam-internal type may name one |
| Bundle (`check_components`) | the named dam, when in the bundle, is `dam` / `dam_and_reservoir` of the same county |
| Ingestion | the dam is resolved in the bundle or among the source's registered records; otherwise the bundle is refused; a component of a dam held for review is held too |
| PostgreSQL | CHECK `infrastructure_asset_dam_internal_is_c4`; `infrastructure_component` (append-only, trigger: component is internal + C4, parent is a physical dam of the same county and synthetic flag); deferred trigger: no internal component without its dam at COMMIT; CHECK on observations too |
| API / disclosure | C4: never listed, exported, generalised (`generalisable: False`) or resolved by identifier for a public reader; the audited read returns `component_of` (the dam's wsp_id) |
| DB access | `infrastructure_component` is restricted-read (no API credential reads it); register rows of components are C4 under row security |

## 4. Sensitivity classification — the existing scheme of 06 §2

No new scheme is introduced. C0 Public geographic (public) or C4 Sensitive infrastructure (institutional / authorised
operator); C1, C2, C3, C5 are refused for an asset record. **Every utility asset is C4** (04 §2 row 13) and **every
dam-internal component is C4** (06 §2 "dam internals"). The class is stated per record with its basis; nothing
defaults it. Which real roads, bridges, dams and facilities are C0 / C4 is **not decided here** (OD-M10-2).

### 4.1 Source model and the candidate-source catalogue

Several independently governed sources may contribute observations of one family. Each source has an **evidence
kind** (`authoritative_register`, `observed_feature_candidate`, `operator_network_record`, `facility_registry`); the
contract's `PATHWAYS` list the sources of each family per kind. **Bridges have two pathways**: an observable-feature
candidate (SRC-OSM-INF — OSM `bridge` / `culvert` tags, ODbL, **BLOCKED** until ADR-0008 and an Owner authorisation; OSM
is never ingested by this work) and an authorised register (SRC-KENHA, SRC-KURA, SRC-KERRA, SRC-COUNTY-INFRA,
SRC-RAIL-BRIDGE — **PARTNER-DEPENDENT**). An observed feature says that something is mapped; a register record is the
structural record — the API keeps them apart (`bridge_evidence`). The 20 candidate sources and their 19 fields each
(evidence-backed or marked NOT VERIFIED / UNAVAILABLE / PARTNER-DEPENDENT) are `SOURCE_CATALOGUE` and [03 §G.2](03-data-source-catalogue.md);
`test_infrastructure_sources.py` asserts 100 % populated-or-marked and that no URL is new.

## 5. Access matrix — as tested

| Reader | C0 record | C4 register row, attributes, operator, geometry, identity | Generalised cell | Owner decisions, grants, read requests, audit, component links |
|---|---|---|---|---|
| `twin_api` | read | **nothing** (row security) | read **only while** the dataset's verified decision AND an active verified disclosure policy for the family / county are in force | permission denied |
| `twin_reviewer` without a verified, granted session | read | **nothing**; read functions refuse (42501) | as `twin_api` | permission denied |
| `twin_reviewer` with a database-verified session of an account holding a grant **that rests on a verified Owner decision still in force** | read | only through `twin_infrastructure_read_request` (committed) + `twin_infrastructure_read`: ≤ 100 per request, reason, audit row per asset; the answer names the grant and the decision | as above | written by the functions; not readable |
| `twin_contributor` | permission denied | permission denied | permission denied | permission denied |
| `twin_worker` (registrar) | read, insert | read, insert (append-only) | written by the database only | reads decisions / grants; writes none |
| `twin_owner` (migrator) | read | read | — | **records a decision only while presenting the Owner's verified assertion**; writes grants / policies only on such a decision |
| `twin_backup` | read (BYPASSRLS) | read | read | read |

Through the API: any user → C0 only; a C4 asset by identifier → 404 (same as unknown); `authority` / `staff` /
`admin` without a decision-backed grant → 403 (400 without `X-Access-Reason`); with one → 200, audited; export of C4 →
403 for everyone. A **text** `approval_reference` / `granted_by`, a JSON document declaring itself approved or the
migration credential alone opens nothing (tested, §12.2).

## 6. API

| Route | For | Answer |
|---|---|---|
| `GET /v1/infrastructure/coverage` | any session | 15 family × county entries: ADR-0009 `state` + the eight-value `coverage_state`, explanation, sources, pathways |
| `GET /v1/infrastructure/assets?bbox=…` | any session | C0 assets in a bounded bbox, page ≤ 500, keyset cursor; generalised C4 cells only while decided; coverage |
| `GET /v1/infrastructure/assets/{wsp_id}` | any session; C4 under a decision-backed grant | one asset |
| `GET /v1/infrastructure/restricted` | account with a decision-backed grant | C4 of one family in one county, page ≤ 100, `X-Access-Reason`, audited |
| `GET /v1/infrastructure/export` | any session | GeoJSON page of C0 assets; C4 never exported |
| `GET /v1/infrastructure/quality` | identity reviewer | quality over the read credential's (C0) scope, per cell and per dataset |

A production instance serves no synthetic record.

### 6.1 API contract — additive fields of 2026-12-15 (backward compatible: nothing removed or renamed)

Every field below is **added**; every field of `e2b7e038` keeps its name, type and meaning.

**Feature** (items of `/assets` `features`, `/assets/{wsp_id}` for C0, `/export` `features[].properties`):

```json
{
  "bridge_subtype": "road | railway | pedestrian | culvert | other | null",
  "evidence_kind": "authoritative_register | observed_feature_candidate | operator_network_record | facility_registry",
  "bridge_evidence": "structural_register_record | observed_feature_candidate | null",
  "review_pending": false,
  "sources": [
    {"source_id": "m10.synthetic_register", "source_record_id": "R1", "source_version": "reg-1",
     "observed_on": "2026-06-30", "evidence_kind": "authoritative_register",
     "reconciliation": "new_identity | same_source_record | declared_cross_reference",
     "review_state": "not_required | pending_review", "synthetic": true}
  ]
}
```

`bridge_subtype` is null outside the bridge family; `bridge_evidence` is null outside it, `structural_register_record`
when any public source of the asset is an authorised register, otherwise `observed_feature_candidate`. `sources` lists
the C0 observations of the asset (oldest first; the first is the one that created the identity); unmerged and C4
observations are never listed. `evidence_kind` is that of the dataset that created the identity.

**Coverage** (`/coverage`): top level `"coverage_states": ["acquired", "processing", "processed_awaiting_qc",
"unavailable", "not_acquired", "restricted", "outside_coverage", "invalid_inconsistent"]`; per entry:

```json
{
  "coverage_state": "not_acquired",
  "explanation": "No bridges and culverts dataset is acquired for Nairobi: … A missing record is never 'no infrastructure'.",
  "pathways": {"authoritative_register": ["SRC-KENHA", "…"], "observed_feature_candidate": ["SRC-OSM-INF"]},
  "sources": [{"source": "SRC-KENHA", "provider": "…", "evidence_kind": "authoritative_register",
               "catalogue_refs": ["DS-INF-002", "DS-INF-004"], "acquisition_date": "NOT ACQUIRED",
               "acquisition_possible": "PARTNER-DEPENDENT — …", "outstanding": "…", "ingestion_permitted": false}]
}
```

`/assets` `coverage[]` entries gain `coverage_state`. `state` (ADR-0009) is unchanged; `coverage_state` maps it:
`validated*`, unknown or a refused coverage record → `invalid_inconsistent`; `acquisition_requested` → `not_acquired`;
`outdated` → `acquired`; acquired / processing / awaiting QC of a C4-only family (utility) → `restricted`;
`outside_coverage` is reserved for an area outside the three counties (none of the 15).

**Restricted** (`/restricted`, and `/assets/{wsp_id}` for an authorised C4 read): `"authority": {"grant_uid": "…",
"owner_decision_uid": "…"}`; each asset gains `"component_of": "<wsp_id of the dam> | null"` and
`source.evidence_kind`. A refused restricted request returns the usual error body only — no identifier, attribute,
geometry or count.

**Quality** (`/quality`): `"datasets": [{dataset_uid, source_id, catalogue_ref, source_version, source_date,
evidence_kind, evidence, bundle_sha256, record_count, c4_public_disclosure, recorded_at, observations,
reconciliation{new_identity, same_source_record, declared_cross_reference, unmerged_review}, pending_review,
observations_with_conflicts, c4_observations, positional_uncertainty{stated_by_source, not_stated, status, reason},
attribute_completeness{per_attribute, target, target_status, status}, freshness{status, reason, dataset_source_date,
dataset_age_days, observed_on{oldest, newest}}, positional_accuracy{status, reason}}]` (C0 scope for the API credential).

## 7. Quality requirements and their honest status (05 §6.8, §6.10)

| Requirement | Target (provisional) | Status today |
|---|---|---|
| Positional accuracy | RMSE vs an independent reference sample of ≥ 50 per class per county — **roads ≤ 5 m and point facilities ≤ 25 m only** | **NOT VERIFIED** — no reference sample. No target and no sample rule are invented for bridges, dams / reservoirs or utilities (`required_n: null`). |
| Attribute completeness | class, owner / operator, source date ≥ 95 % | **NOT RUN** on real data (none). Synthetic: a number, NOT VERIFIED. |
| Sensitivity class assigned | 100 % | enforced by the database (software verification); real data NOT RUN |
| Freshness | 05 §6.10 names no SLA | **NOT VERIFIED** (OD-M10-4) |

Per acquired dataset the report gives: source, version, source date, evidence kind, bundle checksum, record and
observation counts, reconciliation outcome, pending reviews, conflicts, C4 count, stated positional uncertainty,
completeness, freshness (age, observation dates) and positional accuracy (NOT VERIFIED).

## 8. Acceptance items — separate lines (engineering only; no Owner acceptance)

| Item | Engineering status | Evidence kind |
|---|---|---|
| Identity, lineage, multi-source reconciliation | PASS WITH LIMITATIONS — §12.4; promotion of a newer observation to the register is not built | disposable PostgreSQL, synthetic |
| Dam-internal components C4 | PASS (software) — §3.1 | disposable PostgreSQL, synthetic |
| Verified Owner decisions | PASS (software) with a synthetic test key in disposable databases; **no real key, no real decision** | disposable PostgreSQL, synthetic key |
| Restricted / public access | PASS (software) | disposable PostgreSQL, synthetic |
| Source catalogue | complete as a record; every licence / agreement field NOT VERIFIED or PARTNER-DEPENDENT where unknown | repository |
| Coverage: 15 explicit states | PASS — 15 / 15 `not_acquired` or `unavailable` with sources and explanation (§12.6) | disposable PostgreSQL |
| Performance | see §12.8 | disposable PostgreSQL, synthetic workload |
| Standing database at version 27 | NOT RUN — not applied (§10) | — |
| **M10 Core acceptance** | **BLOCKED** — no real dataset, agreement, reference sample, Owner key or Owner decision (§11) | — |

The test runs of 2026-12-15 (reconciliation) are §12.9.

## 9. Defects found

| ID | Defect | Resolution |
|---|---|---|
| D-1 | Before `0026`, an infrastructure-kind asset could exist without a class and was publicly readable. | Closed by `0026` (unchanged). |
| D-2 | 05 §6.10 has no freshness SLA for infrastructure. | Reported; NOT VERIFIED stays (OD-M10-4). |
| D-3 | 03 §G lists no dam source (they are in §E). | Contract references both; 03 §G.2 now lists every candidate. |
| D-4 (2026-12-15) | `0026` accepted a C4 grant on a text `approval_reference` and public generalisation on a text `c4_disclosure_decision_ref`: a text is not proof. | Closed by `0027` (§12.2). |
| D-5 (2026-12-15) | Dam internals (06 §2) had no type and no C4 floor. | Closed by `0027` (§3.1). |
| D-6 (2026-12-15) | Bridges rested on one partner-dependent register; a second source of the same asset could only be refused; no source record was kept. | Closed by `0027` + ingestion (§4.1, §12.4). |
| D-7 (2026-12-15) | The ≥ 50 reference rule was applied to every family. | Now roads and point facilities only. |

## 10. Runbook — applying 0026 + 0027 to the standing twin database (the Owner's step)

**Not done by this work.** Code and schema go together: this code's readiness refuses a version-25 or version-26
database (`schema versions applied …, this release expects 0..27`); the previous release refuses version 27.

| Step | Command / check | Expected | Stop condition |
|---|---|---|---|
| 1. Order | deploy nothing yet; stop the twin API and workers only at step 5 | — | — |
| 2. Code version | the release containing `0027_m10_infrastructure_reconciliation.sql` (this work, on top of `e2b7e038`) | `python -c "from PE.twin import migrate as M; print(M.latest_version())"` → `27` | any other number |
| 3. Backup | existing procedure (`ops/backup`), then **verify the backup** (restore into a scratch cluster, `schema_check --role migration` there) | restore READY at version 25 | backup or restore fails |
| 4. Pre-flight (read-only) | `psql "$TWIN_MIGRATION_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f twin/preflight/m10_infrastructure_preflight.sql` (one READ ONLY transaction, rolled back) | versions 0–25 with their checksums; no infrastructure-kind asset; no infrastructure source; M10 tables NULL; no `pe-project-owner` key; verdict `OK: version 25, ready for 0026 + 0027` | verdict `STOP…` or `REVIEW…` (decide what each unclassified asset is first); a pe-project-owner key that the Owner did not register |
| 5. Stop services | twin API, workers, ingestion jobs | — | — |
| 6. Migrate | `python -m PE.twin.migrate apply --database twin` (migration credential as `twin_owner`; each migration in its own transaction; re-applies grants) | applies `[26, 27]` | any error: the failed migration is rolled back; stop and restore if a partial state is suspected |
| 7. Checksums | `python -m PE.twin.migrate status --database twin` | `0026` `e5abca512d992674631c52e7f0e0297a9797b39fc745b771603f17d5b9cb3e36`; `0027` `3da9a745aa97d782b353ead2261cf7b21acd0c9c2e71fdcb6377928bbc8a87dc`; 0001–0025 unchanged | any drift |
| 8. Readiness | `python -m PE.twin.schema_check --role migration` and `--role runtime` (API and worker credentials); `python -m PE.ops.db audit --service twin` | `READY`; no audit finding | any finding |
| 9. Post-upgrade integrity | the pre-flight script again | identity counts and `identity_digest` equal to step 4; `twin_schema_migrations` 0–27; M10 tables all 0; three `m10.synthetic_*` sources (simulated, never real); verdict `OK: 0027 applied` | any difference |
| 10. Roles | (in the audit) `twin_owner_decision` and `infrastructure_component` unreadable by `twin_api` / `twin_reviewer`; decisions and disclosure policies migration-only; new tables append-only | — | any audit finding |
| 11. Start services | with this code; `GET /v1/infrastructure/coverage` | 15 entries, `not_acquired` / `unavailable`, `coverage_state` present | any other state |

**Recovery.** Forward-only: there is no down-migration. A failure inside step 6 rolls back the failing migration;
if 0026 committed and 0027 failed, the database is at version 26 with empty M10 tables — fix and re-run step 6 (the
pre-flight verdict says `OK: version 26, ready for 0027`), or restore the step-3 backup. Never edit an applied
migration file (the runner stops on drift). 0027 refuses to run when the 0026 tables hold rows (stop condition).

## 11. For the Project Owner — external dependencies and open decisions (all UNRESOLVED)

| ID | Decision | Default in force |
|---|---|---|
| OD-M10-1 | Apply `0026` + `0027` to the standing twin database (§10) | not applied; version 25 |
| OD-M10-2 | Infrastructure classification and disclosure: which real roads, bridges, dams, facilities are C0 / C4; which dam information is C4 beyond internals | none ingested; a record states its class; utilities and dam internals are C4 |
| OD-M10-3 | Whether C4 presence is published generalised (cell ≥ 500 m), per dataset and per family / county | **withheld**; needs a verified generalisation decision AND an activated disclosure policy |
| OD-M10-4 | Freshness SLA for infrastructure layers | none; NOT VERIFIED |
| OD-M10-5 | Quality targets: 05 §6.8 thresholds and the positional-validation protocol (and whether bridges / dams / utilities get any) | provisional; never PASS; none invented |
| OD-M10-6 | C4 access: which operator / staff accounts, under which agreement | nobody (no decision can be recorded) |
| OD-M10-7 | Source licences and agreements (every row of 03 §G.2); ADR-0008 (ODbL) for OSM | nothing acquired; OSM blocked |
| OD-M10-8 | Reclassification path (C0 ↔ C4) and promotion of a newer source observation to the register | not built |
| OD-M10-9 | **Registration of the Owner's signing key** (`twin-owner-decision` profile: issuer `pe-project-owner`, audience `pe-db:twin`, purpose `owner_decision`, presenter `twin_migrator`) by the provisioning credential, and its custody | **no key registered**: nothing verifiable, default deny |

## 12. 2026-12-15 reconciliation — technical changes

### 12.1 Migration strategy and checksums

**Chosen: a forward-only `0027`, `0026` untouched.** `0026` is published in `e2b7e038`; the runner pins every applied
migration byte for byte (`twin/migrate.py drift`), so editing `0026` would make every database that applied it — any
developer, CI or staging copy — refuse to migrate. A forward-only `0027` changes no applied migration (≤ 0025 untouched;
`0026` untouched), runs in its own transaction after `0026`, and alters only objects `0026` created (two CHECKs
replaced, columns added, four functions replaced with the same signatures, row security on one `0026` table) — asserted
by `test_infrastructure_migration_0027.py`. Its stop condition (any row in a `0026` table) makes the window between the
two migrations harmless: `0026`'s text-approval path cannot have been used on a database `0027` accepts.

| Migration | SHA-256 |
|---|---|
| `0025_m9_landslide_screening.sql` (applied on the standing database) | `5644f54b81ab5d8e746c0834b9ca95c3c7a31ecb1a13e7855539c5b41e40d936` |
| `0026_m10_infrastructure.sql` (published, unchanged) | `e5abca512d992674631c52e7f0e0297a9797b39fc745b771603f17d5b9cb3e36` |
| `0027_m10_infrastructure_reconciliation.sql` (new) | `3da9a745aa97d782b353ead2261cf7b21acd0c9c2e71fdcb6377928bbc8a87dc` |

### 12.2 Verified Owner decisions (pe_auth)

`twin_owner_decision` is append-only and migration-only; its BEFORE INSERT trigger requires, in the same transaction,
`pe_auth.claims('pe-db:twin')` — an RS256 assertion PostgreSQL verified against a superuser-registered key — with
`iss = pe-project-owner`, `pur = owner_decision`, `dkd` = the row's kind, `dsh` = SHA-256 of the exact stored document,
and `okid` naming a Project-Owner key in force (claim names shared with Commerce). Because `pe_auth.claims` does not
return the key id, the trigger additionally requires that `okid` is the **only** Owner key in force (otherwise the
claimed id could name a key other than the signer): keys are rotated without overlap. The document is canonical JSON
(`pe-twin-owner-decision/1`: kind, `authorises`, statement, `decided_on`) whose `authorises` must have exactly the
shape of its kind. The row stores the verified claims without `jti`, the key id, issuer, subject and digest.

| Action | Requires (database AND application) | In force while |
|---|---|---|
| C4 access grant | decision `infrastructure_c4_access_grant` authorising exactly subject, capability, family, county, valid_until, organisation, agreement | its key is in force (a withdrawal needs no decision) |
| C4 read | the grant's decision, re-checked in `twin_infrastructure_authority` on every request and read; the API refuses an answer without `authority.owner_decision_uid` | idem |
| Public generalisation of a dataset | decision `infrastructure_c4_public_generalisation` naming the source id and version, families, counties, 1 000 m | its key is in force |
| Activation of a restricted disclosure policy | decision `infrastructure_disclosure_policy_activation` for the policy, family, county, 1 000 m; deactivation needs none | its key is in force |

A cell is public only while BOTH the dataset's decision and the family / county policy are in force (row security on
`infrastructure_public_generalised` and the API query). Revoking the Owner key withdraws every decision at once.

### 12.3 Dam-internal components — §3.1.

### 12.4 Reconciliation rules (ingestion + database)

Every record of every dataset becomes an `infrastructure_observation`: source id, source record id, source version,
observation date, SHA-256 of the record and of its geometry (source CRS), attributes (incl. verbatim
`source_attributes`), geometry (EPSG:4326), stated positional uncertainty (else NULL = NOT VERIFIED), declared
cross-references, provenance. Then, per record:

| Situation | Outcome |
|---|---|
| same source, same record id as a registered asset (a new version) | `same_source_record` — no new wsp_id; differing values kept as `conflicts`, register not overwritten |
| a cross-reference the record declares resolves to exactly ONE asset of the same family and class | `declared_cross_reference` — +1 `asset_xref`, conflicts kept |
| it resolves to several assets, or family / class differ | `unmerged_review` — no identity touched |
| no identifier match, a record of ANOTHER source of the same family within 50 m | `unmerged_review` (**proximity alone never merges**) |
| no identifier match otherwise | `new_identity`; a SAME-source record with near-identical geometry (Hausdorff ≤ 1 m) is kept as its own identity and flagged `pending_review` |

The 50 m and 1 m figures are **engineering review triggers**, not quality thresholds, and never merge anything. The
database enforces the identifier rule (a cross-source observation must name, through its declared cross-reference, an
observation of that asset), one identity per source record, one ingestion per source version, unmerged ⇔ no asset,
class / family agreement, and a source observation for every register row.

### 12.5 Source catalogue — §4.1 and 03 §G.2.

### 12.6 Coverage — 15 family × county states

Answered by `GET /v1/infrastructure/coverage` on a disposable database with no infrastructure record (the state of
every standing database), `r2-coverage-15.json`:

| Family | Nairobi KE-30 | Mombasa KE-28 | Nakuru KE-31 | Sources named (pathways) |
|---|---|---|---|---|
| road | `not_acquired` | `not_acquired` | `not_acquired` | SRC-OSM-INF (candidate, blocked), SRC-KRB, SRC-KENHA, SRC-KURA, SRC-KERRA, SRC-COUNTY-INFRA |
| bridge (incl. culverts) | `unavailable` | `unavailable` | `unavailable` | SRC-OSM-INF (candidate, blocked); SRC-KENHA, SRC-KURA, SRC-KERRA, SRC-COUNTY-INFRA, SRC-RAIL-BRIDGE (register, partner-dependent) |
| dam_reservoir | `not_acquired` | `not_acquired` | `not_acquired` | SRC-NWHSA, SRC-WRA, SRC-AQUASTAT |
| utility (electricity, water & sanitation) | `not_acquired` | `not_acquired` | `not_acquired` | SRC-KPLC, SRC-KETRACO, SRC-COUNTY-WSS, SRC-WTP-OPERATORS |
| facility (health, schools, other) | `not_acquired` | `not_acquired` | `not_acquired` | SRC-OSM-FAC (candidate, blocked), SRC-KMHFR, SRC-MOH-REGISTERS, SRC-MOE-REGISTERS |

15 / 15 states explicit, `state_source = infrastructure_contract_default`, each with its explanation ("… never 'no
infrastructure'"). No state is `acquired`, `processing`, `processed_awaiting_qc`, `restricted`, `outside_coverage` or
`invalid_inconsistent` today; those values are exercised by the contract tests only. No completeness is claimed.

### 12.7 Migration tests (disposable PostgreSQL)

Fresh install; upgrade 25 → 27 (unclassified pre-0026 asset kept, hidden; identities and ledger unchanged; pre-flight
before / after); upgrade 26 → 27; STOP condition on a 0026 database holding a text-approved grant; idempotent
migration and readiness; readiness / audit findings for weakened 0027 protections; role privileges on the new tables;
dam-internal CHECK; append-only; checksums — `test_infrastructure_migration_0027.py`.

### 12.8 Performance (synthetic workload)

`twin/tests/test_infrastructure_performance.py`, `TWIN_M10_PERF_PER_CELL=2000`: **30 000 invented records** (8 001 C4;
4 624 generalised cells; every record reconciled as `new_identity`, 30 000 observations), the same queries, bbox and
repetition counts as the baseline (`06-performance-30000.json`): 1 warm-up then **15 timed runs** per public read,
**8** for the audited read. PostgreSQL 14.24 + PostGIS 3.2.0, `shared_buffers` 128 MB, `work_mem` 4 MB, `fsync` off,
schema 27. Host: WSL2, i7-8665U, 8 CPU; **load average 3.9–5.6, MemAvailable 3.2–3.5 GiB, ~1.2 GiB swap in use**
(other agents' suites ran on the host). The baseline recorded no host conditions. Evidence:
`r2-be-performance-30000.json` (plans, samples, settings), `r2-be-performance-host-before.txt` / `-after.txt`.

| Read | Rows | Baseline median / p95 | Now median / p95 | Δ median | Index |
|---|---|---|---|---|---|
| public assets in a bbox, page of 100 | 101 | 22.9 / 27.2 ms | 21.3 / 24.2 ms | −7 % | `ix_asset_geometry_geom` |
| public roads of one county, page of 500 | 153 | 28.8 / 34.0 ms | 28.2 / 36.1 ms | −2 % | `ix_infrastructure_asset_lookup` |
| one public asset by wsp_id | 1 | 2.6 / 3.3 ms | 2.8 / 3.3 ms | +7 % | primary keys |
| generalised cells in a bbox | 101 | 3.4 / 3.7 ms | 8.2 / 10.4 ms | **+138 %** | `ix_infrastructure_public_generalised_cell` |
| sources of a page of 100 assets (new, additive) | 100 | — | 6.9 / 8.1 ms | new | `ix_infrastructure_observation_asset` |
| audited read of C4, page of 100 (two transactions, audit rows) | 100 | 150 / 154 ms | 171 / 197 ms | +14 % | — |
| ingestion of the 30 000-record bundle | — | 31 s | 55 s | +77 % | (reconciliation: observations, proximity review) |

**No PASS is claimed.** The host was not comparable to the baseline's (unrecorded) conditions, and the generalised-cell
read regressed by more than 20 %: its plan shows two init-plans (≈ 1.8 ms and ≈ 3.0 ms) evaluating
`twin_infrastructure_public_cell_keys()` — once for row security, once for the API's explicit second lock — each
calling `pe_auth.key_status`. The cost is per query, not per row (the GiST index is used), so it stays bounded; it is
the price of checking the Owner key at read time. Ingestion is slower because every record is now kept as an
observation and reviewed for proximity.

### 12.9 Test runs of 2026-12-15 (reconciliation)

All on disposable PostgreSQL clusters (`twin/tests/conftest.py`), synthetic records, a synthetic test Owner key; each
command wrapped in the shared `flock`; `PE_CI_GUARD=1` with the `pytest_pe_guard` plugin (a skip fails the run); evidence
in `~/.local/share/pe-evidence/2026-12-15-m9-m10/m10-infrastructure/`.

| Evidence | Files | Passed | Failed | Skipped | Duration | Exit |
|---|---|---|---|---|---|---|
| `r2-01-contract-sources` | `test_infrastructure_contract.py`, `test_infrastructure_sources.py` | 105 | 0 | 0 | 6 s | 0 |
| `r2-02-database-migration-decisions-reconciliation` (+ `r2-access-matrix.json`) | `test_ingest_infrastructure.py`, `test_infrastructure_database.py`, `test_infrastructure_migration_0027.py`, `test_infrastructure_owner_decisions.py`, `test_infrastructure_reconciliation.py` | 72 | 0 | 0 | 469 s | 0 |
| `r2-03-api` (+ `r2-coverage-15.json`) | `test_twin_api_infrastructure.py` | 15 | 0 | 0 | 129 s | 0 |
| `r2-04-neighbour-modules` | `test_twin_api_landslide.py`, `test_ingest_landslide.py`, `test_verified_reviewer_identity.py`, `test_identity_evidence.py`, `test_database_privilege_boundary.py`, `test_twin_api_hardening.py`, `test_contribution_credential_least_privilege.py`, `test_identity_m5_2_migration.py`, `test_provisioning.py`, `test_backup_restore.py` | 222 | 0 | 0 | 1 252 s | 0 |
| `r2-be-20-performance-30000` (+ `r2-be-performance-30000.json`) | `test_infrastructure_performance.py` | 1 | 0 | 0 | 72 s | 0 |

The full twin suite was not run by this workstream.

### 12.10 Remaining limitations

- No real data, agreement, reference sample, Owner key or Owner decision: M10 stays BLOCKED for acceptance.
- Promotion of a newer source observation to the asset's current geometry / attributes, retirement of a record
  missing from a new source version, and review workflows for `pending_review` observations are not built.
- Owner-key rotation requires non-overlapping validity (one Owner key in force at a time) for decisions to be recorded.
- The source catalogue is a desk record from this repository's documents only; every licence / agreement field is
  NOT VERIFIED or PARTNER-DEPENDENT until checked by the Owner / counsel.

## Frontend presentation (2026-12-15)

The twin client (`InSAR-Final-main/frontend`) shows M10 in the existing city workspace, as a "Critical infrastructure"
group of its layer registry — no separate map, and no identity other than `wsp_id`.

- Layers: `infraBridges` (bridges and culverts, a layer of its own, on by default; road / railway / pedestrian bridge,
  culvert and "other or unstated" told apart, from `bridge_subtype` when given, else `asset_type`), `infraRoads`,
  `infraDams`, `infraFacilities`; `infraUtilities` and `infraRestricted` (class C4) are status rows only, never drawn.
- Admission (`src/lib/workspace/infrastructure.ts`): a record is drawn, selectable and exportable only if it states
  `sensitivity_class: "C0"` exactly, has a `wsp_id`, a public family and a geometry. C4, unclassified, other classes,
  utilities, dam-internal types, audited-read answers and malformed identifiers are dropped and only counted. A detail
  answer (`/assets/{wsp_id}`) that is not C0 removes the record from the map. Generalised C4 cells are not drawn.
- Coverage: the full family × county matrix (15 cells) from `/coverage` (`coverage_state` preferred over `state`);
  an unknown or missing state is "Unknown — not verified"; every state text says it is not "no infrastructure"; a
  family without public records cannot be switched on. No completeness percentage is computed by the client.
- Records are read for views of 1 km² or less; synthetic records are labelled SYNTHETIC; positional accuracy is shown
  as the API states it (NOT VERIFIED). Export re-checks the `/export` page with the same admission rule and never sends
  `include_restricted`; the client has no call to `/restricted` and never sends `X-Access-Reason`; `/quality` is on
  demand (403 → "for reviewers").
- Tests (synthetic fixtures only): `src/lib/workspace/infrastructure.test.ts`, the M10 block of
  `src/components/workspace/CityWorkspace.test.tsx` (vitest, jsdom), and `e2e/infrastructure.browser.test.mjs` (real
  headless Chromium against the Vite dev server with the six routes intercepted — a client test, not a test of the twin).
