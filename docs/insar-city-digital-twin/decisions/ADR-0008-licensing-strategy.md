# ADR-0008: Licensing and share-alike strategy for open sources

- **Decision ID:** ADR-0008
- **Status:** OPEN — needs legal review (Q-08)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Candidate sources include ODbL (OSM, Overture buildings, Microsoft), CC BY, non-commercial (FABDEM, GADM) and unknown terms (GACOS). See 03.

## Decision
Proposed direction, not settled: keep each source as a segregated layer with its licence record. Do not use NC-licensed data in commercial products. Determine with counsel whether the identity registry and derived attributes form a 'derivative database' under ODbL.

## Alternatives considered
(a) Avoid all ODbL sources. (b) Accept full share-alike for the inventory.

## Reasons for selection
Cannot be decided without counsel.

## Trade-offs
—

## Dependencies
Counsel.

## Risks
R-05.

## Evidence
03 §4.

**M3 final remediation (2026-11-24) — owner authorisation, legal review still OPEN.** The owner authorised internal
engineering and private database integration of the acquired M3 sources (`internal_engineering_use_authorized`). This
authorisation is **not** legal approval, and it does not permit publication, customer export or commercial
redistribution.

**How the states are recorded.** Migration 0005 keeps three states separate in `data_source`:

- `internal_use` = `authorized_internal_engineering`;
- `distribution_clearance` = `pending_legal_review`;
- `legal_review` = `pending`.

The validator excludes legal clearance from its technical gates and reports it as a separate, always-pending status.

**Terms and open questions.** Source terms and the exact open questions (for example HydroSHEDS 2.1.1 / 2.1.2, and
the identification of the Copernicus licence) are listed in 03 §M3. Status remains **OPEN — needs legal review
(Q-08)**.
