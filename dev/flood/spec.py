"""What the flood screening run produces and what it must say about itself (constants only — no GDAL, no numpy, so
the twin's tests can read this file and compare it with twin/flood_contract.py).

Every product is a REGIONAL SCREENING index. None is a validated hydraulic model, a site-level water depth or an
authoritative warning, and none carries a return period: no frequency analysis exists for any of them.
"""
from __future__ import annotations

EPSG = 32737
CRS = f"EPSG:{EPSG}"
NODATA = -9999.0
PRODUCT_CLASS = "regional_screening"
REGIONAL_FROM_M = 30.0                      # 05 §6.7: a grid of 30 m or coarser is labelled "regional"
RETURN_PERIOD_NOT_ESTABLISHED = "not established"
VALIDATION_NOT_VERIFIED = "NOT VERIFIED"
STORAGE_AREA = "PE_M8_FLOOD_ROOT"
BUNDLE_FORMAT = "pe-flood-bundle/1"
MANIFEST_FORMAT = "pe-flood-manifest/1"

# modelling parameters (recorded in every run; a change is a different run id)
DRAINAGE_AREA_KM2 = 1.0                     # contributing area from which a cell is treated as modelled drainage (HAND)
TWI_MIN_TAN_SLOPE = 0.001                   # floor of tan β in ln(a / tan β)
# The epoch the Copernicus DEM GLO-30 surface was acquired in (TanDEM-X, as the M3 catalogue records it).
TERRAIN_EPOCH = ("2011-01-01", "2016-01-01")

SOURCE_ID = "m8.flood_terrain_screening"
M3_PRODUCTS = {"dem": "m3_dem_glo30_dsm_epsg32737_30m", "slope": "m3_slope_dsm_glo30_epsg32737_30m",
               "extents": "m3_processing_extents_level12_geodesic2km_v2",
               "catchments": "m3_selected_catchments_level12_repaired"}
M3_SOURCES = {"dem": ("m3.copernicus_dem_glo30", "DS-ENV-001"), "slope": ("m3.slope_dsm_glo30", "DS-ENV-001"),
              "extents": ("m3.processing_extents", "DS-ADM-001; DS-ADM-002; DS-ENV-005"),
              "catchments": ("m3.hydrobasins_v1c", "DS-ENV-005")}

# rainfall providers: SEPARATE products, never blended, never substituted for each other (ADR-0013)
RAINFALL = {
    "tamsat_v3_1": {"bundle_layer": "rainfall_tamsat_v3_1_monthly", "source_id": "rain.tamsat_v3_1", "units": "mm",
                    "catalogue_ref": "DS-FLD-015", "name": "TAMSAT RFE v3.1 monthly"},
    "imerg_v07b": {"bundle_layer": "rainfall_imerg_v07b_monthly", "source_id": "rain.gpm_imerg_v07b", "units": "mm/hr",
                   "catalogue_ref": "DS-FLD-010", "name": "NASA GPM IMERG V07B monthly"},
}

TERRAIN_SCENARIO = {"id": "static-terrain-no-rainfall",
                    "description": "static terrain susceptibility of the Copernicus DEM GLO-30 surface; no rainfall, "
                                   "discharge, tide or surge forcing; no event"}

COMMON_LIMITATIONS = (
    "REGIONAL SCREENING index on a 30 m grid — not a validated hydraulic model, not a site-level water depth, not an "
    "authoritative flood warning",
    "return period: not established (no frequency analysis; no design storm)",
    "validation against independently mapped flood event extents: NOT VERIFIED (no such extent is acquired)",
    "the surface is the Copernicus DEM GLO-30 Digital SURFACE Model (buildings, canopy, bridges and embankments are in "
    "it; culverts, drains and channels narrower than a cell are not); its vertical accuracy is unverified here",
    "no urban drainage network, no river survey, no hydraulic structures, no infiltration, no flow routing in time",
    "sea, lake and reservoir surfaces are not masked: values on open water have no meaning",
    "computed within the M3 processing extent (county ∪ Level-12 upstream catchments + 2 km); flow that crosses the "
    "extent edge, and catchment divides that differ between the DEM and HydroBASINS, are not represented",
    "EPSG:32737 grid distances and cell areas differ from ground values by the UTM scale factor (within about 0.2 % in area)",
    "internal engineering use only: distribution of products derived from the Copernicus DEM and HydroSHEDS is not cleared",
)

