# 05 — Performance, capacity and data-quality specification

> **Every target in this document is a PROPOSED requirement, except where its Status column says otherwise.** When
> the document was written none had been measured against the county-wide twin, because the twin did not exist.
>
> - **2026-12-03 — the Project Owner approved P-07, P-08 and P-09 as the initial M6 performance acceptance targets**
>   (thresholds, profiles and sample sizes exactly as tabled in §3.2; none was changed). P-10 stays an exploratory
>   engineering target and is **not** an acceptance gate. Their first measurements are in
>   [14 §11.6](14-m6-3d-twin-baseline.md); the measurements after the hardening of 2026-12-04 (tile format /3; the
>   thresholds, profiles and sample sizes untouched) are in [14 §12.5](14-m6-3d-twin-baseline.md) — P-07 and P-08
>   are still missed as measured on the one LC-like machine, P-09 is within its target.
> - Status column values: `PROPOSED / NOT MEASURED`, or `MEASURED` with an evidence path.
> - The only measured figures in the repository are AOI-scale and synthetic-data benchmarks in
>   `dev/bench/RESULTS.md`. They are quoted as **feasibility context**, not as evidence of
>   meeting these targets.
> - No benchmark was executed in Milestone 1.

## 1. Reference environments

### 1.1 Clients

| Profile | CPU | RAM | GPU | Display | Browser | Network |
|---|---|---|---|---|---|---|
| **LC** — lower-capability | 4 cores | 8 GB | Integrated | 1366×768 | Current stable Chromium | 10 Mbps down / 2 Mbps up, 100 ms RTT, 1% loss |
| **SC** — standard | 6 cores | 16 GB | Modern integrated or mid-range discrete | 1920×1080 | Current stable Chromium | 50 Mbps down, 40 ms RTT, loss 0% |

The upload bandwidth for SC is not specified in the brief and is set to 10 Mbps (provisional).

These are reference test profiles. They are not claims about all users' devices or about production
networks.

Network shaping uses `tc netem` on the client host. `tc` is already a CI prerequisite
(`ci/README.md`), and `dev/bench` has a `network_emulation` harness. Chromium CPU throttling must
not be used as a substitute for real 4-core hardware in LC runs.

### 1.2 Server reference environment (SRV-REF)

- One staging deployment on fixed, documented hardware.
- Proposed starting size:
  - API / tile host: 8 vCPU, 32 GB.
  - PostGIS: 8 vCPU, 32 GB, NVMe.
- Same region as the client host. The RTT is injected by netem, not by geography.
- Exact SKUs are recorded with each result.
- Results from a developer laptop are labelled `DEV`. They are never used for acceptance.

### 1.3 Representative datasets (must exist before measurement)

| ID | Content | Volume |
|---|---|---|
| RD-1 | Admin boundaries, all levels | 3 counties |
| RD-2 | County-wide building footprints (M4 inventory, or the largest candidate source before M4) | Estimated 1.5–4 M polygons (see §5) |
| RD-3 | LoD1 3D Tiles of RD-2 | Same count |
| RD-4 | DEM COG over the processing extent | Estimated ≤ 2 GB |
| RD-5 | One InSAR generation per county (real or explicitly synthetic, labelled) | Per §5 |

Query workloads sample request locations by stratified random sampling across urban, peri-urban and
rural strata in all three counties. They are not sampled only in dense CBD areas.

## 2. Measurement protocol (applies to all rows)

**Page-load and interaction metrics:**

- At least **100 observations per profile per scenario**.
- Each observation runs in a fresh browser profile, with the cache state stated (cold or warm).
- Collected with Playwright (already used: `ci/test-e2e.sh`, `InSAR-Final-main/frontend/scripts/*.mjs`)
  plus `PerformanceObserver` marks.
- Percentiles are nearest-rank.
- Report n, P50, P75, P95, P99 and the 95% bootstrap CI of the target percentile.

