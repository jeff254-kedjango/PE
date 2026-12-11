# InSAR-Final — Building-Subsidence Threat Monitor (Nairobi)

A satellite-radar (InSAR) monitoring system that surfaces buildings at risk of
ground-movement-driven structural distress across five Nairobi/Mombasa
neighborhoods. It fuses Sentinel-1 InSAR deformation velocities with soil class,
riparian/shoreline distance, building height/load, and an angular-distortion
(differential-settlement) term into a single, explainable **collapse score** and
an absolute **danger tier** — then ranks the worst buildings first for a human
reviewer.

> **Honest framing.** Per-building InSAR in dense, informal settlements is noisy
> (decorrelation on iron-sheet roofs, sub-pixel buildings, construction churn).
> The system classifies **threat to occupants** (act now / soon / later), not
> data quality, and it gates every classification behind a coherence + linear-
> trend defensibility test. It is a screening/triage tool to direct inspection,
> **not** a predictive collapse model — that needs construction-quality data the
> radar cannot see.

## Status (2026-12-04, M7 engineering)

**What is real, what is synthetic, what has been demonstrated** (correction D1 of the current-state audit,
`docs/insar-city-digital-twin/01-current-state-audit.md` §6 — dated 2026-12-04):

| | State |
|---|---|
| **Demonstrated** | A working real-data MVP: Sentinel-1 stacks ordered through ASF HyP3, inverted with MintPy and joined to building footprints, shown publicly on real locations (Kilimani, South C, Huruma, Kilindini Harbour / Mombasa). Its record is in this repository: the truthfulness audit verified against the live database of 2026-06 (`docs/Ref_One.md`: "subsidence velocities are genuine Sentinel-1 InSAR"), the per-area reference points, tracks and processing notes in `backend/scripts/aois.py`, the OpenSARLab runbook, and the provenance record of that time (`backend/data/provenance_bak_20260605.json`). |
| **Real, in this repository today** | The pipeline, scoring, dataset-generation lifecycle, API and map code that produced it; and the county frame plan for Nairobi, Mombasa and Nakuru, built from real ASF catalogue metadata (`docs/COUNTY_FRAME_PLAN.md`). |
| **Synthetic** | The dataset this repository builds and serves by default (`python -m scripts.seed_synthetic --publish`, CI): generated demonstration data for the areas of interest (`docs/DATASETS.md` §8). The MVP's MintPy products and footprints are large, git-ignored artifacts and are not in the repository, so no committed generation carries measured lineage. A synthetic generation is labelled synthetic in its manifest, the API, the map and every export — it is never called real. |
| **Not run** | County-wide Sentinel-1 download, processing and real-data validation for the three counties: **NOT RUN — DEFERRED BY OWNER** until after the engineering milestones. |

| Area | State (2026-12-04) |
|---|---|
| County frame and coverage planning (Nairobi, Mombasa, Nakuru; real county and ward boundaries) | **Implemented and run on real catalogue metadata** — `scripts/frame_plan.py`, `scripts/counties.py`, `docs/COUNTY_FRAME_PLAN.md`. Planning only: nothing was ordered or processed |
| County orchestration (stacks → tiles → the existing chain; dry run, resumable) | **Implemented, exercised with stubbed tools** — `scripts/county_pipeline.py`. Stacks that need two scenes per epoch (Nakuru ascending 130) are ordered as one HyP3 job per along-track slice and epoch pair, and the slices of a tile on a slice seam are mosaicked at the clip stage (`scripts/hyp3_pipeline.py`, `scripts/mosaic_slices.py`) — **exercised with synthetic scenes, a HyP3 stand-in and synthetic rasters only**; a real two-slice order and mosaic were NOT RUN |
| Pipeline driver (`hyp3_pipeline.py`: order → clip → reproject → MintPy → gates → join) | **Stages wired to the existing scripts** (D4). MintPy, GDAL, h5py and an Earthdata login are not part of the locked test environment: there the stages run against stubs and small synthetic rasters |
| Quality gates (≥ 24 epochs, 36-day gap flag, per-ward measured fraction, σ, closure residual, freshness, external validation) | **Implemented and tested on synthetic fixtures** — `scripts/quality.py`. External validation is `NOT VALIDATED` (no GNSS / levelling reference exists); the closure threshold is not set |
| Building summaries keyed by the permanent identity `wsp_id` | **Implemented** — `scripts/building_summaries.py`, `GET /buildings/summaries`; unlinked buildings are `unresolved`, unmeasured ones `unobserved` |
| Read-only risk API, dataset generations, session-authority checks, map UI | **Implemented and verified** (`ci/test-backend.sh insar`, `ci/test-frontend.sh insar-frontend`) |

