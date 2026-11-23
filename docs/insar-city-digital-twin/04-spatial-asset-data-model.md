# 04 — Spatial asset data model, identity and provenance

> Status: **PROPOSED** (Milestone 1). Nothing in this document is implemented. The current-state
> equivalents are referenced from [01-current-state-audit.md](01-current-state-audit.md).
> Decisions behind it: [ADR-0003](decisions/ADR-0003-permanent-weespas-identity.md),
> [ADR-0004](decisions/ADR-0004-provenance-and-confidence-envelope.md),
> [ADR-0002](decisions/ADR-0002-crs-and-spatial-indexing.md).
> Entity diagram: [diagrams/04-asset-identity-erd.md](diagrams/04-asset-identity-erd.md).

## 1. Why a new identity layer is needed

How identity works today:

- InSAR buildings use `building_id` from the `buildings` view over Hive-partitioned Parquet
  (`InSAR-Final-main/backend/scripts/init_db.sql`), plus `footprint_source` and source-id columns.
  These IDs are created per generation and are scoped to an AOI.
- Weespas properties link to InSAR buildings through `weespas/models/insar_link.py`. That link is a
  cross-reference to the InSAR identifier. It is not a shared asset identity.
- Commerce shops and listings are `Geography(POINT, 4326)` rows (`commerce/models/seller.py:93`,
  `commerce/models/listing.py:138`). They have no link to buildings or parcels.

None of these identifiers is stable across dataset regenerations, footprint sources or services. A
county-wide twin needs one permanent identity that each of these systems references.

## 2. Entity catalogue

Every entity has a permanent Weespas ID (§3), a `kind`, validity intervals (§6), and a provenance
envelope (§7) on its geometry and on each material attribute.

| # | Entity (`kind`) | Geometry | Parent (containment) | Key relationships | First milestone |
|---|---|---|---|---|---|
| 1 | `country` | MultiPolygon | — | contains counties | M2 |
| 2 | `county` | MultiPolygon | country | contains sub-counties; coverage reporting unit | M2 |
| 3 | `sub_county` | MultiPolygon | county | contains wards | M2 |
| 4 | `ward` | MultiPolygon | sub_county | contains localities (non-strict) | M2 |
| 5 | `locality` (neighbourhood/estate) | MultiPolygon or Point | ward (may straddle wards) | informal names; aliases | M2/M14 |
| 6 | `parcel` | MultiPolygon | ward (spatial, not legal) | `contains`→building; external LR/title number as xref only | M5 |
| 7 | `building` | MultiPolygon (footprint) + optional 3D | parcel (0..1), ward (1) | has parts, dwellings, observations | M4 |
| 8 | `building_part` | MultiPolygon + height range | building (1) | own height/levels/roof; LoD2 source | M5/M6 |
| 9 | `dwelling` (unit/apartment) | none, or Point/Polygon at floor level | building (1), building_part (0..1) | `level`, unit label; **restricted** by default | M5 |
| 10 | `road_segment` | LineString | network (logical) | `crosses`→bridge, `in`→ward(s) | M10 |
| 11 | `bridge` | LineString/Polygon | road_segment(s) | crosses watercourse | M10 |
| 12 | `dam_reservoir` | Polygon (+dam axis Line) | catchment | upstream/downstream of watercourse | M8/M10 |
| 13 | `utility_asset` (power, water, sanitation) | Point/Line/Polygon | network (logical) | **restricted** sensitivity class | M10 |
| 14 | `facility` (hospital, school, other) | Point/Polygon | building (0..1) | service area | M10 |
| 15 | `natural_unit` (catchment, watercourse, slope unit) | Polygon/Line | — (not admin-nested) | `drains_to`, `intersects`→county | M3/M8/M9 |
| 16 | `satellite_observation` | raster footprint / point | scene/stack | `observes`→asset | M7 |
| 17 | `analytical_result` | references subject geometry | model run | `derived_from`→observations | M7–M15 |
| 18 | `field_observation` | Point (+photos) | asset | by user; evidence state | M13 |
| 19 | `inspection` | — | asset (building/part/dwelling/infrastructure) | performed by professional; contains observations | M12/M13 |
| 20 | `professional_verification` | — | inspection or attribute | credential reference; evidence state | M13 |
| 21 | `business_location` | Point | building (0..1), dwelling (0..1) | existing commerce `shops` (xref) | M14 |

Rules:

- **Administrative containment is spatial and versioned.** A building's ward is computed from its
  geometry against the boundary version that was valid at the time. It is never typed in by hand.
