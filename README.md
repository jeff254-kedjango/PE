# PE — Weespas platform monorepo

Four services that share one set of rails (identity, geo, payments) to attack two
Kenyan problems: **buildings that collapse without warning**, and **small sellers who
can't get discovered**.

The through-line is proximity. InSAR knows which ground is moving; Weespas knows who
lives and sells on it. Commerce turns that same geo-graph into a marketplace where a
seller is found because they are *next door* — no following required, no cold-start tax.

> **Status: active development, MVP+.** Servers run locally on one machine across several
> ports. Nothing here is production-deployed. Documents in this repo are the source of
> truth for design decisions; those marked **(locked)** were settled in design sessions
> and should not be re-litigated without cause.

---

## The four platforms

| Directory | What it is | Stack |
|---|---|---|
| `InSAR-Final-main/` | Subsidence & collapse-risk **producer**. Reads Sentinel-1 satellite radar, scores every building, serves a read-only risk API + map UI. | Python, DuckDB, MapLibre |
| `weespas/` | The **front door**. Owns identity, roles, listings, the verification badge, and structural-flag intake. Calls InSAR; InSAR never calls it. | FastAPI, Postgres, Celery |
| `commerce/` | Neighbour **commerce** — shops, POS, inventory, social listings, proximity feed, boost/reach economy. Own database. | FastAPI, Postgres + PostGIS |
| `mobility/` | Realtime **ride dispatch** — bargain-before-dispatch, live GPS, driver state machine. Earliest stage of the four. | FastAPI, Redis |
| `weespas-frontend/` | Shared React frontend for Weespas + commerce (`/trade`, `/trade/sell`). | React, TypeScript, Vite |

Supporting directories: `dev/` (per-service local run scripts), `deploy/` (gateway config
and production env templates), `uploads/` (runtime media mount point), `twin/` (the digital-twin
spatial-core database: migrations, readiness checks and the InSAR publication boundary — no server;
`docs/insar-city-digital-twin/08-m2-spatial-foundation.md`).

### Why services, not modules

Rides and neighbour-commerce share geo + payment + identity rails and almost nothing else.
They have opposite latency, failure, and settlement profiles — sub-second matching with a
stranded rider as the failure cost, versus request/response where a stale stock count is
the failure cost. Splitting them keeps high-velocity dispatch traffic from ever being
bottlenecked by, or freezing, the heavy InSAR data pipelines.

---

## The core idea: two sensors, fused

InSAR sees the **ground move** but is blind to **construction quality** — bad concrete,
missing rebar, illegal extra floors — which is the dominant reason Nairobi buildings
collapse. So the system fuses satellite motion with a human **structural flag** recorded
by a certified engineer or authority inside Weespas:

```
engineer records flag → Weespas exports it → InSAR reads + re-scores (debounced)
                                           → building's collapse score and tier update
```

The fusion is deliberately **one-directional in risk**:

- An `UNSAFE` flag **raises** a risk floor regardless of measured motion.
- Absence of a flag **never lowers** risk.
- A `CLEARED` flag damps risk, but decays over two years and can **never** silence an
  accelerating mover.

That last constraint is the anti-corruption control: "clear the flag" is exactly where
bribery would attack, so it is the most constrained path in the system.

---

## Documentation

Read these before changing behaviour in the areas they cover.

| Document | Covers |
|---|---|
| `work_flow.md` | How the whole system runs end to end; every process, port, and local run command. **Start here.** |
| `weespas_trade_architecture.md` | The trading layer (mobility + commerce): dispatch, bargain state machine, settlement, the §8 social-marketplace requirement. |
| `commercial_model.md` | Business model and phasing. |
| `billing_architecture.md` | The no-wallet / zero-float settlement rule. |
| `SECURITY.md` | Cross-service trust boundary, data-API access control, shipped controls. |
| `analysis_one.md` … `analysis_three.md` | Design analyses feeding the above. |
| `docs/insar-city-digital-twin/` | County-wide digital twin architecture package (Milestone 1): current-state audit, target architecture, data catalogue, specifications, ADRs. **Proposed, not implemented.** |
| `docs/insar-city-digital-twin/09-m3-environmental-acceptance.md` | M3 environmental and geographic foundation: acceptance decision, evidence and limitations |
| `docs/insar-city-digital-twin/geospatial-data-quality-framework.md` | Weespas Geospatial Data Quality Framework (initial, provisional edition) |

---

## M3 — environmental and geographic foundation (digital twin)

**Status: technical ACCEPTED WITH LIMITATIONS (2026-11-24; every gate PASS or owner-approved limitation — `09-m3-environmental-acceptance.md` §F).**
**External distribution: NOT CLEARED — pending the owner's legal review.**

### Scope

Nairobi, Nakuru and Mombasa. The M3 layers are:

- county boundaries;
- HydroBASINS Level-12 catchments and HydroRIVERS reaches;
- corrected processing extents;
- the Copernicus GLO-30 surface model and its slope;
- ESA WorldCover 2021;
- SoilGrids 2.0 at its native 250 m grid;
- CHIRPS v3 monthly rainfall, 1981.01–2026.10.

Rasters stay files (COG, static STAC). The twin database (PostGIS) holds:

