# ADR-0004: Provenance, confidence and bi-temporal assertions

- **Decision ID:** ADR-0004
- **Status:** Recommended — awaiting validation
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Material attributes and analytical outputs must be traceable. InSAR has generation manifests (`scripts/datasets.py`) but records no source versions for Open Buildings, SoilGrids, CHIRPS or GRACE.

## Decision
Every geometry version, attribute assertion, observation and result references a `provenance` record. Attributes are stored as bi-temporal assertions. A missing record surfaces as `PROVENANCE MISSING`, never as verified. Existing InSAR manifests map into `processing_run`.

## Alternatives considered
(a) Columns on the asset table (current InSAR style). (b) A free-text source note.

## Reasons for selection
Columns cannot hold conflicting or historical values. Free text is not queryable.

## Trade-offs
Storage and query complexity: the 'current value' views must be fast.

## Dependencies
ADR-0001, ADR-0003.

## Risks
Performance of the history views (P-03).

## Evidence
`InSAR-Final-main/backend/scripts/datasets.py`, `provenance.py`.
