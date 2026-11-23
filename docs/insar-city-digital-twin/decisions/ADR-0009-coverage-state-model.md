# ADR-0009: Explicit coverage states per layer, admin unit and dimension

- **Decision ID:** ADR-0009
- **Status:** Recommended — awaiting validation
- **Date:** 2026-11-24 (Milestone 1)

## Problem
An area must never appear analysed just because a basemap covers it, and no data must never read as low risk.

## Decision
Coverage records per (layer, admin unit, dimension) with 10 states and numeric fractions. The API returns the coverage state instead of a value when a result is not validated ([02 §4.4](../02-target-architecture.md#44-coverage-model)).

## Alternatives considered
(a) Implicit coverage from data presence. (b) Per-dataset extent polygons only.

## Reasons for selection
(a) is exactly the failure mode to prevent. (b) does not express quality or freshness.

## Trade-offs
More metadata to maintain.

## Dependencies
ADR-0002 (H3 res 9 aggregation).

## Risks
Keeping coverage records current.

## Evidence
`weespas/services/insar_verify_tasks.py` precedent.