A check that passes on synthetic fixtures shows that the mechanism works. It is not evidence of real-world,
county-scale quality.

### Status record of 2026-11-30 (kept for history)

| Area | State |
|---|---|
| Read-only risk API, dataset generations, session-authority checks, map UI | **Implemented and verified** (`ci/test-backend.sh insar`, floor 478; `ci/test-frontend.sh insar-frontend`, floor 49) |
| Active dataset | **synthetic** for all five areas of interest (`docs/DATASETS.md` §8); no real observation is served |
| Real InSAR pipeline (HyP3 → MintPy → join) | implemented as build-time scripts; producing a real, validated generation for the counties is **M7** (not started) |
| Identity-review workbench of the twin (`?view=identity`) | **Implemented and verified** (`ci/test-twin-e2e.sh`); it talks to the twin API |
| Rainfall context | reads TAMSAT 3.1 / NASA GPM IMERG V07B (not CHIRPS); not used in scoring |

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** For InSAR this
covers two things:
- the per-building score's agreement with field-verified ground movement;
- the listing ↔ building and building ↔ permanent-identity links.

A structural flag is engineer-contributed data. When the Weespas data-contribution platform exists (ADR-0014), flags
and field observations will arrive through it rather than through a fixed export.

---

## Screenshots

| Idle risk map | Velocity story (time slider) |
|---|---|
| ![Idle risk map](screenshots/kil.png) | ![Velocity story](screenshots/ed.png) |

| Drift Map  | Building detail + confidence |
|---|---|
| ![Threat sidebar](screenshots/sx.png) | ![Building detail](screenshots/b.png) |

| WATCH / mixed-signal cohort | AOI overview |
|---|---|
| ![WATCH cohort](screenshots/lm.png) | ![AOI overview](screenshots/ed.png) |


---

## How the system works

### 1. Data acquisition (build-time only)
Sentinel-1 SAR scenes are searched with `asf_search`, interferograms are
processed on ASF **HyP3**, and stacks are time-series-inverted with **MintPy**.
This happens offline, ahead of any demo — the running app never contacts the
satellite data sources. At runtime it reaches only Weespas: session introspection for every
signed-in request, and optional usage telemetry (`WEESPAS_TELEMETRY_URL`).

```
asf_search  →  HyP3 (interferograms)  →  MintPy (time-series velocity)
            →  reproject / clip to common grid  →  GeoParquet  →  DuckDB
```

Key pipeline scripts (`backend/scripts/`):
- `aois.py` — area-of-interest definitions (bbox, tracks, anchor flags).
- `frame_plan.py`, `counties.py`, `county_pipeline.py` — county-scale planning and orchestration (M7): which
  Sentinel-1 tracks see which county and ward, how often and with which gaps (from ASF catalogue metadata and the
  county / ward boundaries); the county stack and tile configuration; and the resumable driver of the chain per stack
  and tile (`docs/COUNTY_FRAME_PLAN.md`).
- `hyp3_pipeline.py`, `osl_fetch_hyp3.py` — order and pull interferograms; `hyp3_pipeline process` then drives clip →
  reproject → MintPy → pre-join gates → join through the scripts below. Ordering and downloading need an Earthdata
  login; discovery does not. MintPy can run on this host (its conda env) or on OpenSARLab.
- `quality.py` — the quality gates and the quality report of a generation (≥ 24 epochs, temporal gaps, per-ward
  measured fraction, σ, closure residual, freshness, external validation).
- `building_summaries.py`, `building_references.py` — building summaries keyed by the permanent identity `wsp_id`,
  resolved through the twin's identity registry.
