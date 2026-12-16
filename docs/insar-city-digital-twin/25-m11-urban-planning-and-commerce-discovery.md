# 25 — M11 Urban Planning and Living-Conditions Intelligence (M11 Core)

> **Status (2026-12-16, round 3): M11 Core IMPLEMENTED and HARDENED (engineering), NOT ACCEPTED as a milestone.**
> Quality is decided **per product and per building / pair / point**, from that output's own inputs — there is no
> global DATA-BLOCKED for M11. Round 3 adds a real-data input path over the **complete** three-county M4 candidate
> geometry held in the M6 leaf tiles (4,563,860 candidates; §3.1) and the M6 terrain as a **surface model** (§3.2).
> On that real geometry: solar position **verified**; separation computed for every pair, **not_verified** (identity)
> and whole metres (RMSE not assessed); shadow polygons computed for **all 1,018** buildings with a source-reported
> height — height **indicative** (no σ), overall **not_verified** (identity) — and **data_blocked per building** for
> the 4,562,842 candidates with only the nominal 3 m drawing height; sunlight at a point follows the conservative
> unknown-height rule (§4.2); DSM surface elevation **indicative** (`dsm_not_dtm`); setbacks and privacy
> **data_blocked** (no parcels, no window / floor evidence); wards **unavailable** (never zero); county candidate
> inventory coverage from the manifest, **not_verified**. Nothing here is a statutory, planning, setback or
> right-to-light determination. Real-data runs are processing evidence, not accuracy validation.
>
> The Commerce work package of this milestone (WP-C11, social and Twin City commerce discovery) is recorded separately in
> [docs/commerce/wp-c11-acceptance-record.md](../commerce/wp-c11-acceptance-record.md); this document is M11 Core only.

## 1. Approved scope and source specifications

| Source | What it fixes for M11 Core |
|---|---|
| [07 §M11 row](07-milestone-dependencies-and-risk-register.md) | Prerequisites M5, M6; outputs "sunlight / shadow / separation as geometric measures; ward indicators"; verification "geometric-vs-legal labelling review; height σ gating"; risk R-07 (no measured heights → LoD1 misleading) |
| [02 §7.4](02-target-architecture.md) | Required data and minimum quality: sunlight / shadow — LoD1+ heights with σ, terrain **DTM**, roof geometry for LoD2, sun ephemeris; **σ ≤ 1.5 m (provisional) or flagged indicative**. Separation — footprints with known positional accuracy, parcels for setbacks; **RMSE ≤ 1 m for metre-level claims (provisional)**. Privacy / overlooking — window / opening positions and floor levels, **field or BIM data only**. "All outputs are geometric measurements … compliance … is a legal determination … out of scope for automated output and labelled accordingly" |
| [05](05-performance-and-quality-specification.md) | §6.1 footprint positional accuracy (centroid offset median ≤ 2 m, P90 ≤ 5 m — not measured); height MAE / σ calibration rows; P-07 / P-08 (unchanged) |
| [14](14-m6-3d-twin-baseline.md) | Height rules: assertion or nominal "height unknown"; floors never derived; terrain GLO-30 is a DSM; LoD1 only |
| [03](03-data-source-catalogue.md) | DS-ENV-001 GLO-30 (DSM), DS-ENV-004 DTM UNAVAILABLE, DS-BLD-* footprints and heights (model / source statements, no measured heights), DS-ADM-001 ADM3 wards (licence / authorisation open) |
| Settled Owner directions (2026-12-16 brief) | M11 outputs are measurements, never legal findings; σ ≤ 1.5 m (provisional); RMSE ≤ 1 m (provisional); DSM ≠ DTM; no LoD2 claim without roof geometry; privacy needs genuine window / floor evidence (else data-blocked); wards only from genuine admitted boundaries (unavailable ≠ zero); production renderer MapLibre + deck.gl |

Out of scope (unchanged): any compliance, setback, plot-ratio or right-to-light determination; inferred floors or
windows; a second production renderer.

## 2. Readiness (what genuinely exists, 2026-12-16)

From the read-only geo inventory (`~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/geo-inventory/inventory.md`) and
the standing twin read-only facts in the brief.