**API and tile load metrics:**

- Open-model load at a fixed arrival rate, with an open-model tool chosen in M2.
- The existing `dev/bench` harness may be extended for this.
- **5-minute warm-up** (discarded), then **≥ 10 minutes steady state**.
- At least 3 repetitions on separate days.
- Report each run, and the worst run against the threshold.
- Latency is measured **at the client**. The server time from `Server-Timing` is recorded
  separately.
- Error rate must be ≤ 0.1% in the steady state. Otherwise the run fails regardless of latency.

**Acceptance:**

- The target percentile must be ≤ threshold in **every** repetition.
- A miss in any repetition is a fail.
- Rows are not averaged across runs to pass.

**Recording:** results are committed under `dev/bench/results/twin/<milestone>/`, together with the
environment manifest, the dataset generation ID and the git SHA.

## 3. Performance budgets

### 3.1 API and tile service

Columns, in brief order: metric (with measurement point) → target → workload and volume →
environment → sample → aggregation → procedure → acceptance → status.

| ID | Area | Metric (measurement point) | Target | Workload & data volume | Env | Sample | Aggregation | Procedure | Acceptance | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| P-01 | Indexed spatial query | Client-observed latency of `GET /identify` (point) and `GET /features?bbox` | P95 ≤ 250 ms; P99 ≤ 750 ms | RD-1 + RD-2 loaded. Bbox ≤ 1 km². Response ≤ 1,000 features and ≤ 1 MB gzip (larger → 413 / pagination). Mix: 70% point, 30% bbox | SRV-REF, client co-located, no netem | ≥ 10 min steady state × 3 runs | Nearest-rank percentiles per run | §2 open model at 25 req/s | Each run P95 ≤ 250 and P99 ≤ 750 ms; errors ≤ 0.1% | PROPOSED / NOT MEASURED |
| P-02 | Spatial API concurrency | Sustained throughput and latency | 50 concurrent virtual users and 25 req/s sustained, while P-01 latency holds | As P-01; 50 VUs with think time 2 s (exponential) | SRV-REF | ≥ 10 min × 3 | — | Closed-model run with 50 VUs, plus an open-model run at 25 req/s | P-01 thresholds met; no queue growth (InSAR-style admission rejections ≤ 0.1%) | PROPOSED / NOT MEASURED |
| P-03 | Common API operations | Latency of authenticated and unauthenticated reads (asset detail, history, coverage report, provenance) | P95 ≤ 300 ms; P99 ≤ 800 ms | Per-asset payload ≤ 200 KB. Authenticated calls include Weespas introspection (measured today at P95 12.8 ms, c1 — `dev/bench/RESULTS.md:306`) | SRV-REF | ≥ 10 min × 3 | Nearest-rank | §2 | Each run meets both percentiles | PROPOSED / NOT MEASURED |
| P-04 | Warm tile response | Client TTFB + download per tile, cache hit | P95 ≤ 500 ms | Random z10–z16 tiles over all three counties from RD-2 MVT and RD-4 raster tiles; 70% vector / 30% raster | SRV-REF, LC network shaping | ≥ 10,000 tile requests × 3 runs | Nearest-rank | Pre-warm the cache with the identical tile list, then replay | P95 ≤ 500 ms every run | PROPOSED / NOT MEASURED |
| P-05 | Cold tile response | As P-04, cache disabled / first request | P95 ≤ 1,500 ms | As P-04, tiles generated on demand from PostGIS / COG | SRV-REF, LC network | ≥ 2,000 unique tiles × 3 | Nearest-rank | Purge cache; unique tile list | P95 ≤ 1,500 ms every run | PROPOSED / NOT MEASURED |

**Feasibility notes:**

- The existing AOI-scale API measured P95 198 ms at 30 rps for ordinary routes and P95 150 ms for
  InSAR geospatial at 25 rps (`dev/bench/RESULTS.md:676,692`). That was on a developer machine,
  with synthetic data, at AOI scale.