- `mintpy_run.py` — time-series inversion and velocity estimation.
- `reproject_hyp3.py`, `clip_to_common_grid.py` — align ASC/DESC stacks to one grid.
- `decompose.py` — decompose ascending+descending into vertical / east-west motion.
- `fetch_gacos.py` — GACOS atmospheric correction.
- `fetch_env_context.py` — soil, shoreline, riparian, reclaimed-land context; the rainfall-anomaly series reads the
  validated TAMSAT 3.1 or NASA GPM IMERG V07B monthly crops of the PE rainfall data root (`dev/rainfall/`, ADR-0013;
  one provider per series, `INSAR_RAINFALL_PROVIDER`, default `tamsat`). "Validated" is checked, not assumed: a crop
  is read only while a passing validation recorded in the rainfall manifest names its current SHA-256 — a crop that
  was never validated, failed validation, or was re-made since is skipped. It no longer downloads CHIRPS. The production
  join (`join_insar.py`) leaves `rainfall_anom_mm` NULL rather than fabricate it: rainfall is **not** an input of
  the collapse score.
- `open_buildings_footprints.py`, `osm_footprints.py` — building footprints.
- `join_insar.py`, `postprocess.py` — join InSAR pixels to buildings, score them.
- `seed_synthetic.py` — generate a plausible synthetic dataset for a dry run.

### 2. Scoring (the collapse score)
For each building the pipeline computes a **movement-dominant composite score**
and an absolute **danger tier**. Inputs and guards:

- **Deformation velocity** (mm/yr), de-meaned per AOI to remove common-mode /
  atmospheric drift.
- **Defensibility gate** — a pixel is only trusted if coherence (γ) is high
  **and** the displacement is a genuine linear trend (`trend_r2`). High-γ but
  non-linear pixels are surfaced as **WATCH**, not buried.
- **Angular distortion / tilt** — a velocity-gradient term across each footprint
  (differential settlement is what actually cracks structures). This is
  **escalate-only**: InSAR can't resolve true building-scale tilt, so it can
  raise a flag but never lowers a score.
- **Environmental context** — soil class, distance to river/shoreline,
  reclaimed-land flag.
- **Load proxy** — building height (imputed safely when unknown) and footprint.
- **Confidence-scaled shear** — uncertain pixels contribute less.

Output tiers map to occupant action: **Act now / Soon / Later / Watch /
Insufficient evidence**. See `docs/risk_model.md` and `docs/Ref_One.md`.

### 3. API (FastAPI + DuckDB)
A single read-only FastAPI process (`backend/app/main.py`) serves the **active dataset generation**
(`backend/data/active.json` → `backend/data/generations/<id>/demo.duckdb`; `docs/DATASETS.md`):

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness check |
| `GET /health/dataset` | The active generation and its validation state |
| `GET /health/authority` | Whether the Weespas session authority is reachable |
| `GET /aois` | List areas of interest |
| `GET /aoi/{code}/bundle` | Pre-baked binary bundle for fast frontend load |
| `GET /buildings` | Buildings in a bbox |
| `GET /buildings/at-date` | Building states at a given date (time slider) |
| `GET /buildings/{id}/timeseries` | Per-building displacement time series |
| `GET /buildings/summaries` | Building summaries keyed by `wsp_id` (null + `unresolved` when the twin did not link the building), with the real measurement state: `measured`, `simulated` or `unobserved` — an unobserved building is never stable. East-west drift only for a validated ascending + descending decomposition |
| `GET /risk-summary` | AOI-level threat counts (`n_unmeasured` is counted apart, never as stable) |

`GET /health/dataset` also reports, per area, the quality status of the served generation: epochs per stack against
the 24-epoch gate, temporal gaps flagged against the provisional 36-day limit, freshness against the provisional
90-day limit (`stale_aois`), and external validation (`NOT VALIDATED`). The same facts travel in every bundle header
(`dataset.quality`); the sidebar shows them, and labels a measured dataset older than the limit *stale*, not *live*.

