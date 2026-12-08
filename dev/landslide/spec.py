"""What the landslide screening run reads, produces and must say about itself (constants only — no GDAL, no numpy, so
the twin's tests can read this file and compare it with twin/landslide_contract.py).

Every product is REGIONAL (30 m), PROVISIONAL and UNVALIDATED. The factor layers are geometric properties of the
Copernicus DEM GLO-30 Digital SURFACE Model (buildings and canopy are in it — it is not bare-earth terrain). The
screening index is a fixed, documented combination of those properties whose weights are ENGINEERING ASSUMPTIONS: it
is not calibrated, not trained, not a probability of occurrence and not a hazard or risk classification.
"""
from __future__ import annotations

EPSG = 32737
CRS = f"EPSG:{EPSG}"
NODATA = -9999.0
PRODUCT_CLASS = "regional_screening"
REGIONAL_FROM_M = 30.0                      # 05 §6.7: a grid of 30 m or coarser is labelled "regional"
LABELS = ("REGIONAL", "PROVISIONAL", "UNVALIDATED")
VALIDATION_NOT_VERIFIED = "NOT VERIFIED"
VALIDATION_GATE = "NOT VERIFIED — DATA-BLOCKED"
STORAGE_AREA = "PE_M9_LANDSLIDE_ROOT"
BUNDLE_FORMAT = "pe-landslide-bundle/1"
MANIFEST_FORMAT = "pe-landslide-manifest/1"
SOURCE_ID = "m9.landslide_terrain_screening"
SURFACE = "Digital SURFACE Model (Copernicus DEM GLO-30) — not bare earth"
# The epoch the Copernicus DEM GLO-30 surface was acquired in (TanDEM-X, as the M3 catalogue and M8 record it).
TERRAIN_EPOCH = ("2011-01-01", "2016-01-01")
SCENARIO = {"id": "static-terrain-no-trigger",
            "description": "static geometry of the Copernicus DEM GLO-30 surface; no rainfall, seismic or human trigger; "
                           "no event; no time dimension"}

# The accepted M3 derived products the run reads (dev/m3qa/derived.py registry) — the same four M8 reads. The slope is
# the M3 product (dev/m3qa/slope.py, Horn 1981): it is REUSED, never recomputed into a second slope product.
M3_PRODUCTS = {"dem": "m3_dem_glo30_dsm_epsg32737_30m", "slope": "m3_slope_dsm_glo30_epsg32737_30m",
               "extents": "m3_processing_extents_level12_geodesic2km_v2",
               "catchments": "m3_selected_catchments_level12_repaired"}

# ---- method parameters (recorded in every run; a change is a different run id) ----------------------------------------
RELIEF_RADIUS_CELLS = 5                     # local relief: max − min of the surface in a (2·5 + 1)² = 11 × 11 cell window
BLOCK_ROWS = 1024                           # rows processed at a time (bounded memory); results do not depend on it
STEEP_PERCENTILE = 95.0                     # "steep-terrain portion" of a county: cells at or above this percentile of ITS OWN slope
SLOPE_REPORT_BINS_DEG = (5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 45.0)   # reporting bins of the slope table — NOT classes
SLOPE_CONSISTENCY_TOL_DEG = 0.01            # the M3 slope must equal Horn's slope of the M3 surface model within this

# The screening index. ENGINEERING ASSUMPTIONS — not calibrated against any inventory (none exists), not a probability.
INDEX_WEIGHTS = {"slope": 0.60, "relief": 0.25, "convergence": 0.15}
INDEX_FORMULA = ("index = 0.60·S + 0.25·R + 0.15·C, each term in [0, 1]:  S = sin(β), β = the M3 slope of the surface "
                 "model;  R = min(local relief / window width, 1), local relief = max − min of the surface in the 11 × 11 "
                 "cell window (window width 330 m at 30 m);  C = min(max(plan curvature × cell size, 0), 1), plan curvature "
                 "= second derivative of the surface ACROSS the slope direction (positive = convergent hollow). A cell "
                 "where any term has no value has NO index value")
INDEX_BASIS = (
    "S: sin β is the fraction of gravity acting along the slope — the one factor every susceptibility method shares",
    "R: relief relative to the window width is the mean gradient across 330 m; it carries the height of the slope above "
    "and below a cell, which a 3 × 3 slope does not see",
    "C: across-slope concavity (a hollow) concentrates subsurface and surface water; scaled by the cell size it is "
    "dimensionless",
    "the weights 0.60 / 0.25 / 0.15 express only that slope dominates; they are assumptions of this version, chosen "
    "before any result was looked at and never fitted to data",
)

