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


**Identity decisions D-1 / D-2 (2026-12-04) — what they do and do not mean for licensing.** **D-1 — APPROVED, 4 December 2026** names footprints
"represented in Google Maps, Microsoft Maps or project-held documents". D-1 does **not** authorise scraping Google
Maps or Bing Maps, bypassing a service's terms, or redistributing protected data, and the implementation uses no map
service: the Google and Microsoft evidence is the openly licensed releases the M4 inventory already holds — Google Open
Buildings v3 (DS-BLD-002; CC BY 4.0 or ODbL at the user's choice, as recorded in 03) and Microsoft Global ML Building
Footprints (DS-BLD-004; the acquired `LICENSE` states CDLA-Permissive-2.0, 03 recorded ODbL — NOT VERIFIED) — plus
footprint documents the project itself holds (`footprints.project_held`, a new optional M4 source). Geometry is
retained only for these sources; a document whose terms forbid keeping its geometry is not placed in the acquisition.
Each source has its own admission policy (`owner.d-1.google`, `owner.d-1.microsoft`, `owner.d-1.project-held`), so a
restriction on one provider can be applied by withdrawing that policy without stopping the others. OpenStreetMap
(ODbL share-alike, Q-08) is not named by D-1 and is not admitted. **Nothing in `data_source` was changed by
migration `0015`**: `licence_verified = false`, `internal_use = not_authorized`, `distribution_clearance =
pending_legal_review` for every footprint source, exactly as before. This ADR's status stays **OPEN — needs legal
review (Q-08)**, and D-4 (M5.1 register) stays open: nothing derived from these identities may be published,
exported or redistributed on the strength of D-1.
