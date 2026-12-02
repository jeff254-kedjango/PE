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

## Status (2026-11-30)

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
- `hyp3_pipeline.py`, `osl_fetch_hyp3.py` — order and pull interferograms.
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
| `GET /risk-summary` | AOI-level threat counts |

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
A React + TypeScript app (`frontend/src/`) renders footprints as data-driven
extrusions over an offline PMTiles basemap:

- `RiskMap.tsx` — MapLibre GL + deck.gl polygon/extrusion layer.
- `ThreatSidebar.tsx` — worst-first building list, confidence pills, WATCH toggle.
- `TimeSlider.tsx` — scrub/play the deformation story over ~24 months.
- `TopBar.tsx` — AOI picker and legend.

At idle the map paints the **composite-risk percentile** (green → red). Pressing
play switches to the **velocity story**; the legend switches with it.

---

## Areas of interest

Five neighborhoods are configured for Sentinel-1 InSAR processing. **The active dataset is currently
synthetic for all five** (`docs/DATASETS.md` §8): no real observation is being served.

- **Huruma**, Nairobi (informal settlement)
- **South C**, Nairobi
- **Kileleshwa**, Nairobi
- **Kilimani**, Nairobi
- **Mombasa** Old Town / Kilindini (coastal subsidence)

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
  src/components/        RiskMap, ThreatSidebar, TimeSlider, TopBar
  src/lib/               data bundle + AOI hooks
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
ci/test-backend.sh insar               # from the repository root: seeds + publishes a synthetic generation, then pytest (≥ 478 tests)
ci/test-frontend.sh insar-frontend     # vitest (≥ 49 tests), tsc, production build
```

The backend suite checks scoring invariants and the defensibility gate. CI fails on any
skipped test that is not listed in `ci/skip-allowlist.txt` (none is listed for InSAR). After
seeding, `cd backend && pytest` works for a quick local run.
