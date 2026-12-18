# ADR-0017: Two data pathways — development and production share one code path, switched by the environment setting

- **Decision ID:** ADR-0017
- **Status:** **Owner direction (2026-12-17), implemented as binding engineering design by the lead engineer.** No
  signed Owner decision exists for it and none is implied.
- **Date:** 2026-12-17

## Problem
Earlier engineering rounds stopped the development seeder and every building-linked feature because no admitted
real building identity exists anywhere the project can reach (the M4 run needed for registration is lost; register
"Update — 2026-12-16 (round 3)"). The Owner's direction: build the complete software side first on synthetic
development data, then go to the ground for real data — two pathways, "like switching a tap from hot to cold".
The genuine M4 candidate footprints are available in the M6 tiles.

## Decision
The rule is stated once, in [`docs/product/two-tap-data-pathways.md`](../../product/two-tap-data-pathways.md). In
summary: the tap is each service's **existing** environment setting (`COMMERCE_ENV`, `TWIN_ENV`, Weespas
`APP_ENV`); the development tap has development building identities — issued by the Twin's own identity authority
for genuine M4 candidate footprints under a non-real evidence class — and seeded shops linked through the real
reference workflow, all labelled "Development data"; the production tap accepts only genuine, active, admitted,
real-data identities with an allowlisted origin and refuses everything synthetic server-side; synthetic provenance
survives every service boundary.

## Alternatives considered
(a) Wait for real identities — rejected by the Owner's direction. (b) A new "mode" flag independent of the
environment — rejected: a second authority that can disagree with the environment setting. (c) Treat candidate ids
as identities in development — rejected: a `candidate_id` is never presented as a `wsp_id` (ADR-0003).

## Reasons for selection
Same code and same interface on both pathways; no new authority; the database itself refuses a development
identity as a real-data admission (twin migration `0007` guards).

## Trade-offs
Development evidence proves the software, not real-world accuracy: every acceptance record must keep the two kinds
of evidence apart.

## Dependencies
ADR-0003 (permanent identity), ADR-0004 (provenance and evidence classes), ADR-0009 (coverage states).

## Risks
Synthetic data mistaken for real (07 R-13) — mitigated by labels on every surface, provenance across service
boundaries and server-side production refusal.

## Evidence
`twin/identity/development.py`; `twin/api/discovery_eligibility.py`; `dev/seed/`;
[`docs/commerce/development-seed.md`](../../commerce/development-seed.md).