**Permanent building identity (M5.2 Workstream 2; implemented here, not yet run against a twin).** `building_id`
is a row index of one AOI in one dataset generation — a reference to a building, never an identity. From
`backend/`: `python -m scripts.building_references export --out BUNDLE.json` writes one reference per building of
the active generation (`insar:<aoi>:building:<id>` + a point inside its footprint, mode 0600); the twin's worker
resolves it; `… apply RESULT.json` writes `backend/data/identity/<generation_id>.json` (linked buildings only —
unresolved, ambiguous and conflicting ones get no identity; a result of another generation is refused). Sealed
generations and the binary bundle are untouched. After a restart `/buildings`, `/buildings/at-date` and
`/buildings/{id}/timeseries` carry an additive `wsp_id` (null when not linked) and `/health/dataset` reports
`identity_links`. Every new generation needs a new export and apply.

Every data endpoint requires a Weespas-issued RS256 telemetry token (verified with the public key
`INSAR_JWT_PUBLIC_KEY` / `INSAR_JWT_PUBLIC_KEY_PATH`, scope `insar_telemetry`), and the session behind it is
checked with Weespas on every request (`POST /internal/auth/introspect`, `INSAR_WEESPAS_URL` +
`INSAR_WEESPAS_INTROSPECTION_SECRET`; root `SECURITY.md` §11.12). Without a key, a development run serves the
data endpoints unauthenticated; with `INSAR_ENV=production` the app refuses to start without one.

### 4. Frontend (MapLibre + deck.gl)
A React + TypeScript app (`frontend/src/`). There is one geospatial screen, the
**city workspace** (`components/workspace/`): a single MapLibre + deck.gl scene in
which the twin's terrain and 3D buildings and the offline PMTiles basemap (roads,
water, vegetation) are the city, and the InSAR study areas are layers of it, drawn
on the same terrain.

- `workspace/CityWorkspace.tsx` — the screen: cities, the layer panel, the
  collapsible detail cards, the small-screen sheet, 2D/3D, fullscreen.