- This suggests P-01 to P-03 are plausible with indexed PostGIS. It is **not** evidence that they
  will be met.
- The current InSAR `/buildings` route scans DuckDB without an R-tree (`main.py:1118`). It would not
  be expected to meet P-01 at county scale without the PostGIS / index work in M2.

### 3.2 Client

| ID | Area | Metric (measurement point) | Target | Workload | Env | Sample | Aggregation | Procedure | Acceptance | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| P-06 | Initial usable 2D map | Navigation start → basemap rendered **and** primary features (boundaries + buildings at z14) painted **and** first click returns identify result (`twin:2d-usable` mark) | P75 ≤ 3 s; P95 ≤ 5 s | Cold cache; start view at z14 over 1 of 9 stratified locations (3 per county); JS bundle as shipped | LC and SC, separately | ≥ 100 per profile | Nearest-rank | Playwright, fresh profile per run | **Both** profiles meet P75 and P95 | PROPOSED / NOT MEASURED |
| P-07 | Initial useful 3D scene | Navigation → terrain + LoD1 buildings in view visible and pickable (`twin:3d-usable`) | P75 ≤ 5 s; P95 ≤ 8 s | Representative 3D viewport (§4) | LC and SC | ≥ 100 per profile | Nearest-rank | As P-06 | Both profiles | **APPROVED** by the Project Owner 2026-12-03 as an initial M6 acceptance target (was PROPOSED). MEASURED on an LC-like machine, not on the reference environment: [14 §11.6](14-m6-3d-twin-baseline.md) (2026-12-03) and [14 §12.5](14-m6-3d-twin-baseline.md) (2026-12-04, current) |
| P-08 | 3D rendering | Frame time during a scripted 60 s camera path (orbit + 2 fly-tos + zoom) | Median ≥ 30 FPS **and** P95 frame time ≤ 33.3 ms | Representative 3D viewport (§4) | LC and SC | ≥ 20 runs per profile (≥ 30,000 frames) | Frame-time percentiles from `requestAnimationFrame` deltas; first 5 s excluded | Scripted path, identical across runs | Both conditions on LC | **APPROVED** by the Project Owner 2026-12-03 as an initial M6 acceptance target (was PROPOSED). MEASURED on an LC-like machine, not on the reference environment: [14 §11.6](14-m6-3d-twin-baseline.md) (2026-12-03) and [14 §12.5](14-m6-3d-twin-baseline.md) (2026-12-04, current) |
| P-09 | Browser memory | Peak tab memory during P-08 path + 5 selections | ≤ 1.5 GB | Representative 3D viewport (§4) | LC | ≥ 20 runs | Max per run; report P95 of maxima | `performance.measureUserAgentSpecificMemory()` + CDP process memory | P95 of run peaks ≤ 1.5 GB | **APPROVED** by the Project Owner 2026-12-03 as an initial M6 acceptance target (was PROPOSED). MEASURED on an LC-like machine, not on the reference environment: [14 §11.6](14-m6-3d-twin-baseline.md) (2026-12-03) and [14 §12.5](14-m6-3d-twin-baseline.md) (2026-12-04, current) |

The brief does not set an interaction-latency target for selection. One is proposed:

| ID | Area | Metric | Target | Workload | Env | Sample | Aggregation | Procedure | Acceptance | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| P-10 | Selection response | Click → highlight + detail panel populated | P95 ≤ 500 ms | 3D workload | LC | ≥ 200 clicks | Nearest-rank | Scripted clicks on random visible buildings | P95 ≤ 500 ms | PROPOSED — **exploratory, not an M6 acceptance gate** (owner, 2026-12-03). Exploratory measurements: [14 §11.6](14-m6-3d-twin-baseline.md) (2026-12-03) and [14 §12.5](14-m6-3d-twin-baseline.md) (2026-12-04; the selection finding of the first is closed in 14 §12.1) |

