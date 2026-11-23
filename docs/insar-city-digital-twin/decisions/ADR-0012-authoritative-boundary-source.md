# ADR-0012: County boundary source

- **Decision ID:** ADR-0012
- **Status:** OPEN — external dependency (Q-01, R-01)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
County boundaries must be traceable to an identified source and version. No boundary data exists in the repository.

## Decision
Interim: geoBoundaries ADM1/ADM3 cross-checked with COD-AB ADM1/ADM2, after licence verification. Target: Survey of Kenya or county-provided boundaries under agreement. The processing extent is the union of sources.

## Alternatives considered
GADM (non-commercial licence, excluded).

## Reasons for selection
Only public options are viable now; the authoritative source is partner-dependent.

## Trade-offs
Interim boundaries are not legally authoritative.

## Dependencies
DS-ADM-001/002/006.

## Risks
Reporting denominators change when the source changes; versioned boundaries absorb this.

## Evidence
03 §2.A.