| Input | State | Consequence for M11 |
|---|---|---|
| Admitted building identities (`wsp_id`) | **0** anywhere (standing twin: asset 0, identity_admission 0); no restorable artefact; full M4 run directory not on this host | every real-building result is at best `not_verified`; the standing API answers data-blocked |
| Footprint geometry | the **complete** M4 candidate geometry survives in the M6 leaf tiles `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c` (4,563,860 candidates: Mombasa 481,293 / Nairobi 1,552,454 / Nakuru 2,530,113; 7,326 leaf tiles; manifest SHA-256 ddeffce9…0ecd = build report). The M4 run directory itself no longer exists; the 120k sample survives (§6.3) | read-only M11 input (§3.1); identity = candidate_id, not admitted → `not_verified`; D-4 internal engineering only |
| Building heights | **none measured, no σ**; **1,018 source-reported heights** in the tiles (Nairobi 984, Mombasa 20, Nakuru 14; unverified); every other candidate carries only the nominal 3 m drawing height | per building: source height → shadow computed, height **indicative**; nominal → that building **data_blocked** only |
| Footprint positional RMSE | **not assessed** (no independent reference sample) | separation never metre-level: whole metres, indicative (and not_verified while identities are not admitted) |
| Terrain | GLO-30 **DSM** only (`terrain-v2-ellipsoidal-s804e651c`: grids + Terrarium tiles); DTM UNAVAILABLE (FABDEM not permitted) | DSM used as a SURFACE model (surface elevation at a point, `dsm_not_dtm`, indicative); ground methods keep the flat-plane assumption → terrain component indicative; never bare earth, never a global disable |
| Roof geometry | none | LoD1 prisms only; no LoD2 claim |
| Parcels | none authorised | setbacks **data-blocked** |
| Ward boundaries | geoBoundaries ADM3 file on disk, **not authorised, not admitted, no loader** — not used | ward indicators **unavailable** |
| County boundaries | geoBoundaries ADM1 via the accepted M3 bundle (ADR-0012 baseline `m3.geoboundaries_ken_adm1`, internal engineering use) — loadable into a disposable DB with `ingest_m3` | county-level answer; twin-asset indicators "unknown, not zero"; with `source=m6_candidates` the **candidate inventory coverage** per county (M4 county partition by the same geoBoundaries ADM1 source), not_verified |
| Window / floor evidence | none (no public source) | privacy / overlooking **data-blocked** |
| Sun ephemeris | **implemented here** (none existed in project code) | solar position `verified` against published references |

## 3. Implementation

| Part | Where | What |
|---|---|---|
| Solar position | `twin/urban/solar.py` | NOAA GML General Solar Position Calculations (Meeus, *Astronomical Algorithms* 2nd ed., ch. 7, 22, 25, 28) with NOAA refraction; UTC only (a naive time is refused); stated accuracy ~0.0167°, 1800–2100, \|lat\| ≤ 72° |
| Geometry | `twin/urban/geometry.py` | local WGS 84 tangent frame (scale error < ~1.5 cm/km at \|lat\| ≤ 5° within the bounded extent), polygon area / containment / edge distance, ray–polygon entry, Minkowski sweep parts; pure Python |
| Contract and gates | `twin/urban/contract.py` | the quality envelope and every gate (§4) |
| Analyses | `twin/urban/analysis.py` | shadows at an instant (shadow vector h / tan e, drawn outline = footprint ⊕ shadow vector, unioned by PostGIS), direct-sun hours at a ground point (ray casting against LoD1 prisms, 5–60 min sampling, 250 m caster radius), separation (minimum edge-to-edge distance, nearest neighbour), building-to-parcel-boundary distance |
| API | `twin/api/urban.py`, registered in `twin/api/app.py` | 8 authenticated GET routes (below); read credential, read-only transaction; bbox limited by `TWIN_API_MAX_BBOX_KM2`; > 1,000 footprints → 413 (never computed on a truncated set); error contract of `twin/api/errors.py` |
| Candidate geometry input | `twin/urban/candidates.py` | §3.1: the M6 leaf tiles as a read-only input |
| Surface model | `twin/urban/surface.py` | §3.2: DSM surface elevation at a point (`dsm_not_dtm`) |
| Real-data computation | `twin/urban/realdata.py` | `python -m PE.twin.urban.realdata <M4 run or sample> --county … --bbox … --at … --date … --out …`: pyarrow read, every file re-hashed against the run manifest, summary only (no geometry written) |
| Schema | **no migration** | inputs are read from existing tables: `asset` / `asset_geometry_version` (kind building / parcel), `identity_admission` + `m4_run.evidence_class`, `attribute_assertion` (`height_m`, `window_openings`, `floor_levels`), `provenance.quality` (positional RMSE + basis), `asset_registration` (parcels), `admin_unit` / `admin_boundary_version`, `v_coverage_current` (layer `building_identity_inventory`) |

