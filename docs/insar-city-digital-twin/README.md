# InSAR City Visualisation and Digital Twin — Milestone 1 architecture package

Milestone 1 is the architecture, data-readiness and specification baseline for a geospatial
intelligence and digital twin platform. It covers the **complete administrative territories of
Nairobi, Mombasa and Nakuru counties**.

> **Status:** documents 01–07 are the PROPOSED architecture (Milestone 1). Milestone 2 implemented
> the spatial-core foundation described in [08](08-m2-spatial-foundation.md); everything else remains
> proposed.
>
> - Statements about existing code are sourced to repository paths in
>   [01-current-state-audit.md](01-current-state-audit.md), as of baseline commit `694fd0e`.
> - All performance figures are targets and are **NOT MEASURED**.
> - All external data facts carry an evidence grade (see [03](03-data-source-catalogue.md)).
> - No external dataset has been acquired.

## Reading order

| # | Document | Contents |
|---|---|---|
| 1 | [01-current-state-audit.md](01-current-state-audit.md) | Verified inventory of every service, app, store, API, pipeline, auth mechanism and test suite; doc-vs-code inconsistencies |
| 2 | [02-target-architecture.md](02-target-architecture.md) | Target containers, data-store roles, geographic architecture, CRS, coverage model, formats, frontend evaluation, 2D/3D/4D specification |
| 3 | [03-data-source-catalogue.md](03-data-source-catalogue.md) | 70+ candidate datasets with licence, access, quality and status; county readiness; verification backlog |
| 4 | [04-spatial-asset-data-model.md](04-spatial-asset-data-model.md) | Entity catalogue, permanent identity, matching, lineage, provenance and confidence |
| 5 | [05-performance-and-quality-specification.md](05-performance-and-quality-specification.md) | Reference environments, test protocol, performance budgets P-01–P-13, capacity estimates, data-quality metrics |
| 6 | [06-security-privacy-governance.md](06-security-privacy-governance.md) | Classification, access categories, controls, retention, evidence states, professional governance |
| 7 | [07-milestone-dependencies-and-risk-register.md](07-milestone-dependencies-and-risk-register.md) | Milestones 2–16, open questions, risk register |
| 8 | [08-m2-spatial-foundation.md](08-m2-spatial-foundation.md) | **Milestone 2 (implemented):** the `twin` PostGIS database, roles, migrations, the source-neutral provenance / observation contract, the InSAR publication boundary, CRS and performance measurements, verification evidence |
| 9 | [09-m3-environmental-acceptance.md](09-m3-environmental-acceptance.md) | **Milestone 3 (QA, integration, acceptance):** inventory, coverage and quality per county, boundaries, hydrology, processing extents, twin integration, performance; decision **PARTIALLY ACCEPTED** with the path to acceptance |
| 11 | [11-m5-1-identity-foundation.md](11-m5-1-identity-foundation.md) | **Milestone 5.1 (implemented, backend only):** persistence of the M4 inventory evidence (source records, candidates, pair evidence, run provenance), permanent `wsp:` identity issuance, controlled admission under an approved policy, lifecycle and lineage safeguards; reports in [m5-1/](m5-1/) — migration acceptance, ingestion and accounting, performance, security, browser-testing readiness, outstanding owner decisions. No policy is approved: no real candidate is admitted |
| 12 | [12-m5-2-identity-operations.md](12-m5-2-identity-operations.md) | **Milestone 5.2, Workstream 1 (implemented):** registration and reconciliation of permanent identities, cross-source matching with persistent version-bound proposals, reviewer adjudication (same / different / split / merge / not a building), lifecycle and lineage, the property hierarchy, the twin API and the identity-review workbench; matching quality and SRV-REF performance NOT VERIFIED |
| 12a | [m5-2/](m5-2/ws1-acceptance-gap-closure-report.md) | **M5.2 WS1 acceptance-gap closure:** [report](m5-2/ws1-acceptance-gap-closure-report.md) (security attribution and remediation, M3 QA stability, paired WS1.a / WS1.b performance, matching accuracy status, exposure review, browser E2E history, acceptance matrix) · [owner decision register OD-1 … OD-12](m5-2/owner-decision-register.md) · [real-world ground-truth plan](m5-2/ground-truth-acquisition-plan.md) (proposal) |
| 12b | [m5-2/ws1-residual-hardening-report.md](m5-2/ws1-residual-hardening-report.md) | **M5.2 WS1 residual security, identity-integrity and acceptance hardening:** reconciliation of the two trajectories' evidence; the `# nosec` audit and suppression gate; the cross-service JWT trust matrix (and the Weespas access-token fix); the twin API's route / control matrices (explicit environment, https to the session authority, no contract in production, explicit review grant, audit events, limits); database role / privilege matrix and the dwelling-privacy gap with a tested row-security prototype; idempotency review; vulnerability-gate and secret-scan corrections; key-path record; M3 crash, performance and sample-size reviews; the updated [owner decision register](m5-2/owner-decision-register.md) (OD-1 … OD-17). **M5.2 WS1 remains not accepted.** |
| — | [decisions/](decisions/README.md) | Architecture decision records ADR-0001 to ADR-0012 |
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

## Starting Milestone 2

Start with:

1. [07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping), row M2.
2. ADR-0001, ADR-0002, ADR-0005, ADR-0009, ADR-0010 and ADR-0012.
3. Open questions Q-01 to Q-03.
4. The licence verification backlog in [03 §4](03-data-source-catalogue.md#4-verification-backlog-blocking-items).
