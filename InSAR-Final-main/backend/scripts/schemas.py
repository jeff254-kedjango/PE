"""Arrow schemas of the InSAR Parquet tables — the single source of truth shared by phenomena.py,
join_insar.py, postprocess.py (which re-exports them) and datasets.py (validation).

Kept in this dependency-light module (pyarrow only) so that validating or publishing a generation
does not import the scientific stack postprocess.py needs (statsmodels / scipy / pandas: ~100 MiB of
resident memory per process, measured; dev/bench/RESULTS.md, memory amendment)."""
from __future__ import annotations

import pyarrow as pa

# ============================================================================
# Arrow schemas — single source of truth shared by phenomena.py and join_insar.py
# ============================================================================

BUILDINGS_SCHEMA = pa.schema([
    ("building_id",            pa.int64()),
    ("aoi_code",               pa.string()),
    ("footprint_source",       pa.string()),
    ("osm_id",                 pa.int64()),
    ("open_buildings_id",      pa.string()),
    ("geom_wkb",               pa.binary()),
    ("centroid_lon",           pa.float64()),
    ("centroid_lat",           pa.float64()),
    ("height_m",               pa.float64()),
    ("insar_height_m",         pa.float64()),
    ("insar_height_sigma_m",   pa.float64()),
    ("fused_height_m",         pa.float64()),
    ("height_imputed",         pa.bool_()),     # True = height absent from source, estimated
    ("n_floors",               pa.int32()),
    ("insar_pixel_share",      pa.uint16()),    # # buildings sharing this building's 78 m InSAR cell
    ("soil_class",             pa.string()),
    ("riparian_dist_m",        pa.float64()),
    ("shoreline_dist_m",       pa.float64()),
    ("reclaimed_land",         pa.bool_()),
    ("built_year",             pa.int32()),
    # Tier 1: coherence-velocity classification + accel.
    ("classification",         pa.uint8()),
    ("velocity_accel_mm_yr2",  pa.float64()),
    # Tier 2: STL trend decomposition outputs.
    ("trend_slope_mm_yr",      pa.float64()),
    ("seasonal_amplitude_mm",  pa.float64()),
    ("trend_r2",               pa.float64()),
    ("failure_mode",           pa.uint8()),
    # Absolute danger tier (0=STABLE … 4=CRITICAL), comparable across AOIs. Single
    # source of truth for the frontend threat badge. See postprocess.danger_level.
    ("danger_level",           pa.uint8()),
    # Tier 3: velocity σ and cohort percentile context.
    ("velocity_sigma_mm_yr",   pa.float64()),
    ("velocity_ew_sigma_mm_yr", pa.float64()),
    ("cohort_composite_pct",   pa.uint8()),
    ("cohort_shear_pct",       pa.uint8()),
    ("cohort_size",            pa.uint16()),
    # ARCHITECTURE_THREE C1/C4 — fixed-grid block membership + block-relative
    # cohort percentile. block_id = iy*nx + ix (uint16; nx/ny from the AOI bbox,
    # see assign_blocks). cohort_block_pct = percentile rank of this building's
    # latest composite_risk *within its own block* (singletons → 50).
    ("block_id",               pa.uint16()),
    ("cohort_block_pct",       pa.uint8()),
    # ARCHITECTURE_THREE B1 — closure-phase RMS per pixel (rad). Surfaces as
    # "atmospheric noise: low/med/high" badge. High = residual tropo/decorr,
    # NOT geometry change.
    ("closure_rms_rad",        pa.float32()),
    # ARCHITECTURE_THREE B3 — DEM residual estimate (m) from MintPy's joint
    # velocity+DEM solve. |residual| > 15 m → flag this building "DEM-uncertain"
    # in the UI; the apparent velocity is partly DEM artefact, not deformation.
    ("dem_err_m",              pa.float32()),
    ("dem_err_flag",           pa.bool_()),
    # ASC+DESC decomposition provenance. "decomposed_2look" = this building's
    # pixel had a real ascending+descending east-west solution (drift measured);
    # "los_1look" = single orbit only, vertical-equivalent, drift unknown (v_ew
    # and velocity_ew_sigma_mm_yr are NULL). Lets the UI badge drift honestly.
    ("decomposition_mode",     pa.string()),
    # External structural-flag fusion (the second sensor — engineer/authority
    # judgement of construction quality, which InSAR cannot see). All NULL/0 on a
    # building with no flag ⇒ scoring is identical to the motion-only path.
    # state: 0=NONE/uninspected 1=CLEARED 2=UNSAFE 3=AUTH_UNSAFE (see STRUCT_*).
    ("structural_flag_state",       pa.uint8()),
    ("structural_flag_observed_at", pa.date32()),   # NULL if unflagged; age computed at build time
    ("structural_flag_source",      pa.string()),   # 'engineer' | 'authority' | NULL
])

# ARCHITECTURE_THREE B2 — coherence sparkline. One row per building, holding a
# fixed-length packed Float32 binary of `n_epochs` values. Stored as a
# `binary` column rather than `list<float32>` so the read path is a single
# zero-copy memcpy into a JS Float32Array. `n_epochs` is the count for the AOI;
# the frontend reads it from the bundle header and reshapes accordingly.
COH_SERIES_SCHEMA = pa.schema([
    ("building_id",  pa.int64()),
    ("aoi_code",     pa.string()),
    ("coh_series",   pa.binary()),   # raw little-endian Float32, length = 4 × n_epochs
])

SUBSIDENCE_SCHEMA = pa.schema([
    ("building_id",                  pa.int64()),
    ("aoi_code",                     pa.string()),
    ("observation_date",             pa.date32()),
    ("displacement_mm",              pa.float64()),
    ("trend_displacement_mm",        pa.float64()),
    ("velocity_mm_yr",               pa.float64()),
    ("velocity_horizontal_ew_mm_yr", pa.float64()),
    ("coherence",                    pa.float64()),
])

ENV_SCHEMA = pa.schema([
    ("building_id",      pa.int64()),
    ("aoi_code",         pa.string()),
    ("period_start",     pa.date32()),
    ("groundwater_anom", pa.float64()),
    ("rainfall_anom_mm", pa.float64()),
    ("ndvi_proxy",       pa.float64()),
    ("composite_risk",   pa.float64()),
])