API routes (every one requires the Weespas session):

| Route | Answer |
|---|---|
| `GET /v1/urban/status` | counts of every M11 input in this database and the best quality each analysis can reach, with the reason when blocked |
| `GET /v1/urban/sun?lon&lat&at` | solar position (needs no data) |
| `GET /v1/urban/shadow?bbox&at` | per building: shadow length / azimuth / outline, LoD statement, envelope |
| `GET /v1/urban/sunlight?lon&lat&date[&step_min]` | direct-sun hours at a ground point, or data-blocked with the astronomical sun-above-horizon hours |
| `GET /v1/urban/separation?bbox[&max_distance_m≤50]` | pairs and nearest neighbours, distance at the resolution the RMSE supports, uncertainty |
| `GET /v1/urban/setbacks?bbox` | building-to-parcel-boundary distance — data-blocked without a registered public parcel |
| `GET /v1/urban/wards[?county&cursor&limit]` | per admitted ward (or county, with "wards unavailable") counts, footprint area, built fraction |
| `GET /v1/urban/privacy?wsp_id` (or `?candidate_id&source=m6_candidates`) | the overlooking evidence gate only |

Round 3 (backward compatible): every route except `/sun` takes `source=twin` (default, unchanged) or
`source=m6_candidates` (§3.1); every answer carries `input_source` (for the M6 source: tileset manifest SHA-256,
build report, M4 execution id, processing run id, identity scope, D-4 internal-only note, footprint note, the leaf
tiles read with their SHA-256). Same bbox limit (`TWIN_API_MAX_BBOX_KM2`) and footprint limit (> 1,000 → 413, never
truncated); read-only; an M6 output the identity registry has made stale → 503 `content_stale` (as `/v1/3d`); no M6
output configured → 503 `content_unavailable`. Parcels are always read from the twin database. `/sunlight` always
carries a `surface` block and `/sun?surface=true` adds one — each with its own envelope (§3.2). No new route (the
route inventory pin stays at 49).

### 3.1 Candidate geometry from the M6 leaf tiles (`twin/urban/candidates.py`)

- **Selection through the hierarchy**: the county `tileset.json` and its external subtree tilesets are walked and only
  branches whose bounding region meets the requested bbox are followed; a leaf's region is the extent of what it draws,
  so no building that meets the bbox is missed (tested by brute force over every leaf). Tiles are streamed one at a
  time; only the small tileset JSON files are cached.
- **Integrity**: the manifest is checked against `build-report.json` (`manifest_sha256`); every tileset JSON and GLB
  against its manifest SHA-256 (and size); a childless tile must be a manifest leaf; the decoded feature count must
  equal the manifest's. Any mismatch refuses the read.
- **Footprints**: decoded with `twin/tiles3d/glb.py`; ring edges recovered from the wall triangles (a_foot, b_foot,
  b_roof), chained into rings, holes assigned to their exterior; tile-local ENU (glTF axes) → ECEF through the composed
  tile transform → WGS 84 (`twin/tiles3d/geodesy.py`). The footprint is the M4 representative footprint **as drawn**:
  float32 rounding in the tile frame, 5 mm vertex merge, near-collinear vertices dropped — not the provider polygon.
- **Identity**: `id` = candidate_id (`id_kind: candidate_id`), de-duplicated by building_ref; never presented as a
  wsp_id; not admitted → every result `not_verified` (identity) — never discarded, never read as "no building".
- **Heights**: per-feature `height_kind`: `source_reported` → height used (value as stored, σ none, source named:
  OSM `height` tag / Microsoft `height` property of a member footprint) → height component **indicative**;
  `nominal_height_unknown` → the 3 m drawing height is **never used** → that building's height-dependent output
  data_blocked. `base_elevation_m` (DSM at the centroid) is carried as `surface.dsm_elevation_m`, `used_as_ground: false`.
- **County inventory**: per county candidates / height kinds from the manifest; the M4 county partition uses the
  geoBoundaries KEN ADM1 baseline. Exposed as "candidate inventory coverage" (not a census) on county units measured
  with the ADR-0012 baseline; elsewhere unavailable, never zero.

