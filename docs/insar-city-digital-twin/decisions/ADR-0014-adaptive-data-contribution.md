# ADR-0014: Weespas as an adaptive, multi-purpose geospatial data-contribution platform

- **Decision ID:** ADR-0014
- **Status:** Agreed — as a **binding architectural principle** (owner directive of 2026-11-30). **Not implemented**:
  see the implementation status table below.
- **Date:** 2026-11-30
- **Requirement IDs:** ADC-01 … ADC-12 (this record), tracked in
  [`../engineering-acceptance-register.md`](../engineering-acceptance-register.md) §ADC.

## Problem
Weespas must not become an application where users upload files for storage. Authorised professionals contribute data
for different purposes:
- field survey measurements and observations;
- ground-control points;
- building footprints and features;
- infrastructure and asset information;
- independently labelled reference datasets;
- validation and training datasets;
- environmental and rainfall data.

Each kind has its own schema, accuracy, provenance, intended use and validation requirements.

Today a new dataset needs engineers to wire it into every downstream service by hand. For example:
- the M3 layers arrive through an operator-run validator and ingester;
- the M5 reference labels have two empty tables and no upload path.

The platform therefore cannot improve from properly contributed data.

## Decision
Weespas evolves into a platform where accepted contributions flow automatically, traceably and reversibly to the
services that need them:

1. **Submit** (ADC-01). Authorised contributors submit a dataset through a platform interface and declare its purpose
   from a registered catalogue of purposes.
   - Contributors: engineers, surveyors, geospatial analysts and other authorised data contributors.
   - Purposes: survey measurements, ground control, footprints, infrastructure, reference labels, training,
     validation, rainfall, and others the catalogue registers.
2. **Identify** (ADC-02). The system records the declared purpose and identifies the source, format, CRS and the
   metadata the purpose requires.
3. **Validate** (ADC-03). Automated checks run for every submission:
   - integrity: checksums, completeness, readability;
   - structure: schema, geometry, CRS, extents;
   - purpose-specific quality: positional accuracy claims, label completeness, value ranges, licence and provenance.
4. **Quarantine** (ADC-04). An invalid, incomplete or untrusted dataset is rejected or quarantined with its reasons.
   Nothing from it reaches operational data.
5. **Register** (ADC-05). An accepted dataset is registered with its provenance, owner, version, licence, intended
   use and full validation history. Registered versions are immutable; a correction is a new version.
6. **Make available** (ADC-06). An accepted dataset becomes available automatically to the downstream services,
   pipelines and analytical workflows that subscribe to its purpose. No per-dataset code change is needed.
7. **Refresh** (ADC-07). Indexes, derived datasets and products that depend on the dataset are refreshed automatically
   and recorded as new generations.
8. **Adapt** (ADC-08). Where a purpose allows it, accepted data drives controlled improvement:
   - matching calibration;
   - classification;
   - model calibration or training.

   Every model or profile update is versioned with its training-data references and evaluated automatically against
   configured acceptance criteria.
9. **Promote or hold back** (ADC-09). A candidate passes its quality and safety gates before it is promoted. A failed
   candidate is held back, and the previous working version stays in service.
10. **Traceable, reproducible, reversible** (ADC-10). Every acceptance, promotion and rollback is audited and
    reproducible from recorded inputs, and any promotion can be rolled back.
11. **Independent approval where required** (ADC-11). Where a purpose demands it, an authorised approver who is
    neither the contributor nor the evaluation run approves activation. Examples: a production admission policy, or a
    calibration profile that changes operational matching. Uploading data never makes it ground truth, and a
    calibration run never approves its own policy.
12. **Measurable** (ADC-12). Every stage has numerical engineering acceptance criteria, recorded in the register before
    that stage is built:
    - upload processing time;
    - rejection of invalid, incomplete and corrupted files;
    - propagation latency to subscribers;
    - promotion and rollback correctness.

## Implementation status (2026-11-30)

