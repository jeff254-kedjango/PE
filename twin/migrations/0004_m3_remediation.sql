-- twin 0004 — M3 outstanding remediation (docs/insar-city-digital-twin/09-m3-environmental-acceptance.md §R).
--
-- Reference data only (no table or column changes):
--   * two M3 sources produced by the remediation: the SoilGrids 2.0 native-lattice extracts (they replace the
--     resampled WCS subsets of m3.soilgrids_2, which stays for the historical record) and the slope derivative of
--     the Copernicus DEM, which is a SURFACE model;
--   * the licence text of the M3 sources, restated from the provider documents now stored as evidence
--     (DATA_ROOT/licences/, indexed in licence-evidence.json). licence_verified stays FALSE for every source:
--     the legal review of ADR-0008 (Q-08) has not taken place, and the tooling draws no legal conclusion.

INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified, permitted_use, notes) VALUES
 ('m3.soilgrids_2_native', 'SoilGrids 2.0 native 250 m lattice extracts (ISRIC global VRTs, integer source windows)', 'external_reference',
  'ISRIC — World Soil Information', 'DS-ENV-009',
  'CC-BY 4.0 (ISRIC README and SoilGrids documentation, stored as evidence; README SHA-256 equals the ISRIC-published checksum)', false,
  'attribution to ISRIC / Poggio et al. 2021; legal review pending (ADR-0008)',
  'replaces the resampled WCS subsets of m3.soilgrids_2 (kept as historical input)'),
 ('m3.slope_dsm_glo30', 'Slope (degrees) of the Copernicus DEM GLO-30 surface model, EPSG:32737 30 m (Horn 1981)', 'derived',
  'Weespas PE (derived from Copernicus DEM GLO-30 Public)', 'NOT APPLICABLE',
  'derived in-house; inherits the Copernicus WorldDEM-30 licence (custom ESA licence; notices required)', false,
  'slope of a Digital SURFACE Model — not bare-earth terrain slope; inherits the DEM''s unverified vertical accuracy', '');

UPDATE data_source SET licence = 'Copernicus WorldDEM-30 general-public licence (ESA, custom): reproduction, distribution, '
                                 'modification allowed; mandatory copyright and liability notices; indemnity — evidence stored; '
                                 'owner approval and legal review pending'
 WHERE source_id = 'm3.copernicus_dem_glo30';
UPDATE data_source SET licence = 'HydroSHEDS version 1 License Agreement (WWF, custom): no stand-alone redistribution; distribution only '
                                 'within derivative works under an end-user licence; indemnity; required attributions — evidence stored; '
                                 'owner approval and legal review pending'
 WHERE source_id IN ('m3.hydrobasins_v1c', 'm3.hydrorivers_v10');
UPDATE data_source SET licence = 'CC-BY 4.0 / public domain dedication (CHC CHIRPS3 page, stored as evidence) — retrieved via a third-party mirror'
 WHERE source_id = 'm3.chirps_v3_mirror';
UPDATE data_source SET licence = 'CC BY-IGO 3.0 (HDX dataset metadata of OCHA, stored as evidence)'
 WHERE source_id = 'm3.ocha_codab_ken';
UPDATE data_source SET notes = 'superseded by m3.soilgrids_2_native: these WCS subsets are resampled off the native lattice'
 WHERE source_id = 'm3.soilgrids_2';
UPDATE data_source SET name = 'M3 processing extents (county ∪ COD-AB county ∪ Level-12 upstream catchments + 2 km ground buffer)',
                       provider = 'Weespas PE (derived from geoBoundaries ADM1, OCHA COD-AB ADM1 and HydroBASINS L12)',
                       notes = 'ADR-0012 union policy; buffer built in a local azimuthal-equidistant CRS (the EPSG:6933 artifact is superseded)'
 WHERE source_id = 'm3.processing_extents';