### 3.2 The terrain as a surface model (`twin/urban/surface.py`)

`Surface.sample(lon, lat)`: `dsm_elevation_m` (bilinear in the verified county elevation grid, GLO-30 1″, EGM2008
orthometric) and `scene_surface_h_m` (the Terrarium tile pixel at max zoom, WGS 84 ellipsoidal, tile SHA-256 checked
against the tile list). Label `surface_kind: dsm_not_dtm`, quality **indicative** (DSM ≠ ground; GLO-30 vertical
accuracy not assessed here), `used_as_ground: false`; outside coverage or noData → **unavailable** (never 0 m). The
flat-ground limitation stays for every method that needs a DTM (shadow / sunlight terrain component indicative).

Map layer: **none added** (round 3 included: an M11 overlay of D-4 internal candidate geometry is not cheap and safe
to expose). P-07 / P-08 NOT RUN; no performance claim is made.

## 4. Quality rules (the envelope)

Every output carries `measurement_kind: "geometric"`, `legal_status: "not a statutory/legal determination"`, a legal
note, `quality`, `quality_reasons` (mandatory for any downgrade), `value_withheld`, `inputs` (identity status, height
and σ, positional RMSE and basis, provenance), `method` (algorithm and citation) and `limitations`.

| Quality | Meaning |
|---|---|
| `verified` | genuine admitted inputs meeting every provisional gate |
| `indicative` | genuine inputs, a gate not met (σ unknown or > 1.5 m, source-reported height, RMSE unknown or > 1 m, no DTM) |
| `not_verified` | computed, but an input is synthetic / test-fixture or a non-admitted candidate — never real-data evidence |
| `data_blocked` | a required input is missing (no height, no parcel, no window / floor evidence, no footprint held) — no value |
| `unavailable` | coverage absent (no admitted ward / county boundary; a unit with no buildings and no validated inventory) — no value, never zero |

| Rule | Implementation |
|---|---|
| Height σ gate (provisional) | `height_gate`: no assertion / nominal / unusable → data_blocked; σ missing or > 1.5 m, source-reported, conflicting → indicative; σ ≤ 1.5 m → verified |
| DSM ≠ DTM | `TERRAIN_AVAILABLE = dsm_only`; a flat ground plane is assumed and stated; ground elevations are used only with a genuine DTM (`terrain_kind = dtm`) |
| No LoD2 claim | every result states "LoD1 (flat-roof prism)"; a roof description in an assertion does not change that |
| Positional gate (provisional) | `positional_gate`: RMSE ≤ 1 m with a stated basis → 0.1 m resolution, verified; > 1 m → whole metres rounded up from the RMSE, indicative; unknown or without basis → 1 m, indicative; pair uncertainty √(a² + b²) |
| Identity | admitted real (`identity_admission` from a `real_data` run) → verified; synthetic or not admitted → not_verified |
| Empty neighbourhood | no footprint held within 250 m → sunlight data-blocked ("absence of registered buildings is not absence of buildings") |
| County boundary version | chosen **by source**: the ADR-0012 operational baseline `m3.geoboundaries_ken_adm1` (geoBoundaries KEN ADM1, as `ingest_m3` records it), never "the highest version" (which is the OCHA COD-AB cross-check `m3.ocha_codab_ken` when both are loaded). A county without the baseline is **unavailable** with the held sources named — the cross-check is never used in its place. The chosen source, version, provenance and the held sources are in `boundary` and in the envelope `inputs`. A `test_fixture` boundary is used only as what it is (not_verified) |
| Wards | ward level only from held ward boundaries; otherwise county level with "wards unavailable"; boundary `derived` → indicative; test fixture → not_verified; 0 buildings without validated inventory coverage → unavailable (`unknown_not_zero`); a genuine zero only with a validated `building_identity_inventory` coverage record |
| Privacy | data-blocked unless `window_openings` AND `floor_levels` are professionally verified field observations or BIM references; synthetic evidence is ignored; even then no overlooking value is computed (gate only) |
| Never legal | the legal note in every envelope; no field or word states compliance |

### 4.1 Per-product quality (round 3) — each product carries only its own inputs' limitations