COMMON_LIMITATIONS = (
    "REGIONAL screening on a 30 m grid; PROVISIONAL and UNVALIDATED — not a probability of landslide occurrence, not a "
    "professionally verified hazard classification, not a site-level slope-stability assessment",
    "validation against a landslide inventory (ROC AUC, 05 §6.7): NOT VERIFIED — DATA-BLOCKED: no national or county "
    "landslide inventory is available (DS-LS-004), and NASA COOLR / LHASA are not acquired (DS-LS-001, DS-LS-002)",
    "nothing is trained or calibrated: no labels exist; the index weights are engineering assumptions",
    "the surface is the Copernicus DEM GLO-30 Digital SURFACE Model (buildings, canopy, bridges and embankments are in "
    "it): it is NOT bare-earth terrain, and every derivative carries that bias — strongest in built-up and forested "
    "areas; its vertical accuracy is unverified here",
    "geometry only: no geology or lithology, no soil strength or depth, no groundwater, no land cover or land-use change, "
    "no road cuts or quarries, no rainfall or seismic trigger, no past landslides",
    "features smaller than a few cells (cut slopes, river banks, small scarps) are not resolved at 30 m",
    "computed over the M3 processing extent (county ∪ Level-12 upstream catchments + 2 km), never clipped at the county "
    "boundary; a cell without a value is MISSING — it is not stable ground and not low susceptibility",
    "EPSG:32737 grid distances differ from ground distances by the UTM scale factor (about −0.04 % to +0.1 %)",
    "internal engineering use only: distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared",
)

LAYERS = {
    "landslide_factor_aspect": {
        "kind": "factor", "units": "degree", "title": "Aspect of the surface model",
        "quantity": "direction of steepest descent, degrees clockwise from GRID north in [0, 360), from the same Horn "
                    "(1981) 3 × 3 derivatives as the M3 slope",
        "limitations": ("a cell whose Horn gradient is exactly zero (flattened water surfaces, level roofs) has no "
                        "direction: no value", "grid north of EPSG:32737, not true north",
                        "a circular quantity: 0 and 360 are the same direction; it is not a factor of the index")},
    "landslide_factor_profile_curvature": {
        "kind": "factor", "units": "1/m", "title": "Profile curvature of the surface model",
        "quantity": "second derivative of the surface ALONG the slope direction (Zevenbergen & Thorne 1987 3 × 3 "
                    "derivatives): positive = concave (slope easing downhill), negative = convex (crest, shoulder)",
        "limitations": ("a cell whose gradient is exactly zero has no slope direction: no value",
                        "second derivatives amplify the surface model's noise and its building / canopy steps",
                        "published as a factor only: it is not a term of the index")},
    "landslide_factor_plan_curvature": {
        "kind": "factor", "units": "1/m", "title": "Plan (across-slope) curvature of the surface model",
        "quantity": "second derivative of the surface ACROSS the slope direction (Zevenbergen & Thorne 1987 3 × 3 "
                    "derivatives): positive = convergent (hollow), negative = divergent (spur, ridge)",
        "limitations": ("a cell whose gradient is exactly zero has no slope direction: no value",
                        "second derivatives amplify the surface model's noise and its building / canopy steps")},
    "landslide_factor_local_relief": {
        "kind": "factor", "units": "m", "title": "Local relief of the surface model",
        "quantity": "highest minus lowest surface height in the 11 × 11 cell window (330 m × 330 m) centred on the cell",
        "limitations": ("a cell whose window is not complete (raster edge, a missing height) has no value",
                        "includes the heights of buildings and canopy")},
    "landslide_screening_index": {
        "kind": "screening_index", "units": "1", "title": "Terrain screening index (unitless, uncalibrated)",
        "quantity": INDEX_FORMULA,
        "limitations": ("a unitless ORDERING of cells by terrain geometry in [0, 1] — not a probability, not a hazard "
                        "class; no threshold on it has any established meaning and none is supplied",
                        "its weights are engineering assumptions of version 1.0.0; a different, equally defensible "
                        "choice would order some cells differently",
                        "a low value does not mean that a slope is stable")},
}
FACTOR_LAYERS = tuple(k for k, v in LAYERS.items() if v["kind"] == "factor")
INDEX_LAYER = "landslide_screening_index"

