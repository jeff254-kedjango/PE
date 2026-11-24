"""What M3 expects, and where each expectation comes from.

Every acceptance threshold carries its authority:
  APPROVED       stated in docs/insar-city-digital-twin/05-performance-and-quality-specification.md
                 §6.4 / §6.5 or 07 (M3 row) — the acceptance authority;
  PRODUCT        a documented property of the source product (format, grid, classes, encoding);
  PROPOSED       a target this framework proposes where the specification is silent — reported,
                 never presented as approved;
  INFORMATIONAL  measured and reported, no pass/fail.
"""
from __future__ import annotations

COUNTIES = ("Nairobi", "Mombasa", "Nakuru")
COUNTY_SLUG = {c: c.lower() for c in COUNTIES}

# geoBoundaries ADM1 identifiers the existing processing extents were built with (operational
# baseline). OCHA codes are a DIFFERENT code system (KE030 is Baringo there, not Nairobi).
GEOBOUNDARIES_ISO = {"Nairobi": "KE-30", "Mombasa": "KE-28", "Nakuru": "KE-31"}
EXPECTED_SELECTED_BASINS = {"Nairobi": 33, "Mombasa": 42, "Nakuru": 107}   # as recorded at acquisition
BUFFER_M = 2000.0
HYDROBASINS_LEVEL = 12

# ---- manifest datasets and their files ------------------------------------------------------------
DATASETS = {
    "chirps_v3_monthly_m3_extent": {"dir": "rainfall/chirps_v3/monthly_m3_extent", "pattern": r"^chirps-v3\.0\.\d{4}\.\d{2}\.tif$", "count": 550},
    "copernicus_dem_glo30_public": {"dir": "elevation/copernicus_glo30", "pattern": r"^Copernicus_DSM_COG_10_[NS]\d{2}_00_[EW]\d{3}_00_DEM\.tif$", "count": 11},
    "esa_worldcover_2021_v200": {"dir": "landcover/worldcover_2021_v200", "pattern": r"^ESA_WorldCover_10m_2021_v200_[NS]\d{2}[EW]\d{3}_Map\.tif$", "count": 6},
    "soilgrids_2": {"dir": "soil/soilgrids_2", "pattern": r"^(nairobi|mombasa|nakuru)/[a-z0-9]+_\d+-\d+cm_(mean|uncertainty)\.tif$", "count": 252},
    "geoboundaries_ken_adm1": {"dir": "boundaries/geoboundaries", "pattern": r"^geoBoundaries-KEN-ADM1-(all\.zip|metadata\.json)$", "count": 2},
    "hydrobasins_africa_v1c": {"dir": "hydrology/hydrobasins", "pattern": r"^hybas_af_lev01-12_v1c\.zip$", "count": 1},
    "hydrorivers_africa_v10": {"dir": "hydrology/hydrorivers", "pattern": r"^HydroRIVERS_v10_af\.gdb\.zip$", "count": 1},
    "m3_processing_extents_level12_buffer2km": {"dir": "geography", "pattern": r"^m3_processing_extents_level12_buffer2km\.geojson$", "count": 1},
}
# Acquired inputs that exist on disk but have NO manifest record (reported, never added by the validator).
UNMANIFESTED_EXPECTED = {
    "ocha_codab_ken": {"dir": "boundaries/ocha_codab", "files": ("ken_admin_boundaries.geojson.zip", "source_metadata.json")},
}
OCHA_ARCHIVE = "boundaries/ocha_codab/ken_admin_boundaries.geojson.zip"
OCHA_METADATA = "boundaries/ocha_codab/source_metadata.json"
GEOBOUNDARIES_ARCHIVE = "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip"
GEOBOUNDARIES_METADATA = "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-metadata.json"
HYDROBASINS_ARCHIVE = "hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip"
HYDRORIVERS_ARCHIVE = "hydrology/hydrorivers/HydroRIVERS_v10_af.gdb.zip"
EXTENTS = "geography/m3_processing_extents_level12_buffer2km.geojson"

# ---- source licences / attribution (as recorded in the acquired metadata, or NOT VERIFIED) ----------
SOURCES = {
    "geoboundaries_ken_adm1": {"provider": "geoBoundaries (William & Mary geoLab); source RCMRD GeoPortal / Africa GeoPortal",
                               "licence_from": GEOBOUNDARIES_METADATA, "licence_key": "boundaryLicense"},
    "ocha_codab_ken": {"provider": "UN OCHA / Humanitarian Data Exchange (COD-AB Kenya)",
                       "licence_from": OCHA_METADATA, "licence_key": "licence"},
    "copernicus_dem_glo30_public": {"provider": "ESA / Airbus — Copernicus DEM GLO-30 Public (AWS open data)",
                                    "licence": "NOT VERIFIED (03 catalogue DS-ENV-001: Copernicus DEM licence text not read)"},
    "esa_worldcover_2021_v200": {"provider": "ESA WorldCover consortium", "licence_from_raster_metadata": "license"},
    "soilgrids_2": {"provider": "ISRIC — World Soil Information (SoilGrids 2.0 WCS)",
                    "licence": "CC BY 4.0 per 03 catalogue DS-ENV-009 (grade S, NOT VERIFIED on the provider page)"},
    "chirps_v3_monthly_m3_extent": {"provider": "Climate Hazards Center (UCSB); retrieved via the BaobabTech third-party mirror",
                                    "licence_from_manifest_dataset": "licence"},
    "hydrobasins_africa_v1c": {"provider": "WWF / McGill HydroSHEDS",
                               "licence": "custom HydroSHEDS licence — NOT VERIFIED (manifest: check redistribution terms)"},
    "hydrorivers_africa_v10": {"provider": "WWF / McGill HydroSHEDS",
                               "licence": "custom HydroSHEDS licence — NOT VERIFIED (manifest: check redistribution terms)"},
}

