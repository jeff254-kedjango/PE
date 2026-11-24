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

**M3 (2026-11-24)** — [09 §5.1](../09-m3-environmental-acceptance.md#51-boundaries): geoBoundaries
(KEN-ADM1-32016919) and OCHA COD-AB both have 47 valid counties. National area-weighted IoU is 98.21 %; the
symmetric difference is 6.67 % for Nairobi, 9.93 % for Mombasa and 2.45 % for Nakuru. Their code systems are
not equivalent (only 2 of 47 digits agree), so they are kept side by side in `admin_unit_source_code`.
geoBoundaries remains the operational baseline; the decision is still **OPEN**.

**M3 remediation (2026-11-24)** — [09 §R](../09-m3-environmental-acceptance.md): the corrected processing extents
apply this ADR's interim text literally — "the processing extent is the union of sources": core = geoBoundaries
county ∪ COD-AB county ∪ the Level-12 upstream closure of the basins intersecting either. geoBoundaries remains the
operational code baseline. Neither source is claimed to be legally authoritative; the validator records this as a
limitation that needs the owner's explicit acceptance (`boundary_authority_adr0012`). Status remains **OPEN**.

**M3 final remediation (2026-11-24) — OWNER DECISION (operational policy).** The project owner approved the interim
operational boundary approach (`dev/m3qa/owner-decisions.json` → `boundary_authority_adr0012`, brief §3.1):

- geoBoundaries Kenya ADM1 is the **operational baseline** and supplies the operational county identifiers;
- OCHA COD-AB Kenya ADM1 is kept as an **independent cross-check**;
- both sources and their source-specific identifiers are retained;
- the processing extents keep the **union policy** above.

**Limitations that stay in force:**

- neither source is the legally authoritative surveyed or cadastral boundary, and none is claimed;
- the approval does **not** cover either source's licence (geoBoundaries' licence is known only from the aggregator's
  declaration — legal review pending, ADR-0008);
- reporting denominators will change when an authoritative source arrives.

The *authoritative source* question remains **OPEN** (target: Survey of Kenya / county agreements; framework F-10).
