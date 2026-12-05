"""FROZEN reference: the per-building AOI bundle builder exactly as served before the vectorized
builder (app/main.py `_build_bundle`, commit 7d30e6f). Test-only; never imported by the app.
tests/test_bundle_equivalence.py requires the served builder to produce byte-identical bundles."""
# flake8: noqa
from __future__ import annotations

import json
import math
import struct

import duckdb
import numpy as np

from scripts.postprocess import _block_grid_meta, aggregate_blocks, defensibility_thresholds


def _finite_or_none(x):
    """A DB number for a JSON response: NaN / ±inf (unmeasured) → None (null)."""
    return None if x is None or not math.isfinite(x) else x


def _build_bundle(con: duckdb.DuckDBPyConnection, aoi_code: str, provenance: dict | None = None,
                  identity: dict | None = None, identity_note: str | None = None) -> bytes:
    """Build one binary payload per AOI:

        [u32 header_len][header_json_utf8][packed binary arrays]

    Header JSON contains AOI metadata + offsets/lengths/dtype for each array
    in the binary section. Frontend reads the response as ArrayBuffer once and
    slices typed-array views into it with zero copies.
    """
    # --- AOI metadata
    meta_row = con.execute(
        """
        SELECT aoi_code, name, center_lon, center_lat, side_m, phenomenon,
               footprint_source, narrative,
               bbox_minlon, bbox_minlat, bbox_maxlon, bbox_maxlat,
               reference_lon, reference_lat, reference_note
        FROM aoi_registry WHERE aoi_code = ?
        """,
        [aoi_code],
    ).fetchone()
    if meta_row is None:
        raise RuntimeError(f"AOI {aoi_code!r} not in registry")

    # --- Static buildings: id + footprint polygon (lon/lat ring) + static attrs
    # ST_AsGeoJSON keeps coordinates as nested arrays; we serialize once into
    # flat [n_buildings] of variable-length rings via a flat ring_coords array
    # + ring_offsets for O(1) lookup by building index.
    cur = con.execute(
        """
        SELECT building_id, ST_AsGeoJSON(geom),
               height_m, insar_height_m, insar_height_sigma_m, fused_height_m,
               height_imputed, insar_pixel_share,
               n_floors, soil_class,
               riparian_dist_m, shoreline_dist_m, reclaimed_land,
               classification, velocity_accel_mm_yr2,
               trend_slope_mm_yr, seasonal_amplitude_mm, trend_r2, failure_mode,
               danger_level,
               velocity_sigma_mm_yr, velocity_ew_sigma_mm_yr,
               cohort_composite_pct, cohort_shear_pct, cohort_size,
               block_id, cohort_block_pct,
               closure_rms_rad, dem_err_m, dem_err_flag,
               structural_flag_state
        FROM buildings WHERE aoi_code = ?
        ORDER BY building_id
        """,
        [aoi_code],
    )
    bids: list[int] = []
    heights: list[float] = []
    insar_heights: list[float] = []
    insar_height_sigmas: list[float] = []
    fused_heights: list[float] = []
    height_imputed: list[int] = []
    insar_pixel_share: list[int] = []
    n_floors_list: list[int] = []
    soil_classes: list[str] = []
    riparian_dist: list[float] = []
    shoreline_dist: list[float] = []
    reclaimed_land: list[bool] = []
    classifications: list[int] = []
    velocity_accel: list[float] = []
    trend_slope: list[float] = []
    seasonal_amp: list[float] = []
    trend_r2_list: list[float] = []
    failure_mode: list[int] = []
    danger_level: list[int] = []
    velocity_sigma: list[float] = []
    velocity_ew_sigma: list[float] = []
    cohort_composite_pct: list[int] = []
    cohort_shear_pct: list[int] = []
    cohort_size: list[int] = []
    # ARCHITECTURE_THREE C1/C4 — block membership + block-relative cohort pct
    block_ids: list[int] = []
    cohort_block_pct: list[int] = []
    # ARCHITECTURE_THREE B1/B3 — diagnostic columns
    closure_rms: list[float] = []
    dem_err: list[float] = []
    dem_err_flag: list[int] = []
    # External structural flag: 0=NONE 1=CLEARED 2=UNSAFE 3=AUTH_UNSAFE. Served so the
    # sidebar can show a "ground-verified" provenance badge (a human assessed this
    # building) — distinct from the motion-threat `classification`. 0/NULL = unflagged.
    structural_flag_state: list[int] = []
    ring_coords: list[float] = []   # flat [lon,lat,lon,lat,...]
    ring_offsets: list[int] = [0]   # [n_buildings + 1]; ring_offsets[i+1]-ring_offsets[i] = vertex count * 2

    for row in cur.fetchall():
        (bid, geojson, height_m, insar_h, insar_sigma, fused_h,
         h_imp, px_share,
         nf, soil, ripa, shore, recl, cls, accel,
         t_slope, s_amp, t_r2, fmode, dlevel,
         v_sig, v_ew_sig, c_comp_pct, c_shear_pct, c_size,
         blk_id, c_block_pct,
         closure_r, dem_e, dem_f, sflag_state) = row
        bids.append(bid)
        heights.append(height_m if height_m is not None else 0.0)
        # NaN (not 0.0) when there is no InSAR height — the real path never
        # computes one (the inversion is unbuilt), so a finite 0.0 would be a lie
        # the frontend can't distinguish from a real measurement. NaN lets the UI
        # gate the InSAR height line/disagreement check off cleanly.
        insar_heights.append(insar_h if insar_h is not None else float("nan"))
        insar_height_sigmas.append(insar_sigma if insar_sigma is not None else float("nan"))
        # Fused is the source-of-truth for 3D rendering; fall back to floor
        # estimate so the map never sees a zero-height building.
        fused_heights.append(
            fused_h if fused_h is not None else (height_m if height_m is not None else 0.0)
        )
        height_imputed.append(1 if h_imp else 0)
        insar_pixel_share.append(int(px_share) if px_share is not None else 1)
        n_floors_list.append(nf if nf is not None else 0)
        soil_classes.append(soil or "")
        riparian_dist.append(ripa if ripa is not None else -1.0)
        shoreline_dist.append(shore if shore is not None else -1.0)
        reclaimed_land.append(bool(recl) if recl is not None else False)
        classifications.append(int(cls) if cls is not None else 0)
        velocity_accel.append(float(accel) if accel is not None else 0.0)
        trend_slope.append(float(t_slope) if t_slope is not None else 0.0)
        seasonal_amp.append(float(s_amp) if s_amp is not None else 0.0)
        trend_r2_list.append(float(t_r2) if t_r2 is not None else 0.0)
        failure_mode.append(int(fmode) if fmode is not None else 0)
        # 2026-12-05: no tier (255) for a NULL tier, and for a legacy 0 on an unmeasured building whose structural
        # flag is not UNSAFE (2) / AUTH_UNSAFE (3) — an unobserved building is never STABLE
        sflag_i = int(sflag_state) if sflag_state is not None else 0
        if dlevel is None or ((v_sig is None or not math.isfinite(v_sig)) and int(dlevel) == 0 and sflag_i not in (2, 3)):
            danger_level.append(255)
        else:
            danger_level.append(int(dlevel))
        # NULL σ = the building was NOT measured (no coherent pixel / 1-look drift).
        # Serve NaN, never 0.0: σ=0 reads as "perfectly measured" (a green confidence
        # pill next to a "Ground stable" badge on a building we have no data for), and
        # zeros would also drag this AOI's σ p75 (sigma_max) below the pipeline's own
        # gate. The frontend treats non-finite σ as "not measured".
        velocity_sigma.append(float(v_sig) if v_sig is not None else float("nan"))
        velocity_ew_sigma.append(float(v_ew_sig) if v_ew_sig is not None else float("nan"))
        cohort_composite_pct.append(int(c_comp_pct) if c_comp_pct is not None else 50)
        cohort_shear_pct.append(int(c_shear_pct) if c_shear_pct is not None else 50)
        cohort_size.append(int(c_size) if c_size is not None else 1)
        block_ids.append(int(blk_id) if blk_id is not None else 0)
        cohort_block_pct.append(int(c_block_pct) if c_block_pct is not None else 50)
        # NaN sentinel (-1.0) — frontend treats negative as "not available";
        # closure_rms_rad is physically in [0, π], so -1 is unambiguous.
        closure_rms.append(float(closure_r) if closure_r is not None else -1.0)
        dem_err.append(float(dem_e) if dem_e is not None else 0.0)
        dem_err_flag.append(1 if dem_f else 0)
        # NULL (unflagged) → 0 (STRUCT_NONE), the same default the column uses.
        structural_flag_state.append(int(sflag_state) if sflag_state is not None else 0)
        coords = json.loads(geojson)["coordinates"][0]  # outer ring
        # drop the closing duplicate vertex; deck.gl expects open rings
        if coords and coords[0] == coords[-1]:
            coords = coords[:-1]
        for lon, lat in coords:
            ring_coords.append(lon)
            ring_coords.append(lat)
        ring_offsets.append(len(ring_coords))

    n_buildings = len(bids)

    # --- Time series: dense [n_buildings, n_months] matrices
    months_rows = con.execute(
        """
        SELECT DISTINCT observation_date FROM subsidence_time_series
        WHERE aoi_code = ? ORDER BY observation_date
        """,
        [aoi_code],
    ).fetchall()
    dates_iso = [str(r[0]) for r in months_rows]
    n_months = len(dates_iso)

    # Pull whole matrix in one shot using DuckDB's native arrow output
    arr = con.execute(
        """
        SELECT s.building_id, s.observation_date,
               s.displacement_mm, s.trend_displacement_mm, s.velocity_mm_yr,
               s.velocity_horizontal_ew_mm_yr, s.coherence
        FROM subsidence_time_series s
        WHERE s.aoi_code = ?
        ORDER BY s.building_id, s.observation_date
        """,
        [aoi_code],
    ).fetchnumpy()

    # Build a dense ordering identical to bids list. Because we ORDERed BY
    # building_id and bids is sorted by building_id too, reshape is direct — but
    # a silent drift (a building missing a month, an extra date, a re-ordered
    # bids list) would misalign every velocity row against the wrong footprint on
    # a life-safety screen. Guard the reshape with per-row id alignment, not just
    # a total-count check. All checks are vectorized O(n_buildings · n_months).
    assert len(arr["building_id"]) == n_buildings * n_months, (
        f"row-count mismatch: expected {n_buildings * n_months} "
        f"({n_buildings} buildings × {n_months} months), got {len(arr['building_id'])} "
        f"— a building is missing months or has a duplicate observation_date."
    )
    bid_matrix = np.asarray(arr["building_id"], dtype=np.int64).reshape(n_buildings, n_months)
    bids_expected = np.asarray(bids, dtype=np.int64)
    # Each row must be a single building repeated across all months…
    assert (bid_matrix == bid_matrix[:, :1]).all(), (
        "time-series reshape misaligned: a row spans >1 building_id — the "
        "(building_id, observation_date) grid is ragged, not dense."
    )
    # …and row i must be building bids[i], so velocity[i] ↔ footprint[i] hold.
    assert (bid_matrix[:, 0] == bids_expected).all(), (
        "time-series order ≠ buildings order: ORDER BY building_id diverged "
        "between the buildings and subsidence queries — velocity rows would map "
        "to the wrong footprints."
    )
    displacement      = np.asarray(arr["displacement_mm"],              dtype=np.float32).reshape(n_buildings, n_months)
    trend_displacement = np.asarray(arr["trend_displacement_mm"],       dtype=np.float32).reshape(n_buildings, n_months)
    velocity          = np.asarray(arr["velocity_mm_yr"],               dtype=np.float32).reshape(n_buildings, n_months)
    velocity_ew       = np.asarray(arr["velocity_horizontal_ew_mm_yr"], dtype=np.float32).reshape(n_buildings, n_months)
    coherence         = np.asarray(arr["coherence"],                    dtype=np.float32).reshape(n_buildings, n_months)

    # --- Composite risk: one value per building (most recent quarter)
    risk_rows = con.execute(
        """
        WITH e AS (
            SELECT building_id, composite_risk,
                   ROW_NUMBER() OVER (PARTITION BY building_id ORDER BY period_start DESC) AS rn
            FROM environmental_index WHERE aoi_code = ?
        )
        SELECT building_id, composite_risk FROM e WHERE rn = 1 ORDER BY building_id
        """,
        [aoi_code],
    ).fetchall()
    risk_map = {r[0]: r[1] for r in risk_rows}
    # No score (NULL / NaN — an unmeasured building, see postprocess.composite_risk) or
    # no row at all stays NaN: a missing score is "no data", never the lowest risk.
    composite_risk = np.array(
        [float("nan") if risk_map.get(b) is None else risk_map[b] for b in bids],
        dtype=np.float32,
    )

    # --- ARCHITECTURE_THREE C1 — fixed-grid block aggregation -----------------
    # Blocks are a pure function of building centroids; per-building block_id was
    # assigned at join/seed time (scripts.postprocess.assign_blocks) from the AOI
    # bbox. Reconstruct the SAME grid here from the bbox so n_blocks matches, then
    # roll buildings up per block. Aggregation is O(n_buildings), recomputed once
    # at startup alongside the rest of the bundle.
    block_ids_np = np.asarray(block_ids, dtype=np.uint16)
    cohort_block_pct_np = np.asarray(cohort_block_pct, dtype=np.uint8)
    aoi_bbox = (meta_row[8], meta_row[9], meta_row[10], meta_row[11])
    grid_meta = _block_grid_meta(aoi_bbox)
    n_blocks = grid_meta["nx"] * grid_meta["ny"]
    # End-of-series velocity per building (most-negative drives "worst").
    vel_end = velocity[:, -1] if n_months > 0 else np.zeros(n_buildings, dtype=np.float32)
    block_agg = aggregate_blocks(
        block_ids_np.astype(np.int64), n_blocks,
        vel_end.astype(np.float32), composite_risk,
        np.asarray(classifications, dtype=np.uint8),
    )

    # --- ARCHITECTURE_THREE B2 — coherence sparkline: one packed Float32 stream
    # per AOI of shape (n_buildings × n_epochs). Read all blobs in one shot,
    # concatenate to a single contiguous bytes object, view as Float32Array on
    # the frontend with shape (n_buildings, n_epochs).
    # Coh_series parquet may not exist on older pipeline runs — treat absence
    # as "feature unavailable" rather than failing startup.
    try:
        coh_rows = con.execute(
            """
            SELECT building_id, coh_series FROM coh_series
            WHERE aoi_code = ? ORDER BY building_id
            """,
            [aoi_code],
        ).fetchall()
    except duckdb.Error:
        coh_rows = []

    if coh_rows:
        coh_by_bid = {r[0]: bytes(r[1]) for r in coh_rows}
        # Every blob in a partition has the same length (T × 4). Infer T from
        # the first blob — saves a parquet metadata read and is correct
        # because the writer enforces uniformity.
        sample_blob = next(iter(coh_by_bid.values()))
        n_coh_epochs = len(sample_blob) // 4
        # Buildings without a coh_series row get a zero blob — keeps the
        # frontend matrix dense, sentinel 0 means "no sample".
        zero_blob = bytes(n_coh_epochs * 4)
        coh_series_flat = b"".join(coh_by_bid.get(b, zero_blob) for b in bids)
        coh_series_np = np.frombuffer(coh_series_flat, dtype=np.float32).copy()
    else:
        n_coh_epochs = 0
        coh_series_np = np.zeros(0, dtype=np.float32)

    # --- Pack binary section
    bids_np            = np.asarray(bids,                dtype=np.int32)
    heights_np         = np.asarray(heights,             dtype=np.float32)
    insar_h_np         = np.asarray(insar_heights,       dtype=np.float32)
    insar_sigma_np     = np.asarray(insar_height_sigmas, dtype=np.float32)
    fused_h_np         = np.asarray(fused_heights,       dtype=np.float32)
    height_imputed_np  = np.asarray(height_imputed,      dtype=np.uint8)
    insar_pixel_share_np = np.asarray(insar_pixel_share, dtype=np.uint16)
    n_floors_np        = np.asarray(n_floors_list,       dtype=np.int16)
    riparian_np        = np.asarray(riparian_dist,       dtype=np.float32)
    shoreline_np       = np.asarray(shoreline_dist,      dtype=np.float32)
    reclaimed_np       = np.asarray(reclaimed_land,      dtype=np.uint8)
    classification_np  = np.asarray(classifications,     dtype=np.uint8)
    velocity_accel_np  = np.asarray(velocity_accel,      dtype=np.float32)
    trend_slope_np     = np.asarray(trend_slope,         dtype=np.float32)
    seasonal_amp_np    = np.asarray(seasonal_amp,        dtype=np.float32)
    trend_r2_np        = np.asarray(trend_r2_list,       dtype=np.float32)
    failure_mode_np    = np.asarray(failure_mode,        dtype=np.uint8)
    danger_level_np    = np.asarray(danger_level,        dtype=np.uint8)
    velocity_sigma_np  = np.asarray(velocity_sigma,      dtype=np.float32)
    # Explicit per-building no-data state: 1 = InSAR measured this building, 0 = no
    # coherent pixel. The pipeline writes σ for every measured building and NULL σ
    # only for unmeasured ones (join_insar.py `dead` rows), so this is the canonical
    # flag the frontend badge, heat-map and CSV all key on.
    insar_measured_np  = np.isfinite(velocity_sigma_np).astype(np.uint8)
    velocity_ew_sigma_np = np.asarray(velocity_ew_sigma, dtype=np.float32)
    # Defensibility gate thresholds for THIS AOI, recomputed from the same σ array
    # the pipeline used (one source of truth: defensibility_thresholds). The
    # frontend ConfidencePill tints each building's σ against sigma_max so the
    # colour bands track each AOI's own distribution (Huruma ≠ Mombasa ≠ real InSAR).
    r2_min_aoi, sigma_max_aoi = defensibility_thresholds(velocity_sigma_np)
    cohort_comp_pct_np = np.asarray(cohort_composite_pct, dtype=np.uint8)
    cohort_shear_pct_np = np.asarray(cohort_shear_pct,   dtype=np.uint8)
    cohort_size_np     = np.asarray(cohort_size,         dtype=np.uint16)
    closure_rms_np     = np.asarray(closure_rms,         dtype=np.float32)
    dem_err_np         = np.asarray(dem_err,             dtype=np.float32)
    dem_err_flag_np    = np.asarray(dem_err_flag,        dtype=np.uint8)
    structural_flag_state_np = np.asarray(structural_flag_state, dtype=np.uint8)
    wsp_index: list[int] = []
    wsp_table: list[str] = []
    for b in [int(x) for x in bids_np.tolist()]:
        w = (identity or {}).get((aoi_code, b))
        if w is None:
            wsp_index.append(-1)
            continue
        if w not in wsp_table:
            wsp_table.append(w)
        wsp_index.append(wsp_table.index(w))
    wsp_index_np = np.asarray(wsp_index, dtype=np.int32)
    ring_coords_np     = np.asarray(ring_coords,         dtype=np.float32)
    ring_offsets_np    = np.asarray(ring_offsets,        dtype=np.int32)

    sections = [
        ("building_id",                 bids_np),
        ("height_m",                    heights_np),
        ("insar_height_m",              insar_h_np),
        ("insar_height_sigma_m",        insar_sigma_np),
        ("fused_height_m",              fused_h_np),
        ("height_imputed",              height_imputed_np),
        ("insar_pixel_share",           insar_pixel_share_np),
        ("n_floors",                    n_floors_np),
        ("riparian_dist_m",             riparian_np),
        ("shoreline_dist_m",            shoreline_np),
        ("reclaimed_land",              reclaimed_np),
        ("classification",              classification_np),
        ("velocity_accel_mm_yr2",       velocity_accel_np),
        ("trend_slope_mm_yr",           trend_slope_np),
        ("seasonal_amplitude_mm",       seasonal_amp_np),
        ("trend_r2",                    trend_r2_np),
        ("failure_mode",                failure_mode_np),
        ("danger_level",                danger_level_np),
        ("velocity_sigma_mm_yr",        velocity_sigma_np),
        ("insar_measured",              insar_measured_np),
        ("wsp_index",                   wsp_index_np),
        ("velocity_ew_sigma_mm_yr",     velocity_ew_sigma_np),
        ("cohort_composite_pct",        cohort_comp_pct_np),
        ("cohort_shear_pct",            cohort_shear_pct_np),
        ("cohort_size",                 cohort_size_np),
        # ARCHITECTURE_THREE C1/C4 — per-building block membership + block cohort
        ("block_id",                    block_ids_np),
        ("cohort_block_pct",            cohort_block_pct_np),
        # ARCHITECTURE_THREE C1 — per-block aggregates (len = n_blocks)
        ("block_count",                 block_agg["count"]),
        ("block_worst_velocity",        block_agg["worst_velocity"]),
        ("block_mean_risk",             block_agg["mean_risk"]),
        ("block_max_risk",              block_agg["max_risk"]),
        ("block_confirmed",             block_agg["confirmed"]),
        # ARCHITECTURE_THREE B1/B3
        ("closure_rms_rad",             closure_rms_np),
        ("dem_err_m",                   dem_err_np),
        ("dem_err_flag",                dem_err_flag_np),
        # External structural-flag state (ground-verified provenance badge).
        ("structural_flag_state",       structural_flag_state_np),
        ("ring_coords",                 ring_coords_np),
        ("ring_offsets",                ring_offsets_np),
        ("displacement_mm",             displacement.reshape(-1)),
        ("trend_displacement_mm",       trend_displacement.reshape(-1)),
        ("velocity_mm_yr",              velocity.reshape(-1)),
        ("velocity_horizontal_ew",      velocity_ew.reshape(-1)),
        ("coherence",                   coherence.reshape(-1)),
        # ARCHITECTURE_THREE B2 — packed (n_buildings × n_coh_epochs) Float32
        ("coh_series",                  coh_series_np),
        ("composite_risk",              composite_risk),
    ]

    body = bytearray()
    arrays_meta: list[dict] = []
    # Each section is padded to an 8-byte boundary so the browser can build
    # Int32Array / Float32Array / (future) Float64Array views directly. Without
    # this, a u1 or i2 array shifts every following section by 1/2 bytes and
    # `new Int32Array(buf, offset, n)` throws "start offset should be a multiple of 4".
    ALIGN = 8
    for name, ndarr in sections:
        pad = (-len(body)) % ALIGN
        if pad:
            body.extend(b"\x00" * pad)
        offset = len(body)
        contig = np.ascontiguousarray(ndarr)
        body.extend(contig.tobytes())
        arrays_meta.append({
            "name":   name,
            "dtype":  contig.dtype.str.lstrip("<>=|"),   # e.g. 'f4', 'i4', 'i2', 'u1'
            "byteOrder": "<",                            # numpy default on x86; FE will use DataView little-endian
            "shape":  list(contig.shape),
            "offset": offset,
            "length": contig.nbytes,
        })

    header = {
        "aoi": {
            "code": meta_row[0], "name": meta_row[1],
            "center_lon": meta_row[2], "center_lat": meta_row[3],
            "side_m": meta_row[4], "phenomenon": meta_row[5],
            "footprint_source": meta_row[6], "narrative": meta_row[7],
            "bbox": [meta_row[8], meta_row[9], meta_row[10], meta_row[11]],
            # ARCHITECTURE_THREE B4 — InSAR reference point. Frontend renders
            # this as the ⚓ pin on the map; tooltip = reference_note.
            "reference": {
                "lon":  meta_row[12],
                "lat":  meta_row[13],
                "note": meta_row[14],
            },
        },
        "n_buildings":   n_buildings,
        "n_months":      n_months,
        # Per-AOI defensibility gate: σ ≤ sigma_max is the trustworthy band the
        # ConfidencePill tints green; r2_min is the linear-fit floor (here for
        # parity / future use). inf σ_max (empty AOI) serialises as null.
        "sigma_max":     None if not np.isfinite(sigma_max_aoi) else float(sigma_max_aoi),
        "r2_min":        float(r2_min_aoi),
        "n_coh_epochs":  n_coh_epochs,  # B2 — coh_series array reshapes to (n_buildings, n_coh_epochs)
        "dates":         dates_iso,
        "soil_classes":  soil_classes,   # variable-length strings stay in JSON header
        # ARCHITECTURE_THREE C1/C3 — fixed-grid block descriptor. The block
        # aggregate arrays (block_count, block_worst_velocity, …) are dense over
        # [0, n_blocks); the frontend reconstructs each block's polygon from this
        # grid: block id b → ix=b%nx, iy=b//nx → cell [minlon+ix*dlon, minlat+iy*dlat].
        "block_grid": {
            "nx":           grid_meta["nx"],
            "ny":           grid_meta["ny"],
            "n_blocks":     n_blocks,
            "minlon":       grid_meta["minlon"],
            "minlat":       grid_meta["minlat"],
            "cell_lon_deg": grid_meta["cell_lon_deg"],
            "cell_lat_deg": grid_meta["cell_lat_deg"],
        },
        # ARCHITECTURE_THREE — 'synthetic' (plausible seed) or 'insar' (real
        # MintPy join). Drives the sidebar disclaimer copy. See scripts/provenance.py.
        # Derived from the loaded generation's validated manifest (scripts/provenance.py);
        # 'synthetic' whenever there is none — never optimistic.
        "data_provenance": (provenance or {}).get("status", "synthetic"),
        "dataset": {
            "generation_id": (provenance or {}).get("generation_id"),
            "layers":        (provenance or {}).get("layers", {}),
            "processing_mode": (provenance or {}).get("processing_mode"),
            # M7 (2026-12-04): the header gained the additive `dataset.quality` disclosure
            # (app/main.py). The reference carries the same key so the byte comparison keeps
            # checking what it is for — the packed arrays and the rest of the header.
            "quality":       (provenance or {}).get("quality"),
        },
        # 2026-12-05: the canonical identity of each building (per-row reference of app/main._identity_index)
        "identity": {
            "wsp_ids": wsp_table,
            "linked": sum(1 for x in wsp_index if x >= 0),
            "unresolved": sum(1 for x in wsp_index if x < 0),
            "shared": sum(1 for k in range(len(wsp_table)) if wsp_index.count(k) > 1),
            "lifecycle_checked": False,
            "note": identity_note,
        },
        "danger_no_data": 255,
        "arrays":        arrays_meta,
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    # Pad the header so the body starts at an 8-byte boundary inside the
    # response buffer. The frontend adds `4 + headerLen` to each in-header
    # `offset`, so this also has to be aligned for the per-section offsets
    # to land on aligned addresses. JSON ignores trailing whitespace.
    HEADER_ALIGN = 8
    pad = (-(4 + len(header_bytes))) % HEADER_ALIGN
    if pad:
        header_bytes = header_bytes + b" " * pad
    out = bytearray()
    out += struct.pack("<I", len(header_bytes))
    out += header_bytes
    out += body
    return bytes(out)
