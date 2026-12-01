# ADR-0013: Rainfall providers — TAMSAT 3.1 and NASA GPM IMERG V07B

- **Decision ID:** ADR-0013
- **Status:** Agreed (owner directive of 2026-11-30)
- **Date:** 2026-11-30
- **Implementation:** `dev/rainfall/` (acquire → process → validate → bundle), migration `twin/migrations/0011_rainfall_providers.sql`,
  `twin/ingest_rainfall.py`. Status and measured results: `dev/rainfall/README.md`; acceptance criteria RAIN-01 … RAIN-12 in
  [`../engineering-acceptance-register.md`](../engineering-acceptance-register.md).

## Problem
M3 rainfall came from CHIRPS v3, retrieved from a third-party mirror because the provider's server
(`data.chc.ucsb.edu`) is unreachable from the acquisition host (timeouts on HTTPS, HTTP, FTP and rsync; measured again
2026-11-30). No CHIRPS v3 Africa file could be measured. Rainfall therefore depended on a source that could not be
retrieved from its publisher.

## Decision
Two rainfall providers are supported, each as its own layer and its own data source:

| | TAMSAT 3.1 | NASA GPM IMERG V07B |
|---|---|---|
| Product | TAMSAT RFE v3.1 monthly (`rfe`) | GPM_3IMERGM V07 (file version V07B), `Grid/precipitation` |
| Method | Meteosat thermal-infrared cold-cloud duration, calibrated against a rain-gauge archive | GPM passive microwave + infrared, Final Run, adjusted with the GPCC monthly gauge analysis |
| Quantity, unit | monthly total, **mm** | monthly mean rate, **mm/hr** |
| Grid | 0.0375°, Africa | 0.1°, global |
| Period on the archive | 1983-01 … 2026-10 (526 files) | 1998-01 … 2025-09 (333 granules) |
| Access | public HTTPS | public metadata; data needs NASA Earthdata Login |
| Licence | CC BY 4.0 (TAMSAT Data Policy 2017) — verified | NASA EOSDIS open data guidance — licence text not verified |

Rules:
- **Both are satellite-derived estimates, not measurements.** They are never merged, averaged or substituted for each
  other. A value converted to a common unit (`monthly_total_mm`) is still that provider's estimate.
- **Cells and values are not resampled.** Each crop holds the provider's own cells, values and unit, on the provider's
  grid, cut to the corrected M3 processing extents. The only change is that fill values become NoData.
- **CHIRPS is kept for backward compatibility only.** The accepted M3 generation and its CHIRPS crops, data source row and
  raster assets stay as the historical record. CHIRPS is not required to complete rainfall ingestion.

## Alternatives considered
- Keep trying the CHIRPS server, or keep the mirror (rejected: the server is unreachable, and the mirror is not the publisher).
- One provider only (rejected: TAMSAT covers Africa only and is IR-based, while IMERG is global and microwave-based with
  gauge adjustment; the owner chose both).
- Resample both to one grid and blend them (rejected: no scientifically justified blending method has been approved, and
  blending would erase the difference in method).

## Reasons for selection
- Both are retrievable from their publishers.
- Both have documented methods, versions and citations.
- They differ in method, so each is a check on the other.

## Trade-offs
- Two layers, two units and two grids to keep apart.
- IMERG needs per-user Earthdata Login credentials.
- TAMSAT's server is slow: about 20 KB/s measured, so the full archive is a long resumable operator run.

## Dependencies
- M3 corrected processing extents (`PE_M3_DERIVED_ROOT`).
- ADR-0001 (rasters stay files) and ADR-0009 (coverage states).
- Catalogue entries DS-FLD-010 (IMERG) and DS-FLD-015 (TAMSAT).

## Risks
- **IMERG is not verified on a real granule.** No Earthdata credentials exist on the build host, so only the archive's
  metadata (sizes, names) is verified for real; the IMERG reader and the login flow are verified on files and a server
  that reproduce the published structure — synthetic fixtures, not provider data. The real CMR record of the 2020-01
  granule publishes no checksum (observed 2026-12-01): when a provider publishes one it is verified, otherwise the
  integrity checks are the exact published size and the reader's structural checks.
- **CHIRPS access is not a blocker and is not worked on.** CHIRPS remains only as the record of the accepted M3
  generation (its data source row, its raster assets, the M3 validator's inventory): backward compatibility, not a
  rainfall dependency.
- **Legal review of both sources is pending.**

## Evidence
- `dev/rainfall/README.md` §Evidence.
- `.ci-work/engineering-phase/evidence/rainfall/` (git-ignored; present in the checkout that produced it): the real
  TAMSAT 2020 acquisition, processing, validation, reproducibility, twin ingestion and the interrupted-download
  recovery of 2026-12-01; the IMERG acquisition stopped at the credentials. Register rows RAIN-01 … RAIN-12.
- Implementation since the decision (2026-12-01, `dev/rainfall` 1.1.0): a published checksum is verified when the
  provider publishes one; the validation result is recorded with the crops it covers and consumers read only validated
  crops; the bundle is reproducible (no wall-clock time), so a repeated bundle is the same generation in the twin.
