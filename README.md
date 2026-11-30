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

Supporting directories:

- `twin/` — the **digital twin**: its own PostgreSQL / PostGIS database (migrations, readiness checks, the InSAR
  publication boundary, the M3 environmental layers), the M4 building inventory (`twin/inventory/`), the M5
  permanent identity registry (`twin/identity/`) and the **twin API** (`twin/api/`, :8005 locally) — `twin/README.md`;
- `dev/` (per-service local launchers — `dev/README.md`), `ci/` (every CI check as a local script — `ci/README.md`),
  `ops/` (database provisioning, backups, monitoring — `ops/README.md`), `deploy/` (gateway config and production env
  templates), `docs/` (the digital-twin documentation package), `uploads/` (runtime media mount point).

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
| `work_flow.md` | How the Weespas ↔ InSAR system runs end to end: the flag → rebuild loop, its threat model and the original local setup (written 2026-06; its banner lists what changed since). **Start here**, then `dev/README.md` for every current process and port |
| `weespas_trade_architecture.md` | The trading layer (mobility + commerce): dispatch, bargain state machine, settlement, the §8 social-marketplace requirement. |
| `commercial_model.md` | Business model and phasing. |
| `billing_architecture.md` | The no-wallet / zero-float settlement rule. |
| `SECURITY.md` | Cross-service trust boundary, data-API access control, shipped controls. |
| `analysis_one.md` … `analysis_three.md` | Design analyses feeding the above. |
| `docs/insar-city-digital-twin/` | County-wide digital twin documentation: the Milestone 1 architecture (documents 01–07 and the ADRs — proposed, not all built) and the record of every milestone implemented since (M2, M3, M4, M5.1, M5.2 WS1); its `README.md` has the status of each milestone |
| `docs/insar-city-digital-twin/09-m3-environmental-acceptance.md` | M3 environmental and geographic foundation: acceptance decision, evidence and limitations |
| `twin/inventory/README.md` | M4 county-wide building inventory: method, remediations, the first real-data execution, what acceptance still needs |
| `docs/insar-city-digital-twin/geospatial-data-quality-framework.md` | Weespas Geospatial Data Quality Framework (initial, provisional edition) |
| `docs/insar-city-digital-twin/11-m5-1-identity-foundation.md`, `12-m5-2-identity-operations.md` | M5 permanent asset identity: evidence import and admission (M5.1); registration, matching, adjudication, hierarchy, the twin API, hardening, synthetic validation, planned reference-data workflow (M5.2) |
| `docs/insar-city-digital-twin/m5-1/owner-decisions.md` | The owner decisions the identity work depends on (D-1 … D-12) — all open |
| `docs/insar-city-digital-twin/m5-2/owner-decision-register.md` | The M5.2 owner decision register (OD-1 … OD-20): exposure, roles, privacy, tokens, dependencies, runtime, proxies — OD-18 resolved, the rest open |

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

## M4 — county-wide building inventory (digital twin)

**Status: implemented and executed on the acquired real footprint sources (Stage 3, 2026-11-27); NOT accepted.**
A batch pipeline (DuckDB over GeoParquet, no database server) turns the footprint sources into a traceable
multi-source **candidate** inventory for the three counties, with full accounting and match / duplicate diagnostics.
Acceptance still needs an independent reference sample and its quality assessment, approved thresholds in place of
the provisional ones, the owner's decisions and a legal review before any distribution. Record: `twin/inventory/README.md`
(§ "What acceptance still needs").

---

## M5 — permanent asset identity and property hierarchy (digital twin)

**Engineering status (M5.2 WS1 + WS1.b): implemented; verified by automated tests on disposable PostgreSQL / PostGIS
databases and by evaluation on SYNTHETIC data.**
**Operational matching quality on real data: `NOT VERIFIED`. No production admission policy is installed, automatic
matching does not exist as an operating mode, and the identity API is not cleared for exposure — owner decisions
D-1 … D-4 (and the M5.2 register OD-1 … OD-20, except OD-18) are open.**
**Engineering acceptance of M5.2 WS1 (2026-11-30, `42eb0d2`): NOT COMPLETE** — every security and regression gate
passes locally, but one acceptance criterion is open (the CHIRPS download-size limit is an estimate: the official
host was unreachable); hosted CI has never run (account locked for billing); the owner has not accepted the
workstream (`m5-2/ws1-bandit-closure-report.md` §16). Full description: `docs/insar-city-digital-twin/12-m5-2-identity-operations.md` (and `11-…` for
the M5.1 foundation).