### 3.3 Pipeline, storage and availability

| ID | Area | Metric | Target | Workload | Env | Sample | Aggregation | Procedure | Acceptance | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| P-11 | Ingestion capacity | Sustained throughput of the full pipeline (ingest → validate → publish) ÷ forecast peak daily ingestion volume | ≥ 2.0× | Forecast peak day (§5.3), e.g. one InSAR frame update + one building-source release + evidence uploads | Production-equivalent workers | 3 full runs | Minimum ratio across runs | Replay a recorded or synthetic peak-day manifest | min ratio ≥ 2.0 | PROPOSED / NOT MEASURED |
| P-12 | Storage headroom | (provisioned − projected 12-month demand) ÷ provisioned | ≥ 30% | §5 forecast | Capacity model + actual usage | Monthly | — | Compare monthly usage to forecast; re-forecast quarterly | ≥ 30% at every monthly check | PROPOSED / NOT MEASURED |
| P-13 | Availability | Successful synthetic probe fraction per calendar month, for `twin-api` identify, tiles and the auth path | ≥ 99.5% (≈ 3 h 39 min downtime per 30-day month) | Probe every 60 s from outside the host (extend `ops/monitoring/probe.py`) | Production | All probes in month | Ratio | Planned maintenance counted as downtime unless announced ≥ 72 h ahead (provisional) | ≥ 99.5% | PROPOSED / NOT MEASURED |