# ---- raster product specifications -----------------------------------------------------------------
CHIRPS_FIRST, CHIRPS_LAST = (1981, 1), (2026, 10)
CHIRPS_GRID = {"size": (92, 95), "pixel": 0.05000000074505806, "epsg": 4326, "nodata": -9999.0, "type": "Float32"}
DEM = {"size": (3600, 3600), "pixel": 1.0 / 3600.0, "epsg": 4326, "type": "Float32", "registration": "Point",
       "documented_nodata_candidates": (-32767.0,),    # Copernicus DEM handbook value — text NOT VERIFIED here
       "plausible_m": (-50.0, 5300.0)}                 # PROPOSED: region relief (coast to Aberdares/Mau)
WORLDCOVER = {"size": (36000, 36000), "pixel": 1.0 / 12000.0, "epsg": 4326, "type": "Byte", "nodata": 0,
              "classes": {10: "Tree cover", 20: "Shrubland", 30: "Grassland", 40: "Cropland", 50: "Built-up",
                          60: "Bare/sparse vegetation", 70: "Snow and ice", 80: "Permanent water bodies",
                          90: "Herbaceous wetland", 95: "Mangroves", 100: "Moss and lichen"}}
SOIL_PROPERTIES = ("clay", "sand", "silt", "soc", "phh2o", "bdod", "cec")
SOIL_DEPTHS = ("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")
SOIL_STATS = ("mean", "uncertainty")
SOIL_NOMINAL_RES_M = 250.0
SOIL_NATIVE_ORIGIN = (-19949000.0, 8361750.0)   # SoilGrids 2.0 native IGH grid origin (250 m lattice) — PRODUCT
# Mapped units / conversion factors (SoilGrids 2.0 documentation; PRODUCT, page text not re-read in M3):
# stored integer / factor = conventional unit. Plausible stored-value ranges are PROPOSED.
SOIL_UNITS = {
    "clay":  {"stored": "g/kg", "factor": 10, "conventional": "%", "plausible": (0, 1000)},
    "sand":  {"stored": "g/kg", "factor": 10, "conventional": "%", "plausible": (0, 1000)},
    "silt":  {"stored": "g/kg", "factor": 10, "conventional": "%", "plausible": (0, 1000)},
    "soc":   {"stored": "dg/kg", "factor": 10, "conventional": "g/kg", "plausible": (0, 6000)},
    "phh2o": {"stored": "pH x 10", "factor": 10, "conventional": "pH", "plausible": (25, 110)},
    "bdod":  {"stored": "cg/cm3", "factor": 100, "conventional": "kg/dm3", "plausible": (10, 230)},
    "cec":   {"stored": "mmol(c)/kg", "factor": 10, "conventional": "cmol(c)/kg", "plausible": (0, 1500)},
}
SOIL_UNCERTAINTY_SEMANTICS = ("(Q0.95 - Q0.05) / Q0.50, stored x10 (SoilGrids 2.0 'uncertainty' layer; "
                              "dimensionless prediction-interval ratio)")

# ---- thresholds -----------------------------------------------------------------------------------
THRESHOLDS = {
    "county_features": {"value": 47, "authority": "APPROVED (M3 brief §6; 47 counties of Kenya)"},
    "invalid_county_geometries": {"value": 0, "authority": "APPROVED (05 §6.4 / M3 brief §6)"},
    "dem_nodata_pct": {"value": 1.0, "authority": "APPROVED (05 §6.5: ≤ 1 % inside the processing extent, reported per county)"},
    "worldcover_nodata_pct": {"value": 5.0, "authority": "APPROVED (05 §6.5: ≤ 5 % inside the processing extent, reported per county)"},
    "misaligned_tiles": {"value": 0, "authority": "APPROVED (05 §6.5)"},
    "resolution_exact": {"value": "exact", "authority": "APPROVED (05 §6.5: declared vs actual resolution exact)"},
    "child_in_parent_pct": {"value": 99.5, "authority": "APPROVED (05 §6.4)"},
    "sibling_gap_overlap_pct": {"value": 0.1, "authority": "APPROVED (05 §6.4)"},
    "missing_chirps_months": {"value": 0, "authority": "APPROVED (M3 brief §6)"},
    "duplicate_chirps_months": {"value": 0, "authority": "APPROVED (M3 brief §6)"},
    "missing_soil_combinations": {"value": 0, "authority": "APPROVED (M3 brief §6)"},
    "buffer_m": {"value": BUFFER_M, "authority": "APPROVED (M3 brief §6; 02 §4.5 provisional 2 km)"},
    "extent_contains_upstream": {"value": "100 %", "authority": "APPROVED (07 M3 row: processing extent ⊇ upstream catchments)"},
    "coverage_pct": {"value": 100.0, "authority": "APPROVED (M3 brief §6: full county + catchments + buffer)"},
    # proposed where the specification is silent
    "soil_nodata_pct": {"value": 10.0, "authority": "PROPOSED (no approved SoilGrids threshold; 10 % allows water/urban masking)"},
    "chirps_nodata_pct": {"value": 1.0, "authority": "PROPOSED (no approved CHIRPS threshold; land cells should be valued)"},
    "implausible_cells": {"value": 0, "authority": "PROPOSED (no approved threshold; any implausible value is reported)"},
    "texture_sum_tolerance": {"value": (990, 1010), "authority": "PROPOSED (clay+sand+silt mean, g/kg)"},
}