LAYERS = {
    "flood_terrain_sink_depth": {
        "units": "m", "title": "Depression depth below spill level",
        "quantity": "filled surface (Priority-Flood) minus the surface: depth below the spill level of the enclosing "
                    "depression — a geometric property of the surface, NOT a water depth",
        "limitations": ("closed (endorheic) basins have no spill in reality: their depth below the modelled spill "
                        "level is large by construction",
                        "depths within the surface model's vertical noise are not distinguishable from zero")},
    "flood_terrain_hand": {
        "units": "m", "title": "Height above the nearest modelled drainage",
        "quantity": "filled height of the cell minus the filled height of the first modelled drainage cell on its D8 "
                    "flow path (HAND)",
        "limitations": ("drainage is MODELLED from the surface (contributing area ≥ the recorded threshold): it is not a "
                        "mapped watercourse or drain, and a cell without a value has no modelled drainage on its path "
                        "inside the extent — which is not evidence that no watercourse exists",)},
    "flood_terrain_upstream_area": {
        "units": "km2", "title": "Upstream contributing area",
        "quantity": "D8 contributing area on the depression-filled surface, the cell included",
        "limitations": ("D8 sends all flow to one neighbour: dispersion on hillslopes and braided or split flow are "
                        "not represented",)},
    "flood_terrain_twi": {
        "units": "ln(m)", "title": "Topographic wetness index",
        "quantity": "ln(a / tan β): a = contributing area per unit contour width (m), β = the accepted M3 slope of the "
                    "surface model (Horn), tan β floored at the recorded minimum",
        "limitations": ("cells where the M3 slope has no value (raster edge) have no value",)},
    "flood_rainfall_upstream_volume_tamsat_v3_1": {
        "units": "m3", "title": "Upstream rainfall input, TAMSAT 3.1 monthly estimate", "rainfall": "tamsat_v3_1",
        "quantity": "rainfall volume that fell on the cell and everything upstream of it in the scenario month: Σ "
                    "(monthly total × cell area) along the D8 flow paths — rainfall INPUT, not runoff or discharge",
        "limitations": ("TAMSAT 3.1 is a satellite-derived ESTIMATE (≈ 4 km cells), sampled at each 30 m cell centre "
                        "without interpolation; it is acquired for 2020 only (12 monthly files) — the scenario month is "
                        "one of those 12 months, not a climatology and not a design storm",
                        "a monthly total says nothing about storm intensity or duration; no losses are subtracted",
                        "never blended with, or replaced by, IMERG or CHIRPS: a different provider is a different product")},
    "flood_rainfall_upstream_volume_imerg_v07b": {
        "units": "m3", "title": "Upstream rainfall input, NASA GPM IMERG V07B monthly estimate", "rainfall": "imerg_v07b",
        "quantity": "as the TAMSAT product, from IMERG monthly mean rate × hours of the month",
        "limitations": ("IMERG V07B is a satellite-derived ESTIMATE (≈ 11 km cells), sampled at each 30 m cell centre "
                        "without interpolation",
                        "a monthly total says nothing about storm intensity or duration; no losses are subtracted",
                        "never blended with, or replaced by, TAMSAT or CHIRPS: a different provider is a different product")},
}
TERRAIN_LAYERS = tuple(k for k, v in LAYERS.items() if "rainfall" not in v)
RAINFALL_LAYERS = {v["rainfall"]: k for k, v in LAYERS.items() if "rainfall" in v}
