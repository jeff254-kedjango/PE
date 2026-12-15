# PE — the Weespas platform

PE is building **a geospatial intelligence platform for Kenyan cities**, starting with the complete administrative
territories of Nairobi, Mombasa and Nakuru counties. It addresses two problems: **buildings that collapse without
warning**, and **small sellers who cannot get discovered**.

The through-line is proximity:
- **InSAR** knows which ground is moving — where it has a measurement.
- **Weespas** knows who lives and sells on it.
- **Commerce** turns the same geo-graph into a marketplace where a seller is found because they are *next door*.
- **The digital twin** gives every building a permanent identity and every layer its provenance, so that all of this
  rests on traceable evidence.

> **Status (2026-12-01): software engineering phase.** One implementation trajectory continues after the
> selection of 2026-12-01; what both earlier trajectories produced is reconciled, claim by claim, in the
> [engineering acceptance register](docs/insar-city-digital-twin/engineering-acceptance-register.md) §1. Everything runs locally on one machine; nothing is
> production-deployed. This README is the authoritative project overview. Each application's own README has that
> application's status. Documents marked **(locked)** were settled in design sessions and are not re-litigated
> without cause.

---

## Platforms and applications

| Application | What it does | Stack | Status | README |
|---|---|---|---|---|
| **Weespas** (`weespas/`) | The front door. Identity, sessions and roles; listings and media; structural-flag intake from engineers and authorities; billing; notifications. **The session authority** for every other service. Will become the **adaptive data-contribution platform** (below) | FastAPI, PostgreSQL, Celery + Redis, Python 3.12 | implemented; contribution platform planned | [`weespas/README.md`](weespas/README.md) |
| **InSAR** (`InSAR-Final-main/`) | Subsidence and collapse-risk producer: Sentinel-1 radar → per-building risk for the buildings of the dataset generation it serves (today five 2 km areas; a building without a measured pixel is reported as unobserved, never as stable — corrected 2026-12-04, audit D8), a read-only risk API and a map UI; county frame planning for Nairobi, Mombasa and Nakuru (M7, plan only); also hosts the twin web client (identity-review workbench) | Python, DuckDB, MapLibre + deck.gl | implemented; **active dataset synthetic** | [`InSAR-Final-main/README.md`](InSAR-Final-main/README.md) |
| **Digital twin** (`twin/`) | Its own PostgreSQL / PostGIS database: environmental layers (M3, rainfall), the building inventory (M4), permanent asset identity and hierarchy (M5), the twin API | PostgreSQL + PostGIS, DuckDB (M4), FastAPI, Python 3.12 | M2–M5.2 WS1 implemented; evaluation deferred | [`twin/README.md`](twin/README.md) |
| **Commerce** (`commerce/`) | Neighbour commerce: shops, POS, proximity feed, trending, reviews, receipts, a settlement ledger | FastAPI, PostgreSQL + PostGIS, Redis, Python 3.12 | implemented; payment rail is a stub | [`commerce/README.md`](commerce/README.md) |
| **Mobility** (`mobility/`) | Realtime ride dispatch: GPS pings, nearest-driver matching, SSE downlink | FastAPI, Redis | dispatch spine implemented; bargaining, settlement and the durable store planned | [`mobility/README.md`](mobility/README.md) |
| **Frontends** (`weespas-frontend/`, `InSAR-Final-main/frontend/`) | Weespas + Commerce UI (`/trade`); the InSAR map and the twin workbench | React, TypeScript, Vite | implemented | [`weespas-frontend/e2e/README.md`](weespas-frontend/e2e/README.md) |
| **Rainfall** (`dev/rainfall/`) | TAMSAT 3.1 and NASA GPM IMERG V07B acquisition, processing and validation for the twin | Python 3.10, GDAL | TAMSAT verified on real 2020 data; IMERG implemented, real data awaiting credentials | [`dev/rainfall/README.md`](dev/rainfall/README.md) |

