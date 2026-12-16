# 25 — M11 Urban Planning and Living-Conditions Intelligence (M11 Core)

> **Status (2026-12-16): M11 Core IMPLEMENTED (engineering), NOT ACCEPTED as a milestone.** The geometric analyses,
> their quality / label contract and the twin API routes exist and are tested on disposable PostgreSQL with synthetic,
> clearly labelled fixtures. On real data every sunlight / shadow output is **DATA-BLOCKED** (no building height
> assertion exists — only M6's nominal 3 m drawing height, which is never used), every separation is **NOT VERIFIED**
> (no admitted identity; positional RMSE not assessed), ward indicators are **UNAVAILABLE** (no admitted ward boundary)
> and privacy / overlooking is **DATA-BLOCKED** (no window / floor evidence). Nothing here is a statutory or legal
> determination.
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
| Footprint geometry | M4 real-data **sample** `pe-m5-identity/b12d2391/sample-120k` (361,439 candidates, 28/28 hashes verified; engineering use only, never production identities; licensing D-4 open) and candidate geometry inside the M6 tiles | usable only for a read-only engineering computation (§6.3) |
| Building heights | **none measured, no σ**; M6 draws a nominal 3 m; ~1,018 unverified source heights in the full run, **0 in the sample** | sunlight / shadow **data-blocked** (a nominal height is never used); with a source height and no σ the result would be indicative |
| Footprint positional RMSE | **not assessed** (no independent reference sample) | separation never metre-level: whole metres, indicative (and not_verified while identities are not admitted) |
| Terrain | GLO-30 **DSM** only; DTM UNAVAILABLE (FABDEM not permitted) | flat local ground plane; every shadow / sunlight result capped at indicative; the DSM is never used as bare earth |
| Roof geometry | none | LoD1 prisms only; no LoD2 claim |
| Parcels | none authorised | setbacks **data-blocked** |
| Ward boundaries | geoBoundaries ADM3 file on disk, **not authorised, not admitted, no loader** — not used | ward indicators **unavailable** |
| County boundaries | geoBoundaries ADM1 via the accepted M3 bundle (ADR-0012 baseline, internal engineering use) — loadable into a disposable DB with `ingest_m3` | county-level answer possible; with 0 admitted buildings every county is "unknown, not zero" |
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
| `GET /v1/urban/privacy?wsp_id` | the overlooking evidence gate only |

Map layer: **none added in this increment** (the standing twin holds no input that would draw anything but a
data-blocked state). P-07 / P-08 are therefore unaffected by M11 Core; no performance claim is made.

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

## 5. Tests

| File | Covers |
|---|---|
| `twin/tests/test_m11_solar.py` | Julian Day (Meeus Ex. 7.a, J2000, SPA example), Meeus Ex. 25.a solar coordinates, Ex. 28 equation of time, the NREL SPA worked example (zenith 50.11162°, azimuth 194.34024° within 0.0167°), invariants, refraction, determinism, naive-time refusal |
| `twin/tests/test_m11_geometry_shadow.py` | local frame vs published degree lengths, polygon distance / containment / holes, ray entry, shadow length = h / tan e and direction, sweep geometry, shadowed / lit points incl. a DTM receiver, courtyard sunlight, data-blocked sunlight, separation resolution and uncertainty, synthetic / unadmitted labels, parcel distance — on isolated TEST-ONLY boxes |
| `twin/tests/test_m11_quality.py` | quality order, envelope, every gate (σ, terrain, positional, identity, privacy, LoD) |
| `twin/tests/test_m11_api.py` | disposable PostgreSQL + PostGIS: county baseline chosen by source with both versions loaded by `ingest_m3` (synthetic M3 bundle), a cross-check-only county unavailable; 401 on every route, OpenAPI, input validation, 413 bounds (bbox; footprint count — refused, not truncated), empty twin → data_blocked / unavailable, sun, shadow gating (σ, bare number, nominal, unknown, rejected), sunlight blocking, separation resolution, setbacks, privacy (synthetic evidence ignored), wards (county-only scope note, unknown ≠ zero, pagination), read credential cannot write |
| `twin/tests/test_twin_api_residual_hardening.py` | route inventory pin updated: 41 → 49 routes (the 8 urban routes are session routes) |

Evidence and exact results: §6.

## 6. Evidence

Evidence area: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/m11-core/` (log + JUnit + .meta per run; never
overwritten). Developer machine (8 CPU, WSL2, shared by several agents) — never reference-environment evidence.

### 6.1 Test runs

Runner: a copy of the 2026-12-15 twin evidence runner, under the host test lock; `PE_CI_GUARD=1`,
`TWIN_REQUIRE_PG_TESTS=1`; disposable PostgreSQL 14.24 + PostGIS clusters started by `twin/tests/conftest.py`.

| Run | Command (cwd `twin/`) | Exit | Collected / passed / failed / skipped | Duration |
|---|---|---|---|---|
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

## 7. Limitations

- Nothing on real data reaches `verified` or even `indicative` for shadow / sunlight today: no height assertion exists.
  M6's 3 m nominal height is a drawing convention, not a height, and is never used.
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
- No map layer was added; P-07 / P-08 are neither re-measured nor claimed for M11 Core.