Per-building / per-pair / per-point outputs carry `quality_by_input` (identity, height, terrain, positional, parcel,
solar — only the inputs that product uses); `quality` is the worst of these. A collection is never globally blocked:
its quality is the worst among items that carry a value, data_blocked only if none does (`collection_quality`).

| Product | Inputs (and only these) | Today on the M6 candidate geometry |
|---|---|---|
| Solar position | date/time, lat/lon (NOAA / Meeus) | **verified** (in domain) — independent of building data |
| Shadow (per building) | footprint identity, that building's height (+σ), terrain, solar | source height: height **indicative**, identity **not_verified** → overall not_verified, polygon given; nominal: **data_blocked** for that building only |
| Sunlight (per point) | footprints + heights within 250 m, terrain, solar; rule §4.2 | value or **data_blocked for that point** with min/max bounds |
| Separation (per pair) | both footprints' identity and positional RMSE | **not_verified** (identity), positional **indicative**: whole metres (coarser for RMSE > 1 m; unknown → 1 m) |
| Setbacks | registered public parcels (twin DB) + footprints | **data_blocked** (no parcel) |
| Privacy / overlooking | genuine window/opening AND floor-level evidence (field / BIM) | **data_blocked** |
| Surface elevation | M6 terrain (DSM) | **indicative**, `dsm_not_dtm` |
| County indicators | ADM1 baseline boundary `m3.geoboundaries_ken_adm1` (+ M6 manifest counts) | twin assets: unknown ≠ zero; candidate inventory coverage **not_verified** |
| Wards | admitted ward boundaries | **unavailable** (none admitted; ADM3 file never used) — never zero |

Tests show the independent effect of each input (`test_m11_inputs.py`, `test_m11_api.py`): admission → identity labels
only, never values; source height present / absent / nominal → that building's shadow only; σ → height component
only; DSM vs DTM → ground-dependent products only (separation, setbacks, sun unaffected); RMSE → separation and
setbacks only; parcels → setbacks only; window + floor evidence → privacy only (one alone is not enough); county and
ward boundaries → `/wards` only (M6 shadow and separation identical before and after).

### 4.2 Sunlight at a point with obstacles of unknown height (chosen rule)

At each sun-up instant (5–60 min steps): **shaded** if a building with a usable height blocks the ray; else
**undetermined** if the ray towards the sun crosses the footprint of a building without a usable height within the
plausible reach (500 m / tan e) — it could be of any height; else **lit**. Any undetermined instant → the point's value
is withheld (**data_blocked for that point only**) and `direct_sun_hours_bounds` {min: undetermined = shaded, max:
undetermined = lit} are given. With none, the value is computed from the buildings with heights and the height-less
buildings do not affect its quality (they provably cannot change it). Justification: the only conservative statements
possible without a height are the bounds; a height-less footprint that no sun ray crosses is irrelevant, so blocking
the point for it (the round-2 rule) discarded computable results. Consequence on dense real geometry: nearly every
point has a height-less candidate on a low-sun ray, so values are mostly withheld with bounds (§6.4).

## 5. Tests

| File | Covers |
|---|---|
| `twin/tests/test_m11_solar.py` | Julian Day (Meeus Ex. 7.a, J2000, SPA example), Meeus Ex. 25.a solar coordinates, Ex. 28 equation of time, the NREL SPA worked example (zenith 50.11162°, azimuth 194.34024° within 0.0167°), invariants, refraction, determinism, naive-time refusal |
| `twin/tests/test_m11_geometry_shadow.py` | local frame vs published degree lengths, polygon distance / containment / holes, ray entry, shadow length = h / tan e and direction, sweep geometry, shadowed / lit points incl. a DTM receiver, courtyard sunlight, data-blocked sunlight, separation resolution and uncertainty, synthetic / unadmitted labels, parcel distance — on isolated TEST-ONLY boxes |
| `twin/tests/test_m11_quality.py` | quality order, envelope, every gate (σ, terrain, positional, identity, privacy, LoD) |
| `twin/tests/test_m11_api.py` | disposable PostgreSQL + PostGIS: county baseline chosen by source with both versions loaded by `ingest_m3` (synthetic M3 bundle), a cross-check-only county unavailable; 401 on every route, OpenAPI, input validation, 413 bounds (bbox; footprint count — refused, not truncated), empty twin → data_blocked / unavailable, sun, shadow gating (σ, bare number, nominal, unknown, rejected), sunlight blocking, separation resolution, setbacks, privacy (synthetic evidence ignored), wards (county-only scope note, unknown ≠ zero, pagination), read credential cannot write |
| `twin/tests/test_twin_api_residual_hardening.py` | route inventory pin updated: 41 → 49 routes (the 8 urban routes are session routes); unchanged in round 3 (no new route) |
| `twin/tests/test_m11_inputs.py` (round 3) | the independent effect of each input on every product (§4.1); per-building collection never globally blocked; DSM surface sampling and tamper refusal on an ARTIFICIAL terrain output — TEST-ONLY fixtures |
| `twin/tests/test_m11_candidates.py` (round 3) | the M6 reader over an output built by the real builder from the ARTIFICIAL M4 fixture run: per-tile / per-county / height-kind counts equal the manifest; recovered footprints equal the M4 candidate geometry (area, every vertex ≤ 1 cm); hierarchy selection equals a brute force over every leaf; candidate_id identity, source vs nominal heights; per-building shadow / separation labels; hash / build-report mismatch refused |
| `twin/tests/test_m11_api.py` (round 3 additions) | `source=m6_candidates` on shadow / separation / sunlight / setbacks / privacy / status / wards with `input_source` provenance, 413 refusal, 503 when unconfigured, county + ward boundaries change only `/wards`; the sunlight rule §4.2 and the per-building shadow collection on the twin source |