- boundaries, catchments, rivers and extents;
- a register of every raster file;
- coverage states and provenance.

Code and commands: `dev/m3qa/README.md`.

### Boundaries

- **geoBoundaries Kenya ADM1** is the operational baseline and supplies the operational county codes.
- **OCHA COD-AB Kenya ADM1** is kept as an independent cross-check. Both sources and their own identifiers are
  retained, and the codes are not interchangeable.
- **Processing extents** cover the union of both county geometries plus every upstream HydroBASINS L12 catchment,
  buffered 2 km on the ground (owner-approved tolerance ±1 m).
- **Neither source is a legally authoritative surveyed or cadastral boundary** (ADR-0012).

### Licensing

The owner has authorised internal engineering and private database integration of the acquired sources. That
authorisation is **not** legal approval, and it does not allow publication, customer export or commercial
redistribution. Every source's licence status is recorded:

- `docs/insar-city-digital-twin/03-data-source-catalogue.md` §M3;
- `data_source.internal_use`, `distribution_clearance` and `legal_review` in the database.

The legal review (ADR-0008) is **pending**. Notable terms:

- **HydroSHEDS:** no stand-alone redistribution; distribution only inside derivative works under an end-user
  licence; indemnity.
- **Copernicus DEM:** custom ESA licence with mandatory notices; its identification with GLO-30 Public is still open.
- **geoBoundaries:** licence known only from the aggregator's declaration.

### Known limitations — read before using these layers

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

### Data quality and fitness for purpose

The **Weespas Geospatial Data Quality Framework** (provisional, informed by ISO 19157-1:2023 and ISO 19131:2022;
no conformity is claimed) defines:

- how quality is measured, evidenced and disclosed;
- how each threshold's authority is recorded;
- how technical readiness is kept separate from legal distribution clearance.

M3 acceptance means technical correctness for **regional environmental context**. **Every downstream product (M4
onwards) must establish its own fitness for purpose and its own thresholds.** M3 thresholds do not carry over
automatically.

### Future work that must not be overlooked

- Survey / GNSS control for DEM vertical accuracy.
- An authoritative boundary source (ADR-0012).
- Completion of the legal review (ADR-0008).
- Field validation of the soil estimates.
- A local stream network for urban drainage.
- Product specifications (ISO 19131) and customer quality declarations.
- Temporal update requirements.

Full register: framework §10.

---

## Engineering rules

These are enforced on every change in this repo:

1. **O(1) or better.** No N+1 queries, no unbounded scans. Batch and index.
2. **Security is paramount.** Fail-closed boot guards, no cross-tenant existence leaks,
   least-privilege scopes. Flag or fix security bugs even when out of scope.
3. **No dead code.** If it isn't reachable, it doesn't get committed.
4. **Robust error handling**, clarity, and efficiency over cleverness.
5. **Small chunks.** This codebase is large; big-bang changes introduce bugs.
6. **Perfection over speed.**
7. **Measure before theorizing.** Reproduce → capture the real failure → *then* form one
   theory. No guess-and-rerun.

### A worked example of rule 2

`POST /sellers/me/stock/bulk-csv` is all-or-nothing on *validation* — a malformed row
returns 422 naming the offending line before any listing is mutated. But listing IDs the
caller does not own are **skipped, not rejected**, and reported only as an anonymised
`skipped_count`. Raising on them would confirm "this ID exists under another seller",
turning the endpoint into a cross-tenant existence oracle. The distinction is deliberate.

---

## Security posture

- **Asymmetric stateless auth.** Weespas holds the RS256 signing keypair; commerce holds
  only the public half — it can verify weespas-minted tokens but can never forge one.
- **Fail-closed boot guard.** A service configured for production refuses to start
  without its key material. "Forgot the key" is a crash, not a silent downgrade.
- **Service-to-service** calls use a shared secret in `X-Service-Secret`, compared with
  `hmac.compare_digest`, and fail *closed* when unset.
- **Cross-service bridges fail open on outage** (degraded data, never a 5xx) but fail
  closed on misconfiguration. These are different failure classes and are treated as such.

**Never committed:** real `.env` files, `*.pem` / `*.key` material, database dumps
(`backup_*.sql`), user-uploaded media, or InSAR raster data. Only `.env.example`
templates with placeholder values are tracked — they are the documented contract.
If you clone this, copy each `.env.example` to `.env` and fill it in; see `work_flow.md`
for the required values.

---

## Running locally

Every service has a launcher in `dev/`, and `work_flow.md` documents the exact ports and
the order to start things in. Each backend has its own `requirements.txt` and expects its
own virtualenv; the frontend is a standard Vite app.

Test suites (all must be green before a change lands). CI runs every one of them on real
PostgreSQL + PostGIS and Redis, with no skips. The same commands run locally (`ci/README.md`):

```bash
ci/verify.sh pr                            # the whole PR gate, exactly as CI runs it
ci/test-backend.sh weespas                 # one suite: weespas | weespas-postgres | commerce | insar | mobility
ci/test-frontend.sh weespas-frontend       # tsc, lint ratchet, vitest, production build + CSP check
ci/test-e2e.sh pr                          # Playwright against a throwaway full stack
ci/security.sh                             # secrets, dependency advisories, static analysis, config
```

---

## License

Proprietary. All rights reserved.
