# InSAR City Visualisation and Digital Twin — documentation package

The architecture, data-readiness and specification baseline (Milestone 1) and the record of every milestone
implemented since, for a geospatial intelligence and digital twin platform covering the **complete administrative
territories of Nairobi, Mombasa and Nakuru counties**.

> **Status (reconciled 2026-11-30, `main` at `42eb0d2`):**
>
> | Milestone | State | Record |
> |---|---|---|
> | M1 — architecture | documents 01–07: the **proposed** architecture; not every part is built | 01–07, ADRs |
> | M2 — spatial core | **implemented** (the `twin` PostGIS database, roles, migrations, InSAR publication boundary) | [08](08-m2-spatial-foundation.md) |
> | M3 — environmental foundation | technical **ACCEPTED WITH LIMITATIONS** (2026-11-24); external distribution **NOT CLEARED** (legal review pending) | [09](09-m3-environmental-acceptance.md) §F |
> | M3 rainfall providers (ADR-0013) | TAMSAT 3.1 **implemented and verified**; NASA GPM IMERG V07B **implemented but not fully verified** (needs an Earthdata account); CHIRPS kept as the M3 record only | [`dev/rainfall/README.md`](../../dev/rainfall/README.md) |
> | M4 — building inventory | **implemented and executed on the acquired real data** (Stage 3, 2026-11-27); **not accepted** — no independent reference sample, thresholds provisional | [`twin/inventory/README.md`](../../twin/inventory/README.md) (no separate `10-…` document was written) |
> | M5.1 — identity foundation | **implemented** (backend); the full-scale evidence population is **loaded and verified** (2026-12-02, [report](m5-1/full-scale-verification-report.md)); no admission policy approved | [11](11-m5-1-identity-foundation.md), [m5-1/](m5-1/) |
> | M5.2 Workstream 1 — identity operations | **implemented**; engineering acceptance tracked in the [acceptance register](engineering-acceptance-register.md) (the CHIRPS criterion of 2026-11-30 is superseded by ADR-0013); real-world matching quality and performance **deferred to the evaluation phase**; **not owner-accepted** | [12](12-m5-2-identity-operations.md), [m5-2/](m5-2/ws1-bandit-closure-report.md) §16 |
> | M5.2 Workstream 2 | **implemented (committed by the owner as `1a7ef10`) and verified in CI** — suites on SQLite and PostgreSQL, and the release-tier cross-service check over real processes (2026-12-02; hardening uncommitted); **NOT ACCEPTED**; no real record linked | [13](13-m5-2-ws2-application-integration.md) |
> | M6 — 3D digital twin baseline **2026-12-04: vertical datum corrected** (owner-approved; scene heights WGS 84 ellipsoidal, h = H + N, for buildings and terrain; orthometric source values kept; full output 0 findings) — P-07 / P-08 still open | **substantially complete, with outstanding engineering blockers** (2026-12-03): the full three-county LoD1 output (4,563,860 buildings, OGC 3D Tiles 1.1 — the owner-approved delivery architecture) is built, validated and integrated in the client; elevation findings M6-E01 – E04 corrected. **Not accepted:** the approved performance targets P-07 and P-08 are missed on the LC-like machine measured; the reference environment is not available; the renderer is not decided. **2026-12-04 (hardening, 14 §12):** tile format /3 — first load P75 16.8 → 6.6 s, frame rate 8.6 → 15 FPS on that machine, both still short of the targets; the selection finding closed (a harness defect); the vertical-datum offset measured (12 – 30 m) and put to the owner as decision M6-VD-1 | [14](14-m6-3d-twin-baseline.md) §13 (vertical datum), §12 (current), §11, [`twin/tiles3d/README.md`](../../twin/tiles3d/README.md) |
> | M7–M16 | **not started**. M7 – M13 each carry a **Commerce work package** (owner directive 2026-12-04; planned, not built) | [07](07-milestone-dependencies-and-risk-register.md), [15](15-commerce-development-plan-m7-m13.md) |
>
> **Current status (reconciled 2026-12-15, `main` at `10b4fa9` + the uncommitted M9 / M10 work).** The table above
> is the reconciliation of 2026-11-30 and is kept as written; where it says "M7–M16 not started" it is the record of
> that date. The current state of every milestone — M7, M8 and M9 implemented by engineering and not accepted; M10 in
> progress; M11 – M16 not started; **M17 added after M16** (Owner-directed, defined, not started) — is
> [07 §2.1](07-milestone-dependencies-and-risk-register.md#21-current-development-status-reconciled-2026-12-15).
>
> **Reconciliation (second pass, 2026-12-15).** The "uncommitted M9 / M10 work" above was published as **`e2b7e038`**
> ("Advance M9, M10 and Commerce C9/C10 implementation"); `e2b7e038` — not `10b4fa9` — is the current published
> baseline. A second engineering pass on that commit (financial authority at the database, M10 dam-internal C4 and
> multi-source reconciliation, integrated receipts, documentation) is on the working tree, **uncommitted**, and is
> recorded in [acceptance register §14](engineering-acceptance-register.md). Nothing here is Owner acceptance.
> Records added since: [16](16-m7-csv-data-contribution.md) – [18](18-m7-security-hardening-2026-12-06.md) (M7),
> [20](20-m8-flood-hazard-screening.md) – [21](21-m8-hardening-completion-2026-12-07.md) (M8),
> [22](22-m9-landslide-susceptibility-screening.md) (M9), [23](23-m10-critical-infrastructure.md) (M10),
> [24](24-m17-regional-accessibility-adaptive-security-pq-agility.md) (M17), and the Commerce records in
> [`docs/commerce/`](../commerce/).
>
> **2026-12-17 — live status moved to a generated file; the programme extended to M23.** The status tables and
> notes above are dated reconciliations and are kept as written. From this date the current state of every milestone
> is **[`milestones/STATUS.md`](milestones/STATUS.md)**, generated from the machine-readable milestone files
> ([`milestones/README.md`](milestones/README.md)) — it is not restated by hand in this package. At the Owner's
> instruction of the same date the product vision is integrated as **M13 – M23**
> ([`docs/product/roadmap-m13-m23.md`](../product/roadmap-m13-m23.md)): M13 – M17 unchanged, M18 – M23 the extension
> (defined, not started; acceptance criteria proposed, awaiting the Owner — OD-46). M12 (building condition + WP-C12)
> was begun under the assignment of 2026-12-17 ([requirements](m12/assignment-2026-12-17.md)). Development runs on
> the development data pathway; see [the two data pathways](../product/two-tap-data-pathways.md).
>
> - Statements about existing code in [01-current-state-audit.md](01-current-state-audit.md) are as of baseline
>   commit `694fd0e` (Milestone 1); later documents cite their own commits.
> - Performance figures in 05 are targets; the measurements made since are in 08, 09, 11, 12 and their reports, and
>   none is an acceptance against an approved target.
> - All external data facts carry an evidence grade (see [03](03-data-source-catalogue.md)).
> - The M3 environmental sources and the M4 footprint sources have been acquired for **internal engineering use
>   only**; no source is cleared for distribution.

## Reading order

| # | Document | Contents |
|---|---|---|
| 1 | [01-current-state-audit.md](01-current-state-audit.md) | Verified inventory of every service, app, store, API, pipeline, auth mechanism and test suite; doc-vs-code inconsistencies |
| 2 | [02-target-architecture.md](02-target-architecture.md) | Target containers, data-store roles, geographic architecture, CRS, coverage model, formats, frontend evaluation, 2D/3D/4D specification |
| 3 | [03-data-source-catalogue.md](03-data-source-catalogue.md) | 70+ candidate datasets with licence, access, quality and status; county readiness; verification backlog |
| 4 | [04-spatial-asset-data-model.md](04-spatial-asset-data-model.md) | Entity catalogue, permanent identity, matching, lineage, provenance and confidence |
| 5 | [05-performance-and-quality-specification.md](05-performance-and-quality-specification.md) | Reference environments, test protocol, performance budgets P-01–P-13, capacity estimates, data-quality metrics |
| 6 | [06-security-privacy-governance.md](06-security-privacy-governance.md) | Classification, access categories, controls, retention, evidence states, professional governance |
| 7 | [07-milestone-dependencies-and-risk-register.md](07-milestone-dependencies-and-risk-register.md) | Milestones 2–17 (M17 added 2026-12-15) **and 18–23 (added 2026-12-17)**, dated development-status history (§2.1), open questions, risk register |
| 8 | [08-m2-spatial-foundation.md](08-m2-spatial-foundation.md) | **Milestone 2 (implemented):** the `twin` PostGIS database, roles, migrations, the source-neutral provenance / observation contract, the InSAR publication boundary, CRS and performance measurements, verification evidence |
| 9 | [09-m3-environmental-acceptance.md](09-m3-environmental-acceptance.md) | **Milestone 3 (QA, integration, acceptance):** inventory, coverage and quality per county, boundaries, hydrology, processing extents, twin integration, performance; current decision (§F, 2026-11-24): technical **ACCEPTED WITH LIMITATIONS**, external distribution **NOT CLEARED**. The earlier "PARTIALLY ACCEPTED" (§1) and "INCOMPLETE" (§R) decisions are kept as history |
| 10 | [`twin/inventory/README.md`](../../twin/inventory/README.md) | **Milestone 4 (building inventory):** the batch pipeline, remediations R1 / R2, the Stage 3 real-data execution and what acceptance still needs (§F). The planned `10-m4-building-inventory.md` was never written; that README is the M4 record |
| 11 | [11-m5-1-identity-foundation.md](11-m5-1-identity-foundation.md) | **Milestone 5.1 (implemented, backend only):** persistence of the M4 inventory evidence (source records, candidates, pair evidence, run provenance), permanent `wsp:` identity issuance, controlled admission under an approved policy, lifecycle and lineage safeguards; reports in [m5-1/](m5-1/) — migration acceptance, ingestion and accounting, performance, security, browser-testing readiness, outstanding owner decisions. No policy is approved: no real candidate is admitted |
| 12 | [12-m5-2-identity-operations.md](12-m5-2-identity-operations.md) | **Milestone 5.2, Workstream 1 (implemented):** registration and reconciliation of permanent identities, cross-source matching with persistent version-bound proposals, reviewer adjudication (same / different / split / merge / not a building), lifecycle and lineage, the property hierarchy, the twin API and the identity-review workbench; matching quality and SRV-REF performance NOT VERIFIED |
| 12a | [m5-2/](m5-2/ws1-acceptance-gap-closure-report.md) | **M5.2 WS1 acceptance-gap closure:** [report](m5-2/ws1-acceptance-gap-closure-report.md) (security attribution and remediation, M3 QA stability, paired WS1.a / WS1.b performance, matching accuracy status, exposure review, browser E2E history, acceptance matrix) · [owner decision register OD-1 … OD-12](m5-2/owner-decision-register.md) · [real-world ground-truth plan](m5-2/ground-truth-acquisition-plan.md) (proposal) |
| 12b | [m5-2/ws1-residual-hardening-report.md](m5-2/ws1-residual-hardening-report.md) | **M5.2 WS1 residual security, identity-integrity and acceptance hardening:** reconciliation of the two trajectories' evidence; the `# nosec` audit and suppression gate; the cross-service JWT trust matrix (and the Weespas access-token fix); the twin API's route / control matrices (explicit environment, https to the session authority, no contract in production, explicit review grant, audit events, limits); database role / privilege matrix and the dwelling-privacy gap with a tested row-security prototype; idempotency review; vulnerability-gate and secret-scan corrections; key-path record; M3 crash, performance and sample-size reviews; the updated [owner decision register](m5-2/owner-decision-register.md) (OD-1 … OD-17). **M5.2 WS1 remains not accepted.** |
| 12c | [m5-2/ws1-final-security-closure-report.md](m5-2/ws1-final-security-closure-report.md) | **M5.2 WS1 final residual security closure:** atomic rate limiting, strict vulnerability-acceptance format, safe baseline refresh, the inherited Bandit backlog reviewed finding by finding, Pillow 13.0.0 / Weespas on Python 3.12, the database access matrix for dwelling records (OD-12); new owner decisions OD-18, OD-19 |
| 12d | [m5-2/ws1-bandit-closure-report.md](m5-2/ws1-bandit-closure-report.md) | **M5.2 WS1 Bandit closure and acceptance verification:** the last five Bandit findings closed in the M3 input downloader (HTTPS-only allowlist, redirect and resolved-address checks, timeouts, size limits); §16 the acceptance verification — outcome **NOT COMPLETE** (CHIRPS size limit unverified), environment-proxy decision OD-20. The [owner decision register](m5-2/owner-decision-register.md) now runs OD-1 … OD-21 |
| 12b | [14-m6-3d-twin-baseline.md](14-m6-3d-twin-baseline.md) | **Milestone 6 (implementation candidate):** LoD1 building tiles (OGC 3D Tiles 1.1) from the M4 inventory, terrain, authenticated delivery, the 3D view with selection by `wsp_id` / candidate, the renderer comparison harness; what was verified on the real pilot, what Stage 2 must still do |
| 12e | [15-commerce-development-plan-m7-m13.md](15-commerce-development-plan-m7-m13.md) | **Commerce workstream across M7 – M13 (planned, owner directive 2026-12-04):** one Commerce work package per milestone (identity → governance and isolation → operations → money → discovery → shop floor → reputation and acceptance), feature traceability F-01 … F-55, integration contracts, open decisions OD-27 … OD-39 — start here for any milestone's Commerce scope |
| 12f | [16](16-m7-csv-data-contribution.md) · [17](17-m7-engineering-hardening-2026-12-05.md) · [18](18-m7-security-hardening-2026-12-06.md) · [20](20-m8-flood-hazard-screening.md) · [21](21-m8-hardening-completion-2026-12-07.md) · [22](22-m9-landslide-susceptibility-screening.md) · [23](23-m10-critical-infrastructure.md) · [25](25-m11-urban-planning-and-commerce-discovery.md) | **Milestone records M7 – M11** (engineering records; none is an Owner acceptance). The Commerce work-package records are in [`docs/commerce/`](../commerce/) |
| 12g | [m12/assignment-2026-12-17.md](m12/assignment-2026-12-17.md) | **M12 and prior-milestone hardening — the Owner's assignment of 2026-12-17 as requirements:** H-C11, H-C10, H-SEED, M12-COND, M12-ACC, M12-BIM, M12-INSAR, AC-C12-1 … 8. The M12 Core record (`26-m12-building-condition-and-property-intelligence.md`) and the WP-C12 record (`docs/commerce/wp-c12-acceptance-record.md`) are written by their workstreams; the DPIA draft is [`docs/privacy/dpia-m12-building-condition-and-shop-floor.md`](../privacy/dpia-m12-building-condition-and-shop-floor.md) |
| 12h | [24-m17-regional-accessibility-adaptive-security-pq-agility.md](24-m17-regional-accessibility-adaptive-security-pq-agility.md) | **M17 (defined, not started):** the final milestone of the original M1 – M17 programme; §12 its relation to M18 – M23 |
| 12i | [`docs/product/`](../product/README.md) | **The product programme M13 – M23 (added 2026-12-17):** [integrated roadmap](../product/roadmap-m13-m23.md) (one section per milestone: scope, agreed / proposed / open decisions, users and surfaces, foundations, gates, proposed acceptance), [the two data pathways](../product/two-tap-data-pathways.md), the [Product Capability Register](../product/capability-register.md) (including orphaned backend capability), and the Owner's [source documents](../product/source/) |
| 12j | [milestones/](milestones/README.md) | **The single source of truth for "where is M<N>?":** machine-readable milestone definitions, recorded results and the generated [STATUS.md](milestones/STATUS.md); the development standard and the `pe-audit` tool |
| 13 | [engineering-acceptance-register.md](engineering-acceptance-register.md) | **The engineering acceptance register:** every engineering requirement of the current phase with its numerical target, test conditions, command, measured result, status and evidence; the requirements deferred to real-world evaluation; ADC-01 … ADC-12 |
| — | [../engineering-collaboration-standard.md](../engineering-collaboration-standard.md) | **The owner's permanent engineering collaboration standard** (Part I: ownership, prompts, regression and privacy acceptance, defect verification, evidence, human review, publication approval) with the dated assignment of 2026-12-01 (Part II: the sequencing direction — engineering phase first, then the full-scale data population, then real-world evaluation) |
| — | [../privacy/](../privacy/README.md) | **The platform privacy and data-access policy** (canonical), its requirements traceability record, the access matrix and the recommended retention schedule — cross-cutting; implemented inside the existing milestones |
| — | [decisions/](decisions/README.md) | Architecture decision records ADR-0001 to ADR-0015 (0013 rainfall providers, 0014 adaptive data contribution, 0015 Commerce workstream M7 – M13; added 2026-12-17: 0016 programme extension M18 – M23, 0017 two data pathways) |
| — | Diagrams: [system context](diagrams/01-system-context.md) · [containers](diagrams/02-container-architecture.md) · [data lifecycle](diagrams/03-data-lifecycle.md) · [identity ERD](diagrams/04-asset-identity-erd.md) · [trust boundaries](diagrams/05-security-trust-boundaries.md) | Mermaid |

## Ground rules this package enforces

1. Synthetic data is never described as an observation. The current InSAR active generation is
   synthetic: `InSAR-Final-main/docs/DATASETS.md` §8.
2. No observation does not mean low risk or safe ([02 §4.4](02-target-architecture.md#44-coverage-model)).
3. Indicators are not safety certifications, evacuation orders or demolition determinations
   ([06 §6.3](06-security-privacy-governance.md#63-what-indicators-must-never-claim)).
4. External identifiers are cross-references, never Weespas identity
   ([ADR-0003](decisions/ADR-0003-permanent-weespas-identity.md)).
5. No licence is treated as permitting commercial use until its text is verified and reviewed.

## Relationship to existing documentation

This package does not replace `work_flow.md`, `SECURITY.md`, `InSAR-Final-main/docs/DATASETS.md`
or `InSAR-Final-main/docs/risk_model.md`. It references them. Where they conflict with the code,
the conflict is recorded in [01 §6](01-current-state-audit.md#6-documentation-vs-code-inconsistencies)
and left for the named milestone to fix.

## Where to start now

1. The status table above, then the [engineering acceptance register](engineering-acceptance-register.md).
0. *(2026-12-17)* [`milestones/STATUS.md`](milestones/STATUS.md) for the live state, and the
   [product roadmap](../product/roadmap-m13-m23.md) for what comes after M12. Items 1 – 4 below are the list of
   2026-11-30; the decision register now runs OD-1 … OD-57 (its "Update — 2026-12-17" lists every open decision).
2. The open owner decisions: [m5-2/owner-decision-register.md](m5-2/owner-decision-register.md) (OD-1 … OD-21, reviewed 2026-11-30) and
   [m5-1/owner-decisions.md](m5-1/owner-decisions.md) (D-1 … D-12).
3. The next milestones and their dependencies: [07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping).
4. The licence verification backlog in [03 §4](03-data-source-catalogue.md#4-verification-backlog-blocking-items).