- `workspace/WorkspaceMap.tsx` — the WebGL scene (terrain, basemap style, the
  twin's building tiles, the analysis layers handed in).
- `workspace/useInsarLayers.ts` — the study area as deck.gl layers: footprints
  as data-driven extrusions, the time series, watch cohort, block summary, shops.
- `workspace/LayerPanel.tsx` + `lib/workspace/layers.ts` — every layer with its
  legend, source and its availability *here*; a dataset PE does not have is
  listed with what is missing and cannot be switched on.
- `ThreatSidebar.tsx` — the analysis panels (study-area summary, legend of the
  reading shown, the selected building's analysis, data provenance).
- `identity/IdentityWorkbench.tsx` — the staff identity-review tool (`?view=identity`).

The study area is coloured by the reading chosen in the layer panel: the
**screening rank** within the area (green → red) by default, or the measured
**vertical velocity** / **east-west drift** month by month (pressing play shows
the velocity story); the legend follows.

---

## Areas of interest

Five neighborhoods are configured for Sentinel-1 InSAR processing — the areas of the demonstrated real-data MVP
(Status, above). **The dataset this repository builds by default is synthetic for all five** (`docs/DATASETS.md` §8):
it is labelled synthetic everywhere and no real observation is served from it. Scores exist only for the buildings
of the generation being served, and a building without a coherent InSAR pixel is shown as *no data*, never as
stable.

- **Huruma**, Nairobi (informal settlement)
- **South C**, Nairobi
- **Kileleshwa**, Nairobi
- **Kilimani**, Nairobi
- **Mombasa** Old Town / Kilindini (coastal subsidence)

**County expansion (M7).** Nairobi, Mombasa and Nakuru counties are planned from their real county and ward
boundaries — they are not these five areas renamed. `docs/COUNTY_FRAME_PLAN.md` holds the frame plan: per county the
relevant ascending and descending tracks, their footprints, overlaps and gaps, per-ward coverage, epochs, cadence and
gaps, and what the existing chain needs. It is a plan from catalogue metadata: nothing was downloaded or processed.

---

## Repository layout

```
backend/
  app/main.py            FastAPI service (read-only DuckDB)
  scripts/               InSAR pipeline + scoring + env-context fetchers
  tests/                 pytest suite (invariants + scoring)
  data/                  schema + provenance (large data dirs are git-ignored)
  requirements.txt
  ARCHITECTURE_*.md      design notes
frontend/
  src/components/        workspace/ (the city workspace), ThreatSidebar, identity/, twin3d/, ui/
  src/lib/               data bundle + AOI hooks, twin3d/ (tile stream), workspace/ (layers, map style)
  public/tiles/          PMTiles basemap (git-ignored)
docs/                    risk_model, plans, runbooks
screenshots/             README images
```

> **Note on data.** The large InSAR / geospatial artifacts (HyP3 work dirs,
> MintPy stacks, raw downloads, `demo.duckdb`, parquet) are **not** committed —
> they are regenerable from the pipeline and exceed GitHub's file limits. See
> `.gitignore`.

---

## Quickstart

```bash
# 1. Backend — seed a synthetic dataset and serve the API
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m scripts.seed_synthetic --publish        # synthetic demo generation, activated (docs/DATASETS.md)
uvicorn app.main:app --port 8002                  # or: ../../dev/insar-backend.sh (8000 is Weespas)

# 2. Frontend
cd ../frontend
npm install
npm run dev                                      # http://localhost:5173
```

The UI boots on a flat dark canvas without a basemap. To install an offline
PMTiles extract covering the AOIs:

```bash
cd frontend
npm run fetch:pmtiles        # installs pmtiles CLI locally, writes public/tiles/nairobi.pmtiles
```

### Running the real InSAR pipeline
The pipeline scripts in `backend/scripts/` produce GeoParquet with the same
schema as the seeder, so the DuckDB schema (`backend/scripts/init_db.sql`) and
the app load identically whether the data is synthetic or real. Pipeline output becomes a
**validated candidate** generation, not the served one: activate it with
`python -m scripts.datasets activate <id>` and restart the API (`docs/DATASETS.md`). See
`docs/opensarlab_runbook.md` and `docs/insar_alignment_plan.md`.

```bash
cd backend
python -m scripts.hyp3_pipeline plan --aoi huruma                          # discover scenes (no login needed)
python -m scripts.hyp3_pipeline submit --aoi huruma --watch                # order + download (Earthdata login)
python -m scripts.hyp3_pipeline process --aoi huruma --track ASCENDING/57  # clip → reproject → MintPy → gates → join
python -m scripts.hyp3_pipeline process --aoi huruma --dry-run             # the commands only
python -m scripts.quality report --out quality.json                        # quality report of the active generation
python -m scripts.building_summaries export --out summaries.json           # summaries keyed by wsp_id
```

`process` ends in a validated **candidate**; it fails — naming the stage and what it needs — where MintPy, GDAL,
h5py or the HyP3 products are missing, and it never falls back to synthetic data. County scale:
`python -m scripts.frame_plan` and `python -m scripts.county_pipeline` (`docs/COUNTY_FRAME_PLAN.md`).

---

## Tech stack

| Layer | Choice |
|---|---|
| Basemap | MapLibre GL JS + PMTiles (fully offline) |
| 3D viz | deck.gl polygon/extrusion over MapLibre |
| Backend | FastAPI (single process) |
| Store | DuckDB + `spatial` extension + GeoParquet |
| Pipeline | `asf_search` → HyP3 → MintPy → GACOS, build-time only |
| Frontend | React + TypeScript + Vite + Tailwind |

PostGIS is the right answer at city scale; for this laptop-scale MVP, DuckDB
files ship with zero install.

---

## Tests

```bash
ci/test-backend.sh insar               # from the repository root: seeds + publishes a synthetic generation, then pytest
ci/test-frontend.sh insar-frontend     # vitest, tsc, production build
# minimum executed-test counts ("floors") of both: ci/baselines/test-floors.json
```

The backend suite checks scoring invariants and the defensibility gate, and — since M7 — the frame planner, the
county orchestration, the pipeline stages, the quality gates, the generation lifecycle through the real join (on
small synthetic rasters), the building summaries and the statements of this README (`tests/test_frame_plan.py`,
`test_county_pipeline.py`, `test_hyp3_pipeline_stages.py`, `test_quality_gates.py`, `test_generation_lifecycle.py`,
`test_building_summaries.py`, `test_doc_claims.py`). Those fixtures are synthetic: they verify mechanisms, not
real-world quality. CI fails on any
skipped test that is not listed in `ci/skip-allowlist.txt` (none is listed for InSAR). After
seeding, `cd backend && pytest` works for a quick local run.