Weespas, Commerce and the digital twin run on **one Python — 3.12.16 (`ci/python-version`) — with one version of every
package they share** (FastAPI, Starlette, Pydantic, SQLAlchemy, psycopg2, …), enforced before every test run
(`ci/scripts/check_shared_pins.py`; rule and reasons in [`ci/README.md`](ci/README.md)). InSAR, Mobility and the CI
tools moved from Python 3.10 (end-of-life) to 3.12 on 2026-12-02 — each on its own lock and its own entry in
`ci/lib.sh pe_python_version`, not under the shared-package rule. The GDAL-based tooling (`dev/rainfall`, `dev/m3qa`)
still runs on the operating system's Python 3.10, because it uses Ubuntu 22.04's GDAL 3.4 binding.

Supporting directories:

| Directory | Contents | README |
|---|---|---|
| `dev/` | per-service local launchers | [`dev/README.md`](dev/README.md) |
| `ci/` | every check as a local script | [`ci/README.md`](ci/README.md) |
| `ops/` | database provisioning, backups, monitoring | [`ops/README.md`](ops/README.md) |
| `deploy/` | gateway configuration and production environment templates | — |
| `docs/insar-city-digital-twin/` | the architecture package, milestone records, ADRs, the owner decision registers and the engineering acceptance register | [`docs/insar-city-digital-twin/README.md`](docs/insar-city-digital-twin/README.md) |
| `docs/privacy/` | the platform privacy and data-access policy, its requirements traceability record, the access matrix and the recommended retention schedule | [`docs/privacy/README.md`](docs/privacy/README.md) |

## How they fit together

```
                       ┌──────────────── Weespas (:8000) ────────────────┐
 browser ── weespas-frontend (:5174)    identity · sessions · listings · flags · billing
                       │   session authority: POST /internal/auth/introspect (one credential per caller)
                       │   RS256 tokens (commerce_trade, insar_telemetry) — verifiers hold the public key only
        ┌──────────────┼──────────────────────┬───────────────────────┐
   Commerce (:8003)  Mobility (:8004)     InSAR read app (:8002)    twin API (:8005)
   PostGIS + Redis   Redis GEO + Pub/Sub  DuckDB generations         twin PostGIS: environment,
   feed · orders     dispatch spine       risk API · map (:5173)     inventory, identity, review
                                          ▲ structural flags ──┐     ▲ InSAR publication boundary
                                          └────────────────────┘     │ M3 + rainfall layers (dev/m3qa, dev/rainfall)
```

- **Trust.** One identity provider: Weespas. Every signed-in request to Commerce, InSAR and the twin API is checked
  with Weespas at the moment it is made (`SECURITY.md` §11.12). Mobility still verifies offline (OD-15).
- **Data.**
  - InSAR results enter the twin only through its publication boundary.
  - Environmental and rainfall layers enter only after their validators pass.
  - Every record carries its provenance and generation.
  - Rasters stay files (ADR-0001).

### Why services, not modules

Rides and neighbour-commerce share geo, payment and identity rails and almost nothing else. They have opposite
latency, failure and settlement profiles: sub-second matching with a stranded rider as the failure cost, versus
request and response where a stale stock count is the failure cost. Splitting them keeps high-velocity dispatch from
being bottlenecked by, or freezing, the heavy InSAR data pipelines.

## The core idea: two sensors, fused

InSAR sees the **ground move** but is blind to **construction quality** — bad concrete, missing rebar, illegal extra
floors — which is the dominant reason Nairobi buildings collapse. So the system fuses satellite motion with a human
**structural flag** recorded by a certified engineer or authority inside Weespas:

```
engineer records flag → Weespas exports it → InSAR reads + re-scores (debounced)
                                           → building's collapse score and tier update
```

The fusion is deliberately **one-directional in risk**:
- an `UNSAFE` flag **raises** a risk floor, regardless of measured motion;
- the absence of a flag **never lowers** risk;
- a `CLEARED` flag damps risk, but decays over two years and can **never** silence an accelerating mover.

That last constraint is the anti-corruption control. "Clear the flag" is exactly where bribery would attack, so it is
the most constrained path in the system.

---

## Milestones, workstreams and progress