# What each candidate input is, whether it is on disk, and whether THIS version uses it — and why. Nothing is used
# because the architecture could use it. (dataset → decision; recorded in every manifest.)
INPUT_DECISIONS = {
    "surface_model": {"catalogue_ref": "DS-ENV-001", "used": True,
                      "decision": "USED — M3 product m3_dem_glo30_dsm_epsg32737_30m (Copernicus DEM GLO-30, a Digital "
                                  "SURFACE Model), verified against the M3 derived manifest"},
    "slope": {"catalogue_ref": "DS-LS-003 / DS-ENV-001", "used": True,
              "decision": "USED — M3 product m3_slope_dsm_glo30_epsg32737_30m (Horn 1981), reused as it is; not recomputed "
                          "into a second slope product"},
    "aspect_curvature_relief": {"catalogue_ref": "DS-LS-003", "used": True,
                                "decision": "DERIVED here from the same surface model on the same grid (no M3 product "
                                            "exists for them); published as separate factor layers"},
    "contributing_area_twi": {"catalogue_ref": "DS-ENV-001 (M8 products flood_terrain_upstream_area, flood_terrain_twi)",
                              "used": False,
                              "decision": "NOT USED, not duplicated — it exists as M8 screening products of the same "
                                          "surface and extent. D8 routing on a surface model is steered by buildings, "
                                          "canopy and embankments, and a high wetness index marks valley floors: without "
                                          "an inventory neither its sign nor its weight for slope failure can be supported"},
    "land_cover_worldcover_2021": {"catalogue_ref": "DS-ENV-007", "used": False,
                                   "decision": "NOT USED — on disk (ESA WorldCover 2021 v200, 10 m, CC BY 4.0) and "
                                               "authorised for internal engineering, but categorical: turning classes into "
                                               "susceptibility weights needs an inventory, and none exists"},
    "soil_soilgrids_2_native": {"catalogue_ref": "DS-ENV-009", "used": False,
                                "decision": "NOT USED — on disk (SoilGrids 2.0, native 250 m, CC BY 4.0), but 250 m "
                                            "texture predictions with wide uncertainty are not soil strength or depth, and "
                                            "no supported relation to slope failure exists here"},
    "hydrology_hydrobasins_hydrorivers": {"catalogue_ref": "DS-ENV-005", "used": False,
                                          "decision": "NOT USED as a factor — HydroBASINS defines the processing extent "
                                                      "(through the M3 extents product); distance to HydroRIVERS reaches is "
                                                      "not a supported factor without an inventory"},
    "rainfall_tamsat_v3_1": {"catalogue_ref": "DS-FLD-015", "used": False,
                             "decision": "NOT USED — acquired for 2020 only (12 monthly totals, ≈ 4 km): one year is not a "
                                         "climatology and a monthly total says nothing about triggering intensity; this is "
                                         "a static susceptibility screening, not a trigger model"},
    "rainfall_imerg_v07b": {"catalogue_ref": "DS-FLD-010", "used": False,
                            "decision": "NOT ACQUIRED — never substituted by TAMSAT or CHIRPS (ADR-0013)"},
    "rainfall_chirps_v3": {"catalogue_ref": "DS-FLD-009", "used": False,
                           "decision": "NOT USED — the M3 CHIRPS crops are a historical record of that generation; CHIRPS "
                                       "is no longer a rainfall dependency (ADR-0013)"},
    "geology_lithology_faults": {"catalogue_ref": "DS-ENV-010", "used": False,
                                 "decision": "NOT AVAILABLE — no geological, lithological or fault dataset is on disk "
                                             "(DS-ENV-010: not acquired, source unknown)"},
    "landslide_inventory": {"catalogue_ref": "DS-LS-004; DS-LS-002; DS-LS-001", "used": False,
                            "decision": "NOT AVAILABLE — no national / county inventory (DS-LS-004: needs an agreement with "
                                        "NDOC / county disaster units); NASA GLC / COOLR and LHASA are not acquired and "
                                        "their licences are not verified. No label exists: nothing is trained, calibrated "
                                        "or validated"},
}
RAINFALL_INPUTS_USED = tuple(k for k, v in INPUT_DECISIONS.items() if k.startswith("rainfall_") and v["used"])

STATEMENTS = {"probability_of_occurrence": False, "hazard_classification": False, "risk_classes": False,
              "trained_model": False, "calibrated": False, "validated": False, "professionally_verified": False,
              "site_level_assessment": False, "bare_earth_terrain": False}
