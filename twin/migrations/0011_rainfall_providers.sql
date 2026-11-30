-- twin 0011 — rainfall providers: TAMSAT 3.1 and NASA GPM IMERG V07B (owner decision of 2026-11-30: the supported
-- rainfall sources; CHIRPS is no longer a required dependency). Forward-only; 0001–0010 and their checksums are
-- untouched. No table, column, index, view, trigger or row of an earlier migration is removed or rewritten; no grant
-- is issued. The CHIRPS source row (m3.chirps_v3_mirror) and every CHIRPS raster asset stay as they are: they are the
-- record of the accepted M3 generation (backward compatibility), not a dependency of rainfall ingestion.
--
-- 1. Two data sources (reference data: written here, by the migration owner, never by a runtime credential).
--    They are separate sources and separate layers — two satellite-derived ESTIMATES made differently, on different
--    grids, in different units — and nothing in the schema relates or merges them.
-- 2. raster_asset.storage_area may also be PE_RAINFALL_DATA_ROOT: the rainfall data root is kept apart from the
--    accepted M3 data root (dev/rainfall/README.md), so the M3 inventory of that root does not change.

INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes, internal_use, distribution_clearance, legal_review) VALUES
 ('rain.tamsat_v3_1', 'TAMSAT Rainfall Estimate (RFE) v3.1, monthly, 0.0375°', 'external_reference',
  'TAMSAT Research Group, University of Reading', 'DS-FLD-015',
  'CC BY 4.0 (TAMSAT Data Policy, February 2017; stored as evidence)', true,
  'attribution and the TAMSAT citations required — internal engineering use; external distribution pending legal review',
  'satellite-derived estimate (Meteosat TIR cold-cloud duration, gauge-calibrated); monthly total in mm; Africa only',
  'authorized_internal_engineering', 'pending_legal_review', 'pending'),
 ('rain.gpm_imerg_v07b', 'GPM IMERG Final Precipitation L3 monthly 0.1° V07 (V07B)', 'external_reference',
  'NASA GSFC; distributed by NASA GES DISC', 'DS-FLD-010',
  'NASA EOSDIS open data use guidance (CMR UseConstraints) — licence text NOT VERIFIED', false,
  'cite doi:10.5067/GPM/IMERG/3B-MONTH/07 — internal engineering use; external distribution pending legal review',
  'satellite-derived estimate (GPM passive microwave + IR, Final Run, GPCC gauge-adjusted); monthly mean rate in mm/hr',
  'authorized_internal_engineering', 'pending_legal_review', 'pending');

ALTER TABLE raster_asset DROP CONSTRAINT raster_asset_storage_area_check;
ALTER TABLE raster_asset ADD CONSTRAINT raster_asset_storage_area_check
    CHECK (storage_area IN ('PE_M3_DATA_ROOT', 'PE_M3_DERIVED_ROOT', 'PE_RAINFALL_DATA_ROOT'));