Evidence and exact results: §6.

## 6. Evidence

Evidence area: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/` (log + JUnit + .meta per run; never
overwritten). Developer machine (8 CPU, WSL2, shared by several agents) — never reference-environment evidence.

### 6.1 Test runs

Runner: a copy of the 2026-12-15 twin evidence runner, under the host test lock; `PE_CI_GUARD=1`,
`TWIN_REQUIRE_PG_TESTS=1`; disposable PostgreSQL 14.24 + PostGIS clusters started by `twin/tests/conftest.py`.

| Run | Command (cwd `twin/`) | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|
| **round 3 `m11-r1`** (`~/.local/share/pe-evidence/2026-12-16-r3/m11/`) | `flock … pytest -p pytest_pe_guard tests/test_m11_solar.py tests/test_m11_quality.py tests/test_m11_geometry_shadow.py tests/test_m11_inputs.py tests/test_m11_candidates.py tests/test_m11_api.py tests/test_twin_api_residual_hardening.py` (`PE_CI_GUARD=1 TWIN_REQUIRE_PG_TESTS=1`; disposable PostgreSQL 14.24 + PostGIS 3.2.0) | 0 | 102 / 102 / 0 / 0 (pe-guard: 0 skipped, 0 deselected) | 350 s |
| `m11-final-r4` (accepted run, after the baseline-selection fix) | same file list as r3 | 0 | 78 / 78 / 0 / 0 (pe-guard: 0 skipped) | 150 s |
| `m11-final-r3` (superseded) | `pytest -p pytest_pe_guard tests/test_m11_solar.py tests/test_m11_quality.py tests/test_m11_geometry_shadow.py tests/test_m11_api.py tests/test_twin_api_residual_hardening.py` | 0 | 77 / 77 / 0 / 0 (pe-guard: 0 skipped) | 164 s |
| `m11-unit-r1`, `m11-r2` (history) | unit files; unit + API files | 1, 1 | 38/36/2/0; 51/50/1/0 — three test-expectation defects (a time that was not solar noon, two wording checks), fixed in the tests; no product change | 2 s, 75 s |
| `m11-real-counties-r4` | §6.2 (baseline asserted) | 0 | 1 / 1 / 0 / 0 | 13 s |
| `m11-real-counties-r2` (superseded) | §6.2 | 0 | 1 / 1 / 0 / 0 | 15 s |

Files: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/<run>.log`, `.junit.xml`, `.meta`.

### 6.2 Real county geography (disposable database)