- **Natural units are not nested in counties.** Catchments are linked to counties with
  `intersects` and an area fraction. This is what lets hydrology look upstream of a county
  boundary (see [02 §4](02-target-architecture.md#4-geographic-architecture)).
- **Parcels are optional parents.** Parcel data is partner-dependent (see
  [03](03-data-source-catalogue.md)), so a building must remain valid when it has no parcel.

## 3. Permanent identity

### 3.1 Format

`wsp:<kind>:<ULID>`, for example `wsp:building:01JD3Q8X7K4M2N5P6R8S9T0V1W`.

- The ULID is random and time-sortable. It **carries no meaning**: it does not encode geography,
  source or hierarchy, so it never has to change when those change.
- IDs are minted only by the identity registry (M5). They are never reused.
- Geographic lookups use spatial indexes (H3 columns, GiST). They do not parse IDs.

### 3.2 External identifiers are cross-references

Table `asset_xref(wsp_id, source_id, source_version, external_id, match_method, match_confidence,
valid_from, valid_to, review_state)`.

Examples of external identifiers that must be stored only here:

- Overture GERS ID
- Google Open Buildings `full_plus_code`
- Microsoft footprint index
- OSM `way/123`
- LR or title numbers
- KMHFL code
- KeNHA or KURA road code
- the InSAR `building_id`
- the Weespas `property.id`
- the commerce `shop.id`

An external ID may map to several Weespas IDs over time, and the reverse. Both directions are
history-tracked.

### 3.3 Matching and duplicate detection (M4/M5)

1. **Candidate generation.** Select candidates by H3 cell (res 12) neighbourhood and a GiST bbox
   overlap, using EPSG:32737 metric geometry (see ADR-0002).
2. **Features.** Compute these for each candidate pair:
   - IoU
   - overlap ratio of the smaller polygon
   - centroid distance (m)
   - Hausdorff distance (m)
   - area ratio
   - source confidence
   - height agreement, where present
3. **Scoring.** Derive the match confidence `c ∈ [0,1]` from these features with a calibrated model.
   Before calibration, use a rule baseline: IoU ≥ 0.5 **and** centroid ≤ 3 m gives `c = 0.9`.
4. **Decision bands.** These are provisional and must be calibrated against the M4 reference
   sample ([05 §6](05-performance-and-quality-specification.md)).

   | Band | Rule | Outcome |
   |---|---|---|
   | Auto-merge | `c ≥ 0.85` | Same Weespas ID |
   | Review | `0.5 ≤ c < 0.85` | Manual review queue |
   | Distinct | `c < 0.5` | Separate IDs |

5. **Manual review.** Reviewers record a decision (`same`, `different`, `split`, `merge`,
   `not_a_building`) with a reason. That decision overrides the automatic one and becomes a
   reference label for recalibration.

### 3.4 Lifecycle events

Changes are recorded in table `asset_lineage(event_id, event_type, from_ids[], to_ids[],
effective_date, evidence_ref, recorded_by)`.

| Event | Identity outcome |
|---|---|
| Geometry refined (same physical structure) | Same ID; new geometry version |
| Subdivision (one building becomes two structures) | Parent retired (`valid_to`); two new IDs; lineage `split` |
| Merge (two footprints are one structure) | Both retired; one new ID; lineage `merge`, or keep the older ID if review says the duplicate was a false positive |
| Demolition | `status = demolished`, `valid_to` set; the ID is never reused |
| Replacement on the same site | New ID; lineage `replaced_by`; history of the old structure retained |
| Extension / extra floors | Same ID; new part or new height version (4D event) |
| Building parts | `building_part.parent_id`; a part cannot outlive its building |
| Dwellings | `dwelling.building_id` (+`part_id`, `level`); several per building; a demolition retires them |

Observations stay attached to the ID they were taken against. They are **never re-pointed** to a
successor ID. Analytics can traverse lineage on purpose, but the original attachment remains.

## 4. Geometry and CRS conventions

- Storage CRS is EPSG:4326 (lon/lat, WGS 84). Planar measurement (area, buffers, matching) uses
  EPSG:32737 (WGS 84 / UTM 37S). That is the CRS the InSAR pipeline already uses
  (`InSAR-Final-main/backend/scripts/clip_to_common_grid.py`). Distances that must be exact use
  PostGIS `geography` (geodesic). See ADR-0002 for the zone-edge caveat for western Nakuru and for
  the transformation rules.
- Heights are in metres. Every height carries a `vertical_reference` (`ellipsoidal`, `EGM2008`,
  `local_ground`) and a `height_kind` (`roof_max`, `eaves`, `dsm_minus_dtm`, `levels_x_storey`,
  `surveyed`).
- Geometry validity: `ST_IsValid`, no self-intersections, minimum area 4 m² (provisional),
  coordinates rounded to 1e-7°.

## 5. Attribute model

A material attribute is stored as an **assertion**, not as a bare column:

```
attribute_assertion(
  wsp_id, attribute,           -- e.g. "height_m", "levels", "use", "construction_material"
  value, unit,
  provenance_id,               -- §7
  confidence,                  -- 0..1, or NULL = UNKNOWN (never treated as 1)
  evidence_state,              -- see 06 §6
  valid_from, valid_to,        -- real-world validity
  recorded_at, superseded_at   -- system time
)
```

The "current value" of an attribute is a **view** that applies a documented precedence rule:

1. professionally verified
2. surveyed or authoritative source
3. measured remote sensing
4. ML-derived
5. imputed

Within a tier, the most recent value wins. Conflicting assertions are all kept, and the view
exposes `has_conflict = true`.

Imputed values (for example the existing `height_imputed` in InSAR `buildings`) must keep
`height_kind = imputed`. They can never be shown as measured.

## 6. Time: bi-temporal records

Every versioned row has two time dimensions:

- `valid_from` / `valid_to` record when the fact was true in the world.
- `recorded_at` / `superseded_at` record when Weespas knew it.

This is what [4D](02-target-architecture.md#7-2d-3d-and-4d-engineering-specification) is built on:
"what did we believe on date X about date Y" can always be answered.

## 7. Provenance and confidence envelope

Every geometry version, attribute assertion, observation and analytical result references a
`provenance` record:

| Field | Meaning | Required |
|---|---|---|
| `provenance_id` | ULID | yes |
| `source_id` | catalogue ID from [03](03-data-source-catalogue.md) (e.g. `DS-BLD-002`) or `field:<user>` | yes |
| `source_version` | release or tag; `UNKNOWN` allowed but flagged | yes |
| `acquired_at` | when Weespas obtained it | yes |
| `observed_at` / `observed_range` | when the phenomenon was observed | yes (or `UNKNOWN`) |
| `licence_id` | licence record; gates redistribution | yes |
| `processing_run_id` | pipeline run, code version (git SHA), config hash, input checksums | for derived data |
| `spatial_resolution_m`, `temporal_resolution` | native resolution | where applicable |
| `quality` | metrics from [05 §6](05-performance-and-quality-specification.md) | yes (may be `NOT ASSESSED`) |
| `review_state` | `unreviewed`, `auto_checked`, `reviewed`, `professionally_verified`, `contested`, `rejected` | yes |
| `access_class` | public / owner / professional / institutional (see [06](06-security-privacy-governance.md)) | yes |

Invariants:

1. **Missing provenance is not verified.** If the provenance record is absent, the UI and API show
   `PROVENANCE MISSING`. They never fall back to a default of "verified".
2. **No observation is not low risk.** Analytical results carry `coverage_state`
   ([02 §4.4](02-target-architecture.md#44-coverage-model)). A null result is labelled
   `not_observed`, never `low`.
3. The existing InSAR generation manifests (`InSAR-Final-main/backend/scripts/datasets.py`:
   `inputs`, `sha256`, `acquisition_range`, `limitations`) and `config_id`
   (`scripts/provenance.py`) already supply `processing_run_id` content for InSAR. M7 maps them in.
   They are not replaced.

### Provenance by output category

| Output category | Minimum provenance and confidence representation |
|---|---|
| Boundaries | source, version, legal status (`official` / `de facto` / `derived`), edge-matching residual |
| Building footprints | source, version, detection confidence (from source), match confidence, positional QC sample stratum |
| Heights and levels | `height_kind`, vertical reference, method, ±σ (m), confidence |
| Terrain and environmental rasters | product, version, DSM/DTM type, resolution, nodata fraction, vertical accuracy |
| InSAR velocity and time series | stack (track, epochs, date range), GACOS on/off, reference point, coherence, `trend_r2`, σ, decomposition mode |
| Flood / landslide models | model, scenario/return period, input datasets, resolution, validation score, date |
| Infrastructure | source, positional accuracy class, sensitivity class |
| Inspections and verifications | professional, credential reference and verification date, evidence files (hashes), evidence state |
| Commerce / services | self-reported vs verified, last confirmed date |
| Composite risk scores | model version, inputs with their provenance IDs, coverage state; **never** a safety certification |