The digital-twin roadmap has 17 milestones (M17 — regional language accessibility, adaptive AI-era cybersecurity and post-quantum cryptographic agility — was added after M16 on 2026-12-15: [24](docs/insar-city-digital-twin/24-m17-regional-accessibility-adaptive-security-pq-agility.md); defined, not started). M2 – M16 are unchanged ([07 §2](docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md#2-milestone-mapping));
the trading layer has its own locked sequencing (`weespas_trade_architecture.md` §10). From M7 to M13 every milestone
also carries a Commerce work package (owner directive 2026-12-04):
[15 — Commerce development plan](docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md).

| Milestone / workstream | State | Record |
|---|---|---|
| M1 — architecture, data readiness, specifications | **done** (documents 01–07, ADRs) | [docs package](docs/insar-city-digital-twin/README.md) |
| M2 — spatial core (twin database, roles, provenance, InSAR publication boundary) | **implemented and verified** | [08](docs/insar-city-digital-twin/08-m2-spatial-foundation.md) |
| M3 — environmental and geographic base layers | technical **ACCEPTED WITH LIMITATIONS** (2026-11-24); distribution **NOT CLEARED** (legal review) | [09](docs/insar-city-digital-twin/09-m3-environmental-acceptance.md) |
| M3 rainfall providers — TAMSAT 3.1, NASA GPM IMERG V07B (ADR-0013) | TAMSAT **implemented and verified on real acquired data** (2020, 12 months; 2026-12-01); IMERG **implemented, verified on synthetic fixtures only** (real granules need an Earthdata account) | [`dev/rainfall/README.md`](dev/rainfall/README.md) |
| M4 — county-wide building inventory | **implemented and executed on real data; not accepted** (needs a reference sample) | [`twin/inventory/README.md`](twin/inventory/README.md) |
| M5.1 — permanent identity foundation | **implemented**; the full-scale three-county evidence population is **loaded and verified** (2026-12-02: 27 datasets, 32 048 704 rows reconciled, replay 0 stored, deep read-back 27 / 27 — [report](docs/insar-city-digital-twin/m5-1/full-scale-verification-report.md); awaiting the owner's acceptance); the importer's engineering is verified on the representative 120k sample (acceptance register §2.1); M5.1c is **open**: its Stage I checks were rerun on the integrated tree on 2026-12-01 (acceptance register §3), Stage II (the measured importer comparison) is being measured, and its original acceptance contract is missing from the machine, so the lettered gates cannot be closed yet — none of it is signed off | [11](docs/insar-city-digital-twin/11-m5-1-identity-foundation.md), [runbook](docs/insar-city-digital-twin/m5-1/full-scale-runbook.md), [M5.1c](docs/insar-city-digital-twin/m5-1/m5-1c-verification.md) |
| M5.2 Workstream 1 — identity operations, twin API, review workbench, security hardening | **implemented**; engineering acceptance in progress (register) | [12](docs/insar-city-digital-twin/12-m5-2-identity-operations.md), [`m5-2/`](docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md) |
| M5.2 Workstream 2 — Weespas listings, Commerce shops, InSAR references → `wsp:` identities | **implemented (committed by the owner as `1a7ef10`) and verified in CI** — suites on SQLite and PostgreSQL, and the release-tier cross-service check over real processes (2026-12-02; hardening uncommitted); **NOT ACCEPTED**; no real record linked | [13](docs/insar-city-digital-twin/13-m5-2-ws2-application-integration.md) |
| M6 — 3D digital twin baseline | **substantially complete, not accepted** (P-07 / P-08 open; vertical datum corrected 2026-12-04) | [14](docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md) |
| M7 – M9 *(row reconciled 2026-12-15; until then this row read "M7 – M16 … not started")* | **implemented by engineering, not accepted**: M7 hardening and WP-C7; M8 regional flood screening (validation data-blocked) and WP-C8; M9 regional landslide terrain screening (unvalidated, not registered in the standing database) and WP-C9 | [07 §2.1](docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md#21-current-development-status-reconciled-2026-12-15) |
| M10 — critical infrastructure + Commerce WP-C10 (orders to money) | **in progress**: infrastructure foundations built, no dataset acquired; financial records, delegation, receipt outbox, WeeStock contract and eTIMS path built by engineering, Owner decisions OD-31 … OD-34 open; schemas prepared, not applied | [23](docs/insar-city-digital-twin/23-m10-critical-infrastructure.md), [WP-C10 record](docs/commerce/wp-c10-acceptance-record.md) |
| M11 – M16 (planning, building condition, field intelligence, neighbourhood, 4D, production release; Commerce work packages to M13) | **not started** | [07](docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md) |
| M17 — regional language accessibility, adaptive AI-era cybersecurity, post-quantum cryptographic agility (added 2026-12-15, after M16) | **defined, not started** | [24](docs/insar-city-digital-twin/24-m17-regional-accessibility-adaptive-security-pq-agility.md) |
| Trading layer: Commerce | **implemented** (live payment rail pending); further development planned across M7 – M13 | [`commerce/README.md`](commerce/README.md), [15](docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md) |
| Trading layer: Mobility | **dispatch spine implemented**; bargaining, settlement and durable store planned | [`mobility/README.md`](mobility/README.md) |

## Current phase: software engineering, then real-world evaluation

The project runs in two deliberate phases.

**1. Software engineering (now).** The phase:
- completes the implementation;
- establishes reliable ingestion, APIs, database operations and integrations;
- builds the infrastructure for data contribution and later evaluation;
- verifies everything locally with automated tests and measurable engineering criteria.

Engineering performance — API response percentiles on a defined workload, ingestion throughput and correctness,
refusal of invalid and corrupted input, reliability — is measured **now** against numerical criteria. Each criterion
has its command, its measured result and a pass or fail, in the
[engineering acceptance register](docs/insar-city-digital-twin/engineering-acceptance-register.md).
A feature is complete when its criteria pass with recorded evidence, not when its code exists.

**2. Real-world evaluation (next).** This phase needs:
- independently labelled real-world reference data;
- matching accuracy (precision, recall and domain metrics by county and setting);
- approved performance targets;
- realistic workload and scalability tests;
- the improvements they show to be necessary.

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** That evaluation is
**pending**: it has not been cancelled, completed or waived. Synthetic results are never reported as real-world
accuracy.

**Sequencing (owner direction of 2026-12-01, established; not reopened):** complete the software engineering phase
and its required engineering verification **first**; then the full-scale project data population (the M5.1
three-county population, 27 datasets, 32 048 704 rows); then real-world matching accuracy evaluation. (The owner
has since ordered that population: it was completed and verified on 2026-12-02 — M5.1 row above. Real-world
evaluation remains deferred.) Future
professional data contributions (ADR-0014) are a separate planned capability, not this population. Rules for every
assignment: [engineering collaboration standard](docs/engineering-collaboration-standard.md).

**Current engineering priorities:**
1. M5.1c Stage II on one designated host, serially: level 1 is NOT VERIFIED twice (repeatability windows on this
   laptop; the importer passed every check), level 2 passes, level 4 is still to be measured (4 – 7 h). The lettered
   gates also need the missing M5.1c contract.
2. Close every blocking criterion of the acceptance register.
3. Real IMERG acquisition, as soon as a NASA Earthdata account exists.
4. The owner decisions that change software: OD-12 (database-enforced dwelling privacy), OD-15 (Mobility revocation),
   OD-21 (the milestone of the data-contribution platform), OD-22 … OD-25 (the privacy policy's decisions).
5. Then move into real-world evaluation and the review of M5.2 Workstream 2 (implemented and verified in CI, not accepted).

## Development and verification policy (local only)

All engineering happens **locally on the Ubuntu / WSL development machine**:
- implementation and dependency installation;
- security scanning, static analysis and dependency checks;
- backend, frontend, regression, integration, migration, browser and end-to-end tests;
- data ingestion and processing;
- benchmarks.

External datasets are retrieved from their official providers, and everything after the download happens locally.

**GitHub is the remote repository only**: push, pull, history and backup. Development does not depend on GitHub
Actions, hosted CI or GitHub billing. The workflow files in `.github/` are kept as the declarative description of the
gates, and `ci/verify.sh <tier>` runs exactly those gates locally. A result is reported as verified only when the
command was executed and its output recorded.

## Major decisions

| Decision | Summary |
|---|---|
| Services, not modules (locked) | separate services on shared identity, geo and payment rails |
| Asymmetric auth + session authority | Weespas signs (RS256); verifiers hold the public key; every signed-in request is checked with Weespas (`SECURITY.md` §11.12) |
| ADR-0001 … ADR-0012 | PostGIS for operational data, DuckDB / GeoParquet for batch; CRS; permanent Weespas identity; provenance; COG / STAC; Celery; MapLibre + deck.gl; licensing (open); coverage states; vector tiles; 3D Tiles; boundary source (open) — [index](docs/insar-city-digital-twin/decisions/README.md) |
| [ADR-0013](docs/insar-city-digital-twin/decisions/ADR-0013-rainfall-providers-tamsat-imerg.md) | rainfall from TAMSAT 3.1 and NASA GPM IMERG V07B, as separate layers; CHIRPS kept only as the M3 record |
| [ADR-0014](docs/insar-city-digital-twin/decisions/ADR-0014-adaptive-data-contribution.md) | Weespas as an adaptive, multi-purpose geospatial data-contribution platform (principle; not implemented) |
| Engineering before evaluation | real-world accuracy and performance evaluation follow the software engineering phase |
| [Platform privacy policy](docs/privacy/README.md) (2026-12-01) | private by default; access by purpose, permission and least privilege; enforced in the database as well as the application; a **cross-cutting requirement implemented inside the existing milestones**, not a milestone of its own. Engineering direction — formal and legal approval is OD-22 |
| Local-only development | as above |

## Rainfall strategy: TAMSAT 3.1 and NASA GPM IMERG V07B

Rainfall comes from two supported providers ([ADR-0013](docs/insar-city-digital-twin/decisions/ADR-0013-rainfall-providers-tamsat-imerg.md)):

| | TAMSAT 3.1 | NASA GPM IMERG V07B |
|---|---|---|
| Method | Meteosat thermal infrared, gauge-calibrated | GPM microwave + infrared, gauge-adjusted (Final Run) |
| Grid | 0.0375°, Africa | 0.1°, global |
| Values | monthly totals in mm | monthly mean rates in mm/hr |

Both are **satellite-derived estimates**. They are kept as separate layers with their own provenance, version, unit,
resolution and time stamps, and they are **never merged, averaged or substituted for each other**. Each monthly crop
keeps the provider's own cells on the corrected M3 extents (no resampling).

Status (evidence of 2026-12-01; register RAIN-01 … RAIN-12):
- **TAMSAT: implemented and verified on real acquired data.**
  - The 12 monthly files of 2020 were acquired from the provider, each at exactly its published size.
  - They crop cell-for-cell (checked against the provider's netCDF), pass all seven validation checks, and bundle
    reproducibly: two independent runs give byte-identical crops and the same bundle.
  - The bundle ingests into a disposable twin database (12 raster assets; a repeat ingest registers nothing). No
    operational twin database exists yet; nothing was ingested into one.
  - A real interrupted download resumed from its partial file to the published size, conditionally (`If-Range`): a
    file replaced on the server in between would be taken whole, not spliced.
  - Each file's own declared product version is checked (`title … Version 3.1`); another version is refused.
  - Two independent acquisitions of the same 12 months (by the two engineering trajectories) are identical file for
    file, and their crops are byte-identical.
- **IMERG: implemented; verified on synthetic fixtures only.**
  - Its 333-granule archive metadata is measured, and a real NASA CMR granule record is read.
  - Its download, NASA login flow, checksum comparison and reader are tested on files and a server reproducing the
    provider's structure — **synthetic** values, not provider data.
  - Real granules need a NASA Earthdata Login account, which the build host does not have: the acquisition stops
    before anything is sent to the login host. No real IMERG granule has been downloaded or read.
- A consumer uses a crop only while a passing validation names its current content; a file in the data root is not
  evidence by itself.

The earlier CHIRPS source (the provider's server is unreachable from here) remains only as the record of the accepted M3
generation and is no longer a rainfall dependency.

## Weespas: a multi-purpose, adaptive geospatial data platform (the long-term vision)

Weespas must not become an application where users upload files for storage. It is to become a platform where
authorised professionals — engineers, surveyors, geospatial analysts and other authorised contributors — submit
datasets for declared purposes:
- field surveys and ground control;
- footprints and features;
- infrastructure and assets;
- independently labelled reference, validation and training data;
- environmental and rainfall data.

Each dataset then goes through this lifecycle:
1. its purpose, source, format, CRS and metadata are identified;
2. automated integrity, structure and purpose-specific quality checks run;
3. what fails is rejected or quarantined, without touching operational data;
4. what passes is registered with provenance, ownership, version and intended use;
5. it becomes **automatically** available to the services and pipelines that need it, and dependent products are
   refreshed;
6. where appropriate, it drives controlled, versioned recalibration or retraining. Candidates are promoted only
   through measurable quality and safety gates, a failed candidate is held back while the previous version keeps
   running, and every step is traceable, reproducible and reversible.

This is a **core architectural principle**, recorded in
[ADR-0014](docs/insar-city-digital-twin/decisions/ADR-0014-adaptive-data-contribution.md):
- requirements ADC-01 … ADC-12;
- what is implemented, partially implemented and planned;
- the proposed milestone mapping: M13 extended, the evaluation phase and M16, subject to owner decision OD-21.

The provenance and generation model, and the validate-then-register pattern, already exist in the twin. No upload,
purpose catalogue or adaptation path exists yet.

## Privacy and data access (cross-cutting)

The [platform privacy and data-access policy](docs/privacy/README.md) governs every application, service, database
and integration: information stays private unless its owner authorised the disclosure or another lawful basis
permits the processing, and a platform role grants no ownership of, or unrestricted access to, another person's
information.

- **It is not a milestone.** Each requirement is implemented in the existing milestone or workstream that owns the
  functionality, when that functionality is built or changed. The
  [traceability record](docs/privacy/privacy-traceability.md) says, per requirement, what is implemented, tested,
  a recorded gap, future work, or awaiting approval; the [access matrix](docs/privacy/access-matrix.md) says who may
  do what; the [retention schedule](docs/privacy/retention-schedule.md) is a recommendation awaiting approval —
  nothing is deleted automatically, and the 24-month figure is an inactivity *review*, not a deletion deadline.
- **Roles.** The existing `user` / `agent` / `staff` / `admin` roles stay. Property and shop ownership are ownership
  of a resource, and delegates (shop manager, financial delegate, property manager, …) are resource-level grants —
  not new global roles. A human role is never a database identity.
- **One immediate rule: dwelling-level records.** No real dwelling record is admitted until the database-level
  access policy is approved (OD-12), implemented and independently tested, and the DPIA is done (D-6). Since
  migration `0012` the twin **database** refuses a real dwelling record for every caller. The read restriction in the
  database is **not** in place yet: it is the open decision.
- **State.** The policy is the engineering direction; it has not had legal review (OD-22). Recorded gaps include an
  unaudited administrator bypass and directory access for staff in Weespas, no data export, and no retention jobs.
  They are fixed in the workstreams that own them, not hidden.

## Outstanding engineering work and owner decisions

- **Engineering:** the
  [acceptance register](docs/insar-city-digital-twin/engineering-acceptance-register.md) lists every requirement with
  its target, its measured result and whether it blocks completion of this phase.
- **Owner decisions:** the [M5.2 register](docs/insar-city-digital-twin/m5-2/owner-decision-register.md) (OD-1 …
  OD-25, with a review of each open one: options, consequences, recommendation, and what continues meanwhile) and
  [`m5-1/owner-decisions.md`](docs/insar-city-digital-twin/m5-1/owner-decisions.md) (D-1 … D-12).
  *(2026-12-04: D-1 and D-2 were APPROVED by the Project Owner on 4 December 2026 and are implemented — twin migration
  `0015`, `twin/identity/README.md`; D-3, the real-world matching-quality evaluation, is DEFERRED.)*
- **Measured runs still owed (engineering phase):** M5.1c Stage II
  ([record](docs/insar-city-digital-twin/m5-1/m5-1c-verification.md): `dev/m5/stage2_chain.sh`, run from a clean
  clone of one commit). Long levels need the owner's own terminal: an agent session cannot keep a multi-hour run
  alive past its own end.
- **Deferred to after the engineering phase:** the M5.1 full-scale population
  ([runbook](docs/insar-city-digital-twin/m5-1/full-scale-runbook.md); its audit and preflight pass; its destination,
  D-10, is decided when it is scheduled; the historical cluster is preserved untouched), then real-world matching
  evaluation.
- **Missing record:** the original M5.1c acceptance contract and its acceptance builder were kept only in an ignored
  directory and are gone. Until the contract is restored or re-issued, checks can be reported but the lettered gates
  A1 … F2 cannot be closed. Evidence now lives outside the checkout (`~/.local/share/pe-evidence/`).
- **Status that is preserved, not reopened:** M3 is technically **accepted with limitations**; its external
  distribution is not cleared (legal review of dataset licences) — a distribution boundary, not a development
  blocker. The M4 inventory pipeline is implemented and was executed on real data; its real-world matching accuracy
  against independently labelled reference data is **deferred to the evaluation phase**, which is not an unfinished
  pipeline. The M4 design document `10-m4-building-inventory.md` does not exist; the methodology is
  [`twin/inventory/README.md`](twin/inventory/README.md).

## Direction and next steps

1. **Finish the software engineering phase.** Close the register's blocking criteria; acquire real IMERG once
   credentials exist; implement the owner decisions that change software (OD-12, OD-15) when they are taken.
2. **Move into real-world evaluation.** Use independently labelled reference data and approved targets for matching
   quality (D-2, D-3, OD-4, OD-8) and performance (D-11, OD-7). *(2026-12-04: D-2 — automatic matching — is approved
   and implemented; the evaluation of its real-world quality is D-3 / OD-8, deferred to this phase.)*
3. **M5.2 Workstream 2.** Connect Weespas listings, Commerce shops and InSAR references to permanent `wsp:` identities.
4. **The data-contribution platform (ADR-0014)** at its confirmed milestone, then the later roadmap (M6 onwards).

## Documentation map

| Document | Covers |
|---|---|
| `work_flow.md` | How the Weespas ↔ InSAR loop runs end to end, with its threat model and the original local setup (2026-06; its banner lists what changed since) |
| `weespas_trade_architecture.md` | The trading layer (Mobility + Commerce): dispatch, bargain state machine, settlement, the social-marketplace requirement (locked decisions) |
| `commercial_model.md`, `billing_architecture.md` | Business model and phasing; the no-wallet / zero-float settlement rule |
| `SECURITY.md` | Cross-service trust boundary, data-API access control, every shipped control |
| `analysis_one.md` … `analysis_three.md` | Design analyses feeding the above |
| `docs/engineering-collaboration-standard.md` | The owner's permanent engineering collaboration standard (ownership, prompts, regression and privacy acceptance, defect verification, evidence, human review, publication approval) with the dated assignment of 2026-12-01 |
| `docs/insar-city-digital-twin/` | Architecture (01–07), milestone records (08, 09, 11, 12, `m5-1/`, `m5-2/`), ADRs, the data-quality framework, the owner decision registers, the engineering acceptance register |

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

Every service has a launcher in `dev/`; `dev/README.md` lists every port and the secrets each needs
(`work_flow.md` §6 walks through the original Weespas + InSAR setup). Each backend has its own `requirements.txt` and
expects its own virtualenv; the frontends are standard Vite apps.

Every check is a local script: the suites run on throwaway PostgreSQL + PostGIS and Redis instances, with no skips
and with test floors (`ci/README.md`). All must be green before a change lands:

```bash
ci/verify.sh pr                            # the whole PR gate, exactly as CI runs it
ci/test-backend.sh weespas                 # one suite: weespas | weespas-postgres | commerce | insar | mobility | twin
ci/test-frontend.sh weespas-frontend       # weespas-frontend | insar-frontend: tsc, lint ratchet, vitest, production build
ci/test-e2e.sh pr                          # Playwright against a throwaway full stack
ci/test-twin-e2e.sh                        # the twin identity-review workbench in a browser
ci/security.sh                             # secrets, dependency advisories, static analysis, config, workflows
cd dev && python3 -m unittest discover -s rainfall/tests -t .   # the rainfall providers (also run by ci/test-backend.sh twin)
```

Suites that sign tokens (Mobility, Commerce, the browser suites, cross-service) need the development RS256 key pair in
`dev/keys/`. Create it once as `dev/keys/.gitignore` describes, or let the scripts create a throwaway pair with
`PE_ALLOW_DEV_KEYGEN=1`. It is git-ignored and never committed.

---

## License

Proprietary. All rights reserved.