`~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/test_m11_real_counties.py` (not a repository suite — the data is not in a CI checkout), run as
`m11-real-counties-r4` (facts `m11-real-counties-facts-r4.json`; `r2` before the baseline fix; `r1` failed: its 1.2 km² bbox was refused with 413 by the API's 1 km² bound — the test, not the
product, was corrected). Facts: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/m11-real-counties-facts.json`.

- The accepted M3 bundle (`bundle_sha256` 05efc86b…34fa; geoBoundaries ADM1 + OCHA cross-check, ADR-0012 baseline,
  internal engineering use) ingested with `ingest_m3` into a fresh disposable database at migration head 0027 in 3.2 s:
  1 country + 47 counties, 94 boundary versions (all `derived`), 0 wards, 0 building assets.
- `/v1/urban/wards` → level **county**, scope note "wards unavailable: no admitted ward boundary is held — county level
  only", overall **unavailable**, 47 units; Mombasa KE-28, Nairobi KE-30, Nakuru KE-31 each **unavailable**,
  `zero_status = unknown_not_zero`, indicators withheld (never 0), reasons: boundary `derived` + no building held and
  inventory not validated. Since r4 each of the three is measured with the ADR-0012 baseline boundary
  (`m3.geoboundaries_ken_adm1`), with the OCHA cross-check listed under `held_sources` and not used. (r2 used the
  highest version — the OCHA cross-check; corrected.)
- `/v1/urban/status` → wards best possible quality **unavailable** ("no admitted ward boundary; county level only").
- `/v1/urban/shadow` (Nairobi CBD, 0.44 km²) → **data_blocked**, no features; `/v1/urban/sunlight` → **data_blocked**,
  direct-sun value withheld, astronomical sun-above-horizon 12.167 h on 2026-12-16.

### 6.3 Real footprint geometry (read-only file computation, no database)

`python -m PE.twin.urban.realdata ~/.local/share/pe-m5-identity/b12d2391/sample-120k --county nairobi
--bbox 36.815,-1.290,36.825,-1.280 --at 2026-12-16T09:00:00Z --date 2026-12-16 --out …` →
`~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/realdata-nairobi-cbd-final.json` (+ `.log`; an identical earlier run of the same code path:
`realdata-nairobi-cbd-try.json`). Input: the M4 real-data sample `m4run-315a9a014dfc261d+sample-c4d530ac34c0`
(run-manifest SHA-256 cf8d086a…6e29); all 5 files read re-hashed and equal to the manifest. No database; no geometry
written.

| Analysis | Result on REAL third-party footprints (M4 candidates, NOT admitted) |
|---|---|
| Buildings | 216 candidates in the bbox; 0 with a height assertion (the sample holds no source height at all), 0 with σ, 0 with positional RMSE, 0 admitted |
| Separation (≤ 20 m) | 653 pairs, all **not_verified** (identity not admitted) and reported to the whole metre (RMSE not assessed); 315 pairs touch or overlap — overlapping multi-source candidates, not buildings |
| Shadow at 2026-12-16 09:00 UTC | sun azimuth 163.24°, apparent elevation 66.93°; 216 / 216 **data_blocked** (no height; DSM ≠ DTM and not-admitted also recorded) |
| Direct-sun hours at the bbox centre | **data_blocked** — 45 / 45 buildings within 250 m without a usable height; sun above horizon 12.167 h |

This is engineering evidence that the gates and labels behave as specified on real geometry; it is **not** accuracy or
validation evidence, and the footprint sources' licensing / internal-use decision (D-4) remains open.

### 6.4 Round 3: the complete M6 candidate geometry (read-only files, no database)

Runner: `python -m PE.twin.urban.realdata {tiles|census} …` under the host lock; evidence
`~/.local/share/pe-evidence/2026-12-16-r3/m11/m11-real-{nairobi,mombasa,nakuru,census}-r1.{json,log,meta}` (aggregates,
SHA-256 digests, no geometry written — D-4). Input: tileset manifest SHA-256 ddeffce9…0ecd (equal to the build report),
M4 execution `m4run-315a9a014dfc261d-20261127T110745Z`; terrain `terrain-v2-ellipsoidal-s804e651c`. Instant
2026-12-16T09:00Z, day 2026-12-16. **Processing evidence only, never accuracy validation.**

Whole run (`census`, 31 s, peak RSS 244 MB): every one of the 7,326 leaf tiles read and verified; candidates per county
Mombasa **481,293** / Nairobi **1,552,454** / Nakuru **2,530,113** = 4,563,860, **equal to the manifest** (per county,
leaf tiles and height kinds too); distinct building_refs = candidates (no duplicate); height_kind
`source_reported` **1,018** (Nairobi 984, Mombasa 20, Nakuru 14), `nominal_height_unknown` 4,562,842. Shadow of every
source-height building at the instant: **1,018 / 1,018 computed**, height component indicative, overall not_verified
(identity); shadow length median 6.37 m (0.42–63.88 m).

| Area (≈ 1 km²) | Leaf tiles read / candidates in them / meeting bbox | Heights used (source) / nominal never used | Separation ≤ 20 m | Shadow | Sunlight points | DSM (25 samples) |
|---|---|---|---|---|---|---|
| Nairobi 36.9010,-1.3150,36.9100,-1.3060 | 12 / 8,139 / 2,933 | 385 (8–15 m) / 2,548 | 24,187 pairs, all not_verified, 1 m resolution; median 9 m; 3,875 touching / overlapping | 385 polygons (height indicative, overall not_verified); 2,548 data_blocked per building; collection not_verified | 35: 12 inside a footprint, 23 withheld by §4.2 (bounds median 0.33–10.5 h); 0 computed | indicative; 1,622–1,632 m (H); h − H median −16.2 m |
| Mombasa 39.663,-4.050,39.672,-4.041 | 11 / 6,289 / 4,138 | 9 (16–51 m) / 4,129 | 48,018 pairs, not_verified, 1 m; median 10 m; 5,821 touching | 9 polygons; 4,129 data_blocked | 34: 16 inside, 18 withheld; 0 computed | indicative; 0–28 m; h − H median −29.0 m |
| Nakuru 36.175,-0.236,36.184,-0.227 | 8 / 5,364 / 2,072 | 3 (6–15 m) / 2,069 | 14,629 pairs, not_verified, 1 m; median 8 m; 1,783 touching | 3 polygons; 2,069 data_blocked | 28: 1 inside, 27 withheld; 0 computed | indicative; 2,021–2,113 m; h − H median −14.1 m |

In every area: solar position **verified**; setbacks **data_blocked** (no parcel); privacy **data_blocked**; 0
admitted identities, 0 σ, 0 RMSE. Overlapping multi-source candidates make many separation distances 0 — a property
of unadmitted candidates. h − H is the geoid undulation plus pixel-vs-bilinear sampling differences (a consistency
check, not an accuracy figure). Sunlight points within 250 m of the bbox edge may miss casters outside the area read.

## 7. Limitations

- Round 3 real data: candidate geometry only (no admitted identity) → at best `not_verified`; 1,018 heights, all
  unverified source statements with no σ; footprints as drawn in M6 (float32, 5 mm merge, collinear drop); positional
  RMSE not assessed → separation in whole metres; D-4: internal engineering use only, no geometry in evidence.
- Sunlight: with the conservative rule (§4.2) dense real areas give bounds rather than values, because almost every
  point has a candidate of unknown height on some low-sun ray.
- DSM used only as a surface model; no DTM → flat ground for shadows / sunlight; GLO-30 vertical accuracy not assessed.
- County candidate inventory coverage is manifest counts by the M4 county partition — not a census, completeness not
  validated; wards unavailable.
- No compliance statement of any kind (statutory, planning, setback, right-to-light).

- (Round 2, superseded for the M6 source) on the 120k sample no height exists, so shadow / sunlight were blocked
  there. M6's 3 m nominal height is a drawing convention, not a height, and is never used.
- Separation on real geometry is not metre-level (RMSE not assessed) and not verified (identities not admitted). The M4
  candidate set contains overlapping candidates from several sources; touching / overlapping pairs (distance 0) are a
  property of unadmitted candidates, not of buildings.
- Flat ground plane: no bare-earth DTM exists. Terrain slope, a terrain horizon and vegetation are not modelled.
- LoD1 prisms only: no roofs, eaves, balconies or parapets.
- The solar model is NOAA-class (~1 arc-minute); UT is used for TT; no parallax; standard-atmosphere refraction.
- Sunlight considers casters within 250 m only; shadows longer than 1,000 m are truncated and flagged; the sun below
  1° gives no drawn shadow.
- The local tangent frame is valid for the bounded extents only (< ~1.5 cm/km at |lat| ≤ 5°).
- Ward indicators count what the twin holds — not a census — and need admitted ward boundaries, which do not exist.
  The ADM3 file is not authorised and is not used.
- Privacy / overlooking: the evidence gate only; no analysis is implemented.
- The gates σ ≤ 1.5 m and RMSE ≤ 1 m are provisional engineering gates (02 §7.4), not Owner-approved thresholds.
- No map layer was added; P-07 / P-08 NOT RUN — neither re-measured nor claimed for M11 Core.