| Capability | State | Where |
|---|---|---|
| Provenance, lineage and generation model that every registered dataset needs | **Implemented** (M2) | `twin` schema: `data_source`, `dataset_generation`, `provenance`, `processing_run`, `processing_input`, append-only guards |
| Validation-before-registration pattern (gate, then register; failed layers keep provenance only) | **Implemented for operator-run pipelines** (not for user contributions) | `dev/m3qa` + `twin/ingest_m3.py`; `dev/rainfall` + `twin/ingest_rainfall.py` |
| Field-observation contract (an authenticated person's observation with review) | **Partially implemented** (schema only; no upload interface) | `twin/migrations/0002` (`observation`, `field_observation_detail`, `observation_review`) |
| Reference labels for matching evaluation | **Partially implemented** (two empty tables and a measurement function; no upload) | `twin/migrations/0007` (`match_label_set`, `match_label`); `12-m5-2-identity-operations.md` §12c |
| Contributor roles and credentials (engineer, surveyor, analyst) | **Planned for a future milestone** | M13 (credential records, evidence workflow) |
| Upload interfaces, purpose catalogue, automated purpose-specific validation, quarantine (ADC-01 … ADC-05) | **Planned for a future milestone** | proposed: M13, extended (see mapping) |
| Automatic downstream availability and refresh (ADC-06, ADC-07) | **Planned for a future milestone** | proposed: M13, extended; M16 for production operation |
| Controlled adaptation, evaluation, promotion and rollback of models and profiles (ADC-08 … ADC-11) | **Planned for a future milestone**; the first use (matching calibration from reference labels) is **deferred to real-world evaluation** | the staff-operated reference-data and calibration workflow (`12-…` §12c), after the engineering phase |

## Reconciliation of 2026-12-04 — the initial M7 CSV contribution slice

*Dated addition. Nothing above is rewritten: the implementation status table of 2026-11-30 records what was true on
that day, and the allocations of ADC-01 … ADC-12 below are unchanged.*

On 4 December 2026 the Project Owner directed that M7 deliver an **initial Weespas professional CSV data
contribution**: a durable, authenticated, purpose-declared CSV submission capability for structured field observations
and reference measurements, to prepare the later real-world matching evaluation. Four things are now distinct and must
not be read as one:

| | What it is | State on 2026-12-04 | Where it is allocated |
|---|---|---|---|
| **(a) The initial M7 CSV contribution slice** | One vertical slice: an explicitly authorised contributor submits a CSV file for one of two declared purposes (`match_reference_labels`, `field_observations`); the file is stored verbatim with its SHA-256, validated, rejected or quarantined with reasons, or registered as an immutable dataset version that the workflow of its purpose can read | **Implemented** — contract, behaviour, tests and limits in [`../16-m7-csv-data-contribution.md`](../16-m7-csv-data-contribution.md); code `twin/contributions/`, `twin/api/contributions.py`, twin migration `0016` | **M7**, by the Owner direction of 2026-12-04 |
| **(b) The wider adaptive-data-contribution platform, ADC-01 … ADC-12** | The purpose catalogue as a registered, extensible service; every data kind of §Problem; subscriptions and automatic refresh of derived products; controlled adaptation, evaluation, promotion and rollback; independent approval; numerical acceptance criteria per stage; the professional credential workflow | **Planned for a future milestone — not implemented.** The slice (a) implements none of ADC-01 … ADC-12 as a requirement: it is one fixed pair of purposes with no catalogue service, no subscription mechanism, no refresh, no adaptation, no promotion and no approval workflow | **Unchanged**: M13 (extended) for ADC-01 … ADC-07 and ADC-10; the real-world evaluation phase for ADC-08, ADC-09 and ADC-11; M16 for the production operation of ADC-06 and ADC-07 (§Milestone mapping below) |
| **(c) The D-3 real-world matching evaluation** | Commissioning, labelling and measuring matching quality against an independent real-world reference ([`../m5-2/ground-truth-acquisition-plan.md`](../m5-2/ground-truth-acquisition-plan.md)) | **Deferred by the Owner. Not run.** The slice (a) gives that evaluation a way to receive its label sets — with the calibration and evaluation sets kept apart by the database — and nothing more. No real label set exists; nothing measured on the synthetic fixtures of the test suite is accuracy evidence | After the engineering milestones (owner decisions D-2, D-3) |
| **(d) Production operation and propagation SLAs** | Numerical targets for upload processing time, propagation latency to subscribers, refresh, promotion and rollback (ADC-12), and their operation in production | **Not defined, not measured.** The slice (a) states no latency or throughput target and claims none | M16 (ADC-06 / ADC-07 operation); ADC-12 criteria are recorded before each stage is built |

**OD-21 does not block the slice.** OD-21 decides whether M13's scope is extended to carry ADC-01 … ADC-07 or a
dedicated workstream is created. The slice (a) is delivered in M7 by the Owner's direction of 2026-12-04 and neither
answers nor depends on OD-21; OD-21 stays open for the platform (b).

**What the slice reuses rather than builds.** Registration goes through the existing generation, lineage and
publication tables (`dataset_generation`, `publication_event`, `active_publication`, `processing_run`,
`processing_input`, `provenance`), the existing label tables (`match_label_set`, `match_label`) and the existing
observation tables (`observation`, `field_observation_detail`, `observation_review`). Authentication is the existing
Weespas session and session authority; the write path is the existing "one credential files, another applies"
pattern of the reviewer's decisions. No second ingestion framework, queue or authentication exists.

**Rules of this record that the slice already keeps.** An uploaded file is not ground truth because it was uploaded
(ADC-11): a label set records what its contributor *declared* about its independence and is approved by nobody; no
`match_validation` row is written, and no matching threshold, policy or profile changes when a dataset is accepted.
Calibration and evaluation label sets never share a pair (the rule of twin migration 0015, which the slice feeds). Nothing of a rejected or quarantined file reaches an
operational table (the intent of ADC-04).

**One permission is missing and is an Owner decision** (16 §3): Weespas has no verified "professional contributor"
permission that the twin could read. Until the Owner decides one, a contributor is an account the Owner names per
environment — nobody by default.

## Milestone mapping (proposed — owner confirmation needed)
No new milestone number is created and no sequencing is changed. The mapping onto the existing roadmap
([07 §2](../07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)) is:

- **M13 — Field Intelligence and Professional Verification** (its existing scope: credential records, assignments,
  evidence workflow, object-storage evidence) carries ADC-01 … ADC-07 and ADC-10 as an **extension of its scope**. This
  is where professional contributors and their evidence already live.
- **The real-world evaluation phase** that follows the current software engineering phase carries ADC-08, ADC-09 and
  ADC-11 for their first purpose: independently labelled reference data, matching evaluation and calibration profiles
  (`12-…` §12c; owner decisions D-2, D-3).
- **M16 — Production hardening** carries the production operation of ADC-06 and ADC-07: SLOs for propagation and
  refresh.

Whether M13's scope is extended this way, or a dedicated workstream is created, is the owner's decision
(OD-21 in `m5-2/owner-decision-register.md`).

## Alternatives considered
- File storage with manual engineering integration per dataset (rejected by the owner: no continuous improvement).
- Fully automatic retraining and promotion without gates (rejected: unsafe; a bad contribution would reach operation).

## Reasons for selection
- The platform's value grows with the professional data it can absorb.
- Gates, versioning and rollback keep that growth safe and auditable.

## Trade-offs
- A purpose catalogue and per-purpose validators are real engineering work for every new data kind.
- Automatic propagation needs strict provenance so that a bad version can be traced and withdrawn.

## Dependencies
- ADR-0003 (permanent identity), ADR-0004 (provenance), ADR-0009 (coverage states).
- `06-security-privacy-governance.md` (access categories, professional governance).
- M13 credential source (R-04).

## Risks
- **Contaminated operational data**, mitigated by quarantine and gates (ADC-03, ADC-04, ADC-09).
- **Silent behaviour change**, mitigated by versioned promotion and rollback (ADC-09, ADC-10).
- **Licence and privacy of contributed data**, mitigated by declaring them at submission and by DPIA (D-6).

## Evidence
- The owner directive of 2026-11-30.
- `README.md` (root) §Weespas data-contribution vision.
- `weespas/STATE.md` §Direction.
- `12-m5-2-identity-operations.md` §12c (the reference-data workflow this generalises).
