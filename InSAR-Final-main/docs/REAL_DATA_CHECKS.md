# Real-data checks remaining (M7 slice-aware acquisition and mosaic)

Status on 2026-12-05: every item below is **NOT RUN**. The slice-aware ordering (`scripts/hyp3_pipeline.py`
`plan_slice_pairs`), the clip stage (`scripts/clip_to_common_grid.py`) and the slice mosaic
(`scripts/mosaic_slices.py`) are verified only with synthetic catalogue scenes, a HyP3 stand-in, synthetic NumPy
rasters and synthetic GeoTIFFs written and reopened with the system GDAL 3.4.1
(`tests/test_multi_slice_acquisition.py`, `tests/test_mosaic_currentness.py`, `tests/test_mosaic_gdal.py`). No
HyP3 or Sentinel-1 product was ordered or downloaded for this work. The MintPy conda environment that runs the
clip and mosaic in production (`scripts/setup_mintpy_env.sh`, `~/miniforge3`) is **not installed** on the
development machine, so its GDAL build was not exercised either.

These are the checks the data-validation phase must run before a multi-slice county tile is processed for real.
Each names what to measure, where the code makes an assumption, and what a failure would look like.

| # | Check | Assumption in the code | How to run it | Failure looks like |
|---|-------|------------------------|---------------|--------------------|
| 1 | **Overlap suitability of real seams.** For each slice seam a planned tile straddles (Nakuru ascending 130, frames 1173/1178; the other seams listed in `docs/frame-plans/…/frame-plan.json`), the number of pixels both clipped slices hold on the 80 m clip grid, and their coherence. | `MIN_OVERLAP_PX = 25` shared valid pixels are enough to estimate one offset (`mosaic_slices.py`). Along-track burst overlap is ~1.5 km, i.e. roughly 15–20 rows of 80 m pixels times the tile width; that it is coherent is not known. | Order ONE epoch pair of one seam tile (`hyp3_pipeline submit --aoi <tile> --track ASCENDING/130 --watch`), clip, then read `mosaic.json` (`overlap_px`, `residual_spread_rad`) and plot the coherence of the strip. | `MosaicRefused: shares N valid pixel(s)` for most pairs, or a strip dominated by low-coherence pixels. |
| 2 | **Phase-offset constancy across real seams.** Whether two separately unwrapped slices differ by ONE constant over the strip. | A constant (median) offset; refused when the robust spread exceeds `MAX_RESIDUAL_RAD = π/2`. A ramp (orbit or tropospheric difference between the slices' unwrapping) is NOT modelled. | For several epoch pairs: the distribution of `out − b` over the strip (`merge_phase`), a plane fit of it against row/column, the spread recorded in `mosaic.json`. Compare the mosaicked velocity across the seam with a single-slice reference where one exists. | A spread near or above π/2, a significant gradient of the difference, or a velocity step along the seam row in the inverted stack. |
| 3 | **HyP3 handling of partly overlapping granules.** What INSAR_GAMMA delivers when the reference and secondary scenes of a slice cover the tile only partly (the planner orders a slice when it intersects the tile). | One product per scene pair, georeferenced on HyP3's UTM grid, no-data 0 outside the burst coverage; the clip warps with `-srcnodata 0 -dstnodata 0`. | Inspect one delivered product per slice: extent, no-data value (`gdalinfo`), whether the burst coverage matches the scene footprint, and the `.txt` metadata the mosaic copies from the FIRST slice (orbit, baseline). | A product with a no-data value other than 0 (`read_raster` refuses it), shifted extents, or metadata that differ materially between the two slices of one pass. |
| 4 | **Job-name length.** `HYP3_NAME_MAX = 20` is enforced for slice-aware names (`n-A130-25010112-1178` is exactly 20); the module's comment that justifies 20 is missing ("comment above" refers to nothing). Legacy (non-slice) names are not length-checked. | The HyP3 API accepts such names and returns them unchanged; name-based resume (`_ondisk_pair_index`, `_dir_key`) depends on it. | Submit one real job with the longest planned name; read it back with `find_jobs`; confirm the limit in the HyP3 API schema of the day. | A rejected submission, or a truncated name that the resume index cannot match. |
| 5 | **Grid identity after the real clip.** Every clipped slice of one epoch pair on exactly one grid. | `clip_to_common_grid` warps every raster with `-te … -ts W H` in EPSG:32737, so the mosaic's grid check (size, geotransform within ⅛ pixel, CRS) passes. | Run the clip in the MintPy environment on the products of check 3; the mosaic refuses otherwise. | `… is not on the grid of …` from the mosaic. |
| 6 | **Water-mask semantics of real products.** | HyP3 water mask: 1 = land, 0 = water; merged as "land where any slice says land" with 0 as no-data, so water is 0 in the mosaic. | Compare the mosaicked mask with the single-slice masks over the strip. | Land/water inverted, or a value other than 0/1. |
| 7 | **The mosaic's cost on real sizes.** | Content hashing (SHA-256, measured ~270 MB/s on the development machine, 300 MB synthetic file) of clipped slices is negligible; a 5 km tile at 80 m is ~63 × 63 px per raster (more where its processing box is wider). | Time `python -m scripts.mosaic_slices` on the real clipped slices. | — (informational) |

What is NOT a check here because it is already enforced on every route (2026-12-05): GACOS troposphere,
EPSG:4326, velocity not no-data / degenerate / implausible, ≥ 24 epochs and MintPy product completeness are
applied inside the join (`scripts/join_insar.stack_gates`) and required by the manifest validator
(`scripts/quality.entry_gate_errors`); they will refuse bad real data, but whether their thresholds suit real
county stacks is part of the M7 real-data validation that is DEFERRED BY OWNER.