**Feasibility of P-13:** today there are no containers, no redundancy and a single-machine
deployment ([01 §2.5](01-current-state-audit.md#25-deployment-infrastructure-and-operations)).
99.5% needs at least automated restart, a tested restore and off-host probes. The DR work in
`docs/production-readiness/` is the starting point. This is a design target for M16.

## 4. Representative 3D workload

| Parameter | Value (provisional) |
|---|---|
| Viewport | Full browser window at profile resolution (1366×768 LC; 1920×1080 SC), device pixel ratio 1 |
| Location set | 3 per county: dense core (e.g. Nairobi CBD / Mombasa Island / Nakuru town), peri-urban, rural/escarpment |
| Camera | Pitch 60°, altitude ≈ 800 m above terrain |
| Visible buildings | 20,000 LoD1 prisms (dense case) and 5,000 (peri-urban); LoD2 ≤ 500 where available |
| Terrain | GLO-30 DSM mesh, hillshade raster overlay |
| Overlays | 1 thematic colouring (e.g. InSAR velocity class), selection highlight, labels on |
| Excluded | Vegetation instancing, shadows (separate scenario if introduced) |

## 5. Capacity and scalability estimates

**ESTIMATES.** The inputs are approximate public figures that were **NOT VERIFIED** in M1. They must
be re-baselined once RD-2 exists.

### 5.1 Geography and assets

| Quantity | Estimate | Basis / assumption |
|---|---|---|
| County land area | Nairobi ≈ 700 km², Mombasa ≈ 220 km² (land), Nakuru ≈ 7,500 km² | Commonly cited figures (NOT VERIFIED); to be computed from RD-1 |
| Hydrological processing extent | ≈ 2–4× county area for Nairobi and Nakuru | Upstream catchments (Athi / Nairobi river, Rift lakes basins) — to be computed from HydroBASINS |
| Buildings (three counties) | 1.5–4 M | Microsoft Kenya set ≈ 14.7 M for all Kenya (DS-BLD-005) scaled by the three counties' census population share (~16%, NOT VERIFIED); urban density uncertainty widens the range |
| Building parts / dwellings | Unknown; dwellings may be ≫ buildings in Nairobi multi-storey areas | Only from submissions (DS-BLD-009) |
| Road segments | 10⁵–10⁶ | OSM-scale estimate |
| Services / POIs | 10⁵ | Overture + OSM estimate |

### 5.2 Storage (12-month projection)

| Store | Estimate | Assumptions |
|---|---|---|
| PostGIS `twin` | 20–60 GB | 4 M buildings × ~3 geometry versions × ~2 KB, + assertions, xrefs, indexes ×2 |
| GeoParquet releases | 5–20 GB per release set; keep last 6 | Per-source snapshots |
| DEM / land cover COGs | ≤ 10 GB | 30 m and 10 m over the processing extent |
| InSAR (HyP3 products + MintPy outputs) | 0.2–1 TB / year | ~4–8 track/frame stacks × ~60–90 pairs/yr × 0.3–1 GB per product (NOT VERIFIED). The HyP3 14-day expiry forces archive on receipt |
| 3D Tiles LoD1 | 3–15 GB per build | 1–4 KB per building glTF + metadata |
| Vector / raster tile caches | 50–200 GB | Depends on pre-seed depth |
| Evidence (photos, PDFs) | 0.1–1 TB / year | 3,000–30,000 inspections × 10–20 photos × 3 MB (assumption) |
| Backups | ≈ 2× PostGIS + evidence + catalogue (not raw re-downloadable public data) | Extends `ops/backup` |

### 5.3 Processing and concurrency

| Scenario | Assumption |
|---|---|
| Peak ingestion day | 1 county-wide building-source release (≈ 4 M features) + 1 InSAR frame update + ≤ 1,000 evidence uploads |
| County-wide footprint matching | DuckDB batch over GeoParquet on one 16-vCPU worker; target ≤ 6 h per full re-match (provisional, NOT MEASURED) |
| Concurrency scenarios | Baseline 50 VUs / 25 req/s (P-02); launch event ×4 (200 VUs / 100 req/s) as a stretch scenario, not an acceptance target until demand data exists |

### 5.4 Scaling options and trade-offs

| Option | Gain | Cost / trade-off |
|---|---|---|
| Vertical PostGIS scaling | Simplest; covers the estimates above | Single point of failure until a replica exists |
| Read replica | Read scaling, failover | Weespas authority refuses standbys (`weespas/core/database.py` `StandbyDatabaseRefused`); the twin must route writes and authz to the primary |
| Pre-generated PMTiles for static layers | Removes DB load for tiles | Freshness lag; rebuild cost |
| CDN in front of tiles | Low-latency warm tiles in Kenya | External dependency, cost |
| Horizontal workers (Celery queues) | Ingestion throughput | Redis broker becomes critical |

### 5.5 Retention and archival

| Data class | Online | Archive | Delete |
|---|---|---|---|
| Raw public downloads | 90 days | Not required (re-downloadable), keep manifest and checksums | after 90 days |
| HyP3 products, MintPy stacks | Current + previous generation | Cold storage indefinitely (non-reproducible after 14-day HyP3 expiry) | never without decision |
| Published generations | Last 6 | All manifests forever | data beyond 6 to cold |
| Asset history (bi-temporal) | Forever | — | never (personal attributes excepted, see 06) |
| Personal data / evidence | Per [06 §5](06-security-privacy-governance.md#5-retention-and-deletion) | — | per policy |

## 6. Data-quality specification

All thresholds are **PROVISIONAL**. They are confirmed or revised once the first representative
reference sample exists. Different dataset categories have different metrics; no single accuracy
threshold is applied across them.

### 6.1 Building footprints (M4)

**Reference sample:**

- ≥ **300 independently reviewed buildings per county** (≥ 900 total).
- Stratified urban / peri-urban / rural, with a minimum of 75 per stratum where the stratum exists.
- Sampled by random H3 res 9 cells within each stratum. Every structure in a sampled cell is
  digitised, which makes recall measurable.

**Reviewers:**

- Two reviewers digitise independently from imagery that is newer than, and independent of, the
  source.
- Disagreements go to a third reviewer.
- The VHR imagery source is DS-RS-006. It is currently **UNAVAILABLE**, which is risk R-03.

**Precision:** with n = 300 per county, a 95% Wilson interval half-width is ≈ ±3.4 percentage points
at p = 0.90.

| Metric | Definition | Provisional threshold |
|---|---|---|
| Precision | matched candidate ÷ all candidate polygons in sampled cells (match = IoU ≥ 0.5) | ≥ 0.90 urban; ≥ 0.85 peri-urban / rural |
| Recall (completeness) | matched reference ÷ all reference buildings | ≥ 0.85 urban; ≥ 0.75 rural |
| False-positive rate | 1 − precision, reported by stratum | — |
| Duplicate rate | candidate pairs with IoU ≥ 0.5 representing one structure ÷ candidates | ≤ 1.0% |
| Positional accuracy | centroid offset to reference (m) | median ≤ 2 m; P90 ≤ 5 m |
| Shape agreement | IoU of matched pairs | median ≥ 0.6 |
| Merge errors | candidate polygons covering ≥ 2 reference buildings ÷ candidates | ≤ 3% urban (informal-settlement merging is a known ML failure mode) |

### 6.2 Building matching / identity (M5)

| Metric | Method | Provisional threshold |
|---|---|---|
| Auto-merge precision | Labelled pairs from the review queue + reference sample; ≥ 500 pairs per county | ≥ 0.97 |
| Match recall | Same set | ≥ 0.90 |
| Review-queue rate | Pairs in 0.5–0.85 band ÷ total | Reported; ≤ 10% target for operability |
| ID stability | Fraction of `wsp:` IDs unchanged across two consecutive source releases for unchanged structures | ≥ 0.99 |

### 6.3 Heights and floors (M4 / M6)

| Metric | Method | Provisional threshold |
|---|---|---|
| Height MAE / RMSE | vs surveyed or photogrammetric reference (≥ 100 buildings per county, stratified by height class) | MAE ≤ 3 m for `dsm_minus_dtm` / model heights to be labelled "estimated"; otherwise "indicative" |
| σ calibration | Fraction of reference within ±1σ | 0.60–0.75 |
| Floor-count accuracy | Exact match rate vs field reference | Shown as fact only if source is survey / professional; ML-derived floors not displayed |

### 6.4 Boundaries (M2)

| Metric | Threshold |
|---|---|
| Child-in-parent containment | ≥ 99.5% area |
| Gaps / overlaps between siblings | ≤ 0.1% of parent area |
| Inter-source discrepancy | Reported (km² and %) per county; no threshold — informational |
| Source traceability | 100% of boundary rows with `source_id` + `source_version` |

### 6.5 Rasters (M3)

| Metric | Threshold |
|---|---|
| Declared vs actual resolution | Exact (metadata check) |
| Nodata fraction inside processing extent | ≤ 1% DEM; ≤ 5% land cover; reported per county |
| DEM vertical accuracy | Reported vs GNSS / survey benchmarks where obtainable (none in hand — R-03) |
| CRS / grid alignment | 0 misaligned tiles (automated check) |

### 6.6 InSAR (M7)

Builds on existing gates: ≥ 24 epochs (`_verify_prejoin.py`), coherence + `trend_r2` defensibility
(`postprocess.py:927`).

| Metric | Threshold |
|---|---|
| Epoch count per stack | ≥ 24 (existing) |
| Max temporal gap | ≤ 36 days (provisional) else flagged |
| Fraction of buildings with measured (gated) pixel | Reported per ward; never hidden |
| Velocity σ | Reported per building (existing `velocity_sigma_mm_yr`) |
| Closure / unwrapping residual | Existing `closure_rms_rad` reported; threshold set in M7 |
| External validation | vs GNSS or levelling where available; **no source identified** — reported as `NOT VALIDATED` |

**Status note — 2026-12-04 (M7 engineering; the table above is unchanged).** Implemented in
`InSAR-Final-main/backend/scripts/quality.py` and documented in `InSAR-Final-main/docs/DATASETS.md` §15:

| Metric | Implementation status (2026-12-04) |
|---|---|
| Epoch count per stack ≥ 24 | Enforced before a join (`_verify_prejoin`, `join_insar`, every stack), in the manifest validator, and at the twin publication boundary. Tested on synthetic stacks |
| Max temporal gap ≤ 36 days (provisional) | Flagged in the manifest, `datasets status`, `GET /health/dataset`, the bundle header and the sidebar; never a refusal, never concealed |
| Measured fraction per ward | `python -m scripts.quality report --wards …`: per-ward fractions; buildings in no ward and wards without buildings are reported |
| Velocity σ | Kept per building, summarised in the report, exposed by `GET /buildings/summaries` |
| Closure / unwrapping residual | `closure_rms_rad` kept and reported. **The threshold is NOT set**: the MVP's interferogram network is a sequential chain (no triplets), so no real closure value exists to justify one. A configurable threshold (`INSAR_CLOSURE_RMS_MAX_RAD`) is implemented; final threshold validation is deferred to the real-data phase. "threshold set in M7" above is therefore open |
| External validation | Mechanism implemented (GNSS / levelling reference file, operator-given radius and tolerance). No reference data exists: status `NOT VALIDATED` |
| Freshness (provisional 90 days, 02 §4.4 `freshness`) | Reported by status, API, sidebar and summaries; the twin refuses to activate a stale satellite-derived AOI without an explicit override |

Everything above was exercised with synthetic rasters and contract fixtures. That is not evidence of
real-world county-scale quality: large-scale acquisition, processing and real-data validation are
**NOT RUN — DEFERRED BY OWNER**.

### 6.7 Flood and landslide (M8 / M9)

| Metric | Threshold |
|---|---|
| Model grid resolution | Declared; urban pluvial ≤ 10 m preferred, ≥ 30 m labelled "regional" |
| Flood extent skill | Critical Success Index vs independently mapped event extents (e.g. Sentinel-1 flood maps of a documented event) ≥ 0.5 (provisional) |
| Landslide susceptibility | ROC AUC vs held-out inventory ≥ 0.75 (provisional); inventory itself a gap (DS-LS-004) |
| Scenario labelling | 100% of outputs with return period / scenario and date |

### 6.8 Infrastructure (M10)

| Metric | Threshold |
|---|---|
| Positional accuracy | RMSE per class vs reference sample (≥ 50 per class per county): roads ≤ 5 m; point facilities ≤ 25 m (provisional) |
| Attribute completeness | Class, owner/operator, source date ≥ 95% |
| Sensitivity class assigned | 100% (06) |

### 6.9 Inspection evidence (M13)

| Metric | Threshold |
|---|---|
| Required-field completeness | 100% (asset `wsp_id`, inspector, credential ref, date, method, findings, evidence files) |
| Evidence integrity | 100% files with SHA-256 recorded at upload |
| Credential verified before `professionally_verified` | 100% |
| Location consistency | Photo GPS (if present) within 100 m of asset, else flagged |

### 6.10 Freshness

| Layer | Freshness SLA (provisional) → `outdated` |
|---|---|
| Building inventory | > 12 months since source release check |
| InSAR | > 90 days since last epoch in an active stack |
| Rainfall | > 2 days |
| Services / commerce | > 6 months unconfirmed |
| Boundaries | On notice of re-delimitation |

*Note 2026-12-15 (M10).* This table has no row for infrastructure (roads, bridges, dams, utilities, facilities): its
freshness target is **not defined** and is an Owner decision ([23 §11](23-m10-critical-infrastructure.md)). Until it
is, the M10 quality report states infrastructure freshness as NOT VERIFIED. The §6.8 infrastructure thresholds
remain provisional engineering targets, not Owner-approved acceptance thresholds, and positional accuracy cannot be
reported as PASS without the independent reference sample §6.8 requires.