### What is implemented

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

Not implemented, not verified, or deliberately absent: automatic matching or merging; a production admission policy;
real-data registration; parcels and dwellings from real sources; cross-application integration (Workstream 2:
Weespas listings, Commerce shops, InSAR references — those applications keep their own native identifiers).

### How it is validated today: realistic synthetic data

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

### Planned: staff-operated reference data and calibration — not implemented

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

### Remaining work

**Technical acceptance** — status after the M5.2 WS1 acceptance-gap closure
(`docs/insar-city-digital-twin/m5-2/ws1-acceptance-gap-closure-report.md`, with the final acceptance matrix; evidence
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

**Residual hardening (2026-11-30)** — `docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md` (the
table above describes commit `616a882`; this is what changed after it — M5.2 WS1 is still **not accepted**):

| Item | Status |
|---|---|
| Cross-service tokens | a real defect fixed: Weespas accepted any correctly signed token whose scope was not on a two-entry deny-list (and RS256 tokens without a scope) as a full access token — now an allow-list. Issuer / audience claims, a dedicated twin scope and per-service keys: design and the twin API's verifier side done, **switched off**, owner decision OD-13. Mobility has no revocation path (OD-15) |
| Twin API | refuses to start without an explicit `TWIN_ENV`; production requires `https` to the session authority and serves no `/docs`, `/redoc`, `/openapi.json`; identity review is an explicit grant in production (nobody is named by default — OD-3); every refusal and reviewer operation is an audit event; per-process limits only — the shared limit is the gateway's (OD-14) |
| Database boundary | role / privilege matrix verified on a disposable database; **known gap pinned by a test**: the API's read credential can read dwelling rows directly (the API hides them, the database does not); real dwelling records are refused at registration until the owner decides (D-6, OD-12); a row-security design was prototyped and tested, not shipped |
| Static analysis | 39 findings hidden by `# nosec` in WS1 code reviewed one by one (38 retained with a rule and a reason, 1 removed); suppressions are now gated; the bandit ratchet **still fails** on 82 inherited pairs |
| Dependencies | the gate was failing open for legacy entries, severity changes and empty scans — fixed and tested; it **still fails** on `pillow` 12.3.0 (no fixed release for Python 3.10) |
| Secret scan | the two working-tree exceptions were not bound to content — replaced by exact-text allowlists; passes; exceptions not owner-approved |
| Development keys | launchers and examples made portable and consistent; the CI helper no longer generates a key pair on a developer machine; **the existing pair could not be verified — it is absent from the checkout this work ran in** |
| M3 QA crash | 32 more fresh-process runs (forced garbage collection, memory debugging): **not reproduced — root cause unresolved** |
| Performance, matching accuracy | evidence audited; both labelling plans recalculated (under-powered as published); **BLOCKED** — no approved target, reference environment or labelled data |
| Hosted CI | **not run**: the account is still locked for billing and the candidate is not on the remote |

**Final security closure (2026-11-30)** — `docs/insar-city-digital-twin/m5-2/ws1-final-security-closure-report.md`
(what changed after `d55b59e`; M5.2 WS1 is still **not accepted**):

| Item | Status |
|---|---|
| Rate limiting (twin API, per process) | admission is atomic: 100 simultaneous requests against a limit of 10 admit exactly 10 (the code of `d55b59e` admitted all 100); authentication attempts reserve allowance before any work and settle or release it afterwards; a full key table shares one strict overflow bucket instead of failing open. Still a per-process backstop; the gateway route stays disabled |
| Vulnerability gate | only `ACCEPTED[ pending upgrade\|, no fix available]: <rationale>` authorises an advisory; `--write-baseline` resets an advisory whose severity rose to `TRIAGE` and never adds a lock to an approval |
| Dependencies | **gate passes.** Pillow 13.0.0 (fixes the HIGH advisory and 42 others) — Weespas now runs on **Python 3.12** (`ci/lib.sh pe_python_version`; the other services stay on 3.10); tornado 6.6.1; twin pytest 9.2.0. 82 inherited advisories remain under the CI author's dispositions — not owner-approved. Deploying Weespas needs Python 3.12 (OD-19) |
| Bandit | 267 inherited findings reviewed one by one: 46 fixed (including three SQL-injection paths in the identity importer and sampler), 216 verified false positives with reviewed suppressions, **5 open** in `dev/scripts/download_m3_inputs.py`, which was not modified — `sast-bandit` failed on that file pending OD-18. Baseline not raised. *Closed afterwards — see the next table* |
| Database access to dwelling rows | role-by-table matrix and a least-privilege recommendation delivered; **nothing changed** — owner decision OD-12 |

**Bandit closure and acceptance verification (2026-11-30, `0524a6b` and `42eb0d2`)** —
`docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md` (this is the current state):

| Item | Status |
|---|---|
| Bandit | **gate passes.** The last five findings, in the M3 input downloader, closed under the owner's authorisation (OD-18): 4 fixed in code (HTTPS-only exact-host allowlist, validated redirects, resolved-address (SSRF) checks, connect ≤ 10 s / read inactivity ≤ 30 s, per-source size limits enforced while streaming), 1 reviewed false positive (retry jitter). Baseline unchanged |
| Suppressions, Ruff, secrets | nosec audit 335 / 335 recorded, 0 problems; Ruff 0; secret scans pass |
| Downloader regression tests | 67, run in CI by `ci/test-backend.sh twin` (local servers only) |
| CHIRPS download-size limit | **NOT VERIFIED** — 12 MiB is an estimate from the raster size; the official host is unreachable from the build machine. Fails closed. **The one open engineering criterion** |
| Environment proxies | the downloader no longer uses them (it did implicitly before); no checked-in configuration needs one — owner decision OD-20 |
| Hosted CI | `42eb0d2` is on the remote; its run failed in every job **without starting** ("account is locked due to a billing issue"). No hosted result exists |

**Reference data and calibration** — all open, none started: an approved reference-data schema and file standard;
staff upload and data-management interfaces; independent labelling with quality control; the automated evaluation
and calibration pipeline; versioned calibration profiles; approval, monitoring, rollback and drift handling;
real-world matching-quality validation.

**Owner decisions and approvals** — all open (`docs/insar-city-digital-twin/m5-1/owner-decisions.md`; nothing in
that register has been decided):

| Decision | What is needed | Why it blocks |
|---|---|---|
| D-1 Production admission policy | which single-source candidates may be admitted automatically (sources, confidence floor, flagged candidates) | no policy row exists, so no real candidate becomes an identity |
| D-2 Automatic cross-source merging | the metrics, thresholds, reference size and approver under which a multi-source group may be admitted without a reviewer | automatic merging stays disabled; the 0.85 / 0.50 bands stay provisional |
| D-3 Independent reference sample | who labels, where, how many (recommended ≥ 500 pairs per county), by when | without it every statement about real matching quality is `NOT VERIFIED` |
| D-4 Licence review of the footprint sources | internal-use authorisation, licence choice, share-alike position, what may be shown downstream | the identity API must not be exposed beyond the internal network before it |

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
(`work_flow.md` §6 walks through the original Weespas + InSAR setup). Each backend has its own `requirements.txt` and expects its
own virtualenv; the frontend is a standard Vite app.

Test suites (all must be green before a change lands). CI runs every one of them on real
PostgreSQL + PostGIS and Redis, with no skips. The same commands run locally (`ci/README.md`):

```bash
ci/verify.sh pr                            # the whole PR gate, exactly as CI runs it
ci/test-backend.sh weespas                 # one suite: weespas | weespas-postgres | commerce | insar | mobility | twin
ci/test-frontend.sh weespas-frontend       # weespas-frontend | insar-frontend: tsc, lint ratchet, vitest, production build
ci/test-e2e.sh pr                          # Playwright against a throwaway full stack
ci/test-twin-e2e.sh                        # the twin identity-review workbench in a browser
ci/security.sh                             # secrets, dependency advisories, static analysis, config
```

---

## License

Proprietary. All rights reserved.
